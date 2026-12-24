"""What a signer reviewed, and whether it is still true (increment 24).

A signature must cover exactly what the signer looked at. When a signing link
is opened the server writes a **review** (``sign_reviews``): the ready lines
for the link's role as the page shows them — criteria, result, measured value,
conditions, notes, who recorded the result, roles, linked drawing revisions
and the SHA-256 of every verified photo — and the digest of that content. The
page sends the review's id and digest back with the signature. Inside the
signing transaction (with the lines locked) the server rebuilds the content
from the database; only if it is identical is anything signed. Otherwise
nothing is signed and the signer is told, line by line, what changed.

In-app signing uses the same snapshot for one line (``review_digest`` on the
line, sent back with the signature).
"""

from __future__ import annotations

from typing import Any

from sqlmodel import Session, col, select

from app.api.itp_state import digest_of, line_snapshot
from app.core.signing import RoleLine
from app.models import ItpItem, ProjectItp, SignReview

FIELD_NAMES = {
    "status": "result",
    "result_label": "result",
    "measured_value": "measured value",
    "measured_entry": "measured value",
    "measured_unit": "unit",
    "measured_by": "who took the reading",
    "value_required": "reading rule",
    "limit_blocking": "reading rule",
    "exception": "written exception",
    "value_unit": "unit",
    "value_min": "limits",
    "value_max": "limits",
    "conditions": "conditions",
    "notes": "notes",
    "requirement": "wording",
    "section": "section",
    "classification": "classification",
    "acceptance_criteria": "acceptance criteria",
    "reference_doc": "reference document",
    "recorded_by": "who recorded the result",
    "roles": "sign-off roles",
    "drawings": "linked drawing",
    "evidence": "photo evidence",
    "doc_number": "document number",
    "itp_title": "document title",
    "number": "line number",
}


def review_content(ready: list[RoleLine]) -> list[dict[str, Any]]:
    """The review snapshot of these (ready) lines, in document order."""
    out: list[dict[str, Any]] = []
    for rl in ready:
        out.append(
            {
                "doc_number": rl.state.doc_number,
                "itp_title": rl.state.itp.title,
                "number": rl.state.items.index(rl.line) + 1,
                **line_snapshot(rl.line),
            }
        )
    return out


def _label(entry: dict[str, Any]) -> str:
    doc = entry.get("doc_number") or entry.get("itp_title") or ""
    text = str(entry.get("requirement") or "")
    if len(text) > 60:
        text = text[:57].rstrip() + "…"
    where = (
        f"{doc} line {entry.get('number')}" if doc else f"Line {entry.get('number')}"
    )
    return f"{where} “{text}”"


def describe_changes(
    before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> list[str]:
    """What is different between two review snapshots, in plain words."""
    old = {e["item_id"]: e for e in before}
    new = {e["item_id"]: e for e in after}
    changes: list[str] = []
    for item_id, entry in old.items():
        if item_id not in new:
            changes.append(f"{_label(entry)} is no longer ready to sign.")
            continue
        fields: list[str] = []
        for key in entry.keys() | new[item_id].keys():
            if entry.get(key) != new[item_id].get(key):
                name = FIELD_NAMES.get(key, "details")
                if name not in fields:
                    fields.append(name)
        if fields:
            changes.append(f"{_label(entry)}: the {', '.join(sorted(fields))} changed.")
    for item_id, entry in new.items():
        if item_id not in old:
            changes.append(f"{_label(entry)} is now ready to sign as well.")
    return changes or ["The lines ready for you changed."]


def lock_lines(db: Session, itps: list[ProjectItp]) -> None:
    """Lock every line of these ITPs until the transaction ends.

    Recording a result locks its line too, and adding a photo or a signature
    to a line waits for this lock (the foreign key), so nothing a signer
    reviewed can change between the check and the commit. Locked in id order
    so two signers never deadlock.
    """
    itp_ids = [itp.id for itp in itps if itp.id is not None]
    if not itp_ids:
        return
    db.exec(
        select(ItpItem.id)
        .where(col(ItpItem.project_itp_id).in_(itp_ids))
        .order_by(col(ItpItem.id))
        .with_for_update()
    ).all()


def save_review(
    db: Session,
    *,
    project_id: int,
    role_id: int | None,
    role_name: str,
    method: str,
    content: list[dict[str, Any]],
    reviewed_by: str | None,
    token_id: int | None = None,
) -> SignReview:
    """Write a review (not committed). Reuses a link's last one if identical."""
    digest = digest_of(content)
    if token_id is not None:
        last = db.exec(
            select(SignReview)
            .where(SignReview.external_token_id == token_id)
            .order_by(col(SignReview.id).desc())
        ).first()
        if last is not None and last.digest == digest:
            return last
    review = SignReview(
        project_id=project_id,
        external_token_id=token_id,
        signoff_role_id=role_id,
        role_name=role_name,
        method=method,
        content=content,
        digest=digest,
        line_count=len(content),
        reviewed_by=reviewed_by,
    )
    db.add(review)
    db.flush()
    return review
