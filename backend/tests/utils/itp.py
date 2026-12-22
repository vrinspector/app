"""Shared ITP fixtures: a realistic master template and helpers to apply it."""

from typing import Any

from fastapi.testclient import TestClient

from tests.utils.domain import V1

CONCRETE_POUR: dict[str, Any] = {
    "title": "Concrete pour",
    "signoffRoles": [
        {"name": "Site engineer", "party": "contractor"},
        {"name": "Client engineer", "party": "client"},
    ],
    "pages": [
        {
            "name": "pre-pour",
            "title": "Pre-pour",
            "elements": [
                {
                    "type": "radiogroup",
                    "name": "formwork",
                    "title": "Formwork checked against drawings",
                    "choices": ["pass", "fail", "na"],
                    "classification": "surveillance",
                },
                {
                    "type": "radiogroup",
                    "name": "rebar",
                    "title": "Reinforcement inspected before pour",
                    "choices": ["pass", "fail", "na"],
                    "classification": "hold",
                    "signoffRoles": ["Client engineer", "Site engineer"],
                },
                {
                    "type": "panel",
                    "name": "reo",
                    "title": "Reinforcement",
                    "elements": [
                        {
                            "type": "text",
                            "name": "cover",
                            "title": "Cover to reinforcement (mm)",
                            "classification": "record",
                        }
                    ],
                },
            ],
        },
        {
            "name": "pour",
            "title": "Pour",
            "elements": [
                {"type": "html", "name": "note", "html": "<p>Slump at truck</p>"},
                {
                    "type": "radiogroup",
                    "name": "pour",
                    "title": "Pour witnessed",
                    "classification": "witness",
                    "signoffRoles": ["Client engineer"],
                },
                {
                    "type": "text",
                    "name": "cylinders",
                    "title": "Test cylinders taken",
                    "classification": "record",
                },
            ],
        },
    ],
}


def create_template(
    client: TestClient, h: dict[str, str], **overrides: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Concrete pour",
        "description": "Slab pour, AS 3600",
        "status": "published",
        "body": CONCRETE_POUR,
    }
    body.update(overrides)
    r = client.post(f"{V1}/itp-templates", json=body, headers=h)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def apply_template(
    client: TestClient,
    h: dict[str, str],
    project_id: int,
    template_id: int,
    **overrides: Any,
) -> dict[str, Any]:
    r = client.post(
        f"{V1}/projects/{project_id}/itps",
        json={"template_id": template_id, **overrides},
        headers=h,
    )
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def create_area(
    client: TestClient, h: dict[str, str], project_id: int, name: str, **extra: Any
) -> dict[str, Any]:
    r = client.post(
        f"{V1}/projects/{project_id}/areas",
        json={"name": name, **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def review_digest(client: TestClient, h: dict[str, str], item_id: int) -> str:
    """The line's ``review_digest`` as ``h`` sees it now (increment 24)."""
    from sqlmodel import Session

    from app.core.db import engine
    from app.models import ItpItem

    with Session(engine) as db:
        item = db.get(ItpItem, item_id)
        assert item is not None
        itp_id = item.project_itp_id
    itp = client.get(f"{V1}/itps/{itp_id}", headers=h).json()
    line = next(i for i in itp["items"] if i["id"] == item_id)
    return str(line["review_digest"])


def sign_line(
    client: TestClient,
    h: dict[str, str],
    item_id: int,
    role_id: int,
    **extra: Any,
) -> Any:
    """Sign a line in the app, after reviewing it as it is now."""
    return client.post(
        f"{V1}/itp-items/{item_id}/signatures",
        json={
            "signoff_role_id": role_id,
            "review_digest": review_digest(client, h, item_id),
            **extra,
        },
        headers=h,
    )


def name_signer(
    client: TestClient, oh: dict[str, str], role_id: int, email: str
) -> None:
    """Put a signer's email on a role (a hold point needs one, decision A)."""
    r = client.put(
        f"{V1}/signoff-roles/{role_id}", json={"signer_email": email}, headers=oh
    )
    assert r.status_code == 200, r.text
