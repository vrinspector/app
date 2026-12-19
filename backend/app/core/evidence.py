"""Verified photo evidence (increment 23).

A browser uploads a photo straight to S3 through a presigned link, so until
the server has looked at the stored object it only has the browser's word that
anything is there. This module does that looking. A photo is **verified** once
the server has

1. read the uploaded object (it exists, is not empty, is within
   ``PHOTO_MAX_BYTES``) and decoded it as an accepted image type;
2. computed the SHA-256 of those exact bytes; and
3. written those same bytes to a **final key** under ``photos/verified/``.

No upload link is ever issued for a key under that prefix, so using the same
link again (it stays valid for ten minutes) cannot change the evidence. The
final key, not bucket versioning, is what pins the bytes: it works whether or
not versioning is switched on. Every later read by the server
(:func:`read_photo`) compares the checksum again.

Only verified photos count as evidence (``app/api/itp_state.py``). Photos that
existed before this increment have ``verified_at`` NULL, shown as "Not
verified"; :func:`verify_existing` checks them one at a time
(``POST /photos/{id}/verify``) or all together (``python -m
app.verify_photos``). A check that fails records why and never removes
the photo.
"""

import hashlib
import io
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.storage import ObjectTooLarge, StorageUnavailable, storage
from app.models import Photo

logger = logging.getLogger(__name__)

JPEG = ("image/jpeg", ".jpg")
HEIC = ("image/heic", ".heic")
# Pillow format → (content type, extension). Many phones write "MPO": a JPEG
# that carries a second picture (depth, gain map) behind the first.
_FORMATS = {
    "JPEG": JPEG,
    "MPO": JPEG,
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
}
# What Pillow may try to open the bytes as (MPO is opened as JPEG).
_OPENERS = ["JPEG", "PNG", "WEBP", "GIF"]
_HEIC_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx"}
# Formats Pillow cannot decode at reduced size are refused above this, so one
# small file cannot unpack into gigabytes.
_MAX_PIXELS = 100_000_000

ACCEPTED = "JPEG, PNG, HEIC, WebP or GIF"


class EvidenceError(ValueError):
    """The stored object cannot be evidence (the message is user-facing)."""

    def __init__(self, message: str, *, missing: bool = False) -> None:
        super().__init__(message)
        self.missing = missing


@dataclass(frozen=True)
class CheckedImage:
    data: bytes
    sha256: str
    content_type: str
    extension: str

    @property
    def size(self) -> int:
        return len(self.data)


def _is_complete_heic(data: bytes) -> bool:
    """A HEIC / HEIF file whose boxes are all there.

    Pillow has no HEIC decoder, so the container is walked instead: an ``ftyp``
    box naming a HEIC brand, then ``meta`` and ``mdat``, with every box ending
    inside the file (a cut-off upload does not).
    """
    if data[4:8] != b"ftyp":
        return False
    header = int.from_bytes(data[:4], "big")
    brands = {data[8:12]} | {data[i : i + 4] for i in range(16, min(header, 256), 4)}
    if not brands & _HEIC_BRANDS:
        return False
    found: set[bytes] = set()
    position = 0
    while position < len(data):
        size = int.from_bytes(data[position : position + 4], "big")
        kind = data[position + 4 : position + 8]
        smallest = 8
        if size == 1:
            size = int.from_bytes(data[position + 8 : position + 16], "big")
            smallest = 16
        elif size == 0:  # "to the end of the file"
            size = len(data) - position
        if size < smallest or position + size > len(data):
            return False
        found.add(kind)
        position += size
    return {b"meta", b"mdat"} <= found


# In JPEG scan data a marker is FF followed by anything but 00 (a stuffed byte),
# D0-D7 (restart) or FF (fill).
_JPEG_MARKER = re.compile(rb"\xff[\x01-\xcf\xd8-\xfe]")


def _jpeg_has_its_end(data: bytes) -> bool:
    """Whether the (first) picture reaches its end marker.

    Walks the segments instead of looking at the last bytes, because phones
    append things after the picture (a short video, a depth map).
    """
    position = 2
    while match := _JPEG_MARKER.search(data, position):
        marker = match.group()[1]
        position = match.end()
        if marker == 0xD9:
            return True
        if marker in (0x01, 0xD8):  # markers without a length
            continue
        position += int.from_bytes(data[position : position + 2], "big")
    return False


def _reaches_its_end(data: bytes, kind: str) -> bool:
    """Decoders forgive a picture that lacks its last bytes; evidence does not."""
    if kind == "PNG":
        return b"IEND\xaeB`\x82" in data[-65536:]
    if kind == "WEBP":
        return len(data) >= 8 + int.from_bytes(data[4:8], "little")
    if kind == "GIF":
        return data.rstrip(b"\x00").endswith(b";")
    return _jpeg_has_its_end(data)


def image_type(data: bytes) -> tuple[str, str] | None:
    """``(content type, extension)`` of a whole, readable image; else ``None``.

    Judged from the bytes alone: the file name and the type the browser claims
    are not evidence of anything.
    """
    from PIL import Image

    if _is_complete_heic(data):
        return HEIC
    try:
        with Image.open(io.BytesIO(data), formats=_OPENERS) as image:
            found = _FORMATS[image.format or ""]
            if found == JPEG:
                # Reads the whole file but unpacks it at 1/8 size.
                image.draft("RGB", (image.width // 8, image.height // 8))
            elif image.width * image.height > _MAX_PIXELS:
                return None
            image.load()
            if not _reaches_its_end(data, image.format or ""):
                return None
    except Exception:  # noqa: BLE001 - whatever stops decoding, it is not a photo
        return None
    return found


def read_upload(key: str) -> CheckedImage:
    """The uploaded object, checked. ``EvidenceError`` says what is wrong with it;
    ``StorageUnavailable`` means S3 could not be asked (try again later)."""
    limit = settings.PHOTO_MAX_BYTES
    try:
        data = storage.fetch(key, max_bytes=limit)
    except ObjectTooLarge as exc:
        raise EvidenceError(
            f"The photo is larger than {limit // (1024 * 1024)} MB, "
            "the most one photo can be"
        ) from exc
    if data is None:
        raise EvidenceError(
            "The photo file is not in storage; upload it again", missing=True
        )
    if not data:
        raise EvidenceError("The photo file is empty; take or upload it again")
    found = image_type(data)
    if found is None:
        raise EvidenceError(
            f"The file is not a complete, readable photo ({ACCEPTED}); "
            "take or upload it again"
        )
    content_type, extension = found
    return CheckedImage(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        content_type=content_type,
        extension=extension,
    )


def file_evidence(
    image: CheckedImage, *, inspection_id: int | None, itp_item_id: int | None
) -> str:
    """Write the checked bytes to their final key and return it."""
    prefix = storage.verified_photo_prefix(
        inspection_id=inspection_id, itp_item_id=itp_item_id
    )
    key = f"{prefix}{uuid.uuid4().hex}{image.extension}"
    try:
        storage.put_object(key, image.data, image.content_type)
    except (BotoCoreError, ClientError) as exc:
        raise StorageUnavailable(key) from exc
    return key


def mark_verified(photo: Photo, image: CheckedImage, *, key: str, upload: str) -> None:
    photo.s3_key = key
    photo.upload_key = upload
    photo.sha256 = image.sha256
    photo.file_size = image.size
    photo.content_type = image.content_type
    photo.verified_at = datetime.now(UTC)
    photo.verification_error = None


def same_file_on_line(
    db: Session, itp_item_id: int, sha256: str, *, other_than: int | None = None
) -> Photo | None:
    """A verified photo of this ITP line with exactly the same bytes."""
    stmt = (
        select(Photo)
        .where(Photo.itp_item_id == itp_item_id)
        .where(Photo.sha256 == sha256)
    )
    if other_than is not None:
        stmt = stmt.where(col(Photo.id) != other_than)
    return db.exec(stmt.limit(1)).first()


SAME_FILE = (
    "The same picture is already on this line; each photo must be its own picture"
)


def verify_existing(db: Session, photo: Photo) -> bool:
    """Check a photo that is already on record and commit the outcome.

    On success the photo points at its final copy; the old object is left where
    it is until the photo itself is deleted. On failure the photo stays as it
    was, with the reason in ``verification_error``.
    """
    # Two checks of one photo at once: the second waits and finds it done.
    db.refresh(photo, with_for_update=True)
    if photo.verified_at is not None:
        db.rollback()
        return True
    photo_id = photo.id
    key: str | None = None
    try:
        image = read_upload(photo.s3_key)
        if photo.itp_item_id is not None and same_file_on_line(
            db, photo.itp_item_id, image.sha256, other_than=photo_id
        ):
            raise EvidenceError(SAME_FILE)
        key = file_evidence(
            image, inspection_id=photo.inspection_id, itp_item_id=photo.itp_item_id
        )
        mark_verified(photo, image, key=key, upload=photo.s3_key)
        db.add(photo)
        db.commit()
    except EvidenceError as exc:
        photo.verification_error = str(exc)
        db.add(photo)
        db.commit()
        return False
    except IntegrityError:
        # The same picture was put on this line at the same moment.
        db.rollback()
        if key is not None:
            storage.delete_object(key)
        photo.verification_error = SAME_FILE
        db.add(photo)
        db.commit()
        return False
    except Exception:
        db.rollback()
        if key is not None:
            storage.delete_object(key)
        raise
    return True


def read_evidence(key: str, sha256: str | None) -> bytes | None:
    """The object's bytes; ``None`` if unreadable or not the bytes verified."""
    data = storage.get_object(key)
    if data is None or sha256 is None:
        return data
    if hashlib.sha256(data).hexdigest() != sha256:
        logger.error("Stored photo %s does not match its checksum", key)
        return None
    return data


def read_photo(photo: Photo) -> bytes | None:
    return read_evidence(photo.s3_key, photo.sha256)
