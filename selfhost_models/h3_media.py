"""Bounded media contract shared by the gateway and private H3 worker."""
import base64

MAX_VIDEO_REQUEST = 16 * 1024 * 1024
MAX_SECONDS = 300
SEGMENT_SECONDS = 15
MAX_MP3 = 12_400_000
IMAGE_BYTES = 512 * 288 * 3
CLIP_BYTES = 160 * 90 * 3 * 22
AUDIO_RATE = 16000


def segment_lengths(seconds):
    """Balance segments so the final request never needs a one-second render."""
    count = (seconds + SEGMENT_SECONDS - 1) // SEGMENT_SECONDS
    size, extra = divmod(seconds, count)
    return [size + (i < extra) for i in range(count)]


def decode_guide(guide, seconds):
    """Validate both API hops before dispatch. Legacy images condition the start."""
    if not isinstance(guide, dict):
        raise ValueError("Expected a guide object")
    fields = {"kind", "data"}
    kind = guide.get("kind")
    if kind == "image" and "mode" in guide:
        fields.add("mode")
        if guide["mode"] not in ("first", "last", "pair", "reference"):
            raise ValueError("Invalid image guide mode")
        if guide["mode"] == "pair":
            fields.add("last_data")
    mp3 = False
    if kind == "audio" and "usage" in guide:
        fields.add("usage")
        if guide["usage"] not in ("reference", "soundtrack"):
            raise ValueError("Invalid audio usage")
        if guide["usage"] == "soundtrack" and guide.get("encoding") == "mp3":
            fields.add("encoding")
            mp3 = True
    if guide.keys() != fields or kind not in ("image", "video", "audio"):
        raise ValueError("Invalid guide fields")
    low, high = {"image": (IMAGE_BYTES, IMAGE_BYTES), "video": (CLIP_BYTES, CLIP_BYTES),
                 "audio": (AUDIO_RATE, seconds * AUDIO_RATE * 2)}[kind]

    if mp3:
        low, high = 128, MAX_MP3

    def decode(data):
        if not isinstance(data, str) or not 4 * ((low + 2) // 3) <= len(data) <= 4 * ((high + 2) // 3):
            raise ValueError("Guide length outside the documented bounds")
        raw = base64.b64decode(data, validate=True)
        if not low <= len(raw) <= high or (kind == "audio" and not mp3 and len(raw) % 2):
            raise ValueError("Invalid guide length")
        if mp3 and not (raw[0] == 255 and raw[1] & 0xe6 == 0xe2):
            raise ValueError("Expected tag-free MPEG Layer III audio")
        return raw

    raw = decode(guide["data"])
    if "last_data" in fields:
        return raw, decode(guide["last_data"])
    return raw
