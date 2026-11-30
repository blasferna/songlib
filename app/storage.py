"""
Storage helpers for recordings.

Recordings live in the default storage, which is either a private S3 bucket
(production) or the local filesystem (development). These helpers hide the
difference:

- ``presigned_post``  — instructions for the browser to upload straight to S3,
                        bypassing gunicorn (shows can be hundreds of MB).
- ``presigned_get``   — a short-lived URL to stream or download an object.
- ``ranged_file_response`` — local-storage response that honours HTTP ``Range``
                        so seeking works in the audio player during development.
"""

from __future__ import annotations

import mimetypes
import os
import re

from django.conf import settings
from django.core.files.storage import default_storage
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.utils.http import content_disposition_header

# Declared content type → canonical (content type, extension).
AUDIO_TYPES = {
    "audio/mpeg": ("audio/mpeg", ".mp3"),
    "audio/mp3": ("audio/mpeg", ".mp3"),
    "audio/mp4": ("audio/mp4", ".m4a"),
    "audio/x-m4a": ("audio/mp4", ".m4a"),
    "audio/m4a": ("audio/mp4", ".m4a"),
    "audio/aac": ("audio/aac", ".aac"),
    "audio/x-aac": ("audio/aac", ".aac"),
    "audio/wav": ("audio/wav", ".wav"),
    "audio/x-wav": ("audio/wav", ".wav"),
    "audio/wave": ("audio/wav", ".wav"),
    "audio/vnd.wave": ("audio/wav", ".wav"),
    "audio/ogg": ("audio/ogg", ".ogg"),
    "audio/opus": ("audio/ogg", ".opus"),
    "audio/flac": ("audio/flac", ".flac"),
    "audio/x-flac": ("audio/flac", ".flac"),
    "audio/webm": ("audio/webm", ".webm"),
    "audio/aiff": ("audio/aiff", ".aiff"),
    "audio/x-aiff": ("audio/aiff", ".aiff"),
}

# Extension → canonical (content type, extension), used when the browser sends
# a generic type (or video/mp4 for an .m4a file, which some systems do).
AUDIO_EXTENSIONS = {
    ".mp3": ("audio/mpeg", ".mp3"),
    ".m4a": ("audio/mp4", ".m4a"),
    ".aac": ("audio/aac", ".aac"),
    ".wav": ("audio/wav", ".wav"),
    ".ogg": ("audio/ogg", ".ogg"),
    ".oga": ("audio/ogg", ".ogg"),
    ".opus": ("audio/ogg", ".opus"),
    ".flac": ("audio/flac", ".flac"),
    ".webm": ("audio/webm", ".webm"),
    ".weba": ("audio/webm", ".webm"),
    ".aif": ("audio/aiff", ".aiff"),
    ".aiff": ("audio/aiff", ".aiff"),
}

GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream", "video/mp4", "video/webm"}


def normalize_audio_type(filename: str, declared: str | None) -> tuple[str, str] | None:
    """Return ``(content_type, extension)`` for an audio upload, or ``None`` if it isn't audio."""
    declared = (declared or "").split(";")[0].strip().lower()
    if declared in AUDIO_TYPES:
        return AUDIO_TYPES[declared]
    ext = os.path.splitext(filename or "")[1].lower()
    if declared in GENERIC_TYPES or declared.startswith("audio/"):
        if ext in AUDIO_EXTENSIONS:
            return AUDIO_EXTENSIONS[ext]
    return None


def max_upload_bytes() -> int:
    return int(settings.RECORDINGS_MAX_UPLOAD_MB) * 1024 * 1024


def is_s3(storage=None) -> bool:
    storage = storage if storage is not None else default_storage
    return hasattr(storage, "bucket_name") and hasattr(storage, "connection")


def _s3_key(storage, name: str) -> str:
    from storages.utils import clean_name

    return storage._normalize_name(clean_name(name))


def presigned_post(name: str, content_type: str, max_bytes: int, expires: int = 3600) -> dict:
    """Presigned POST so the browser can upload ``name`` directly to S3."""
    storage = default_storage
    client = storage.connection.meta.client
    post = client.generate_presigned_post(
        Bucket=storage.bucket_name,
        Key=_s3_key(storage, name),
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, max_bytes],
        ],
        ExpiresIn=expires,
    )
    return {"url": post["url"], "fields": post["fields"]}


def presigned_get(field_file, *, download_name: str | None = None, expires: int | None = None) -> str:
    """Short-lived URL to read the object straight from S3."""
    storage = field_file.storage
    params = {"Bucket": storage.bucket_name, "Key": _s3_key(storage, field_file.name)}
    if download_name:
        params["ResponseContentDisposition"] = content_disposition_header(True, download_name)
    return storage.connection.meta.client.generate_presigned_url(
        "get_object",
        Params=params,
        ExpiresIn=expires or settings.RECORDINGS_URL_EXPIRE,
    )


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK = 64 * 1024


def _iter_range(fh, length):
    try:
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        fh.close()


def ranged_file_response(request, field_file, content_type: str, download_name: str | None = None):
    """Serve a locally stored file with support for single ``Range`` requests."""
    storage = field_file.storage
    name = field_file.name
    size = storage.size(name)
    content_type = content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    match = _RANGE_RE.match(request.headers.get("Range", "").strip())

    if match and size and not download_name:
        start_s, end_s = match.groups()
        if start_s == "":
            suffix = int(end_s or 0)
            start, end = max(0, size - suffix), size - 1
        else:
            start = int(start_s)
            end = min(int(end_s), size - 1) if end_s else size - 1
        if start >= size or start > end:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            return response
        fh = storage.open(name, "rb")
        fh.seek(start)
        length = end - start + 1
        response = StreamingHttpResponse(
            _iter_range(fh, length), status=206, content_type=content_type
        )
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
        response["Content-Length"] = str(length)
    else:
        response = FileResponse(storage.open(name, "rb"), content_type=content_type)
        response["Content-Length"] = str(size)
        if download_name:
            response["Content-Disposition"] = content_disposition_header(True, download_name)
    response["Accept-Ranges"] = "bytes"
    return response
