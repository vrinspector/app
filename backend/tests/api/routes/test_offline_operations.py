"""Increment 29: offline retries never duplicate.

Every offline create (inspection, finding, pin, photo) carries an operation id
(``Idempotency-Key``) made on the device before the first try. The server
keeps it with what it created, per account, in the same transaction: a retry
gets the first record back, different content under the same id is refused,
and two tries at once leave one record.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api import operations
from app.core.db import engine
from app.models import ClientOperation
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.domain import (
    OWNER,
    V1,
    create_project,
    headers,
    invite,
    upload_drawing,
)
from tests.utils.s3 import FakeS3, browser_put, jpeg

KEY = "Idempotency-Key"
REPLAYED = "Idempotent-Replayed"


def _with_key(h: dict[str, str], key: str) -> dict[str, str]:
    return {**h, KEY: key}


def _setup(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    owner = headers(tenant, OWNER)
    project = create_project(client, owner)
    invite(client, owner, project["id"], DEFAULT_EMAIL, "inspector")
    drawing = upload_drawing(client, owner, project["id"])
    return {
        "owner": owner,
        "h": headers(tenant),
        "project": project,
        "drawing": drawing,
    }


def _inspection_body(project_id: int, **overrides: Any) -> dict[str, Any]:
    body = {
        "project_id": project_id,
        "title": "Level 3 pour",
        "inspection_type": "civil",
        "inspector": "S. Roberts",
        "notes": None,
        "status": "open",
    }
    body.update(overrides)
    return body


def _finding_body(inspection_id: int, **overrides: Any) -> dict[str, Any]:
    body = {
        "inspection_id": inspection_id,
        "title": "Honeycombing at column C4",
        "description": "Exposed aggregate 300 mm above the slab",
        "priority": "high",
        "location_ref": "Grid C-4",
        "status": "open",
    }
    body.update(overrides)
    return body


def _pin_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "x_pct": 42.5,
        "y_pct": 17.25,
        "status": "not_started",
        "page_number": 1,
    }
    body.update(overrides)
    return body


def _post_inspection(
    client: TestClient, h: dict[str, str], key: str | None, body: dict[str, Any]
) -> Response:
    return client.post(
        f"{V1}/inspections", json=body, headers=h if key is None else _with_key(h, key)
    )


def _post_finding(
    client: TestClient, h: dict[str, str], key: str, body: dict[str, Any]
) -> Response:
    return client.post(f"{V1}/findings", json=body, headers=_with_key(h, key))


def _post_pin(
    client: TestClient,
    h: dict[str, str],
    key: str,
    drawing_id: int,
    body: dict[str, Any],
) -> Response:
    return client.post(
        f"{V1}/drawings/{drawing_id}/pins", json=body, headers=_with_key(h, key)
    )


def _presign(client: TestClient, h: dict[str, str], inspection_id: int) -> str:
    r = client.post(
        f"{V1}/photos/presign",
        json={
            "inspection_id": inspection_id,
            "filename": "IMG_0042.jpg",
            "content_type": "image/jpeg",
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    key: str = r.json()["s3_key"]
    return key


def _register(
    client: TestClient,
    h: dict[str, str],
    key: str,
    inspection_id: int,
    s3_key: str,
    finding_id: int | None = None,
    **extra: Any,
) -> Response:
    body = {
        "inspection_id": inspection_id,
        "s3_key": s3_key,
        "filename": "IMG_0042.jpg",
        "content_type": "image/jpeg",
        "uploaded_by": "Test Inspector",
        "captured_at": "2026-12-28T15:04:05Z",
        **({"finding_id": finding_id} if finding_id is not None else {}),
        **extra,
    }
    return client.post(f"{V1}/photos", json=body, headers=_with_key(h, key))


def _photo_try(
    client: TestClient,
    h: dict[str, str],
    key: str,
    inspection_id: int,
    picture: bytes,
    finding_id: int | None = None,
) -> Response:
    """One full try of the offline photo queue: presign, upload, register."""
    s3_key = _presign(client, h, inspection_id)
    browser_put(s3_key, picture)
    return _register(client, h, key, inspection_id, s3_key, finding_id)


def _list(client: TestClient, h: dict[str, str], path: str) -> list[dict[str, Any]]:
    r = client.get(f"{V1}{path}", headers=h)
    assert r.status_code == 200, r.text
    rows: list[dict[str, Any]] = r.json()
    return rows


def _operations() -> int:
    with Session(engine) as session:
        return session.exec(select(func.count()).select_from(ClientOperation)).one()


def _verified(fake_s3: FakeS3) -> list[str]:
    return [k for k in fake_s3.objects if k.startswith("photos/verified/")]


# --- lost reply ---------------------------------------------------------------


def test_a_lost_reply_retried_returns_the_first_inspection(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])
    first = _post_inspection(client, s["h"], "local-insp-0001", body)
    assert first.status_code == 201, first.text
    assert REPLAYED not in first.headers
    # The reply never reached the phone: it sends the same create again.
    again = _post_inspection(client, s["h"], "local-insp-0001", body)
    assert again.status_code == 201, again.text
    assert again.headers[REPLAYED] == "true"
    assert again.json() == first.json()
    rows = _list(client, s["h"], f"/inspections?project_id={s['project']['id']}")
    assert [r["id"] for r in rows] == [first.json()["id"]]
    assert _operations() == 1


def test_without_an_operation_id_creates_behave_as_before(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])
    a = _post_inspection(client, s["h"], None, body)
    b = _post_inspection(client, s["h"], None, body)
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] != b.json()["id"]
    assert _operations() == 0


def test_different_content_under_the_same_id_is_refused(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    project_id = s["project"]["id"]
    first = _post_inspection(
        client, s["h"], "local-insp-0002", _inspection_body(project_id)
    )
    assert first.status_code == 201
    other = _post_inspection(
        client, s["h"], "local-insp-0002", _inspection_body(project_id, title="Other")
    )
    assert other.status_code == 409
    assert other.json()["detail"] == operations.DIFFERENT_CONTENT
    # The same id for another kind of record is refused the same way.
    inspection_id = first.json()["id"]
    finding = _post_finding(
        client, s["h"], "local-insp-0002", _finding_body(inspection_id)
    )
    assert finding.status_code == 409
    rows = _list(client, s["h"], f"/inspections?project_id={project_id}")
    assert [r["title"] for r in rows] == ["Level 3 pour"]
    assert _list(client, s["h"], f"/findings?inspection_id={inspection_id}") == []


def test_operation_ids_are_per_account(client: TestClient, tenant: FakeTenant) -> None:
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])
    mine = _post_inspection(client, s["h"], "local-shared-0001", body)
    theirs = _post_inspection(client, s["owner"], "local-shared-0001", body)
    assert mine.status_code == theirs.status_code == 201
    assert REPLAYED not in theirs.headers
    assert mine.json()["id"] != theirs.json()["id"]


@pytest.mark.parametrize(
    "bad", ["short", "has space-0001", "x" * 101, "bad/slash-0001"]
)
def test_a_malformed_operation_id_is_refused(
    client: TestClient, tenant: FakeTenant, bad: str
) -> None:
    s = _setup(client, tenant)
    r = client.post(
        f"{V1}/inspections",
        json=_inspection_body(s["project"]["id"]),
        headers={**s["h"], KEY: bad},
    )
    assert r.status_code == 422
    assert _list(client, s["h"], f"/inspections?project_id={s['project']['id']}") == []


def test_a_retry_returns_the_record_as_it_is_now(
    client: TestClient, tenant: FakeTenant
) -> None:
    """A retry after the record moved on (resolved, signed off) still gets it."""
    s = _setup(client, tenant)
    inspection = _post_inspection(
        client, s["h"], "local-insp-0003", _inspection_body(s["project"]["id"])
    ).json()
    body = _finding_body(inspection["id"])
    finding = _post_finding(client, s["h"], "local-find-0003", body).json()
    r = client.patch(
        f"{V1}/findings/{finding['id']}/resolve",
        json={"resolution_notes": "Patched"},
        headers=s["h"],
    )
    assert r.status_code == 200, r.text
    r = client.patch(f"{V1}/inspections/{inspection['id']}/signoff", headers=s["h"])
    assert r.status_code == 200, r.text
    # A signed-off inspection takes no new findings, but this is not new.
    again = _post_finding(client, s["h"], "local-find-0003", body)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == finding["id"]
    assert again.json()["status"] == "resolved"


def test_a_retry_after_the_record_was_deleted_creates_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])
    first = _post_inspection(client, s["h"], "local-insp-0004", body).json()
    r = client.delete(f"{V1}/inspections/{first['id']}", headers=s["h"])
    assert r.status_code == 204, r.text
    again = _post_inspection(client, s["h"], "local-insp-0004", body)
    assert again.status_code == 409
    assert again.json()["detail"] == operations.RESULT_GONE
    assert _list(client, s["h"], f"/inspections?project_id={s['project']['id']}") == []


def test_a_retry_is_answered_only_to_someone_who_may_still_read_it(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])
    assert _post_inspection(client, s["h"], "local-insp-0005", body).status_code == 201
    members = _list(client, s["owner"], f"/projects/{s['project']['id']}/members")
    me = next(m for m in members if m["email"] == DEFAULT_EMAIL)
    r = client.delete(
        f"{V1}/projects/{s['project']['id']}/members/{me['id']}", headers=s["owner"]
    )
    assert r.status_code == 204, r.text
    again = _post_inspection(client, s["h"], "local-insp-0005", body)
    assert again.status_code == 404


# --- children attached once ---------------------------------------------------


def test_every_create_retried_leaves_one_record_with_its_children_once(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    """An inspection, its finding, the finding's pin and photo: each sent twice."""
    s = _setup(client, tenant)
    h, drawing_id = s["h"], s["drawing"]["id"]
    inspection_body = _inspection_body(s["project"]["id"])
    replies = [
        _post_inspection(client, h, "local-insp-0010", inspection_body)
        for _ in range(2)
    ]
    inspection_id = replies[0].json()["id"]
    assert {r.json()["id"] for r in replies} == {inspection_id}

    finding_body = _finding_body(inspection_id)
    replies = [
        _post_finding(client, h, "local-find-0010", finding_body) for _ in range(3)
    ]
    finding_id = replies[0].json()["id"]
    assert {r.json()["id"] for r in replies} == {finding_id}

    pin_body = _pin_body(finding_id=finding_id)
    replies = [
        _post_pin(client, h, "local-pin-0010", drawing_id, pin_body) for _ in range(2)
    ]
    assert len({r.json()["id"] for r in replies}) == 1

    picture = jpeg()
    replies = [
        _photo_try(client, h, "photo-0010", inspection_id, picture, finding_id)
        for _ in range(2)
    ]
    assert [r.status_code for r in replies] == [201, 201]
    assert len({r.json()["id"] for r in replies}) == 1

    assert len(_list(client, h, f"/inspections?project_id={s['project']['id']}")) == 1
    assert len(_list(client, h, f"/findings?inspection_id={inspection_id}")) == 1
    pins = _list(client, h, f"/drawings/{drawing_id}/pins")
    assert [p["finding_id"] for p in pins] == [finding_id]
    photos = _list(client, h, f"/photos?inspection_id={inspection_id}")
    assert [p["finding_id"] for p in photos] == [finding_id]
    # The repeat upload was cleared away; one file is on record.
    assert len(_verified(fake_s3)) == 1
    assert not [k for k in fake_s3.objects if k.startswith("photos/inspections/")]
    assert _operations() == 4


def test_a_pin_retry_with_other_content_is_refused(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    drawing_id = s["drawing"]["id"]
    assert (
        _post_pin(client, s["h"], "local-pin-0011", drawing_id, _pin_body()).status_code
        == 201
    )
    moved = _post_pin(client, s["h"], "local-pin-0011", drawing_id, _pin_body(x_pct=10))
    assert moved.status_code == 409
    assert len(_list(client, s["h"], f"/drawings/{drawing_id}/pins")) == 1


# --- photos -------------------------------------------------------------------


def test_a_photo_retry_with_another_picture_is_refused(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    inspection_id = _post_inspection(
        client, s["h"], "local-insp-0020", _inspection_body(s["project"]["id"])
    ).json()["id"]
    first = _photo_try(client, s["h"], "photo-0020", inspection_id, jpeg())
    assert first.status_code == 201, first.text
    other = _photo_try(client, s["h"], "photo-0020", inspection_id, jpeg())
    assert other.status_code == 409
    assert other.json()["detail"] == operations.DIFFERENT_CONTENT
    # Not a photo at all under the same id: refused the same way.
    s3_key = _presign(client, s["h"], inspection_id)
    browser_put(s3_key, b"not a picture")
    junk = _register(client, s["h"], "photo-0020", inspection_id, s3_key)
    assert junk.status_code == 409
    # Other details under the same id are refused before any file is read.
    s3_key = _presign(client, s["h"], inspection_id)
    browser_put(s3_key)
    renamed = _register(
        client, s["h"], "photo-0020", inspection_id, s3_key, filename="other.jpg"
    )
    assert renamed.status_code == 409
    photos = _list(client, s["h"], f"/photos?inspection_id={inspection_id}")
    assert [p["id"] for p in photos] == [first.json()["id"]]
    assert len(_verified(fake_s3)) == 1


def test_a_photo_retry_whose_upload_is_gone_returns_the_first_photo(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    inspection_id = _post_inspection(
        client, s["h"], "local-insp-0021", _inspection_body(s["project"]["id"])
    ).json()["id"]
    first = _photo_try(client, s["h"], "photo-0021", inspection_id, jpeg())
    # The same register sent again (its upload is cleared after the first one).
    again = _register(
        client,
        s["h"],
        "photo-0021",
        inspection_id,
        _presign(client, s["h"], inspection_id),
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first.json()["id"]
    assert again.headers[REPLAYED] == "true"


def test_a_photo_retry_naming_the_first_upload_returns_the_first_photo(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    inspection_id = _post_inspection(
        client, s["h"], "local-insp-0022", _inspection_body(s["project"]["id"])
    ).json()["id"]
    s3_key = _presign(client, s["h"], inspection_id)
    browser_put(s3_key)
    first = _register(client, s["h"], "photo-0022", inspection_id, s3_key)
    again = _register(client, s["h"], "photo-0022", inspection_id, s3_key)
    assert again.status_code == 201
    assert again.json()["id"] == first.json()["id"]


# --- two tries at once --------------------------------------------------------


def _at_once(count: int, attempt: Callable[[int], Response]) -> list[Response]:
    barrier = Barrier(count)

    def go(n: int) -> Response:
        barrier.wait()
        return attempt(n)

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(go, range(count)))


def test_two_retries_at_once_leave_one_record_each(
    client: TestClient, tenant: FakeTenant, fake_s3: FakeS3
) -> None:
    s = _setup(client, tenant)
    h, drawing_id = s["h"], s["drawing"]["id"]
    body = _inspection_body(s["project"]["id"])
    replies = _at_once(
        4, lambda _: _post_inspection(client, h, "local-insp-0030", body)
    )
    assert {r.status_code for r in replies} == {201}
    inspection_id = replies[0].json()["id"]
    assert {r.json()["id"] for r in replies} == {inspection_id}

    finding_body = _finding_body(inspection_id)
    replies = _at_once(
        4, lambda _: _post_finding(client, h, "local-find-0030", finding_body)
    )
    assert {r.status_code for r in replies} == {201}
    finding_id = replies[0].json()["id"]
    assert {r.json()["id"] for r in replies} == {finding_id}

    pin_body = _pin_body(finding_id=finding_id)
    replies = _at_once(
        4, lambda _: _post_pin(client, h, "local-pin-0030", drawing_id, pin_body)
    )
    assert {r.status_code for r in replies} == {201}
    assert len({r.json()["id"] for r in replies}) == 1

    picture = jpeg()
    keys = []
    for _ in range(4):
        key = _presign(client, h, inspection_id)
        browser_put(key, picture)
        keys.append(key)
    replies = _at_once(
        4,
        lambda n: _register(
            client, h, "photo-0030", inspection_id, keys[n], finding_id
        ),
    )
    assert {r.status_code for r in replies} == {201}, [r.text for r in replies]
    assert len({r.json()["id"] for r in replies}) == 1

    assert len(_list(client, h, f"/inspections?project_id={s['project']['id']}")) == 1
    assert len(_list(client, h, f"/findings?inspection_id={inspection_id}")) == 1
    assert len(_list(client, h, f"/drawings/{drawing_id}/pins")) == 1
    assert len(_list(client, h, f"/photos?inspection_id={inspection_id}")) == 1
    assert len(_verified(fake_s3)) == 1
    assert _operations() == 4


@pytest.fixture
def lost_race(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make the next lookup miss, as if a parallel try had not committed yet."""

    def arm() -> None:
        real = operations.Operation.previous
        calls = {"n": 0}

        def previous(self: operations.Operation, session: Session) -> int | None:
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            return real(self, session)

        monkeypatch.setattr(operations.Operation, "previous", previous)

    return arm


def test_the_try_that_loses_the_race_answers_with_the_winner(
    client: TestClient,
    tenant: FakeTenant,
    fake_s3: FakeS3,
    lost_race: Callable[[], None],
) -> None:
    """Deterministic version of the race: the commit meets the unique index."""
    s = _setup(client, tenant)
    h, drawing_id = s["h"], s["drawing"]["id"]
    body = _inspection_body(s["project"]["id"])
    winner = _post_inspection(client, h, "local-insp-0040", body).json()
    lost_race()
    loser = _post_inspection(client, h, "local-insp-0040", body)
    assert loser.status_code == 201
    assert loser.json()["id"] == winner["id"]
    assert loser.headers[REPLAYED] == "true"
    assert len(_list(client, h, f"/inspections?project_id={s['project']['id']}")) == 1

    finding_body = _finding_body(winner["id"])
    finding = _post_finding(client, h, "local-find-0040", finding_body).json()
    lost_race()
    again = _post_finding(client, h, "local-find-0040", finding_body)
    assert again.json()["id"] == finding["id"]

    pin = _post_pin(client, h, "local-pin-0040", drawing_id, _pin_body()).json()
    lost_race()
    again = _post_pin(client, h, "local-pin-0040", drawing_id, _pin_body())
    assert again.json()["id"] == pin["id"]

    picture = jpeg()
    photo = _photo_try(client, h, "photo-0040", winner["id"], picture).json()
    lost_race()
    again = _photo_try(client, h, "photo-0040", winner["id"], picture)
    assert again.status_code == 201, again.text
    assert again.json()["id"] == photo["id"]
    # The loser's copy of the file was removed with its rolled-back row.
    assert _verified(fake_s3) == [photo["s3_key"]]
    assert len(_list(client, h, f"/photos?inspection_id={winner['id']}")) == 1


def test_a_lost_race_with_other_content_is_refused(
    client: TestClient, tenant: FakeTenant, lost_race: Callable[[], None]
) -> None:
    s = _setup(client, tenant)
    project_id = s["project"]["id"]
    _post_inspection(client, s["h"], "local-insp-0041", _inspection_body(project_id))
    lost_race()
    other = _post_inspection(
        client, s["h"], "local-insp-0041", _inspection_body(project_id, title="B")
    )
    assert other.status_code == 409
    assert len(_list(client, s["h"], f"/inspections?project_id={project_id}")) == 1


def test_an_unrelated_integrity_error_is_not_mistaken_for_a_race(
    client: TestClient, tenant: FakeTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a winner on record turns a failed commit into a replay."""
    s = _setup(client, tenant)
    body = _inspection_body(s["project"]["id"])

    def broken_commit(_self: Session) -> None:
        raise IntegrityError("INSERT", {}, Exception("some other constraint"))

    monkeypatch.setattr(Session, "commit", broken_commit)
    for key in (None, "local-insp-0042"):
        with pytest.raises(IntegrityError):
            _post_inspection(client, s["h"], key, body)
    monkeypatch.undo()
    assert _list(client, s["h"], f"/inspections?project_id={s['project']['id']}") == []


def test_a_retry_of_any_kind_after_its_record_was_deleted_creates_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    h, drawing_id = s["h"], s["drawing"]["id"]
    inspection_id = _post_inspection(
        client, h, "local-insp-0050", _inspection_body(s["project"]["id"])
    ).json()["id"]
    picture = jpeg()
    photo = _photo_try(client, h, "photo-0050", inspection_id, picture).json()
    pin = _post_pin(client, h, "local-pin-0050", drawing_id, _pin_body()).json()
    finding_body = _finding_body(inspection_id)
    finding = _post_finding(client, h, "local-find-0050", finding_body).json()
    for path in (
        f"/photos/{photo['id']}",
        f"/pins/{pin['id']}",
        f"/findings/{finding['id']}",
    ):
        assert client.delete(f"{V1}{path}", headers=h).status_code == 204
    replies = [
        _photo_try(client, h, "photo-0050", inspection_id, picture),
        _post_pin(client, h, "local-pin-0050", drawing_id, _pin_body()),
        _post_finding(client, h, "local-find-0050", finding_body),
    ]
    for reply in replies:
        assert reply.status_code == 409
        assert reply.json()["detail"] == operations.RESULT_GONE
    assert _list(client, h, f"/findings?inspection_id={inspection_id}") == []
    assert _list(client, h, f"/photos?inspection_id={inspection_id}") == []
    assert _list(client, h, f"/drawings/{drawing_id}/pins") == []
