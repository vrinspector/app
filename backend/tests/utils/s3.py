"""In-memory stand-in for the boto3 S3 client.

The API signs URLs and deletes objects for user uploads, writes the
server-generated PDFs, and reads uploaded photos to check and copy them
(increment 23). Tests record those calls instead of reaching AWS, and play the
browser's PUT to the presigned link with ``browser_put``.
"""

import io
import itertools
from dataclasses import dataclass, field
from typing import Any


@dataclass
class FakeS3:
    presigned: list[tuple[str, dict[str, Any], int]] = field(default_factory=list)
    deleted: list[tuple[str, str]] = field(default_factory=list)
    fail_delete: bool = False
    # key → (bytes, content type): objects "uploaded" by tests or written by the API.
    objects: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    fail_get: bool = False
    # An S3 error code for every get / put (an outage, a missing permission).
    get_error: str | None = None
    put_error: str | None = None

    def generate_presigned_url(
        self, ClientMethod: str, Params: dict[str, Any], ExpiresIn: int
    ) -> str:
        self.presigned.append((ClientMethod, dict(Params), ExpiresIn))
        verb = "put" if ClientMethod == "put_object" else "get"
        return (
            f"https://{Params['Bucket']}.s3.test/{Params['Key']}"
            f"?X-Amz-Signature=fake-{verb}&X-Amz-Expires={ExpiresIn}"
        )

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if self.fail_delete:
            from botocore.exceptions import ClientError

            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "nope"}}, "DeleteObject"
            )
        self.deleted.append((Bucket, Key))
        self.objects.pop(Key, None)
        return {}

    def put_object(
        self, Bucket: str, Key: str, Body: bytes, ContentType: str
    ) -> dict[str, Any]:
        assert Bucket
        if self.put_error:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": self.put_error}}, "PutObject")
        self.objects[Key] = (bytes(Body), ContentType)
        return {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        assert Bucket
        if self.get_error:
            raise ClientError({"Error": {"Code": self.get_error}}, "HeadObject")
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(self.objects[Key][0])}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        assert Bucket
        if self.get_error:
            raise ClientError({"Error": {"Code": self.get_error}}, "GetObject")
        if self.fail_get or Key not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject"
            )
        data, content_type = self.objects[Key]
        return {
            "Body": io.BytesIO(data),
            "ContentType": content_type,
            "ContentLength": len(data),
        }


_shots = itertools.count(1)


def jpeg(width: int = 64, height: int = 48) -> bytes:
    """A small JPEG; every call gives a different picture (different bytes)."""
    from PIL import Image

    n = next(_shots)
    image = Image.new("RGB", (width, height), (n % 256, n // 256 % 256, 90))
    out = io.BytesIO()
    image.save(out, format="JPEG", comment=f"shot {n}".encode())
    return out.getvalue()


def browser_put(
    key: str, data: bytes | None = None, content_type: str = "image/jpeg"
) -> bytes:
    """What the browser does with the presigned link: PUT the file at ``key``."""
    from app.core.storage import storage

    body = jpeg() if data is None else data
    storage.client.put_object(
        Bucket=storage.bucket, Key=key, Body=body, ContentType=content_type
    )
    return body


def heic(*, cut: int = 0, brand: bytes = b"heic") -> bytes:
    """The outline of an iPhone photo: ``ftyp``, ``meta``, ``mdat`` boxes.

    ``cut`` drops that many bytes from the end (an upload that stopped).
    """

    def box(kind: bytes, body: bytes) -> bytes:
        return (8 + len(body)).to_bytes(4, "big") + kind + body

    data = (
        box(b"ftyp", brand + b"\x00\x00\x00\x00" + b"mif1")
        + box(b"meta", b"\x00" * 40)
        + box(b"mdat", b"\x01" * 200)
    )
    return data[: len(data) - cut]
