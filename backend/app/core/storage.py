"""S3 object storage (Hard Rule 8: files live in S3 only, never on the server).

The API never streams file bytes. Uploads go browser → S3 through a presigned
PUT URL that is bound to the owning project/inspection prefix; reads go
through short-lived presigned GET URLs. This mirrors the deployed Block 3 /
Block 8D flow (``/photos/presign`` → PUT → ``/photos``) byte for byte at the
API level while keeping all S3 access in one place.

Credentials are resolved by boto3 from the runtime environment (instance
role or ``AWS_*`` variables) — nothing is read from the repository.
"""

import logging
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

logger = logging.getLogger(__name__)

PHOTO_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif"}
)
DRAWING_EXTENSIONS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".svg"})


# What S3 answers for an object that is not there. Without the ListBucket
# permission it says "access denied" (403) instead of "no such key".
_MISSING_CODES = frozenset({"NoSuchKey", "404", "NotFound", "AccessDenied", "403"})


class StorageUnavailable(Exception):
    """S3 could not be asked (network, throttling): try again later."""


class ObjectTooLarge(Exception):
    """The object is bigger than the caller is willing to read."""


def _boto3_client() -> S3Client:
    return boto3.client(
        "s3",
        region_name=settings.AWS_REGION,
        config=BotoConfig(signature_version="s3v4"),
    )


class Storage:
    """Presigned-URL helpers over one lazily created S3 client."""

    def __init__(
        self, bucket: str, client_factory: Callable[[], S3Client] = _boto3_client
    ) -> None:
        self.bucket = bucket
        self._client_factory = client_factory
        self._client: S3Client | None = None

    @property
    def client(self) -> S3Client:
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def use_client(self, client: Any) -> None:
        """Replace the client (tests inject a fake; ``None`` resets to boto3)."""
        self._client = client

    # --- keys ---------------------------------------------------------------

    @staticmethod
    def safe_extension(filename: str | None, allowed: frozenset[str]) -> str:
        ext = os.path.splitext(filename or "")[1].lower()
        return ext if ext in allowed else ""

    @staticmethod
    def photo_prefix(inspection_id: int) -> str:
        return f"photos/inspections/{int(inspection_id)}/"

    @staticmethod
    def itp_photo_prefix(itp_item_id: int) -> str:
        """Evidence photos of one ITP line (increment 13.6)."""
        return f"photos/itp-items/{int(itp_item_id)}/"

    @staticmethod
    def verified_photo_prefix(
        *, inspection_id: int | None, itp_item_id: int | None
    ) -> str:
        """Final copies of checked photos (increment 23). Upload links are never
        issued for keys under ``photos/verified/``."""
        if itp_item_id is not None:
            return f"photos/verified/itp-items/{int(itp_item_id)}/"
        assert inspection_id is not None
        return f"photos/verified/inspections/{int(inspection_id)}/"

    @staticmethod
    def drawing_prefix(project_id: int) -> str:
        # Deployed Block 8D layout: drawings/projects/{project_id}/{uuid}{ext}
        return f"drawings/projects/{int(project_id)}/"

    @staticmethod
    def report_prefix(inspection_id: int) -> str:
        # Rebuild (increment 10): reports/inspections/{inspection_id}/v{n}-{uuid}.pdf
        return f"reports/inspections/{int(inspection_id)}/"

    @staticmethod
    def sign_pack_prefix(kind: str, document_id: int) -> str:
        """Sign-off pack versions (increment 14): ``packs/itps/{id}/`` or
        ``packs/areas/{id}/``."""
        assert kind in ("itps", "areas")
        return f"packs/{kind}/{int(document_id)}/"

    @staticmethod
    def signature_prefix(project_id: int) -> str:
        """Drawn signatures (increment 14), filed under their project."""
        return f"signatures/projects/{int(project_id)}/"

    # --- URLs ----------------------------------------------------------------

    def presign_put(self, key: str, content_type: str) -> str:
        return self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=settings.S3_PRESIGN_PUT_SECONDS,
        )

    def presign_get(self, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=settings.S3_PRESIGN_GET_SECONDS,
        )

    def delete_object(self, key: str) -> bool:
        """Best-effort delete; the DB row is removed regardless (returns False on error)."""
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except BotoCoreError, ClientError:
            logger.warning("S3 delete failed for %s", key, exc_info=True)
            return False
        return True

    # --- objects -------------------------------------------------------------
    #
    # Browsers never send files through the API (presigned PUT above). These
    # methods are for documents the *server* produces (report and pack PDFs),
    # for the photos they embed, and for checking an uploaded photo and
    # writing its final copy (increment 23, ``app/core/evidence.py``).

    def put_object(self, key: str, body: bytes, content_type: str) -> None:
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=body, ContentType=content_type
        )

    def fetch(self, key: str, *, max_bytes: int) -> bytes | None:
        """The object's bytes, or ``None`` if there is no such object.

        Unlike :meth:`get_object` it tells "not there" from "could not ask"
        (``StorageUnavailable``), and reads at most ``max_bytes``
        (``ObjectTooLarge``).
        """
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            if response["ContentLength"] > max_bytes:
                response["Body"].close()
                raise ObjectTooLarge(key)
            data: bytes = response["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in _MISSING_CODES:
                logger.warning("S3 object %s is not readable (%s)", key, code)
                return None
            raise StorageUnavailable(key) from exc
        except BotoCoreError as exc:
            raise StorageUnavailable(key) from exc
        return data

    def exists(self, key: str) -> bool:
        """Whether the object is there (a ``HEAD`` request; reads nothing).

        Used by the database preflight (increment 27). Raises
        ``StorageUnavailable`` when S3 cannot be asked, so "could not check"
        is never reported as "missing".
        """
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in _MISSING_CODES:
                return False
            raise StorageUnavailable(key) from exc
        except BotoCoreError as exc:
            raise StorageUnavailable(key) from exc
        return True

    def get_object(self, key: str) -> bytes | None:
        """The object's bytes, or ``None`` if it is missing or unreadable."""
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except BotoCoreError, ClientError:
            logger.warning("S3 read failed for %s", key, exc_info=True)
            return None
        data: bytes = response["Body"].read()
        return data


storage = Storage(settings.S3_BUCKET)
