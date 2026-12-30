"""Inspections (Block 1/2) and sign-off (Block 8B), ported to SQLModel.

Legacy contract (deployed SPA, July 2026):

    GET   /inspections?project_id=N     → list (each row also carries ``type``)
    POST  /inspections                  → 201 inspection
    GET   /inspections/{id}             → inspection
    PUT   /inspections/{id}             → inspection
    DELETE /inspections/{id}            → 204
    PATCH /inspections/{id}/signoff     → inspection (``inspection_status`` = closed)
    PATCH /inspections/{id}/reopen      → inspection (``inspection_status`` = open)
    GET   /inspections/{id}/amendments  → its sign-off history (increment 25)

Increment 25 (owner decision C, ``app/api/records.py``): a signed-off
inspection refuses edits, deletion and a second sign-off, and so do its
findings, photos and their pins. New inspections always start open. Reopening
takes ``{"reason": "..."}`` and keeps the earlier sign-off and the signed
version in the amendment history; an inspection with history, like a
signed-off one, cannot be deleted.

Increment 29 (``app/api/operations.py``): ``POST`` takes an optional
``Idempotency-Key``; a retry with the same key and content returns the first
inspection instead of making a second one.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlmodel import Session, col, select

from app.api import conflicts, operations
from app.api.authz import (
    WRITE_ROLES,
    current_email,
    get_authorized_inspection,
    require_project_member,
)
from app.api.conflicts import ChangedAtHeader, IfMatchHeader
from app.api.deps import CurrentUser, SessionDep
from app.api.operations import OperationIdHeader
from app.api.records import (
    conflict,
    ensure_inspection_open,
    inspection_records,
    lock_inspection,
    record_reopening,
    refuse_deletion,
)
from app.core.auth import AuthUser
from app.models import (
    Inspection,
    InspectionAmendment,
    InspectionAmendmentPublic,
    InspectionCreate,
    InspectionPublic,
    InspectionReopen,
    InspectionUpdate,
)

router = APIRouter(prefix="/inspections", tags=["inspections"])


def _public(inspection: Inspection) -> InspectionPublic:
    return InspectionPublic.from_inspection(inspection)


@router.get("", response_model=list[InspectionPublic])
def list_inspections(
    session: SessionDep,
    current_user: CurrentUser,
    project_id: int = Query(...),
) -> Any:
    require_project_member(session, project_id, current_user)
    stmt = (
        select(Inspection)
        .where(Inspection.project_id == project_id)
        .order_by(col(Inspection.created_at).desc(), col(Inspection.id).desc())
    )
    return [_public(i) for i in session.exec(stmt).all()]


@router.post("", response_model=InspectionPublic, status_code=status.HTTP_201_CREATED)
def create_inspection(
    payload: InspectionCreate,
    session: SessionDep,
    current_user: CurrentUser,
    response: Response,
    idempotency_key: OperationIdHeader = None,
) -> Any:
    op = operations.begin(
        current_user, idempotency_key, "inspection", payload.model_dump(mode="json")
    )
    if op is not None and (first := op.previous(session)) is not None:
        return _replay(session, first, current_user, response)
    require_project_member(session, payload.project_id, current_user, roles=WRITE_ROLES)
    if payload.status != "open":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A new inspection always starts open; sign it off once its "
            "findings are recorded",
        )
    inspection = Inspection(
        project_id=payload.project_id,
        title=payload.title,
        inspection_type=payload.inspection_type,
        inspector=payload.inspector,
        notes=payload.notes,
        status=payload.status,
    )
    session.add(inspection)
    if (first := operations.save(session, op, inspection)) is not None:
        return _replay(session, first, current_user, response)
    session.refresh(inspection)
    return _public(inspection)


def _replay(
    session: Session, inspection_id: int, user: AuthUser, response: Response
) -> InspectionPublic:
    """The inspection an earlier try of this create made (increment 29)."""
    if session.get(Inspection, inspection_id) is None:
        raise operations.result_gone()
    operations.mark_replayed(response)
    return _public(get_authorized_inspection(session, inspection_id, user))


@router.get("/{inspection_id}", response_model=InspectionPublic)
def read_inspection(
    inspection_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    return _public(get_authorized_inspection(session, inspection_id, current_user))


@router.put("/{inspection_id}", response_model=InspectionPublic)
def update_inspection(
    inspection_id: int,
    payload: InspectionUpdate,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> Any:
    inspection = get_authorized_inspection(
        session, inspection_id, current_user, roles=WRITE_ROLES
    )
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update"
        )
    # Increment 30: an offline edit is applied only to the version it was
    # made against; otherwise both versions are kept for review.
    edit = conflicts.offline_edit(if_match, changed_at)
    inspection = conflicts.lock_row(session, inspection)
    target = _target(inspection)
    if not conflicts.guarded(
        session,
        target,
        updates,
        edit,
        current_user,
        lambda: ensure_inspection_open(inspection),
    ) or not conflicts.check(session, target, updates, edit, current_user):
        return _public(inspection)
    inspection.sqlmodel_update(updates)
    conflicts.stamp(inspection, current_user)
    session.add(inspection)
    session.commit()
    session.refresh(inspection)
    return _public(inspection)


def _target(inspection: Inspection) -> conflicts.Target:
    return conflicts.Target(
        table="inspections",
        row=inspection,
        project_id=inspection.project_id,
        label=f"Inspection “{inspection.title}”",
    )


@router.delete("/{inspection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_inspection(
    inspection_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    if_match: IfMatchHeader = None,
    changed_at: ChangedAtHeader = None,
) -> None:
    inspection = get_authorized_inspection(
        session, inspection_id, current_user, roles=WRITE_ROLES
    )
    edit = conflicts.offline_edit(if_match, changed_at)
    lock_inspection(session, inspection)
    inspection = conflicts.lock_row(session, inspection)
    assert inspection.id is not None
    target = _target(inspection)
    inspection_id_ = inspection.id
    conflicts.guarded(
        session,
        target,
        None,
        edit,
        current_user,
        lambda: refuse_deletion(
            "inspection",
            inspection_records(session, [inspection_id_]),
            instead="Its findings and photos stay on record.",
        ),
    )
    conflicts.check_delete(session, target, edit, current_user)
    session.delete(inspection)
    session.commit()


@router.patch("/{inspection_id}/signoff", response_model=InspectionPublic)
def signoff_inspection(
    inspection_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    """Block 8B: close the inspection and lock it (increment 25: once)."""
    inspection = get_authorized_inspection(
        session, inspection_id, current_user, roles=WRITE_ROLES
    )
    ensure_inspection_open(
        inspection, session, detail="This inspection is already signed off"
    )
    inspection.inspection_status = "closed"
    inspection.status = "closed"
    inspection.signed_off_by = current_email(current_user)
    inspection.signed_off_at = datetime.now(UTC)
    session.add(inspection)
    session.commit()
    session.refresh(inspection)
    return _public(inspection)


@router.patch("/{inspection_id}/reopen", response_model=InspectionPublic)
def reopen_inspection(
    inspection_id: int,
    payload: InspectionReopen,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Increment 25: reopen with a reason; the signed version is kept."""
    inspection = get_authorized_inspection(
        session, inspection_id, current_user, roles=WRITE_ROLES
    )
    lock_inspection(session, inspection)
    if inspection.inspection_status != "closed":
        raise conflict("This inspection is not signed off")
    record_reopening(
        session,
        inspection,
        reason=payload.reason,
        reopened_by=current_email(current_user),
        reopened_by_sub=current_user.sub,
    )
    inspection.inspection_status = "open"
    inspection.status = "open"
    inspection.signed_off_by = None
    inspection.signed_off_at = None
    session.add(inspection)
    session.commit()
    session.refresh(inspection)
    return _public(inspection)


@router.get(
    "/{inspection_id}/amendments", response_model=list[InspectionAmendmentPublic]
)
def list_amendments(
    inspection_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    """Every reopening, oldest first: who signed, when, who reopened and why."""
    inspection = get_authorized_inspection(session, inspection_id, current_user)
    return session.exec(
        select(InspectionAmendment)
        .where(InspectionAmendment.inspection_id == inspection.id)
        .order_by(col(InspectionAmendment.reopened_at), col(InspectionAmendment.id))
    ).all()
