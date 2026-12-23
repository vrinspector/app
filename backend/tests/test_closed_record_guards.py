"""Database guards behind "closed means closed" (increment 25, decision C).

The API refuses these deletions with a plain reason first; the database
refuses them too, so a route that forgets the check (or a hand-written SQL
statement) cannot remove a signed record. Amendment history and line
comments cannot be edited at all.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import engine
from tests.api.routes.test_closed_records import _reopen, _signed_line, _signed_off
from tests.utils.auth0 import FakeTenant
from tests.utils.domain import V1


def _refused(sql: str, fragment: str, **params: Any) -> None:
    with engine.connect() as conn:
        with pytest.raises(IntegrityError, match=fragment):
            conn.execute(text(sql), params)
        conn.rollback()


def test_signed_off_records_cannot_be_deleted_in_sql(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_off(client, tenant)
    ids = {
        "project": s["project"]["id"],
        "inspection": s["inspection"]["id"],
        "finding": s["finding"]["id"],
        "photo": s["photo"]["id"],
        "drawing": s["drawing"]["id"],
        "pin": s["pin"]["id"],
    }
    _refused("DELETE FROM projects WHERE id = :project", "holds signed records", **ids)
    _refused("DELETE FROM inspections WHERE id = :inspection", "is signed off", **ids)
    _refused("DELETE FROM findings WHERE id = :finding", "signed-off inspection", **ids)
    _refused("DELETE FROM photos WHERE id = :photo", "part of a signed record", **ids)
    _refused("DELETE FROM drawings WHERE id = :drawing", "pins of signed", **ids)
    _refused(
        "DELETE FROM inspection_pins WHERE id = :pin", "marks a signed record", **ids
    )

    # The history written on reopening is append-only.
    assert _reopen(client, s["h"], ids["inspection"], "Correction").is_success
    _refused("UPDATE inspection_amendments SET reason = 'other'", "cannot be changed")
    _refused("DELETE FROM inspection_amendments", "part of the record")
    _refused(
        "DELETE FROM inspections WHERE id = :inspection", "sign-off history", **ids
    )
    # Reopened, its findings are free again.
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM inspection_pins WHERE id = :pin"), ids)
        conn.execute(text("DELETE FROM findings WHERE id = :finding"), ids)


def test_signed_lines_keep_their_comments_photos_and_pins_in_sql(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_line(client, tenant)
    pour = s["items"]["pour"]["id"]
    r = client.post(
        f"{V1}/itp-items/{pour}/comments", json={"body": "Retest"}, headers=s["ih"]
    )
    assert r.status_code == 201
    _refused("UPDATE itp_item_comments SET body = 'x'", "cannot be changed")
    _refused("DELETE FROM itp_item_comments", "part of the record")
    _refused(
        "DELETE FROM inspection_pins WHERE id = :pin",
        "marks a signed record",
        pin=s["pin"]["id"],
    )
    _refused(
        "DELETE FROM drawings WHERE id = :drawing",
        "pins of signed",
        drawing=s["drawing"]["id"],
    )
    _refused(
        "DELETE FROM projects WHERE id = :project",
        "holds signed records",
        project=s["project"]["id"],
    )


def test_the_refusal_names_what_a_deletion_would_remove() -> None:
    from app.api.records import SignedRecords

    assert not SignedRecords()
    assert SignedRecords().describe() == "no signed records"
    assert SignedRecords(signatures=1).describe() == "1 ITP signature"
    assert (
        SignedRecords(signed_off=2, amended=1, signatures=3, pins=1).describe()
        == "2 signed-off inspections, 1 inspection with sign-off history, "
        "3 ITP signatures and 1 pin on a signed record"
    )


def test_nothing_linked_is_never_locked() -> None:
    from sqlmodel import Session

    from app.api.records import drawing_records, finding_is_locked, line_is_signed

    with Session(engine) as db:
        assert finding_is_locked(db, None) is False
        assert finding_is_locked(db, 999_999) is False
        assert line_is_signed(db, None) is False
        assert not drawing_records(db, [])
