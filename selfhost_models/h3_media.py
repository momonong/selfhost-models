"""Bounded, decoder-independent media contract for one private H3 job."""
import base64

MAX_VIDEO_REQUEST = 2 * 1024 * 1024
IMAGE_BYTES = 512 * 288 * 3
CLIP_BYTES = 160 * 90 * 3 * 22
AUDIO_RATE = 16000


def decode_guide(guide, seconds):
    if not isinstance(guide, dict) or guide.keys() != {"kind", "data"}:
        raise ValueError("Expected guide.kind and guide.data")
    kind, data = guide["kind"], guide["data"]
    if kind not in ("image", "video", "audio") or not isinstance(data, str):
        raise ValueError("Invalid guide format")
    low, high = {"image": (IMAGE_BYTES, IMAGE_BYTES), "video": (CLIP_BYTES, CLIP_BYTES),
                 "audio": (AUDIO_RATE, seconds * AUDIO_RATE * 2)}[kind]
    if not 4 * ((low + 2) // 3) <= len(data) <= 4 * ((high + 2) // 3):
        raise ValueError("Guide length outside the documented bounds")
    raw = base64.b64decode(data, validate=True)
    if not low <= len(raw) <= high or (kind == "audio" and len(raw) % 2):
        raise ValueError("Invalid guide length")
    return raw
