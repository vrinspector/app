"""Findings (Block 2) and the defect repair workflow (Block 8A), ported to SQLModel.

Legacy contract (deployed SPA, July 2026):

    GET   /findings?inspection_id=N   → list
    POST  /findings                   → 201 finding
    GET   /findings/{id}              → finding
    PUT   /findings/{id}              → finding
    DELETE /findings/{id}             → 204
    PATCH /findings/{id}/status       → finding   body {status}
    PATCH /findings/{id}/resolve      → finding   body {resolution_notes}

Status vocabulary: ``open`` → ``in-progress`` → ``resolved`` (and back via
``status``). Resolving records who/when; leaving ``resolved`` clears them.
All writes are refused with 409 while the inspection is signed off (Block 8B).

Increment 15 (Block 10B / 10A) adds two optional create fields:
``discipline`` (the drawing discipline vocabulary; also editable) and
``ai_suggestion_id`` — the AI draft the inspector reviewed before saving. The
finding is always created from what was submitted; the draft is then marked
``confirmed`` (``edited`` when any field differs from the proposal). A draft
backs at most one finding (409 on a second use) and must be from the same
inspection (404 otherwise).

Increment 29 (``app/api/operations.py``): ``POST`` takes an optional
``Idempotency-Key``; a retry with the same key and content returns the first
finding instead of making a second one.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlmodel import Session, col, select

from app.api import conflicts, operations
from app.api.authz import (
    WRITE_ROLES,
    current_email,
    get_authorized_finding,
    get_authorized_inspection,
)
from app.api.conflicts import ChangedAtHeader, IfMatchHeader
from app.api.deps import CurrentUser, SessionDep
from app.api.operations import OperationIdHeader
from app.api.records import ensure_inspection_open
from app.api.routes.ai import (
    claim_suggestion,
    finding_differs,
    finding_draft,
    mark_confirmed,
)
from app.core.auth import AuthUser
from app.models import (
    Finding,
    FindingCreate,
    FindingPublic,
    FindingResolve,
    FindingStatusUpdate,
    FindingUpdate,
    Inspection,
)

router = APIRouter(prefix="/findings", tags=["findings"])


@router.get("", response_model=list[FindingPublic])
def list_findings(
    session: SessionDep,
    current_user: CurrentUser,
    inspection_id: int = Query(...),
) -> Any:
    get_authorized_inspection(session, inspection_id, current_user)
    stmt = (
        select(Finding)
        .where(Finding.inspection_id == inspection_id)
        .order_by(col(Finding.created_at).desc(), col(Finding.id).desc())
    )
    return list(session.exec(stmt).all())


@router.post("", response_model=FindingPublic, status_code=status.HTTP_201_CREATED)
def create_finding(
    payload: FindingCreate,
    session: SessionDep,
    current_user: CurrentUser,
    response: Response,
    idempotency_key: OperationIdHeader = None,
) -> Any:
    op = operations.begin(
        current_user, idempotency_key, "finding", payload.model_dump(mode="json")
    )
    if op is not None and (first := op.previous(session)) is not None:
        return _replay(session, first, current_user, response)
    inspection = get_authorized_inspection(
        session, payload.inspection_id, current_user, roles=WRITE_ROLES
    )
    ensure_inspection_open(inspection, session)
    suggestion = None
    if payload.ai_suggestion_id is not None:
        suggestion = claim_suggestion(
            session,
            payload.ai_suggestion_id,
            inspection_id=payload.inspection_id,
            kinds=("voice", "photo"),
        )
        already = session.exec(
            select(Finding.id).where(Finding.ai_suggestion_id == suggestion.id)
        ).first()
        if already is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A finding was already saved from this AI draft",
            )
    finding = Finding(
        inspection_id=payload.inspection_id,
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        location_ref=payload.location_ref,
        status=payload.status,
        discipline=payload.discipline,
        ai_suggestion_id=payload.ai_suggestion_id,
    )
    if payload.status == "resolved":
        _mark_resolved(finding, current_user_email=current_email(current_user))
    if suggestion is not None:
        mark_confirmed(
            suggestion,
            user=current_user,
            edited=finding_differs(
                finding_draft(suggestion), payload.model_dump(exclude_unset=False)
            ),
        )
        session.add(suggestion)
    session.add(finding)
    if (first := operations.save(session, op, finding)) is not None:
        return _replay(session, first, current_user, response)
    session.refresh(finding)
    return finding


def _replay(
    session: Session, finding_id: int, user: AuthUser, response: Response
) -> Finding:
    """The finding an earlier try of this create made (increment 29)."""
    if session.get(Finding, finding_id) is None:
        raise operations.result_gone()
    operations.mark_replayed(response)
    finding, _ = get_authorized_finding(session, finding_id, user)
    return finding


@router.get("/{finding_id}", response_model=FindingPublic)
def read_finding(
    finding_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    finding, _ = get_authorized_finding(session, finding_id, current_user)
    return finding


def _target(finding: Finding, inspection: Inspection) -> conflicts.Target:
    return conflicts.Target(
        table="findings",
        row=finding,
        project_id=inspection.project_id,
        label=f"Finding “{finding.title}”",
    )


def _offline_gate(
    session: Session,
    finding: Finding,
    inspection: Inspection,
    values: dict[str, Any],
    user: AuthUser,
    if_match: str | None,
    changed_at: str | None,
) -> tuple[Finding, bool]:
    """Increment 30: lock the finding and decide whether this edit applies.

    ``(finding, False)``: it already says this; answer it as it is.
    """
    edit = conflicts.offline_edit(if_match, changed_at)
    finding = conflicts.lock_row(session, finding)
    target = _target(finding, inspection)
    apply = conflicts.guarded(
        session,
        target,
        values,
        edit,
        user,
        lambda: ensure_inspection_open(inspection, session),
    ) and conflicts.check(session, target, values, edit, user)
    return finding, apply


@router.put("/{finding_id}", response_model=FindingPublic)
def update_finding(
    finding_id: int,
    payload: FindingUpdate,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> Any:
    finding, inspection = get_authorized_finding(
        session, finding_id, current_user, roles=WRITE_ROLES
    )
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update"
        )
    finding, apply = _offline_gate(
        session, finding, inspection, updates, current_user, if_match, changed_at
    )
    if not apply:
        return finding
    finding.sqlmodel_update(updates)
    conflicts.stamp(finding, current_user)
    session.add(finding)
    session.commit()
    session.refresh(finding)
    return finding


@router.delete("/{finding_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_finding(
    finding_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> None:
    finding, inspection = get_authorized_finding(
        session, finding_id, current_user, roles=WRITE_ROLES
    )
    edit = conflicts.offline_edit(if_match, changed_at)
    finding = conflicts.lock_row(session, finding)
    target = _target(finding, inspection)
    conflicts.guarded(
        session,
        target,
        None,
        edit,
        current_user,
        lambda: ensure_inspection_open(inspection, session),
    )
    conflicts.check_delete(session, target, edit, current_user)
    session.delete(finding)  # pins referencing it go to finding_id = NULL
    session.commit()


def _mark_resolved(
    finding: Finding, *, current_user_email: str, notes: str | None = None
) -> None:
    finding.status = "resolved"
    finding.resolved_by = current_user_email
    finding.resolved_at = datetime.now(UTC)
    if notes is not None:
        finding.resolution_notes = notes


def _clear_resolution(finding: Finding) -> None:
    finding.resolved_by = None
    finding.resolved_at = None


@router.patch("/{finding_id}/status", response_model=FindingPublic)
def set_finding_status(
    finding_id: int,
    payload: FindingStatusUpdate,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> Any:
    """Block 8A: move a finding between open / in-progress / resolved."""
    finding, inspection = get_authorized_finding(
        session, finding_id, current_user, roles=WRITE_ROLES
    )
    finding, apply = _offline_gate(
        session,
        finding,
        inspection,
        {"status": payload.status},
        current_user,
        if_match,
        changed_at,
    )
    if not apply:
        return finding
    if payload.status == "resolved":
        _mark_resolved(finding, current_user_email=current_email(current_user))
    else:
        finding.status = payload.status
        _clear_resolution(finding)
    conflicts.stamp(finding, current_user)
    session.add(finding)
    session.commit()
    session.refresh(finding)
    return finding


@router.patch("/{finding_id}/resolve", response_model=FindingPublic)
def resolve_finding(
    finding_id: int,
    payload: FindingResolve,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> Any:
    """Block 8A: resolve with optional notes; records who and when."""
    finding, inspection = get_authorized_finding(
        session, finding_id, current_user, roles=WRITE_ROLES
    )
    finding, apply = _offline_gate(
        session,
        finding,
        inspection,
        {"status": "resolved", "resolution_notes": payload.resolution_notes},
        current_user,
        if_match,
        changed_at,
    )
    if not apply:
        return finding
    _mark_resolved(
        finding,
        current_user_email=current_email(current_user),
        notes=payload.resolution_notes,
    )
    if payload.resolution_notes is None:
        finding.resolution_notes = None
    conflicts.stamp(finding, current_user)
    session.add(finding)
    session.commit()
    session.refresh(finding)
    return finding
