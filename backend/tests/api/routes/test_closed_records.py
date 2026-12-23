"""Closed means closed (increment 25, owner decision C).

One rule used by every write route: a signed-off inspection refuses edits,
deletion, photo and finding changes (and the pins of its findings) and a
second sign-off; new inspections start open; reopening needs a reason and
keeps the earlier sign-off and the signed version; notes on signed ITP lines
lock and later remarks go in a dated comment log; deleting a project, area,
inspection, drawing or finding that would remove signed records is refused.
Offline changes replay through the same routes, so the same rule refuses
them with a plain reason (the device keeps it).
"""

from typing import Any

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.itp_state import digest_of
from app.core.db import engine
from app.core.storage import storage
from app.models import InspectionAmendment
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.domain import (
    OUTSIDER,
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
    upload_photo,
)
from tests.utils.itp import apply_template, create_template, name_signer, sign_line
from tests.utils.s3 import browser_put

SIGNED_OFF = "This inspection is signed off. Reopen it with a reason"

TEMPLATE: dict[str, Any] = {
    "title": "Pour",
    "signoffRoles": [{"name": "Client engineer", "party": "client"}],
    "pages": [
        {
            "name": "p",
            "elements": [
                {
                    "type": "radiogroup",
                    "name": "pour",
                    "title": "Pour witnessed",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                },
                {
                    "type": "radiogroup",
                    "name": "cure",
                    "title": "Curing started",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                },
            ],
        }
    ],
}


def _signed_off(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    """A project with one inspection, a finding, a photo and a finding pin,
    signed off by the default user."""
    h = headers(tenant)
    project = create_project(client, h)
    inspection = create_inspection(client, h, project["id"], title="Day 1")
    finding = create_finding(client, h, inspection["id"], title="Missing bolt")
    photo = upload_photo(client, h, inspection["id"], finding_id=finding["id"])
    drawing = upload_drawing(client, h, project["id"])
    pin = create_pin(client, h, drawing["id"], finding_id=finding["id"])
    r = client.patch(f"{V1}/inspections/{inspection['id']}/signoff", headers=h)
    assert r.status_code == 200, r.text
    return {
        "h": h,
        "project": project,
        "inspection": inspection,
        "finding": finding,
        "photo": photo,
        "drawing": drawing,
        "pin": pin,
    }


def _reopen(
    client: TestClient, h: dict[str, str], inspection_id: int, reason: str
) -> Any:
    return client.patch(
        f"{V1}/inspections/{inspection_id}/reopen", json={"reason": reason}, headers=h
    )


def _refused(r: Any, fragment: str = SIGNED_OFF) -> None:
    assert r.status_code == 409, r.text
    assert fragment in r.json()["detail"], r.json()["detail"]


# ── New inspections start open; one sign-off ────────────────────────────────


def test_a_new_inspection_always_starts_open(
    client: TestClient, tenant: FakeTenant
) -> None:
    h = headers(tenant)
    p = create_project(client, h)
    r = client.post(
        f"{V1}/inspections",
        json={"project_id": p["id"], "title": "Imported", "status": "closed"},
        headers=h,
    )
    assert r.status_code == 422
    assert "always starts open" in r.json()["detail"]
    assert create_inspection(client, h, p["id"])["inspection_status"] == "open"


def test_a_second_sign_off_is_refused_and_keeps_the_first(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_off(client, tenant)
    first = client.get(f"{V1}/inspections/{s['inspection']['id']}", headers=s["h"])
    other = headers(tenant, OWNER)
    invite(client, s["h"], s["project"]["id"], OWNER["email"], "inspector")
    r = client.patch(f"{V1}/inspections/{s['inspection']['id']}/signoff", headers=other)
    _refused(r, "already signed off")
    now = client.get(f"{V1}/inspections/{s['inspection']['id']}", headers=s["h"])
    assert now.json()["signed_off_by"] == DEFAULT_EMAIL
    assert now.json()["signed_off_at"] == first.json()["signed_off_at"]


# ── Every write route on a signed-off inspection ────────────────────────────


def test_every_write_on_a_signed_off_inspection_is_refused(
    client: TestClient, tenant: FakeTenant, fake_s3: Any
) -> None:
    s = _signed_off(client, tenant)
    h, iid = s["h"], s["inspection"]["id"]
    fid, pid = s["finding"]["id"], s["photo"]["id"]

    # The inspection itself.
    _refused(client.put(f"{V1}/inspections/{iid}", json={"title": "X"}, headers=h))
    _refused(client.delete(f"{V1}/inspections/{iid}", headers=h), "signed-off")
    # Findings.
    _refused(
        client.post(
            f"{V1}/findings",
            json={"inspection_id": iid, "title": "Late", "priority": "low"},
            headers=h,
        )
    )
    _refused(client.put(f"{V1}/findings/{fid}", json={"title": "X"}, headers=h))
    _refused(
        client.patch(
            f"{V1}/findings/{fid}/status", json={"status": "in-progress"}, headers=h
        )
    )
    _refused(client.patch(f"{V1}/findings/{fid}/resolve", json={}, headers=h))
    _refused(client.delete(f"{V1}/findings/{fid}", headers=h))
    # Photos: no new ones, the old ones stay and keep their filing.
    _refused(
        client.post(
            f"{V1}/photos/presign",
            json={"inspection_id": iid, "filename": "late.jpg"},
            headers=h,
        )
    )
    key = f"{storage.photo_prefix(iid)}late.jpg"
    browser_put(key)
    _refused(
        client.post(
            f"{V1}/photos",
            json={"inspection_id": iid, "s3_key": key, "filename": "late.jpg"},
            headers=h,
        )
    )
    _refused(client.delete(f"{V1}/photos/{pid}", headers=h))
    _refused(
        client.put(
            f"{V1}/photos/{pid}/tags",
            json={"category": "defect", "defect_tags": [], "severity": None},
            headers=h,
        )
    )
    assert s["photo"]["s3_key"] in fake_s3.objects
    # The pin of its finding: no move, relink, unlink or delete, and no new
    # pin on that finding.
    pin = s["pin"]["id"]
    for body in ({"x_pct": 10}, {"finding_id": None}, {"position_confirmed": True}):
        _refused(client.put(f"{V1}/pins/{pin}", json=body, headers=h), "signed-off")
    _refused(client.delete(f"{V1}/pins/{pin}", headers=h), "signed-off")
    r = client.post(
        f"{V1}/drawings/{s['drawing']['id']}/pins",
        json={"x_pct": 1, "y_pct": 1, "finding_id": fid},
        headers=h,
    )
    _refused(r, "signed-off")
    # Reading is untouched.
    assert client.get(f"{V1}/findings/{fid}", headers=h).status_code == 200
    assert client.get(f"{V1}/photos/{pid}", headers=h).status_code == 200


def test_a_photo_registered_before_the_sign_off_still_answers_its_retry(
    client: TestClient, tenant: FakeTenant
) -> None:
    """The reply was lost and the device retries after the sign-off: it gets
    the photo it already made, not a refusal."""
    h = headers(tenant)
    p = create_project(client, h)
    i = create_inspection(client, h, p["id"])
    photo = upload_photo(client, h, i["id"])
    assert client.patch(f"{V1}/inspections/{i['id']}/signoff", headers=h).is_success
    with Session(engine) as db:
        from app.models import Photo

        row = db.get(Photo, photo["id"])
        assert row is not None and row.upload_key is not None
        upload_key = row.upload_key
    r = client.post(
        f"{V1}/photos",
        json={"inspection_id": i["id"], "s3_key": upload_key, "filename": "x.jpg"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["id"] == photo["id"]


# ── Reopening keeps the earlier sign-off and the signed version ─────────────


def test_reopening_needs_a_reason_and_keeps_the_signed_version(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_off(client, tenant)
    h, iid = s["h"], s["inspection"]["id"]
    signed = client.get(f"{V1}/inspections/{iid}", headers=h).json()

    path = f"{V1}/inspections/{iid}/reopen"
    assert client.patch(path, headers=h).status_code == 422
    assert client.patch(path, json={"reason": "   "}, headers=h).status_code == 422
    viewer = headers(tenant, VIEWER)
    invite(client, h, s["project"]["id"], VIEWER["email"], "viewer")
    assert client.patch(path, json={"reason": "x"}, headers=viewer).status_code == 403
    assert (
        client.patch(path, json={"reason": "x"}, headers=headers(tenant, OUTSIDER))
    ).status_code == 404

    r = _reopen(client, h, iid, "  Bolt torque was recorded on the wrong flange ")
    assert r.status_code == 200, r.text
    assert r.json()["inspection_status"] == "open"
    assert r.json()["signed_off_by"] is None
    _refused(_reopen(client, h, iid, "again"), "not signed off")

    # Now it can change, but the signed version is kept as it was.
    r = client.put(
        f"{V1}/findings/{s['finding']['id']}", json={"title": "Bolt"}, headers=h
    )
    assert r.status_code == 200
    (amendment,) = client.get(f"{V1}/inspections/{iid}/amendments", headers=h).json()
    assert amendment["reason"] == "Bolt torque was recorded on the wrong flange"
    assert amendment["reopened_by"] == DEFAULT_EMAIL
    assert amendment["signed_off_by"] == DEFAULT_EMAIL
    assert amendment["signed_off_at"] == signed["signed_off_at"]
    version = amendment["signed_version"]
    assert version["inspection"]["title"] == "Day 1"
    assert version["inspection"]["signed_off_by"] == DEFAULT_EMAIL
    assert [f["title"] for f in version["findings"]] == ["Missing bolt"]
    assert [p["sha256"] for p in version["photos"]] == [s["photo"]["sha256"]]
    assert [p["id"] for p in version["pins"]] == [s["pin"]["id"]]
    assert amendment["digest"] == digest_of(version)
    # Viewers can read the history; outsiders cannot see it exists.
    assert client.get(f"{V1}/inspections/{iid}/amendments", headers=viewer).is_success
    assert (
        client.get(
            f"{V1}/inspections/{iid}/amendments", headers=headers(tenant, OUTSIDER)
        ).status_code
        == 404
    )

    # Sign off again, reopen again: the history grows, oldest first.
    assert client.patch(f"{V1}/inspections/{iid}/signoff", headers=h).is_success
    assert _reopen(client, h, iid, "Second correction").status_code == 200
    history = client.get(f"{V1}/inspections/{iid}/amendments", headers=h).json()
    assert [a["reason"] for a in history] == [
        "Bolt torque was recorded on the wrong flange",
        "Second correction",
    ]
    assert history[1]["signed_version"]["findings"][0]["title"] == "Bolt"

    # With history it can no longer be deleted; its findings and photos can
    # change again while it is open.
    _refused(client.delete(f"{V1}/inspections/{iid}", headers=h), "sign-off history")
    assert (
        client.delete(f"{V1}/findings/{s['finding']['id']}", headers=h).status_code
        == 204
    )


# ── Deleting parents never removes signed records ───────────────────────────


def test_a_project_with_signed_records_is_archived_not_deleted(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_off(client, tenant)
    h, pid = s["h"], s["project"]["id"]
    invite(client, h, pid, OWNER["email"], "owner")
    oh = headers(tenant, OWNER)
    r = client.delete(f"{V1}/projects/{pid}", headers=oh)
    _refused(r, "1 signed-off inspection")
    assert "Archive it instead" in r.json()["detail"]
    # Reopened, it still holds history.
    _reopen(client, h, s["inspection"]["id"], "Correction")
    _refused(client.delete(f"{V1}/projects/{pid}", headers=oh), "sign-off history")
    # Archive instead.
    r = client.put(f"{V1}/projects/{pid}", json={"status": "archived"}, headers=oh)
    assert r.status_code == 200 and r.json()["status"] == "archived"
    assert client.get(f"{V1}/inspections/{s['inspection']['id']}", headers=h).is_success
    # A project with nothing signed still deletes.
    empty = create_project(client, oh)
    create_inspection(client, oh, empty["id"])
    assert client.delete(f"{V1}/projects/{empty['id']}", headers=oh).status_code == 204


def test_a_drawing_with_a_signed_off_finding_pin_stays(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_off(client, tenant)
    h, did = s["h"], s["drawing"]["id"]
    r = client.delete(f"{V1}/drawings/{did}", headers=h)
    _refused(r, "1 pin on a signed record")
    assert "Upload a new revision instead" in r.json()["detail"]
    _refused(
        client.delete(
            f"{V1}/drawings/{did}", params={"revision_only": True}, headers=h
        ),
        "drawing revision holds",
    )
    # Reopened, the finding is free again, and so is its sheet.
    _reopen(client, h, s["inspection"]["id"], "Wrong sheet")
    assert client.delete(f"{V1}/pins/{s['pin']['id']}", headers=h).status_code == 204
    assert client.delete(f"{V1}/drawings/{did}", headers=h).status_code == 204


# ── Signed ITP lines ────────────────────────────────────────────────────────


def _signed_line(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    """OWNER's project; the default user records; VIEWER signs ``pour``."""
    oh = headers(tenant, OWNER)
    project = create_project(client, oh)
    invite(client, oh, project["id"], DEFAULT_EMAIL, "inspector")
    invite(client, oh, project["id"], VIEWER["email"], "viewer")
    template = create_template(client, oh, name="Pour", body=TEMPLATE)
    itp = apply_template(client, oh, project["id"], template["id"])
    items = {i["element_name"]: i for i in itp["items"]}
    role = items["pour"]["required_roles"][0]["id"]
    name_signer(client, oh, role, VIEWER["email"])
    ih = headers(tenant)
    drawing = upload_drawing(client, ih, project["id"])
    pin = create_pin(client, ih, drawing["id"], itp_item_id=items["pour"]["id"])
    r = client.put(
        f"{V1}/itp-items/{items['pour']['id']}",
        json={"status": "pass", "notes": "Pump truck 2"},
        headers=ih,
    )
    assert r.status_code == 200, r.text
    r = sign_line(client, headers(tenant, VIEWER), items["pour"]["id"], role)
    assert r.status_code == 201, r.text
    return {
        "oh": oh,
        "ih": ih,
        "vh": headers(tenant, VIEWER),
        "project": project,
        "itp": itp,
        "items": items,
        "drawing": drawing,
        "pin": pin,
    }


def test_notes_on_a_signed_line_lock_and_comments_go_in_a_dated_log(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_line(client, tenant)
    ih, pour, cure = s["ih"], s["items"]["pour"]["id"], s["items"]["cure"]["id"]
    r = client.put(f"{V1}/itp-items/{pour}", json={"notes": "Edited"}, headers=ih)
    _refused(r, "its notes are locked")
    # Sending the same notes again (an offline copy) is no change.
    r = client.put(f"{V1}/itp-items/{pour}", json={"notes": "Pump truck 2"}, headers=ih)
    assert r.status_code == 200
    # An unsigned line's notes still change.
    r = client.put(f"{V1}/itp-items/{cure}", json={"notes": "Hessian"}, headers=ih)
    assert r.status_code == 200 and r.json()["notes"] == "Hessian"

    path = f"{V1}/itp-items/{pour}/comments"
    r = client.post(
        path, json={"body": "  Slump retest at 14:10 was 85 mm "}, headers=ih
    )
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["body"] == "Slump retest at 14:10 was 85 mm"
    assert first["author"] == DEFAULT_EMAIL and first["created_at"]
    client.post(path, json={"body": "Cylinders sent"}, headers=s["oh"])
    client.post(f"{V1}/itp-items/{cure}/comments", json={"body": "Started"}, headers=ih)
    assert client.post(path, json={"body": "  "}, headers=ih).status_code == 422
    assert client.post(path, json={"body": "x"}, headers=s["vh"]).status_code == 403
    outsider = headers(tenant, OUTSIDER)
    assert client.post(path, json={"body": "x"}, headers=outsider).status_code == 404
    assert client.get(path, headers=outsider).status_code == 404

    listed = client.get(path, headers=s["vh"]).json()
    assert [c["body"] for c in listed] == [
        "Slump retest at 14:10 was 85 mm",
        "Cylinders sent",
    ]
    whole = client.get(f"{V1}/itps/{s['itp']['id']}/comments", headers=ih).json()
    assert [(c["itp_item_id"], c["body"]) for c in whole] == [
        (pour, "Slump retest at 14:10 was 85 mm"),
        (pour, "Cylinders sent"),
        (cure, "Started"),
    ]
    # The notes the signer saw are unchanged.
    itp = client.get(f"{V1}/itps/{s['itp']['id']}", headers=ih).json()
    line = next(i for i in itp["items"] if i["id"] == pour)
    assert line["notes"] == "Pump truck 2"


def test_a_signed_lines_pin_and_sheet_stay(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _signed_line(client, tenant)
    ih, pin, did = s["ih"], s["pin"]["id"], s["drawing"]["id"]
    pour, cure = s["items"]["pour"]["id"], s["items"]["cure"]["id"]
    _refused(client.delete(f"{V1}/pins/{pin}", headers=ih), "signed ITP line")
    _refused(
        client.put(f"{V1}/pins/{pin}", json={"itp_item_id": None}, headers=ih),
        "signed ITP line",
    )
    _refused(
        client.put(f"{V1}/pins/{pin}", json={"itp_item_id": cure}, headers=ih),
        "signed ITP line",
    )
    # Moving it on its sheet is fine (the review names the sheet, not the spot).
    r = client.put(f"{V1}/pins/{pin}", json={"x_pct": 12.5}, headers=ih)
    assert r.status_code == 200
    # No new pin on a signed line.
    r = client.post(
        f"{V1}/drawings/{did}/pins",
        json={"x_pct": 1, "y_pct": 1, "itp_item_id": pour},
        headers=ih,
    )
    _refused(r, "This ITP line is signed")
    # The sheet and the area / ITP / project holding the signature stay.
    r = client.delete(f"{V1}/drawings/{did}", headers=ih)
    _refused(r, "1 ITP signature and 1 pin on a signed record")
    _refused(
        client.delete(f"{V1}/itps/{s['itp']['id']}", headers=ih),
        "This ITP holds 1 ITP signature",
    )
    _refused(
        client.delete(f"{V1}/projects/{s['project']['id']}", headers=s["oh"]),
        "1 ITP signature",
    )


# ── Offline replay goes through the same rule ───────────────────────────────


def test_offline_changes_replayed_after_a_sign_off_are_refused_with_a_reason(
    client: TestClient, tenant: FakeTenant
) -> None:
    """What the upload queue sends, in order, after someone else signed off
    while this device had no signal (``lib/sync/upload.ts``). Each refusal
    is a plain sentence the device keeps; nothing is written."""
    s = _signed_off(client, tenant)
    h, iid, fid = s["h"], s["inspection"]["id"], s["finding"]["id"]
    queued = [
        ("POST", f"{V1}/findings", {"inspection_id": iid, "title": "Offline"}),
        ("PUT", f"{V1}/findings/{fid}", {"title": "Edited offline"}),
        ("PATCH", f"{V1}/findings/{fid}/status", {"status": "resolved"}),
        ("PUT", f"{V1}/pins/{s['pin']['id']}", {"x_pct": 50, "y_pct": 50}),
        ("PUT", f"{V1}/inspections/{iid}", {"notes": "Offline note"}),
        ("DELETE", f"{V1}/findings/{fid}", None),
    ]
    for method, path, body in queued:
        r = client.request(method, path, json=body, headers=h)
        assert r.status_code == 409, (method, path, r.text)
        detail = r.json()["detail"]
        assert isinstance(detail, str) and detail.endswith(
            ("before changing it", "before changing it.")
        ), detail
    with Session(engine) as db:
        assert db.exec(select(InspectionAmendment)).all() == []
    finding = client.get(f"{V1}/findings/{fid}", headers=h).json()
    assert finding["title"] == "Missing bolt" and finding["status"] == "open"
    findings = client.get(
        f"{V1}/findings", params={"inspection_id": iid}, headers=h
    ).json()
    assert [f["title"] for f in findings] == ["Missing bolt"]
