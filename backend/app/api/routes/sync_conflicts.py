"""Offline changes kept for review (rebuild increment 30).

    GET  /projects/{id}/sync-conflicts[?state=open|resolved|all]  → list (members)
    GET  /sync-conflicts/{id}                                       → one (members)
    POST /sync-conflicts/{id}/resolve  {keep: server|offline, note} → resolved (owner)

``app/api/conflicts.py`` keeps an offline edit here, with the server's values,
when the record changed (or was signed, or its drawing replaced) after the
device's copy was taken. A project owner then chooses:

* **keep the server's version** — nothing changes; the offline values stay on
  record with who chose and why;
* **use the offline version** (only when the record simply changed) — the
  offline values are applied now through the same route and rules as any
  edit, in the chooser's name: they are the one deciding the line says this,
  so (decision A) they cannot also release that hold point. If the rules
  refuse it (the line was signed since, a reading is out of range…), the
  conflict stays open with the reason.

While a line has an open conflict it takes no signature (``itp_state``).
"""

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import Session, col, select

from app.api.authz import (
    MANAGE_ROLES,
    current_email,
    not_found,
    require_project_member,
)
from app.api.deps import CurrentUser, SessionDep
from app.api.routes import drawings, findings, inspections, itps
from app.core.auth import AuthUser
from app.models import (
    Finding,
    FindingResolve,
    FindingStatusUpdate,
    FindingUpdate,
    Inspection,
    InspectionPin,
    InspectionUpdate,
    ItpItem,
    ItpItemUpdate,
    PinUpdate,
    SyncConflict,
    SyncConflictPublic,
    SyncConflictResolve,
)

router = APIRouter(tags=["conflicts"])

MODELS: dict[str, type[Any]] = {
    "inspections": Inspection,
    "findings": Finding,
    "inspection_pins": InspectionPin,
    "itp_items": ItpItem,
}


def conflict_public(row: SyncConflict) -> SyncConflictPublic:
    data = row.model_dump()
    data["can_use_offline"] = row.status == "open" and row.reason == "changed"
    return SyncConflictPublic.model_validate(data)


@router.get(
    "/projects/{project_id}/sync-conflicts", response_model=list[SyncConflictPublic]
)
def list_sync_conflicts(
    project_id: int,
    session: SessionDep,
    current_user: CurrentUser,
    state: Literal["open", "resolved", "all"] = Query(default="open"),
) -> Any:
    require_project_member(session, project_id, current_user)
    stmt = select(SyncConflict).where(SyncConflict.project_id == project_id)
    if state != "all":
        stmt = stmt.where(SyncConflict.status == state)
    rows = session.exec(stmt.order_by(col(SyncConflict.id))).all()
    return [conflict_public(r) for r in rows]


def _authorized(session: Session, conflict_id: int, user: AuthUser) -> SyncConflict:
    row = session.get(SyncConflict, conflict_id)
    if row is None:
        raise not_found("Conflict not found")
    require_project_member(session, row.project_id, user, detail="Conflict not found")
    return row


@router.get("/sync-conflicts/{conflict_id}", response_model=SyncConflictPublic)
def read_sync_conflict(
    conflict_id: int, session: SessionDep, current_user: CurrentUser
) -> Any:
    return conflict_public(_authorized(session, conflict_id, current_user))


def _apply_offline(session: Session, row: SyncConflict, user: AuthUser) -> None:
    """Apply the kept offline values through the route that owns them."""
    model = MODELS[row.table_name]
    if session.get(model, row.row_id) is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This record has since been deleted; keep the server's version",
        )
    values = dict(row.offline_values)
    if row.table_name == "inspections":
        if row.operation == "delete":
            inspections.delete_inspection(row.row_id, session, user)
        else:
            inspections.update_inspection(
                row.row_id, InspectionUpdate.model_validate(values), session, user
            )
    elif row.table_name == "findings":
        if row.operation == "delete":
            findings.delete_finding(row.row_id, session, user)
        elif set(values) == {"status"}:
            findings.set_finding_status(
                row.row_id, FindingStatusUpdate.model_validate(values), session, user
            )
        elif set(values) == {"status", "resolution_notes"}:
            findings.resolve_finding(
                row.row_id,
                FindingResolve(resolution_notes=values.get("resolution_notes")),
                session,
                user,
            )
        else:
            findings.update_finding(
                row.row_id, FindingUpdate.model_validate(values), session, user
            )
    elif row.table_name == "inspection_pins":
        if row.operation == "delete":
            drawings.delete_pin(row.row_id, session, user)
        else:
            drawings.update_pin(
                row.row_id, PinUpdate.model_validate(values), session, user
            )
    else:
        itps.update_itp_item(
            row.row_id, ItpItemUpdate.model_validate(values), session, user
        )


@router.post("/sync-conflicts/{conflict_id}/resolve", response_model=SyncConflictPublic)
def resolve_sync_conflict(
    conflict_id: int,
    payload: SyncConflictResolve,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    row = _authorized(session, conflict_id, current_user)
    require_project_member(session, row.project_id, current_user, roles=MANAGE_ROLES)
    if row.status != "open":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This conflict was already settled",
        )
    if payload.keep == "offline" and row.reason != "changed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This change was made to a record that has since been signed "
                "or replaced, so it can only be noted. Make the change on the "
                "current record instead"
            ),
        )
    # Claim it first, so two people choosing at once settle it once.
    locked = session.exec(
        select(SyncConflict)
        .where(SyncConflict.id == conflict_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if locked.status != "open":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This conflict was already settled",
        )
    locked.status = "resolved"
    locked.resolution = "used_offline" if payload.keep == "offline" else "kept_server"
    locked.resolution_note = (payload.note or "").strip() or None
    locked.resolved_by = current_email(current_user)
    locked.resolved_by_sub = current_user.sub
    locked.resolved_at = datetime.now(UTC)
    session.add(locked)
    session.commit()
    if payload.keep == "offline":
        try:
            _apply_offline(session, locked, current_user)
        except Exception:
            # Refused by the record's rules: the conflict stays open.
            session.rollback()
            reopened = session.get(SyncConflict, conflict_id)
            assert reopened is not None
            reopened.status = "open"
            reopened.resolution = None
            reopened.resolution_note = None
            reopened.resolved_by = None
            reopened.resolved_by_sub = None
            reopened.resolved_at = None
            session.add(reopened)
            session.commit()
            raise
    session.refresh(locked)
    return conflict_public(locked)
