"""Increment 22: one account, one membership.

The project list, object access, in-app signing and the offline sync rules
must give the same answer about who is a member.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.api import authz
from app.core.auth import AuthUser
from app.core.db import engine
from app.models import ProjectMember
from tests.utils.auth0 import DEFAULT_EMAIL, DEFAULT_SUB, FakeTenant
from tests.utils.domain import (
    OWNER,
    V1,
    VIEWER,
    create_finding,
    create_inspection,
    create_project,
    headers,
    invite,
    upload_drawing,
    upload_photo,
)
from tests.utils.itp import apply_template, create_template, review_digest

IMPOSTOR = {
    "sub": "google-oauth2|someone-else",
    "email": DEFAULT_EMAIL,
    "name": "Same Address",
}
SYNC_CONFIG = Path(__file__).resolve().parents[4] / "powersync" / "sync-config.yaml"


def _synced_projects(sub: str) -> list[int]:
    """The projects the sync rules would send to ``sub``: their own query."""
    config = yaml.safe_load(SYNC_CONFIG.read_text(encoding="utf8"))
    query = config["with"]["my_projects"].replace("auth.user_id()", ":sub")
    with engine.connect() as conn:
        return sorted(conn.execute(text(query), {"sub": sub}).scalars().all())


def _listed_projects(client: TestClient, h: dict[str, str]) -> list[int]:
    return sorted(p["id"] for p in client.get(f"{V1}/projects", headers=h).json())


def _subs(project_id: int) -> list[str | None]:
    with Session(engine) as db:
        return list(
            db.exec(
                select(ProjectMember.user_sub)
                .where(ProjectMember.project_id == project_id)
                .order_by(col(ProjectMember.id))
            ).all()
        )


def _add_member(project_id: int, email: str, **values: Any) -> int:
    with Session(engine) as db:
        member = ProjectMember(project_id=project_id, user_email=email, **values)
        db.add(member)
        db.commit()
        assert member.id is not None
        return member.id


def _project_urls(client: TestClient, h: dict[str, str], pid: int) -> list[str]:
    """One object of every kind, as URLs a member can read."""
    inspection = create_inspection(client, h, pid)
    finding = create_finding(client, h, inspection["id"])
    upload_photo(client, h, inspection["id"])
    drawing = upload_drawing(client, h, pid)
    itp = apply_template(client, h, pid, create_template(client, h)["id"])
    return [
        f"{V1}/projects/{pid}",
        f"{V1}/projects/{pid}/members",
        f"{V1}/inspections/{inspection['id']}",
        f"{V1}/findings?inspection_id={inspection['id']}",
        f"{V1}/findings/{finding['id']}",
        f"{V1}/photos?inspection_id={inspection['id']}",
        f"{V1}/drawings/{drawing['id']}",
        f"{V1}/drawings/{drawing['id']}/pins",
        f"{V1}/itps/{itp['id']}",
    ]


def _assert_no_access(
    client: TestClient, h: dict[str, str], sub: str, urls: list[str]
) -> None:
    assert _listed_projects(client, h) == []
    dashboard = client.get(f"{V1}/dashboard", headers=h).json()
    assert dashboard["summary"]["total_projects"] == 0
    for url in urls:
        assert client.get(url, headers=h).status_code == 404, url
    assert _synced_projects(sub) == []


def test_same_email_with_another_account_gets_nothing(
    client: TestClient, tenant: FakeTenant
) -> None:
    owner_h = headers(tenant, OWNER)
    pid = create_project(client, owner_h)["id"]
    urls = _project_urls(client, owner_h, pid)
    invite(client, owner_h, pid, DEFAULT_EMAIL)
    for url in urls:
        assert client.get(url, headers=headers(tenant)).status_code == 200, url
    assert _synced_projects(DEFAULT_SUB) == [pid]

    _assert_no_access(client, headers(tenant, IMPOSTOR), IMPOSTOR["sub"], urls)
    assert _subs(pid) == [OWNER["sub"], DEFAULT_SUB]


def test_unverified_email_gets_nothing_until_it_is_verified(
    client: TestClient, tenant: FakeTenant
) -> None:
    owner_h = headers(tenant, OWNER)
    pid = create_project(client, owner_h)["id"]
    urls = _project_urls(client, owner_h, pid)
    invite(client, owner_h, pid, DEFAULT_EMAIL)

    for flag in (False, None):  # said to be unverified, and not said at all
        h = tenant.auth_headers(email_verified=flag)
        me = client.get(f"{V1}/users/me", headers=h).json()
        assert me["email"] == DEFAULT_EMAIL and me["email_verified"] is False
        _assert_no_access(client, h, DEFAULT_SUB, urls)
    assert _subs(pid) == [OWNER["sub"], None]

    assert _listed_projects(client, tenant.auth_headers()) == [pid]
    # Once linked the account is enough: the email no longer decides.
    assert _listed_projects(client, tenant.auth_headers(email_verified=False)) == [pid]


def test_first_request_after_sign_in_links_every_invitation(
    client: TestClient, tenant: FakeTenant
) -> None:
    """The offline sync matches on ``sub`` only, so it must not lag behind."""
    owner_h = headers(tenant, OWNER)
    ids = sorted(create_project(client, owner_h, name=n)["id"] for n in ("A", "B"))
    for pid in ids:
        invite(client, owner_h, pid, DEFAULT_EMAIL)
    assert _synced_projects(DEFAULT_SUB) == []

    assert client.get(f"{V1}/users/me", headers=headers(tenant)).status_code == 200
    assert _synced_projects(DEFAULT_SUB) == ids
    assert _listed_projects(client, headers(tenant)) == ids


def test_two_accounts_claiming_at_once_give_one_winner(
    client: TestClient, tenant: FakeTenant
) -> None:
    owner_h = headers(tenant, OWNER)
    contenders = [f"auth0|contender-{n}" for n in range(6)]
    for round_ in range(5):
        pid = create_project(client, owner_h)["id"]
        email = f"shared{round_}@example.com"
        invite(client, owner_h, pid, email)
        # A second row for the address (other capitals) must not let a second
        # account in either.
        _add_member(pid, email.upper(), role="viewer")
        barrier = Barrier(len(contenders))

        def claim(
            sub: str, pid: int = pid, email: str = email, gate: Barrier = barrier
        ) -> bool:
            user = AuthUser(sub=sub, email=email, email_verified=True)
            with Session(engine) as db:
                gate.wait(timeout=10)
                member = authz.find_membership(db, pid, user)
                assert member is None or member.user_sub == sub
                return member is not None

        with ThreadPoolExecutor(len(contenders)) as pool:
            won = list(pool.map(claim, contenders))
        assert won.count(True) == 1
        winner = contenders[won.index(True)]
        assert _subs(pid) == [OWNER["sub"], winner, None]


def test_roles_differ_per_project(client: TestClient, tenant: FakeTenant) -> None:
    owner_h, h = headers(tenant, OWNER), headers(tenant)
    reads = create_project(client, owner_h, name="Reads")["id"]
    writes = create_project(client, owner_h, name="Writes")["id"]
    owns = create_project(client, h, name="Owns")["id"]
    invite(client, owner_h, reads, DEFAULT_EMAIL, "viewer")
    invite(client, owner_h, writes, DEFAULT_EMAIL, "inspector")

    def statuses(pid: int) -> tuple[int, int]:
        body = {"project_id": pid, "title": "Walk", "inspection_type": "civil"}
        created = client.post(f"{V1}/inspections", json=body, headers=h)
        renamed = client.put(f"{V1}/projects/{pid}", json={"name": "New"}, headers=h)
        return created.status_code, renamed.status_code

    assert statuses(reads) == (403, 403)
    assert statuses(writes) == (201, 403)
    assert statuses(owns) == (201, 200)


def test_removed_member_loses_access(client: TestClient, tenant: FakeTenant) -> None:
    owner_h = headers(tenant, OWNER)
    pid = create_project(client, owner_h)["id"]
    urls = _project_urls(client, owner_h, pid)
    member = invite(client, owner_h, pid, DEFAULT_EMAIL)
    assert _listed_projects(client, headers(tenant)) == [pid]

    r = client.delete(f"{V1}/projects/{pid}/members/{member['id']}", headers=owner_h)
    assert r.status_code == 204
    _assert_no_access(client, headers(tenant), DEFAULT_SUB, urls)

    # A fresh invitation is claimed afresh, by whoever proves the address.
    invite(client, owner_h, pid, DEFAULT_EMAIL, "viewer")
    assert _listed_projects(client, headers(tenant, IMPOSTOR)) == [pid]
    assert _listed_projects(client, headers(tenant)) == []


def test_duplicates_are_reported_not_merged(
    client: TestClient, tenant: FakeTenant, caplog: pytest.LogCaptureFixture
) -> None:
    owner_h = headers(tenant, OWNER)
    pid = create_project(client, owner_h)["id"]
    first = _add_member(pid, DEFAULT_EMAIL.upper(), role="viewer")
    second = _add_member(pid, DEFAULT_EMAIL, role="inspector")

    with caplog.at_level(logging.WARNING, logger="app.api.authz"):
        assert _listed_projects(client, headers(tenant)) == [pid]
    assert f"Membership {second} of project {pid} was not linked" in caplog.text
    assert DEFAULT_EMAIL not in caplog.text

    rows = client.get(f"{V1}/projects/{pid}/members", headers=owner_h).json()
    assert [(m["id"], m["role"], m["user_sub"], m["duplicate"]) for m in rows] == [
        (rows[0]["id"], "owner", OWNER["sub"], False),
        (first, "viewer", DEFAULT_SUB, True),
        (second, "inspector", None, True),
    ]
    # The older row decides, every time: no role is gained from the other one.
    r = client.post(
        f"{V1}/inspections",
        json={"project_id": pid, "title": "Walk", "inspection_type": "civil"},
        headers=headers(tenant),
    )
    assert r.status_code == 403

    # The same address in other capitals cannot be invited a second time.
    r = client.post(
        f"{V1}/projects/{pid}/members",
        json={"email": DEFAULT_EMAIL, "role": "viewer"},
        headers=owner_h,
    )
    assert r.status_code == 409


def test_database_refuses_a_second_membership_of_one_account(
    client: TestClient, tenant: FakeTenant
) -> None:
    pid = create_project(client, headers(tenant, OWNER))["id"]
    with pytest.raises(IntegrityError):
        _add_member(pid, "other@example.com", user_sub=OWNER["sub"])


def test_claim_losing_to_the_database_rule_is_refused(
    client: TestClient, tenant: FakeTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unique index decides if a parallel request got there first."""
    pid = create_project(client, headers(tenant, OWNER))["id"]
    member_id = _add_member(pid, DEFAULT_EMAIL)

    class Refusing:
        def begin(self) -> Any:
            raise IntegrityError("UPDATE", {}, Exception("duplicate key"))

    user = AuthUser(sub=DEFAULT_SUB, email=DEFAULT_EMAIL, email_verified=True)
    with Session(engine) as db:
        monkeypatch.setattr(authz, "engine", Refusing())
        assert authz._claim(member_id, user) is False
        assert authz.find_membership(db, pid, user) is None


def test_in_app_signing_needs_the_named_verified_account(
    client: TestClient, tenant: FakeTenant
) -> None:
    owner_h = headers(tenant, OWNER)
    pid = create_project(client, owner_h)["id"]
    invite(client, owner_h, pid, DEFAULT_EMAIL, "viewer")
    invite(client, owner_h, pid, VIEWER["email"], "viewer")
    itp = apply_template(client, owner_h, pid, create_template(client, owner_h)["id"])
    item = next(i for i in itp["items"] if i["element_name"] == "rebar")
    roles = client.get(f"{V1}/projects/{pid}/signoff-roles", headers=owner_h).json()
    role = next(r for r in roles if r["role_name"] == "Client engineer")
    r = client.put(
        f"{V1}/signoff-roles/{role['id']}",
        json={"signer_email": DEFAULT_EMAIL},
        headers=owner_h,
    )
    assert r.status_code == 200
    r = client.put(
        f"{V1}/itp-items/{item['id']}", json={"status": "pass"}, headers=owner_h
    )
    assert r.status_code == 200, r.text
    # Both accounts link their own membership.
    assert _listed_projects(client, headers(tenant)) == [pid]
    assert _listed_projects(client, headers(tenant, VIEWER)) == [pid]

    digest = review_digest(client, owner_h, item["id"])

    def sign(h: dict[str, str]) -> Any:
        return client.post(
            f"{V1}/itp-items/{item['id']}/signatures",
            json={"signoff_role_id": role["id"], "review_digest": digest},
            headers=h,
        )

    # Another account with the same address is not a member at all.
    assert sign(headers(tenant, IMPOSTOR)).status_code == 404
    # A member whose account now shows the signer's address is not the signer.
    renamed = headers(tenant, {**VIEWER, "email": DEFAULT_EMAIL})
    r = sign(renamed)
    assert r.status_code == 403 and DEFAULT_EMAIL in r.json()["detail"]
    # The signer, before and after their address is verified.
    r = sign(tenant.auth_headers(email_verified=False))
    assert r.status_code == 403 and "not verified" in r.json()["detail"]
    assert sign(headers(tenant)).status_code == 201
