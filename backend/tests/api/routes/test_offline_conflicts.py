"""Increment 30: offline conflicts are never silent.

Every offline edit carries the ``row_version`` the inspector saw
(``If-Match``). The server applies it only if that still matches, with the row
locked; otherwise nothing is merged — results, releases, readings, positions
and deletions included — and both versions, who made each and when, are kept
for the project team (``sync_conflicts``). A line with an open conflict takes
no signature. New records still sync.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

from app.api import conflicts
from app.core.db import engine
from app.models import Finding, ItpItem, SyncConflict
from tests.api.routes.test_drawing_revisions import upload_revision
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.domain import (
    OWNER,
    V1,
    VIEWER,
    create_finding,
    create_inspection,
    create_pin,
    create_project,
    headers,
    invite,
    upload_drawing,
)
from tests.utils.itp import apply_template, create_template, name_signer, sign_line

SECOND = {
    "sub": "auth0|inspector-0002",
    "email": "second@example.com",
    "name": "Sam Second",
}
CLIENT_EMAIL = VIEWER["email"]
CONFLICT = conflicts.CONFLICT_HEADER

TEMPLATE: dict[str, Any] = {
    "title": "Slab pour",
    "signoffRoles": [{"name": "Client engineer", "party": "client"}],
    "pages": [
        {
            "name": "p",
            "elements": [
                {
                    "type": "radiogroup",
                    "name": "release",
                    "title": "Pre-pour release",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                    "resultScale": "release",
                },
                {
                    "type": "text",
                    "name": "cover",
                    "title": "Cover to reinforcement",
                    "inputType": "number",
                    "classification": "W",
                    "unit": "mm",
                    "min": 40,
                    "max": 60,
                },
                {
                    "type": "radiogroup",
                    "name": "rebar",
                    "title": "Reinforcement inspected",
                    "classification": "H",
                    "signoffRoles": ["Client engineer"],
                },
            ],
        }
    ],
}


def _offline(h: dict[str, str], version: int, at: str | None = None) -> dict[str, str]:
    out = {**h, "If-Match": str(version)}
    if at:
        out["X-Changed-At"] = at
    return out


def _setup(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    oh = headers(tenant, OWNER)
    project = create_project(client, oh)
    invite(client, oh, project["id"], DEFAULT_EMAIL, "inspector")
    invite(client, oh, project["id"], SECOND["email"], "inspector")
    invite(client, oh, project["id"], CLIENT_EMAIL, "viewer")
    template = create_template(client, oh, name="Slab", body=TEMPLATE)
    itp = apply_template(client, oh, project["id"], template["id"])
    items = {i["element_name"]: i for i in itp["items"]}
    role = items["rebar"]["required_roles"][0]["id"]
    name_signer(client, oh, role, CLIENT_EMAIL)
    inspection = create_inspection(client, oh, project["id"])
    people = {
        "a": headers(tenant),
        "b": headers(tenant, SECOND),
        "ch": headers(tenant, VIEWER),
    }
    for h in people.values():  # each links their invitation first
        assert client.get(f"{V1}/projects", headers=h).status_code == 200
    return {
        **people,
        "oh": oh,
        "project": project,
        "itp": itp,
        "items": items,
        "role": role,
        "inspection": inspection,
    }


def _line(client: TestClient, h: dict[str, str], itp_id: int, item_id: int) -> Any:
    itp = client.get(f"{V1}/itps/{itp_id}", headers=h).json()
    return next(i for i in itp["items"] if i["id"] == item_id)


def _conflicts(client: TestClient, h: dict[str, str], project_id: int) -> Any:
    r = client.get(f"{V1}/projects/{project_id}/sync-conflicts", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _count_conflicts() -> int:
    with Session(engine) as db:
        return len(db.exec(select(SyncConflict)).all())


def test_row_version_moves_on_with_every_change_and_is_returned(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    finding = create_finding(client, s["a"], s["inspection"]["id"])
    assert finding["row_version"] == 1
    r = client.put(
        f"{V1}/findings/{finding['id']}", json={"title": "B"}, headers=s["a"]
    )
    assert r.status_code == 200 and r.json()["row_version"] == 2
    # The number is the server's: an update cannot set it.
    with Session(engine) as db:
        db.exec(  # type: ignore[call-overload]
            text("UPDATE findings SET row_version = 50, title = 'C' WHERE id = :id"),
            params={"id": finding["id"]},
        )
        db.commit()
        row = db.get(Finding, finding["id"])
        assert row is not None and row.row_version == 3
    item = s["items"]["rebar"]
    assert item["row_version"] == 1 and item["open_conflicts"] == 0


@pytest.mark.parametrize("first", ["a", "b"])
def test_two_people_record_one_line_offline_in_either_order(
    client: TestClient, tenant: FakeTenant, first: str
) -> None:
    """Both saw version 1. Whoever reconnects first is applied; the second is
    kept with both values, authors and times, and nothing is merged."""
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    second = "b" if first == "a" else "a"
    values = {"a": {"status": "pass"}, "b": {"status": "fail"}}
    emails = {"a": DEFAULT_EMAIL, "b": SECOND["email"]}
    url = f"{V1}/itp-items/{item['id']}"

    r = client.put(
        url,
        json=values[first],
        headers=_offline(s[first], 1, "2026-12-01T08:00:00Z"),
    )
    assert r.status_code == 200, r.text
    assert r.json()["row_version"] == 2

    r = client.put(
        url,
        json=values[second],
        headers=_offline(s[second], 1, "2026-12-01T08:05:00Z"),
    )
    assert r.status_code == 409, r.text
    assert "both versions are kept" in r.json()["detail"]
    conflict_id = int(r.headers[CONFLICT])

    line = _line(client, s["oh"], s["itp"]["id"], item["id"])
    assert line["status"] == values[first]["status"]  # never merged
    assert line["result_recorded_by"] == emails[first]
    assert line["open_conflicts"] == 1

    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["id"] == conflict_id
    assert kept["table_name"] == "itp_items" and kept["row_id"] == item["id"]
    assert kept["reason"] == "changed" and kept["operation"] == "edit"
    assert kept["base_version"] == 1 and kept["server_version"] == 2
    assert kept["server_values"] == values[first]
    assert kept["server_by"] == emails[first]
    assert kept["server_at"] is not None
    assert kept["offline_values"] == values[second]
    assert kept["offline_by"] == emails[second]
    assert kept["offline_at"].startswith("2026-12-01T08:05:00")
    assert kept["can_use_offline"] is True


def test_a_release_waits_until_the_conflict_is_settled(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    url = f"{V1}/itp-items/{item['id']}"
    assert (
        client.put(
            url, json={"status": "pass"}, headers=_offline(s["a"], 1)
        ).status_code
        == 200
    )
    r = client.put(url, json={"status": "fail"}, headers=_offline(s["b"], 1))
    assert r.status_code == 409
    conflict_id = int(r.headers[CONFLICT])

    r = sign_line(client, s["ch"], item["id"], s["role"])
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == conflicts.WAITING
    blockers = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["oh"]).json()
    assert any("offline change" in b for b in blockers["completion_blockers"])

    # Only a project owner settles it.
    for who in ("a", "b", "ch"):
        r = client.post(
            f"{V1}/sync-conflicts/{conflict_id}/resolve",
            json={"keep": "server"},
            headers=s[who],
        )
        assert r.status_code == 403, r.text
    r = client.post(
        f"{V1}/sync-conflicts/{conflict_id}/resolve",
        json={"keep": "server", "note": "Rebar was re-checked; pass stands"},
        headers=s["oh"],
    )
    assert r.status_code == 200, r.text
    settled = r.json()
    assert settled["status"] == "resolved" and settled["resolution"] == "kept_server"
    assert settled["resolved_by"] == OWNER["email"]
    assert settled["offline_values"] == {"status": "fail"}  # still on record
    again = client.post(
        f"{V1}/sync-conflicts/{conflict_id}/resolve",
        json={"keep": "offline"},
        headers=s["oh"],
    )
    assert again.status_code == 409

    r = sign_line(client, s["ch"], item["id"], s["role"])
    assert r.status_code == 201, r.text


def test_using_the_offline_version_goes_through_the_line_rules(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["cover"]
    url = f"{V1}/itp-items/{item['id']}"
    r = client.put(url, json={"measured_value": "45"}, headers=_offline(s["a"], 1))
    assert r.status_code == 200, r.text
    r = client.put(url, json={"measured_value": "52.5"}, headers=_offline(s["b"], 1))
    assert r.status_code == 409
    conflict_id = int(r.headers[CONFLICT])
    assert _line(client, s["oh"], s["itp"]["id"], item["id"])["measured_entry"] == "45"

    r = client.post(
        f"{V1}/sync-conflicts/{conflict_id}/resolve",
        json={"keep": "offline"},
        headers=s["oh"],
    )
    assert r.status_code == 200, r.text
    assert r.json()["resolution"] == "used_offline"
    line = _line(client, s["oh"], s["itp"]["id"], item["id"])
    assert line["measured_entry"] == "52.5"
    # Applied in the chooser's name: they decided the line says this.
    assert line["measured_by"] == OWNER["email"]
    assert line["open_conflicts"] == 0


def test_offline_version_refused_by_the_rules_leaves_the_conflict_open(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["cover"]
    url = f"{V1}/itp-items/{item['id']}"
    assert (
        client.put(
            url, json={"measured_value": "45"}, headers=_offline(s["a"], 1)
        ).status_code
        == 200
    )
    r = client.put(url, json={"measured_value": "1,5"}, headers=_offline(s["b"], 1))
    assert r.status_code == 409
    conflict_id = int(r.headers[CONFLICT])
    r = client.post(
        f"{V1}/sync-conflicts/{conflict_id}/resolve",
        json={"keep": "offline"},
        headers=s["oh"],
    )
    assert r.status_code == 422, r.text
    (still,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert still["status"] == "open"


def test_release_conditions_are_never_merged(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["release"]
    url = f"{V1}/itp-items/{item['id']}"
    r = client.put(
        url,
        json={"status": "pass", "conditions": "Clean the deck first"},
        headers=_offline(s["a"], 1),
    )
    assert r.status_code == 200, r.text
    r = client.put(
        url,
        json={"status": "pass", "conditions": "Add two bar chairs at C4"},
        headers=_offline(s["b"], 1),
    )
    assert r.status_code == 409
    assert _line(client, s["oh"], s["itp"]["id"], item["id"])["conditions"] == (
        "Clean the deck first"
    )
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["offline_values"]["conditions"] == "Add two bar chairs at C4"
    assert kept["server_values"]["conditions"] == "Clean the deck first"


def test_a_retry_of_an_edit_that_went_through_is_not_a_conflict(
    client: TestClient, tenant: FakeTenant
) -> None:
    """The reply was lost: the same edit comes again against the old version."""
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    url = f"{V1}/itp-items/{item['id']}"
    first = client.put(url, json={"status": "pass"}, headers=_offline(s["a"], 1))
    again = client.put(url, json={"status": "pass"}, headers=_offline(s["a"], 1))
    assert first.status_code == again.status_code == 200
    assert again.json()["row_version"] == first.json()["row_version"] == 2
    assert _count_conflicts() == 0
    # Two people who recorded the same thing do not disagree either.
    assert (
        client.put(
            url, json={"status": "pass"}, headers=_offline(s["b"], 1)
        ).status_code
        == 200
    )
    assert _count_conflicts() == 0


def test_two_offline_edits_at_the_same_moment_give_one_winner(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    url = f"{V1}/itp-items/{item['id']}"
    barrier = Barrier(2)

    def send(who: str, status: str) -> int:
        barrier.wait()
        return client.put(
            url, json={"status": status}, headers=_offline(s[who], 1)
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = sorted(pool.map(send, ["a", "b"], ["pass", "fail"]))
    assert codes == [200, 409]
    assert _count_conflicts() == 1
    with Session(engine) as db:
        row = db.get(ItpItem, item["id"])
        assert row is not None and row.row_version == 2


def test_pin_positions_are_never_merged(client: TestClient, tenant: FakeTenant) -> None:
    s = _setup(client, tenant)
    drawing = upload_drawing(client, s["oh"], s["project"]["id"])
    pin = create_pin(client, s["a"], drawing["id"])
    url = f"{V1}/pins/{pin['id']}"
    r = client.put(url, json={"x_pct": 10, "y_pct": 10}, headers=_offline(s["a"], 1))
    assert r.status_code == 200, r.text
    r = client.put(url, json={"x_pct": 80, "y_pct": 70}, headers=_offline(s["b"], 1))
    assert r.status_code == 409
    now = client.get(url, headers=s["oh"]).json()
    assert (now["x_pct"], now["y_pct"]) == (10, 10)
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["table_name"] == "inspection_pins"
    assert kept["offline_values"] == {"x_pct": 80, "y_pct": 70}
    assert kept["server_values"] == {"x_pct": 10, "y_pct": 10}


def test_a_move_on_a_superseded_drawing_is_kept_not_applied(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    drawing = upload_drawing(client, s["oh"], s["project"]["id"])
    pin = create_pin(client, s["a"], drawing["id"])
    upload_revision(client, s["oh"], drawing)  # rev B replaces it meanwhile
    r = client.put(
        f"{V1}/pins/{pin['id']}",
        json={"x_pct": 55, "y_pct": 44},
        headers=_offline(s["a"], 1),
    )
    assert r.status_code == 409, r.text
    assert "new revision" in r.json()["detail"]
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["reason"] == "superseded"
    assert kept["can_use_offline"] is False
    assert kept["offline_values"] == {"x_pct": 55, "y_pct": 44}
    r = client.post(
        f"{V1}/sync-conflicts/{kept['id']}/resolve",
        json={"keep": "offline"},
        headers=s["oh"],
    )
    assert r.status_code == 409
    r = client.post(
        f"{V1}/sync-conflicts/{kept['id']}/resolve",
        json={"keep": "server"},
        headers=s["oh"],
    )
    assert r.status_code == 200


def test_an_offline_deletion_of_a_changed_record_is_kept_not_applied(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    finding = create_finding(client, s["a"], s["inspection"]["id"])
    r = client.put(
        f"{V1}/findings/{finding['id']}",
        json={"priority": "low"},
        headers=_offline(s["b"], 1),
    )
    assert r.status_code == 200
    r = client.delete(f"{V1}/findings/{finding['id']}", headers=_offline(s["a"], 1))
    assert r.status_code == 409, r.text
    assert (
        client.get(f"{V1}/findings/{finding['id']}", headers=s["a"]).status_code == 200
    )
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["operation"] == "delete"
    assert kept["offline_values"] == {"deleted": True}
    # Choosing the deletion deletes it then.
    r = client.post(
        f"{V1}/sync-conflicts/{kept['id']}/resolve",
        json={"keep": "offline"},
        headers=s["oh"],
    )
    assert r.status_code == 200, r.text
    assert (
        client.get(f"{V1}/findings/{finding['id']}", headers=s["a"]).status_code == 404
    )
    # The current version deletes as before.
    other = create_finding(client, s["a"], s["inspection"]["id"])
    r = client.delete(f"{V1}/findings/{other['id']}", headers=_offline(s["a"], 1))
    assert r.status_code == 204


def test_finding_status_and_edits_follow_the_same_rule(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    finding = create_finding(client, s["a"], s["inspection"]["id"])
    fid = finding["id"]
    r = client.patch(
        f"{V1}/findings/{fid}/resolve",
        json={"resolution_notes": "Patched"},
        headers=_offline(s["a"], 1),
    )
    assert r.status_code == 200 and r.json()["row_version"] == 2
    r = client.patch(
        f"{V1}/findings/{fid}/status",
        json={"status": "in-progress"},
        headers=_offline(s["b"], 1),
    )
    assert r.status_code == 409
    r = client.put(
        f"{V1}/findings/{fid}",
        json={"title": "Other"},
        headers=_offline(s["b"], 1),
    )
    assert r.status_code == 409
    assert (
        client.get(f"{V1}/findings/{fid}", headers=s["a"]).json()["status"]
        == "resolved"
    )
    assert len(_conflicts(client, s["oh"], s["project"]["id"])) == 2
    # Online edits (no If-Match) change the record as it is now, as before.
    r = client.put(f"{V1}/findings/{fid}", json={"title": "Online"}, headers=s["a"])
    assert r.status_code == 200


def test_an_offline_change_to_a_signed_line_is_kept_not_applied(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    url = f"{V1}/itp-items/{item['id']}"
    assert client.put(url, json={"status": "pass"}, headers=s["a"]).status_code == 200
    assert sign_line(client, s["ch"], item["id"], s["role"]).status_code == 201
    # B's phone still had version 2 (pass, unsigned) and noted a problem.
    r = client.put(
        url,
        json={"status": "fail", "notes": "Bar missing"},
        headers=_offline(s["b"], 2),
    )
    assert r.status_code == 409, r.text
    line = _line(client, s["oh"], s["itp"]["id"], item["id"])
    assert line["status"] == "pass" and line["notes"] is None
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["reason"] == "signed" and kept["can_use_offline"] is False
    assert kept["offline_values"] == {"status": "fail", "notes": "Bar missing"}


def test_an_offline_change_under_a_signed_off_inspection_is_kept(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    finding = create_finding(client, s["a"], s["inspection"]["id"])
    r = client.patch(
        f"{V1}/inspections/{s['inspection']['id']}/signoff", headers=s["oh"]
    )
    assert r.status_code == 200, r.text
    r = client.put(
        f"{V1}/findings/{finding['id']}",
        json={"title": "Changed offline"},
        headers=_offline(s["a"], 1),
    )
    assert r.status_code == 409
    (kept,) = _conflicts(client, s["oh"], s["project"]["id"])
    assert kept["reason"] == "signed"


def test_a_removed_member_changes_nothing_and_leaves_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    members = client.get(
        f"{V1}/projects/{s['project']['id']}/members", headers=s["oh"]
    ).json()
    second = next(m for m in members if m["user_email"] == SECOND["email"])
    r = client.delete(
        f"{V1}/projects/{s['project']['id']}/members/{second['id']}", headers=s["oh"]
    )
    assert r.status_code == 204
    r = client.put(
        f"{V1}/itp-items/{item['id']}",
        json={"status": "fail"},
        headers=_offline(s["b"], 1),
    )
    assert r.status_code == 404
    assert _line(client, s["oh"], s["itp"]["id"], item["id"])["status"] == "pending"
    assert _count_conflicts() == 0
    r = client.get(f"{V1}/projects/{s['project']['id']}/sync-conflicts", headers=s["b"])
    assert r.status_code == 404


def test_independent_additions_still_sync(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    url = f"{V1}/itp-items/{item['id']}"
    assert (
        client.put(
            url, json={"status": "pass"}, headers=_offline(s["a"], 1)
        ).status_code
        == 200
    )
    assert (
        client.put(
            url, json={"status": "fail"}, headers=_offline(s["b"], 1)
        ).status_code
        == 409
    )
    # B's other offline work — a new finding and a new pin — goes through.
    finding = client.post(
        f"{V1}/findings",
        json={
            "inspection_id": s["inspection"]["id"],
            "title": "Spalling at C4",
            "priority": "high",
            "status": "open",
        },
        headers={**s["b"], "Idempotency-Key": "local-0000-finding"},
    )
    assert finding.status_code == 201, finding.text
    drawing = upload_drawing(client, s["oh"], s["project"]["id"])
    pin = client.post(
        f"{V1}/drawings/{drawing['id']}/pins",
        json={"x_pct": 5, "y_pct": 5, "status": "not_started", "page_number": 1},
        headers={**s["b"], "Idempotency-Key": "local-0000-pin"},
    )
    assert pin.status_code == 201, pin.text


def test_bad_if_match_is_refused(client: TestClient, tenant: FakeTenant) -> None:
    s = _setup(client, tenant)
    item = s["items"]["rebar"]
    r = client.put(
        f"{V1}/itp-items/{item['id']}",
        json={"status": "pass"},
        headers={**s["a"], "If-Match": "yesterday"},
    )
    assert r.status_code == 422
    assert _line(client, s["oh"], s["itp"]["id"], item["id"])["status"] == "pending"


def test_changed_at_from_a_clock_far_ahead_is_not_believed() -> None:
    assert conflicts.parse_changed_at("2999-01-01T00:00:00Z") is None
    assert conflicts.parse_changed_at("nonsense") is None
    assert conflicts.parse_version('W/"7"') == 7
    assert conflicts.same_value(10, 10.0004)
    assert conflicts.same_value(None, "")
    assert not conflicts.same_value("pass", "fail")
