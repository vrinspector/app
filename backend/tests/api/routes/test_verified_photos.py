"""Increment 23: a photo is evidence only once the server has checked its file."""

import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app import verify_photos
from app.core import evidence, packs
from app.core.config import settings
from app.core.db import engine
from app.models import ProjectItp
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.domain import (
    OUTSIDER,
    OWNER,
    V1,
    VIEWER,
    create_inspection,
    create_project,
    headers,
    invite,
    upload_drawing,
    upload_photo,
)
from tests.utils.itp import apply_template, create_template, name_signer, sign_line
from tests.utils.s3 import FakeS3, browser_put, heic, jpeg

TEMPLATE: dict[str, Any] = {
    "title": "Rebar",
    "signoffRoles": ["Contractor"],
    "pages": [
        {
            "name": "rebar",
            "elements": [
                {
                    "type": "radiogroup",
                    "name": "single",
                    "title": "Formwork photo",
                    "classification": "record",
                    "photoRequired": True,
                },
                {
                    "type": "radiogroup",
                    "name": "set",
                    "title": "Bar spacing",
                    "classification": "hold",
                    "signoffRoles": ["Contractor"],
                    "photoSet": "three_shot",
                },
            ],
        }
    ],
}
SLOTS = ("context", "intermediate", "closeup")


def _encoded(fmt: str, **options: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), (10, 90, 40)).save(out, format=fmt, **options)
    return out.getvalue()


def _setup(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    h = headers(tenant, OWNER)
    project = create_project(client, h)
    invite(client, h, project["id"], DEFAULT_EMAIL, "inspector")
    invite(client, h, project["id"], VIEWER["email"], "viewer")
    template = create_template(client, h, name="Rebar", body=TEMPLATE)
    itp = apply_template(client, h, project["id"], template["id"])
    single, shots = itp["items"]
    return {
        "h": h,
        "ih": headers(tenant),
        "project": project,
        "itp": itp,
        "single": single["id"],
        "set": shots["id"],
        "role": shots["required_roles"][0]["id"],
    }


def _presign(client: TestClient, h: dict[str, str], item_id: int) -> str:
    r = client.post(
        f"{V1}/photos/presign",
        json={"itp_item_id": item_id, "filename": "a.jpg"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    return str(r.json()["s3_key"])


def _register(
    client: TestClient, h: dict[str, str], item_id: int, key: str, **extra: Any
) -> Any:
    return client.post(
        f"{V1}/photos",
        json={"itp_item_id": item_id, "s3_key": key, "filename": "a.jpg", **extra},
        headers=h,
    )


def _add(
    client: TestClient,
    h: dict[str, str],
    item_id: int,
    data: bytes | None = None,
    **extra: Any,
) -> Any:
    key = _presign(client, h, item_id)
    browser_put(key, data)
    return _register(client, h, item_id, key, **extra)


def _pass(client: TestClient, h: dict[str, str], item_id: int) -> Any:
    return client.put(f"{V1}/itp-items/{item_id}", json={"status": "pass"}, headers=h)


def _line(client: TestClient, s: dict[str, Any], item_id: int) -> dict[str, Any]:
    itp = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["h"]).json()
    return next(i for i in itp["items"] if i["id"] == item_id)


def _unverify(photo_id: int, key: str) -> None:
    """Make a photo look like one registered before increment 23."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE photos SET s3_key = :key, upload_key = NULL, sha256 = NULL, "
                "file_size = NULL, verified_at = NULL WHERE id = :id"
            ),
            {"id": photo_id, "key": key},
        )


# --- what is accepted -----------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (_encoded("JPEG"), "image/jpeg"),
        (_encoded("JPEG", progressive=True), "image/jpeg"),
        (_encoded("PNG"), "image/png"),
        (_encoded("WEBP"), "image/webp"),
        (_encoded("GIF"), "image/gif"),
        (heic(), "image/heic"),
        (heic(brand=b"hevc"), "image/heic"),
        # Not photos, whatever they are called.
        (b"%PDF-1.7 not a photo", None),
        (b"<html><script>alert(1)</script></html>", None),
        (_encoded("BMP"), None),
        (_encoded("JPEG")[:-60], None),
        (_encoded("JPEG")[:-2], None),
        (_encoded("JPEG", progressive=True)[:-2], None),
        (_encoded("PNG")[:-30], None),
        (_encoded("PNG")[:-4], None),
        (_encoded("WEBP")[:-4], None),
        (_encoded("GIF")[:-1], None),
        (heic(cut=50), None),
        (heic(cut=210), None),
        (heic(brand=b"isom"), None),
        (b"\x00\x00\x00\x18ftypheic", None),
    ],
    ids=(
        "jpeg progressive png webp gif heic heic-burst "
        "pdf html bmp cut-jpeg jpeg-end jpeg-progressive-end "
        "cut-png png-end webp-end gif-end cut-heic heic-no-data mp4 stub"
    ).split(),
)
def test_the_type_comes_from_the_bytes(data: bytes, expected: str | None) -> None:
    found = evidence.image_type(data)
    assert (found[0] if found else None) == expected


def test_multi_picture_jpegs_from_phones_are_jpegs() -> None:
    out = io.BytesIO()
    first, second = (Image.new("RGB", (40, 30), (c, 0, 0)) for c in (10, 200))
    first.save(out, format="MPO", save_all=True, append_images=[second])
    data = out.getvalue()
    assert evidence.image_type(data) == ("image/jpeg", ".jpg")
    # A "motion photo": the picture followed by a video with any bytes in it.
    video = bytes(range(256)) * 40 + b"\xff\xda\xff\xd8"
    assert evidence.image_type(_encoded("JPEG") + video) is not None


def test_a_small_file_that_unpacks_to_gigabytes_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(evidence, "_MAX_PIXELS", 1000)
    assert evidence.image_type(_encoded("PNG")) is None
    assert evidence.image_type(_encoded("JPEG")) is not None


# --- registering ------------------------------------------------------------------


def test_registering_checks_the_file_and_keeps_its_own_copy(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    data = _encoded("PNG")
    key = _presign(client, s["ih"], s["single"])
    browser_put(key, data, "text/html")  # the browser's claim counts for nothing
    r = _register(client, s["ih"], s["single"], key, content_type="text/html")
    assert r.status_code == 201, r.text
    photo = r.json()
    assert photo["verified_at"] is not None and photo["verification_error"] is None
    assert photo["sha256"] == hashlib.sha256(data).hexdigest()
    assert photo["file_size"] == len(data)
    assert photo["content_type"] == "image/png"
    final = photo["s3_key"]
    assert final.startswith(f"photos/verified/itp-items/{s['single']}/")
    assert final.endswith(".png") and final in photo["view_url"]
    assert fake_s3.objects[final] == (data, "image/png")
    assert key not in fake_s3.objects  # the upload is tidied away afterwards
    assert _pass(client, s["ih"], s["single"]).status_code == 200


def test_missing_empty_wrong_and_oversized_files_never_allow_pass(
    client: TestClient,
    tenant: FakeTenant,
    fake_s3: FakeS3,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _setup(client, tenant)
    key = _presign(client, s["ih"], s["single"])
    r = _register(client, s["ih"], s["single"], key)  # never uploaded
    assert r.status_code == 409 and "not in storage" in r.json()["detail"]

    for data, words in (
        (b"", "empty"),
        (b"%PDF-1.7", "not a complete, readable photo"),
        (jpeg()[:-40], "not a complete, readable photo"),
    ):
        r = _add(client, s["ih"], s["single"], data)
        assert r.status_code == 422 and words in r.json()["detail"]

    monkeypatch.setattr(settings, "PHOTO_MAX_BYTES", 100)
    r = _add(client, s["ih"], s["single"])
    assert r.status_code == 422 and "larger than" in r.json()["detail"]
    monkeypatch.undo()

    listed = client.get(f"{V1}/photos?itp_item_id={s['single']}", headers=s["ih"])
    assert listed.json() == []
    assert not [k for k in fake_s3.objects if k.startswith("photos/verified/")]
    r = _pass(client, s["ih"], s["single"])
    assert r.status_code == 409 and "a photo on file" in r.json()["detail"]


def test_storage_trouble_is_worth_retrying_and_registers_nothing(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    key = _presign(client, s["ih"], s["single"])
    browser_put(key)
    fake_s3.get_error = "SlowDown"
    assert _register(client, s["ih"], s["single"], key).status_code == 503
    fake_s3.get_error = None
    fake_s3.put_error = "InternalError"
    assert _register(client, s["ih"], s["single"], key).status_code == 503
    fake_s3.put_error = None
    # The same request goes through once storage is back.
    assert _register(client, s["ih"], s["single"], key).status_code == 201


def test_one_file_cannot_fill_two_slots(client: TestClient, tenant: FakeTenant) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["set"]
    data = jpeg()
    key = _presign(client, h, item)
    browser_put(key, data)
    first = _register(client, h, item, key, shot_slot="context")
    assert first.status_code == 201

    # The same upload again for another slot, and the same picture re-uploaded.
    r = _register(client, h, item, key, shot_slot="intermediate")
    assert r.status_code == 409 and "already filed" in r.json()["detail"]
    r = _add(client, h, item, data, shot_slot="intermediate")
    assert r.status_code == 409 and "same picture" in r.json()["detail"]
    # Nor by naming the final copy of another photo.
    r = _register(client, h, item, first.json()["s3_key"], shot_slot="closeup")
    assert r.status_code == 404

    line = _line(client, s, item)
    assert line["shot_slots"] == ["context"] and line["evidenced"] is False
    assert _pass(client, h, item).status_code == 409

    # Three different pictures do.
    for slot in SLOTS[1:]:
        assert _add(client, h, item, shot_slot=slot).status_code == 201
    assert _pass(client, h, item).status_code == 200


def test_a_lost_reply_does_not_make_a_second_photo(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["single"]
    data = jpeg()
    key = _presign(client, h, item)
    browser_put(key, data)
    first = _register(client, h, item, key).json()
    assert _register(client, h, item, key).json()["id"] == first["id"]
    # The offline queue starts again from a new link with the same picture.
    assert _add(client, h, item, data).json()["id"] == first["id"]
    assert _line(client, s, item)["photo_count"] == 1
    # Someone else sending the same picture is told, not given that photo.
    assert _add(client, s["h"], item, data).status_code == 409


def test_the_same_request_several_times_at_once_gives_one_photo(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["single"]
    key = _presign(client, h, item)
    browser_put(key)
    barrier = Barrier(5)

    def go(_: int) -> Any:
        barrier.wait()
        return _register(client, h, item, key)

    with ThreadPoolExecutor(5) as pool:
        replies = list(pool.map(go, range(5)))
    assert {r.status_code for r in replies} == {201}
    assert len({r.json()["id"] for r in replies}) == 1
    final = [k for k in fake_s3.objects if k.startswith("photos/verified/")]
    assert final == [replies[0].json()["s3_key"]]


# --- nothing changes behind a signature -------------------------------------------


def test_a_later_upload_to_the_same_link_cannot_change_signed_evidence(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    h, item = s["h"], s["set"]
    originals: dict[str, tuple[str, bytes]] = {}
    for slot in SLOTS:
        key = _presign(client, h, item)
        data = browser_put(key)
        photo = _register(client, h, item, key, shot_slot=slot).json()
        originals[key] = (photo["s3_key"], data)
    assert _pass(client, h, item).status_code == 200
    # Decision A: the inspector, named on the role, releases what the owner
    # recorded.
    name_signer(client, h, s["role"], DEFAULT_EMAIL)
    r = sign_line(client, s["ih"], item, s["role"])
    assert r.status_code == 201, r.text

    pack = client.post(f"{V1}/itps/{s['itp']['id']}/packs", headers=h).json()
    for key in originals:
        browser_put(key)  # the links still work for some minutes
    for final, data in originals.values():
        assert fake_s3.objects[final][0] == data
    again = client.post(f"{V1}/itps/{s['itp']['id']}/packs", headers=h).json()
    assert again["version"] == pack["version"] and again["regenerated"] is False


def test_bytes_that_no_longer_match_are_not_shown(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    photo = _add(client, s["ih"], s["single"]).json()
    with Session(engine) as db:
        itp = db.get(ProjectItp, s["itp"]["id"])
        assert itp is not None
        target = packs.itp_target(db, itp)

        def html() -> str:
            content = packs.pack_content(db, target.project, target.itps, None)
            return packs.render_html(
                content,
                version=1,
                generated_by="x",
                generated_at=datetime(2026, 12, 19, tzinfo=UTC),
            )

        assert "data:image/jpeg" in html() and "Photo unavailable" not in html()
        fake_s3.objects[photo["s3_key"]] = (jpeg(), "image/jpeg")
        assert "data:image/jpeg" not in html() and "Photo unavailable" in html()


def test_the_pack_lists_every_original_with_its_checksum(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    h = s["ih"]
    shared = jpeg()
    # More photos than the line itself prints.
    photos = [
        _add(client, h, s["single"], captured_at="2026-12-18T15:00:00Z").json()
        for _ in range(packs.PACK_PHOTOS_PER_LINE + 1)
    ]
    photos.append(_add(client, h, s["single"], shared).json())
    _add(client, h, s["set"], shared, shot_slot="context")
    old = photos[0]
    _unverify(old["id"], "photos/1/old.jpg")
    with Session(engine) as db:
        itp = db.get(ProjectItp, s["itp"]["id"])
        assert itp is not None
        target = packs.itp_target(db, itp)
        content = packs.pack_content(db, target.project, target.itps, None)
        html = packs.render_html(
            content,
            version=1,
            generated_by="x",
            generated_at=datetime(2026, 12, 19, tzinfo=UTC),
        )
    rows = content["documents"][0]["evidence"]
    assert len(rows) == len(photos) + 1
    assert {r["line"] for r in rows} == {1, 2}
    assert "Evidence index" in html
    for photo in photos[1:]:
        assert photo["sha256"] in html
    assert old["sha256"] not in html and "Not verified" in html
    assert "Same file as on line 1" in html
    assert "Taken Dec 18, 2026 15:00 UTC" in html


# --- deleting -----------------------------------------------------------------------


def test_a_failed_commit_leaves_the_photo_and_drawing_readable(
    client: TestClient,
    tenant: FakeTenant,
    fake_s3: FakeS3,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = headers(tenant)
    p = create_project(client, h)
    i = create_inspection(client, h, p["id"])
    photo = upload_photo(client, h, i["id"])
    drawing = upload_drawing(client, h, p["id"])
    browser_put(drawing["s3_key"])
    key = client.post(
        f"{V1}/photos/presign",
        json={"inspection_id": i["id"], "filename": "b.jpg"},
        headers=h,
    ).json()["s3_key"]
    browser_put(key)
    before = dict(fake_s3.objects)

    def lost(_self: Session) -> None:
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    with monkeypatch.context() as m:
        m.setattr(Session, "commit", lost)
        for call in (
            lambda: client.delete(f"{V1}/photos/{photo['id']}", headers=h),
            lambda: client.delete(f"{V1}/drawings/{drawing['id']}", headers=h),
            lambda: client.post(
                f"{V1}/photos",
                json={"inspection_id": i["id"], "s3_key": key},
                headers=h,
            ),
        ):
            with pytest.raises(OperationalError):
                call()
    assert fake_s3.objects == before
    assert client.get(f"{V1}/photos/{photo['id']}", headers=h).status_code == 200
    # The upload is still there, so the registration can simply be repeated.
    r = client.post(
        f"{V1}/photos", json={"inspection_id": i["id"], "s3_key": key}, headers=h
    )
    assert r.status_code == 201

    assert client.delete(f"{V1}/photos/{photo['id']}", headers=h).status_code == 204
    assert photo["s3_key"] not in fake_s3.objects
    r = client.delete(f"{V1}/drawings/{drawing['id']}", headers=h)
    assert r.status_code == 204 and drawing["s3_key"] not in fake_s3.objects


# --- photos from before this increment -----------------------------------------------


def test_photos_on_record_do_not_count_until_checked(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["single"]
    photo = _add(client, h, item).json()
    _unverify(photo["id"], "photos/1/old.jpg")
    line = _line(client, s, item)
    assert line["photo_count"] == 1 and line["unverified_photo_count"] == 1
    assert line["evidenced"] is False
    r = _pass(client, h, item)
    assert r.status_code == 409 and "Check photo" in r.json()["detail"]

    url = f"{V1}/photos/{photo['id']}/verify"
    assert client.post(url, headers=headers(tenant, VIEWER)).status_code == 403
    assert client.post(url, headers=headers(tenant, OUTSIDER)).status_code == 404

    # Its file is gone: the photo stays, with the reason.
    r = client.post(url, headers=h)
    assert r.status_code == 200 and r.json()["verified_at"] is None
    assert "not in storage" in r.json()["verification_error"]
    fake_s3.get_error = "SlowDown"
    assert client.post(url, headers=h).status_code == 503
    fake_s3.get_error = None

    data = browser_put("photos/1/old.jpg")
    r = client.post(url, headers=h)
    assert r.json()["verified_at"] and r.json()["verification_error"] is None
    assert r.json()["sha256"] == hashlib.sha256(data).hexdigest()
    assert "photos/1/old.jpg" in fake_s3.objects  # the old file is left alone
    assert client.post(url, headers=h).json() | {"view_url": ""} == r.json() | {
        "view_url": ""
    }
    assert _pass(client, h, item).status_code == 200


def test_an_unverified_photo_does_not_stand_in_for_the_last_verified_one(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["single"]
    good, old = (_add(client, h, item).json() for _ in range(2))
    _unverify(old["id"], "photos/1/old.jpg")
    assert _pass(client, h, item).status_code == 200
    r = client.delete(f"{V1}/photos/{good['id']}", headers=h)
    assert r.status_code == 409


def test_checking_the_same_old_picture_twice_on_a_line(
    client: TestClient, tenant: FakeTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _setup(client, tenant)
    h, item = s["ih"], s["set"]
    one = _add(client, h, item, shot_slot="context").json()
    two = _add(client, h, item, shot_slot="closeup").json()
    data = jpeg()
    for n, photo in enumerate((one, two)):
        _unverify(photo["id"], f"photos/1/old-{n}.jpg")
        browser_put(f"photos/1/old-{n}.jpg", data)
    url = V1 + "/photos/{}/verify"
    assert client.post(url.format(one["id"]), headers=h).json()["verified_at"]
    r = client.post(url.format(two["id"]), headers=h).json()
    assert r["verified_at"] is None and "same picture" in r["verification_error"]
    # Same answer when only the database notices (both checked at once).
    monkeypatch.setattr(evidence, "same_file_on_line", lambda *_a, **_k: None)
    r = client.post(url.format(two["id"]), headers=h).json()
    assert r["verified_at"] is None and "same picture" in r["verification_error"]
    assert _line(client, s, item)["shot_slots"] == ["context"]


def test_checking_everything_on_record_drops_nothing(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    h = headers(tenant)
    p = create_project(client, h)
    i = create_inspection(client, h, p["id"])
    photos = [upload_photo(client, h, i["id"]) for _ in range(4)]
    for photo, name in zip(photos, ("ok", "gone", "pdf"), strict=False):
        _unverify(photo["id"], f"photos/1/{name}.jpg")
    browser_put("photos/1/ok.jpg")
    browser_put("photos/1/pdf.jpg", b"%PDF-1.7")
    assert verify_photos.main() == (1, 2)
    listed = client.get(f"{V1}/photos?inspection_id={i['id']}", headers=h).json()
    assert len(listed) == 4
    assert sorted(x["verified_at"] is not None for x in listed) == [
        False,
        False,
        True,
        True,
    ]
    # Run again: only what is left, and an outage is counted, not fatal.
    fake_s3.get_error = "SlowDown"
    assert verify_photos.main() == (0, 2)
