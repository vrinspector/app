"""Increment 24: signatures cover exactly what was reviewed.

Opening a signing link writes a server-held review of the ready lines; the
signature is written only if those lines are still exactly what was shown.
In-app signing checks the line's ``review_digest`` the same way. Decision A:
a hold point is released only by the signer named on its role, and never by
whoever recorded its result.
"""

import base64
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import text
from sqlmodel import Session

from app.api.itp_state import digest_of
from app.core.db import engine
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.domain import OWNER, V1, VIEWER, create_project, headers, invite
from tests.utils.itp import (
    apply_template,
    create_template,
    name_signer,
    review_digest,
    sign_line,
)
from tests.utils.s3 import browser_put

CLIENT_EMAIL = VIEWER["email"]

TEMPLATE: dict[str, Any] = {
    "title": "Slab pour",
    "signoffRoles": [
        {"name": "Site engineer", "party": "contractor"},
        {"name": "Client engineer", "party": "client"},
    ],
    "pages": [
        {
            "name": "p",
            "elements": [
                {
                    "type": "radiogroup",
                    "name": "forms",
                    "title": "Formwork checked",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                    "photoRequired": True,
                },
                {
                    "type": "radiogroup",
                    "name": "release",
                    "title": "Pre-pour release",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                    "resultScale": "release",
                },
                {
                    "type": "radiogroup",
                    "name": "rebar",
                    "title": "Reinforcement inspected",
                    "classification": "H",
                    "signoffRoles": ["Client engineer"],
                },
                {
                    "type": "radiogroup",
                    "name": "pour",
                    "title": "Pour witnessed",
                    "classification": "W",
                    "signoffRoles": ["Client engineer"],
                },
            ],
        }
    ],
}


def _png() -> str:
    out = io.BytesIO()
    Image.new("RGBA", (60, 20), (46, 61, 46, 255)).save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def _setup(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    """OWNER's project; the default user is the inspector who records results;
    VIEWER is the client engineer named on the role."""
    oh = headers(tenant, OWNER)
    project = create_project(client, oh)
    invite(client, oh, project["id"], DEFAULT_EMAIL, "inspector")
    invite(client, oh, project["id"], CLIENT_EMAIL, "viewer")
    template = create_template(client, oh, name="Slab", body=TEMPLATE)
    itp = apply_template(client, oh, project["id"], template["id"])
    items = {i["element_name"]: i for i in itp["items"]}
    role = items["rebar"]["required_roles"][0]["id"]
    name_signer(client, oh, role, CLIENT_EMAIL)
    return {
        "oh": oh,
        "ih": headers(tenant),
        "ch": headers(tenant, VIEWER),
        "project": project,
        "itp": itp,
        "items": items,
        "role": role,
    }


def _record(
    client: TestClient, s: dict[str, Any], name: str, **body: Any
) -> dict[str, Any]:
    r = client.put(
        f"{V1}/itp-items/{s['items'][name]['id']}",
        json={"status": "pass", **body},
        headers=s["ih"],
    )
    assert r.status_code == 200, r.text
    return dict(r.json())


def _photo(client: TestClient, h: dict[str, str], item_id: int) -> dict[str, Any]:
    r = client.post(
        f"{V1}/photos/presign",
        json={"itp_item_id": item_id, "filename": "a.jpg"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    key = r.json()["s3_key"]
    browser_put(key)
    r = client.post(
        f"{V1}/photos",
        json={"itp_item_id": item_id, "s3_key": key, "filename": "a.jpg"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


def _link(client: TestClient, s: dict[str, Any]) -> str:
    r = client.post(
        f"{V1}/itps/{s['itp']['id']}/sign-links",
        json={"signoff_role_id": s["role"]},
        headers=s["ih"],
    )
    assert r.status_code == 201, r.text
    return str(r.json()["links"][0]["link"]).rsplit("/sign/", 1)[1]


def _open(client: TestClient, raw: str) -> dict[str, Any]:
    r = client.get(f"{V1}/sign/{raw}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _submit(client: TestClient, raw: str, page: dict[str, Any]) -> Any:
    return client.post(
        f"{V1}/sign/{raw}",
        json={
            "signer_name": "Casey Client",
            "signature_png": _png(),
            "confirm": True,
            "review_id": page["review_id"],
            "review_digest": page["review_digest"],
        },
    )


def _signature_count() -> int:
    with Session(engine) as db:
        return int(db.execute(text("SELECT count(*) FROM itp_signatures")).scalar_one())


def _ready_forms(client: TestClient, s: dict[str, Any]) -> dict[str, Any]:
    photo = _photo(client, s["ih"], s["items"]["forms"]["id"])
    _record(client, s, "forms")
    return photo


# ── External links ──────────────────────────────────────────────────────────


def test_signing_stores_the_review_with_the_signature(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    photo = _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)
    assert page["ready_count"] == 1 and len(page["review_digest"]) == 64
    # Opening again with nothing changed shows the same review.
    assert _open(client, raw)["review_id"] == page["review_id"]
    forms = page["documents"][0]["lines"][0]
    assert [p["id"] for p in forms["photos"]] == [photo["id"]]
    assert forms["photos"][0]["sha256"] == photo["sha256"]

    r = _submit(client, raw, page)
    assert r.status_code == 200, r.text
    assert r.json()["signed_lines"] == 1
    with Session(engine) as db:
        row = db.execute(
            text(
                "SELECT r.digest, r.content, r.method, r.reviewed_by "
                "FROM itp_signatures s JOIN sign_reviews r ON r.id = s.review_id "
                "WHERE s.itp_item_id IS NOT NULL"
            )
        ).one()
    assert row.digest == page["review_digest"] and row.method == "external_link"
    assert row.reviewed_by == CLIENT_EMAIL
    (line,) = row.content
    assert line["requirement"] == "Formwork checked"
    assert line["evidence"] == [
        {"photo_id": photo["id"], "sha256": photo["sha256"], "shot_slot": None}
    ]
    assert line["recorded_by"] == DEFAULT_EMAIL


def test_a_line_added_between_opening_and_signing_signs_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)
    _record(client, s, "release")  # now ready too, but not reviewed

    r = _submit(client, raw, page)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "nothing was signed" in detail["message"]
    assert detail["changes"] == [
        f"{s['itp']['doc_number']} line 2 “Pre-pour release” is now ready to "
        "sign as well."
    ]
    assert _signature_count() == 0
    # The link still works: review again, then sign both.
    again = _open(client, raw)
    assert again["ready_count"] == 2 and again["review_id"] != page["review_id"]
    r = _submit(client, raw, again)
    assert r.status_code == 200 and r.json()["signed_lines"] == 2


def test_a_photo_swapped_between_opening_and_signing_signs_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    first = _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)
    forms = s["items"]["forms"]["id"]
    _photo(client, s["ih"], forms)
    r = client.delete(f"{V1}/photos/{first['id']}", headers=s["ih"])
    assert r.status_code == 204

    r = _submit(client, raw, page)
    assert r.status_code == 409
    (change,) = r.json()["detail"]["changes"]
    assert "Formwork checked" in change and "photo evidence changed" in change
    assert _signature_count() == 0


def test_a_condition_edited_between_opening_and_signing_signs_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _record(client, s, "release", conditions="Clean the joint first")
    raw = _link(client, s)
    page = _open(client, raw)
    line = page["documents"][0]["lines"][1]
    assert line["conditions"] == "Clean the joint first"
    _record(client, s, "release", conditions="No conditions after all")

    r = _submit(client, raw, page)
    assert r.status_code == 409
    (change,) = r.json()["detail"]["changes"]
    assert "Pre-pour release" in change and "conditions" in change
    assert _signature_count() == 0


def test_an_out_of_date_or_missing_review_signs_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)
    r = _submit(client, raw, {**page, "review_digest": "0" * 64})
    assert r.status_code == 409
    assert r.json()["detail"]["changes"] == ["This page is out of date."]
    r = _submit(client, raw, {"review_id": None, "review_digest": None})
    assert r.status_code == 422 and "Reload this page" in r.json()["detail"]
    assert _signature_count() == 0


def test_two_submissions_at_once_give_one_signature(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)
    barrier = threading.Barrier(2)

    def go(_: int) -> Any:
        barrier.wait()
        return _submit(client, raw, page)

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(go, range(2)))
    assert sorted(r.status_code for r in replies) == [200, 410]
    # One line signature and one on the pack.
    assert _signature_count() == 2


def test_lines_a_hold_point_releases_are_not_signed_in_the_same_visit(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _record(client, s, "rebar")
    # A line behind the hold point already holds a result (as data moved from
    # elsewhere can): signing the hold point does not sign it too.
    with Session(engine) as db:
        db.execute(
            text(
                "UPDATE itp_items SET status = 'pass', result_recorded_by = :e "
                "WHERE id = :id"
            ),
            {"e": DEFAULT_EMAIL, "id": s["items"]["pour"]["id"]},
        )
        db.commit()
    raw = _link(client, s)
    page = _open(client, raw)
    lines = {ln["requirement"]: ln for ln in page["documents"][0]["lines"]}
    assert lines["Reinforcement inspected"]["sign_state"] == "ready"
    assert lines["Pour witnessed"]["sign_state"] == "waiting"

    r = _submit(client, raw, page)
    assert r.status_code == 200, r.text
    assert r.json()["signed_lines"] == 1 and r.json()["now_ready"] == 1
    itp = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["oh"]).json()
    pour = next(i for i in itp["items"] if i["element_name"] == "pour")
    assert pour["signatures"] == []


def test_the_signer_opens_photos_of_their_lines_only(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    photo = _ready_forms(client, s)
    raw = _link(client, s)
    page = _open(client, raw)

    r = client.get(f"{V1}/sign/{raw}/photos/{photo['id']}")
    assert r.status_code == 200 and r.json()["url"]
    # A photo of another project's line, or no photo at all: not found.
    other = _setup(client, tenant)
    stranger = _ready_forms(client, other)
    assert client.get(f"{V1}/sign/{raw}/photos/{stranger['id']}").status_code == 404
    assert client.get(f"{V1}/sign/{raw}/photos/999999").status_code == 404
    # Once the link is used, its photos close too.
    assert _submit(client, raw, page).status_code == 200
    assert client.get(f"{V1}/sign/{raw}/photos/{photo['id']}").status_code == 410


# ── Decision A: who releases a hold point ───────────────────────────────────


def test_the_recorder_cannot_release_their_own_hold_point(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _record(client, s, "rebar")  # recorded by the default user
    name_signer(client, s["oh"], s["role"], DEFAULT_EMAIL)

    # In the app …
    r = sign_line(client, s["ih"], s["items"]["rebar"]["id"], s["role"])
    assert r.status_code == 403 and "You recorded this result" in r.json()["detail"]
    # … and by link: the line waits, with the reason.
    r = client.post(
        f"{V1}/itps/{s['itp']['id']}/sign-links",
        json={"signoff_role_id": s["role"]},
        headers=s["oh"],
    )
    assert r.status_code == 409 and "you recorded this result" in r.json()["detail"]

    # Someone else, named on the role, releases it.
    name_signer(client, s["oh"], s["role"], CLIENT_EMAIL)
    r = sign_line(client, s["ch"], s["items"]["rebar"]["id"], s["role"])
    assert r.status_code == 201, r.text


def test_a_hold_point_needs_a_named_signer(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    r = client.put(
        f"{V1}/signoff-roles/{s['role']}", json={"signer_email": None}, headers=s["oh"]
    )
    assert r.status_code == 200
    _record(client, s, "rebar")
    # No owner stand-in on a hold point …
    r = sign_line(client, s["oh"], s["items"]["rebar"]["id"], s["role"])
    assert r.status_code == 409 and "signer named on the role" in r.json()["detail"]
    # … but an ordinary line keeps the owner stand-in.
    _ready_forms(client, s)
    r = sign_line(client, s["oh"], s["items"]["forms"]["id"], s["role"])
    assert r.status_code == 201, r.text
    # A link to a stand-in address is not for the hold point either.
    r = client.post(
        f"{V1}/itps/{s['itp']['id']}/sign-links",
        json={"signoff_role_id": s["role"], "signer_email": "deputy@example.com"},
        headers=s["oh"],
    )
    assert r.status_code == 409


def test_a_hold_point_recorded_before_increment_24_is_recorded_again(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    rebar = s["items"]["rebar"]["id"]
    _record(client, s, "rebar")
    with Session(engine) as db:
        db.execute(
            text(
                "UPDATE itp_items SET result_recorded_by = NULL, "
                "result_recorded_by_sub = NULL, result_recorded_at = NULL "
                "WHERE id = :id"
            ),
            {"id": rebar},
        )
        db.commit()
    r = sign_line(client, s["ch"], rebar, s["role"])
    assert r.status_code == 409 and "record it again" in r.json()["detail"]

    # Recording the same result again names the recorder; then it can go.
    line = client.put(
        f"{V1}/itp-items/{rebar}", json={"status": "pass"}, headers=s["oh"]
    ).json()
    assert line["result_recorded_by"] == OWNER["email"]
    r = sign_line(client, s["ch"], rebar, s["role"])
    assert r.status_code == 201, r.text


# ── In-app signing ──────────────────────────────────────────────────────────


def test_in_app_signing_checks_the_line_as_reviewed(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _record(client, s, "release", conditions="Clean the joint first")
    item = s["items"]["release"]["id"]
    url = f"{V1}/itp-items/{item}/signatures"
    seen = review_digest(client, s["ch"], item)

    r = client.post(url, json={"signoff_role_id": s["role"]}, headers=s["ch"])
    assert r.status_code == 422 and "review it" in r.json()["detail"]
    _record(client, s, "release", conditions="Clean the joint and re-wet it")
    r = client.post(
        url,
        json={"signoff_role_id": s["role"], "review_digest": seen},
        headers=s["ch"],
    )
    assert r.status_code == 409 and "changed after you opened it" in r.json()["detail"]
    assert _signature_count() == 0

    fresh = review_digest(client, s["ch"], item)
    r = client.post(
        url,
        json={"signoff_role_id": s["role"], "review_digest": fresh},
        headers=s["ch"],
    )
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        row = db.execute(
            text(
                "SELECT r.digest, r.content, r.method FROM itp_signatures s "
                "JOIN sign_reviews r ON r.id = s.review_id"
            )
        ).one()
    assert digest_of(row.content[0]) == fresh and row.method == "in_app"
    assert row.digest == digest_of(row.content)
    assert row.content[0]["conditions"] == "Clean the joint and re-wet it"


def test_two_in_app_signatures_at_once_give_one(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _ready_forms(client, s)
    item = s["items"]["forms"]["id"]
    digest = review_digest(client, s["ch"], item)
    barrier = threading.Barrier(3)

    def go(_: int) -> Any:
        barrier.wait()
        return client.post(
            f"{V1}/itp-items/{item}/signatures",
            json={"signoff_role_id": s["role"], "review_digest": digest},
            headers=s["ch"],
        )

    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(go, range(3)))
    assert sorted(r.status_code for r in replies) == [201, 409, 409]
    assert _signature_count() == 1
