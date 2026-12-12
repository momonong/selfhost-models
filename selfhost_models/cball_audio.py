"""Bounded CBALL audio transport. Only the 44-byte canonical PCM header is accepted."""
import json
import re
import socket
import struct
import threading
import time
from contextlib import contextmanager
from email.parser import BytesHeaderParser
from email.policy import default

from .home_api import ApiError, interrupt_socket

MAX_SECONDS = 1800
MAX_SPANS = 512
MAX_WAV = 44 + 32000 * MAX_SECONDS
MAX_META = 128 * 1024
CHUNK = 65536
WIRE = "application/vnd.cball.audio-v1"


def reject(code, status=400):
    return ApiError(status, code, code.replace("_", " "))


def reply_error(handler, exc):
    handler.reply(exc.status, exc.body, exc.headers)
    if handler.command != "POST":
        return
    # A close with unread upload bytes can reset the TCP connection and hide the
    # error from a streaming client. Half-close the reply, then drain bounded input.
    try:
        handler.connection.shutdown(socket.SHUT_WR)
        deadline = time.monotonic() + 2
        remaining = MAX_WAV + MAX_META + 4
        while remaining and (timeout := deadline - time.monotonic()) > 0:
            handler.connection.settimeout(timeout)
            block = handler.rfile.read1(min(CHUNK, remaining))
            if not block:
                break
            remaining -= len(block)
    except OSError:
        pass


@contextmanager
def upload_deadline(handler):
    # Keep the socket idle timeout and give authenticated uploads a bounded total budget.
    handler.ingress.cancel()
    timer = threading.Timer(90, interrupt_socket, (handler.connection,))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


@contextmanager
def upload_slot(server):
    if not server.audio_slots.acquire(blocking=False):
        raise reject("upload_slots_full", 429)
    try:
        yield
    finally:
        server.audio_slots.release()


class Body:
    """Never read beyond Content-Length, including when a part declares a false size."""
    def __init__(self, handler):
        headers = handler.headers
        lengths = headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in headers or "Content-Encoding" in headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            raise reject("invalid_framing")
        self.remaining = int(lengths[0])
        if self.remaining > MAX_WAV + MAX_META + 4:
            raise reject("body_too_large", 413)
        self.stream = handler.rfile

    def read(self, size):
        if size > self.remaining:
            raise reject("incomplete_body")
        value = self.stream.read(size)
        if len(value) != size:
            raise reject("incomplete_body")
        self.remaining -= size
        return value

    def line(self, limit):
        line = self.stream.readline(min(limit + 1, self.remaining))
        if not line or len(line) > limit:
            raise reject("invalid_multipart")
        self.remaining -= len(line)
        return line

    def wav(self, target):
        header = self.read(44)
        riff, size, fmt, fmt_len, codec, channels, rate, byte_rate, align, bits, data, count = struct.unpack(
            "<4sI8sIHHIIHH4sI", header)
        if (riff, fmt, fmt_len, codec, channels, rate, byte_rate, align, bits, data) != (
                b"RIFF", b"WAVEfmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data"):
            raise reject("invalid_wav", 422)
        if count + 44 > MAX_WAV:
            raise reject("audio_too_long", 413)
        if count == 0 or count % 2 or size != count + 36:
            raise reject("invalid_wav", 422)
        target.write(header)
        left = count
        while left:
            block = self.read(min(CHUNK, left))
            target.write(block)
            left -= len(block)
        return count / 32000


def multipart(handler, target):
    headers = handler.headers
    if headers.get_content_type() != "multipart/form-data":
        raise reject("unsupported_media_type", 415)
    boundary = headers.get_boundary()
    if not boundary or not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", boundary):
        raise reject("invalid_multipart")
    marker = b"--" + boundary.encode("ascii")
    body = Body(handler)
    fields = {}
    duration = None
    line = body.line(80)
    while line == marker + b"\r\n":
        raw = bytearray()
        while True:
            header = body.line(4096 - len(raw))
            if header == b"\r\n":
                break
            raw.extend(header)
        part = BytesHeaderParser(policy=default).parsebytes(bytes(raw))
        name = part.get_param("name", header="content-disposition")
        if (not name or part.defects or part.get_content_disposition() != "form-data" or
                "Content-Transfer-Encoding" in part or name in fields or len(fields) >= 10):
            raise reject("invalid_multipart")
        if name == "file":
            if duration is not None or part.get_content_type() != "audio/wav" or not part.get_filename():
                raise reject("invalid_audio_file", 415)
            duration = body.wav(target)
            if body.read(2) != b"\r\n":
                raise reject("invalid_wav", 422)
            line = body.line(80)
        else:
            if part.get_filename() is not None:
                raise reject("invalid_field")
            data = bytearray()
            while True:
                line = body.line(65536 + 82 - len(data))
                if line in (marker + b"\r\n", marker + b"--\r\n", marker + b"--"):
                    break
                data.extend(line)
                if len(data) > 65538:
                    raise reject("field_too_large", 413)
            if not data.endswith(b"\r\n"):
                raise reject("invalid_field")
            fields[name] = data[:-2].decode("utf-8")
    if line not in (marker + b"--\r\n", marker + b"--") or body.remaining or duration is None:
        raise reject("invalid_multipart")
    return fields, duration


def private_body(request, audio):
    metadata = json.dumps(request, ensure_ascii=False, allow_nan=False).encode()
    if len(metadata) > MAX_META:
        raise reject("metadata_too_large", 413)
    prefix = struct.pack(">I", len(metadata)) + metadata
    length = len(prefix) + audio.tell()
    audio.seek(0)

    def chunks():
        yield prefix
        yield from iter(lambda: audio.read(CHUNK), b"")

    return chunks(), length
