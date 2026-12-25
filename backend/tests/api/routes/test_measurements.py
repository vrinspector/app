"""Increment 26 (owner decision B): measurements on ITP lines.

US numbers only (``1,250.5``; ``1,5`` and ``12,34`` refused with an example),
the entry kept as typed with its decimal places and unit, exact comparisons,
required readings, blocking limits (always on hold lines) and the written
exception, which the person who took the reading cannot approve. The same rule
on the line form, an offline replay, the ITP import and the pack.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session

from app.core import packs
from app.core.ai import ai
from app.core.config import settings
from app.core.db import engine
from app.models import ProjectItp
from tests.utils.auth0 import DEFAULT_EMAIL, FakeTenant
from tests.utils.claude import FakeClaude
from tests.utils.domain import OWNER, V1, VIEWER, create_project, headers, invite
from tests.utils.itp import apply_template, create_template, name_signer, sign_line

ACCEPTED = {"1,250.5": "1250.5", "1250.5": "1250.5"}
REFUSED = ("1,5", "12,34")
CHECKER = {"sub": "auth0|checker", "email": "checker@example.com", "name": "Chris"}

TEMPLATE: dict[str, Any] = {
    "title": "Pressure test",
    "signoffRoles": ["Contractor", "Owner's representative"],
    "pages": [
        {
            "name": "test",
            "title": "Test",
            "elements": [
                {
                    # Witness point with limits: a warning only.
                    "type": "text",
                    "inputType": "number",
                    "name": "temp",
                    "title": "Water temperature",
                    "classification": "W",
                    "unit": "°F",
                    "min": 40,
                },
                {
                    # The template makes this limit blocking and the reading
                    # required.
                    "type": "text",
                    "inputType": "number",
                    "name": "duration",
                    "title": "Hold duration",
                    "classification": "R",
                    "unit": "min",
                    "min": 120,
                    "valueRequired": True,
                    "limitBlocking": True,
                },
                {
                    "type": "comment",
                    "name": "gauge",
                    "title": "Gauge serial",
                    "classification": "R",
                    "valueRequired": True,
                },
                {
                    # A hold point with limits (last, so it locks nothing): out of
                    # range always blocks.
                    "type": "text",
                    "inputType": "number",
                    "name": "pressure",
                    "title": "Test pressure held",
                    "classification": "H",
                    "signoffRoles": ["Owner's representative"],
                    "unit": "psi",
                    "min": "1,200",
                    "max": 1300,
                },
            ],
        }
    ],
}


def _setup(client: TestClient, tenant: FakeTenant) -> dict[str, Any]:
    oh = headers(tenant, OWNER)
    project = create_project(client, oh)
    invite(client, oh, project["id"], DEFAULT_EMAIL, "inspector")
    invite(client, oh, project["id"], CHECKER["email"], "inspector")
    invite(client, oh, project["id"], VIEWER["email"], "viewer")
    template = create_template(client, oh, name="Pressure test", body=TEMPLATE)
    itp = apply_template(client, oh, project["id"], template["id"])
    return {
        "oh": oh,
        "ih": headers(tenant),
        "ch": headers(tenant, CHECKER),
        "vh": headers(tenant, VIEWER),
        "itp": itp,
        "items": {i["element_name"]: i for i in itp["items"]},
    }


def _put(
    client: TestClient,
    s: dict[str, Any],
    name: str,
    body: dict[str, Any],
    h: str = "ih",
) -> Any:
    return client.put(
        f"{V1}/itp-items/{s['items'][name]['id']}", json=body, headers=s[h]
    )


def _exception(
    client: TestClient, s: dict[str, Any], name: str, reason: str, h: str = "ch"
) -> Any:
    return client.put(
        f"{V1}/itp-items/{s['items'][name]['id']}/exception",
        json={"reason": reason},
        headers=s[h],
    )


def test_line_form_takes_us_numbers_only(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    for entry, value in ACCEPTED.items():
        r = _put(client, s, "temp", {"measured_value": entry})
        assert r.status_code == 200, r.text
        line = r.json()
        assert (line["measured_value"], line["measured_entry"]) == (value, entry)
        assert line["measured_unit"] == "°F" and line["measured_by"] == DEFAULT_EMAIL
        assert line["measured_at"] is not None
    for entry in REFUSED:
        r = _put(client, s, "temp", {"measured_value": entry})
        assert r.status_code == 422
        detail = r.json()["detail"]
        assert f"“{entry}”" in detail and "1,250.5" in detail and "1.5" in detail
    # Nothing was guessed: the last good reading is still on file.
    line = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["ih"]).json()
    temp = next(i for i in line["items"] if i["element_name"] == "temp")
    assert temp["measured_entry"] == "1250.5"


def test_decimal_places_and_the_entry_are_kept(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    r = _put(client, s, "temp", {"measured_value": "1.00"})
    assert (r.json()["measured_value"], r.json()["measured_entry"]) == ("1.00", "1.00")
    assert r.json()["out_of_tolerance"] is True  # 1.00 < 40, a warning only
    r = _put(client, s, "temp", {"measured_value": "40.0"})
    assert (
        r.json()["measured_value"] == "40.0" and r.json()["out_of_tolerance"] is False
    )
    # The same number written another way is a new entry, kept as typed.
    r = _put(client, s, "pressure", {"measured_value": "1,250.50"})
    assert r.json()["measured_entry"] == "1,250.50"
    assert r.json()["measured_value"] == "1250.50"
    r = _put(client, s, "pressure", {"measured_value": "1250.50"})
    assert r.json()["measured_entry"] == "1250.50"
    # Exact decimals at the boundary.
    for entry, outside in (("1,200", False), ("1199.999", True), ("1,300.00", False)):
        r = _put(client, s, "pressure", {"measured_value": entry})
        assert r.json()["out_of_tolerance"] is outside, entry
    r = _put(client, s, "pressure", {"measured_value": ""})
    line = r.json()
    assert line["measured_value"] is None and line["measured_entry"] is None
    assert line["measured_unit"] is None and line["measured_by"] is None


def test_a_warning_line_still_passes_out_of_range(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    r = _put(client, s, "temp", {"measured_value": "35", "status": "pass"})
    assert r.status_code == 200, r.text
    line = r.json()
    assert line["out_of_tolerance"] is True and line["limit_blocking"] is False
    assert line["reading_problem"] is None
    r = _exception(client, s, "temp", "Cold day")
    assert r.status_code == 409 and "warning only" in r.json()["detail"]


def test_required_readings(client: TestClient, tenant: FakeTenant) -> None:
    s = _setup(client, tenant)
    assert s["items"]["gauge"]["value_required"] is True
    assert "needs a reading" in s["items"]["gauge"]["reading_problem"]
    r = _put(client, s, "gauge", {"status": "pass"})
    assert r.status_code == 409 and "needs a reading" in r.json()["detail"]
    r = _put(client, s, "gauge", {"measured_value": "G-1041", "status": "pass"})
    assert r.status_code == 200 and r.json()["reading_problem"] is None
    # Clearing the reading of a passed line is refused, not silently allowed.
    r = _put(client, s, "gauge", {"measured_value": ""})
    assert r.status_code == 409
    # Fail and N/A need no reading.
    assert _put(client, s, "duration", {"status": "na"}).status_code == 200


def test_out_of_range_hold_line_cannot_pass_without_an_exception(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    pressure = s["items"]["pressure"]
    assert pressure["limit_blocking"] is True  # a hold line always blocks
    r = _put(client, s, "pressure", {"measured_value": "1,150", "status": "pass"})
    assert r.status_code == 409
    assert (
        "1,150 psi is outside the limit (required 1,200–1,300 psi)"
        in (r.json()["detail"])
    )
    # Nothing in the refused request was saved.
    line = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["ih"]).json()
    assert (
        next(i for i in line["items"] if i["id"] == pressure["id"])["measured_value"]
        is None
    )

    assert _put(client, s, "pressure", {"measured_value": "1,150"}).status_code == 200
    # Only an inspector or owner, and never the person who took the reading.
    assert _exception(client, s, "pressure", "x", h="vh").status_code == 403
    r = _exception(client, s, "pressure", "Gauge recalibrated", h="ih")
    assert r.status_code == 403 and "You took this reading" in r.json()["detail"]
    assert _exception(client, s, "pressure", "   ").status_code == 422
    r = _exception(client, s, "pressure", "Engineer accepts 1,150 psi for this run")
    assert r.status_code == 200, r.text
    line = r.json()
    assert (
        line["exception_current"] is True and line["exception_by"] == CHECKER["email"]
    )
    assert line["exception_reason"] == "Engineer accepts 1,150 psi for this run"
    assert line["exception_at"] and line["reading_problem"] is None
    assert _exception(client, s, "pressure", "again").status_code == 409

    r = _put(client, s, "pressure", {"status": "pass"})
    assert r.status_code == 200, r.text
    # A new out-of-range reading needs a new exception: refused while Pass.
    r = _put(client, s, "pressure", {"measured_value": "1,100"})
    assert r.status_code == 409 and "written exception" in r.json()["detail"]
    # A reading back in range voids the old exception and still passes.
    r = _put(client, s, "pressure", {"measured_value": "1,250"})
    assert r.status_code == 200 and r.json()["exception_at"] is None
    assert r.json()["status"] == "pass"


def test_template_blocking_limit_on_an_ordinary_line(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    r = _put(client, s, "duration", {"measured_value": "90", "status": "pass"})
    assert r.status_code == 409 and "outside the limit" in r.json()["detail"]
    assert (
        _put(
            client, s, "duration", {"measured_value": "90", "status": "fail"}
        ).status_code
        == 200
    )
    r = _exception(client, s, "duration", "Approved by EOR, RFI 12")
    assert r.status_code == 200
    assert _put(client, s, "duration", {"status": "pass"}).status_code == 200


def test_exception_needs_a_known_reader_and_an_out_of_range_reading(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    _put(client, s, "pressure", {"measured_value": "1,250"})
    r = _exception(client, s, "pressure", "x")
    assert r.status_code == 409 and "within the limit" in r.json()["detail"]
    _put(client, s, "pressure", {"measured_value": "1,000"})
    # A reading entered before increment 26 has no known reader.
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE itp_items SET measured_by = NULL, measured_by_sub = NULL "
                "WHERE id = :id"
            ),
            {"id": s["items"]["pressure"]["id"]},
        )
    r = _exception(client, s, "pressure", "x")
    assert r.status_code == 409 and "enter it again" in r.json()["detail"]


def test_hold_point_is_not_released_on_an_out_of_range_reading(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    pressure = s["items"]["pressure"]
    role = pressure["required_roles"][0]
    name_signer(client, s["oh"], role["id"], OWNER["email"])
    _put(client, s, "pressure", {"measured_value": "1,250", "status": "pass"})
    # The reading is changed out of range behind the API's back (an old row).
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE itp_items SET measured_value = '1100' WHERE id = :id"),
            {"id": pressure["id"]},
        )
    r = sign_line(client, s["oh"], pressure["id"], role["id"])
    assert r.status_code == 409 and "outside the limit" in r.json()["detail"]
    # A signing link waits for the exception too.
    r = client.post(f"{V1}/itps/{s['itp']['id']}/sign-links", json={}, headers=s["ih"])
    assert r.json()["links"] == []
    assert r.json()["skipped"] == ["Owner's representative: nothing ready to sign yet"]
    itp = client.get(f"{V1}/itps/{s['itp']['id']}", headers=s["ih"]).json()
    assert any("out-of-range reading" in b for b in itp["completion_blockers"])


def test_hold_point_released_with_an_exception_and_snapshot_keeps_it(
    client: TestClient, tenant: FakeTenant
) -> None:
    s = _setup(client, tenant)
    pressure = s["items"]["pressure"]
    role = pressure["required_roles"][0]
    name_signer(client, s["oh"], role["id"], OWNER["email"])
    _put(client, s, "pressure", {"measured_value": "1,150.0"})
    _exception(client, s, "pressure", "EOR accepts")
    assert _put(client, s, "pressure", {"status": "pass"}).status_code == 200
    r = sign_line(client, s["oh"], pressure["id"], role["id"])
    assert r.status_code == 201, r.text

    with Session(engine) as db:
        itp = db.get(ProjectItp, s["itp"]["id"])
        assert itp is not None
        target = packs.itp_target(db, itp)
        content = packs.pack_content(db, target.project, target.itps, None)
        html = packs.render_html(
            content,
            version=1,
            generated_by=OWNER["email"],
            generated_at=datetime.now(UTC),
        )
        snapshot = db.execute(
            text(
                "SELECT r.content FROM sign_reviews r JOIN itp_signatures s "
                "ON s.review_id = r.id WHERE s.itp_item_id = :id"
            ),
            {"id": pressure["id"]},
        ).one()[0]
    # The pack prints the reading as typed with its unit, the limit, who took
    # it and the exception (who, when, why).
    assert "1,150.0 psi" in html and "out of tolerance" in html
    assert "Required 1,200–1,300 psi · reading by" in html
    assert f"approved by {CHECKER['email']}" in html and "EOR accepts" in html
    line = snapshot[0]
    assert line["measured_entry"] == "1,150.0" and line["measured_value"] == "1150.0"
    assert line["exception"]["reason"] == "EOR accepts"
    assert line["exception"]["by"] == CHECKER["email"]


def test_offline_replay_obeys_the_same_rule(
    client: TestClient, tenant: FakeTenant
) -> None:
    """A queued change replays as the same PUT; a refused one keeps its reason."""
    s = _setup(client, tenant)
    for entry in REFUSED:
        r = _put(client, s, "temp", {"measured_value": entry, "notes": "offline"})
        assert r.status_code == 422 and "not guessed" in r.json()["detail"]
    for entry, value in ACCEPTED.items():
        r = _put(client, s, "temp", {"measured_value": entry, "status": "pass"})
        assert r.status_code == 200 and r.json()["measured_value"] == value
    r = _put(client, s, "pressure", {"measured_value": "1,000", "status": "pass"})
    assert r.status_code == 409 and "written exception" in r.json()["detail"]
    # A replayed copy of a reading already on file is no change.
    before = _put(client, s, "temp", {"measured_value": "1250.5"}).json()
    again = _put(client, s, "temp", {"measured_value": "1250.5"}).json()
    assert again["measured_at"] == before["measured_at"]


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = FakeClaude()
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "test-key-not-real")
    ai.use_transport(fake.transport)
    yield fake
    ai.use_transport(None)


def test_itp_import_uses_the_same_rule(
    client: TestClient, tenant: FakeTenant, claude: FakeClaude
) -> None:
    h = headers(tenant)
    assert claude.itp_answer is not None
    slump = claude.itp_answer["sections"][1]["lines"][0]
    slump.update({"min_value": "1,5", "max_value": "5"})
    r = client.post(
        f"{V1}/ai/itp-import",
        files=[("files", ("itp.csv", b"Line,Check\n1,Slump\n", "text/csv"))],
        headers=h,
    )
    assert r.status_code == 201, r.text
    suggestion = r.json()
    draft = suggestion["draft"]
    line = draft["sections"][1]["lines"][0]
    # The AI's "1,5" is cleared and listed, never guessed; "5" is kept.
    assert line["min_value"] is None and line["max_value"] == "5"
    assert any("“1,5”" in note for note in draft["notes"])
    url = f"{V1}/ai/itp-import/{suggestion['id']}/save"
    for entry in REFUSED:
        line["min_value"] = entry
        r = client.post(url, json={"name": "Concrete", "draft": draft}, headers=h)
        assert r.status_code == 422 and "not guessed" in r.json()["detail"]
    line["min_value"] = "1,250.5"
    line["max_value"] = "1,300"
    r = client.post(url, json={"name": "Concrete", "draft": draft}, headers=h)
    assert r.status_code == 201, r.text
    slump_q = r.json()["body"]["pages"][1]["elements"][0]
    assert (slump_q["min"], slump_q["max"]) == ("1,250.5", "1,300")
