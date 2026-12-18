"""Project-membership authorization, ported from the deployed staging routers.

Rules (July 2026 authorization hardening, carried over unchanged):

* Every domain object is reached through its project, and a caller only sees
  a project they are a member of (``project_members``).
* Missing and unauthorized objects are indistinguishable: both are **404**
  (object hiding), with the same ``detail`` strings the legacy router used.
* **One account, one membership** (increment 22). Only the Auth0 ``sub`` on a
  membership row gives access. A row without one is an invitation nobody has
  used yet: the first account that signs in with that email, **verified** by
  Auth0, claims it (one guarded ``UPDATE``), and from then on the email on
  the row gives nobody access. Every check reads the same column, and so do
  the offline sync rules (``powersync/sync-config.yaml``).
* Duplicate memberships are never merged: an account holds at most one row
  per project (``uq_project_members_sub``), and any other row for the same
  address stays unclaimed, is logged, and is flagged in the members list.

Role policy (rebuild; the legacy app stored roles but did not enforce them —
flagged for owner confirmation in the increment 04 PR):

* ``viewer`` — read-only.
* ``inspector`` — read + create/edit inspections, findings, photos, sign-off.
* ``owner`` — everything, plus project edit/delete and member management.
"""

import logging
from collections.abc import Iterable

from fastapi import HTTPException, status
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select

from app.core.auth import AuthUser
from app.core.db import engine
from app.models import (
    MEMBER_ROLES,
    Drawing,
    Finding,
    Inspection,
    InspectionPin,
    ItpItem,
    ItpTemplate,
    Photo,
    Project,
    ProjectArea,
    ProjectItp,
    ProjectMember,
    SignoffRole,
)

logger = logging.getLogger(__name__)

WRITE_ROLES: frozenset[str] = frozenset({"owner", "inspector"})
MANAGE_ROLES: frozenset[str] = frozenset({"owner"})

assert WRITE_ROLES | MANAGE_ROLES <= set(MEMBER_ROLES)


def current_email(user: AuthUser) -> str:
    """Attribution value stored in ``created_by`` / ``uploaded_by`` columns.

    Legacy: ``user_info.get("email") or user_info.get("sub") or "inspector"``.
    """
    return user.email or user.sub


def not_found(detail: str) -> HTTPException:
    # Object-hiding response: 404 for both missing and unauthorized objects.
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _claim(member_id: int, user: AuthUser) -> bool:
    """Link one unclaimed row to ``user``; ``False`` if it was not free.

    A single ``UPDATE`` whose conditions are re-checked under the row lock, so
    of two accounts claiming at once exactly one wins. It is written in its own
    short transaction so it persists on read-only requests without committing
    (and expiring) the request session.

    Refused when the project already has a linked row for this account (a
    duplicate: an account has one membership per project) or a row for the
    same address that belongs to another account.
    """
    other = aliased(ProjectMember)
    taken = (
        select(other.id)
        .where(col(other.project_id) == col(ProjectMember.project_id))
        .where(col(other.user_sub).is_not(None))
        .where(
            (col(other.user_sub) == user.sub)
            | (
                func.lower(col(other.user_email))
                == func.lower(col(ProjectMember.user_email))
            )
        )
        .correlate(ProjectMember)
        .exists()
    )
    try:
        with engine.begin() as conn:
            result = conn.execute(
                update(ProjectMember)
                .where(col(ProjectMember.id) == member_id)
                .where(col(ProjectMember.user_sub).is_(None))
                .where(~taken)
                .values(user_sub=user.sub)
            )
            return result.rowcount == 1
    except IntegrityError:
        # uq_project_members_sub: a parallel request of the same account
        # claimed a duplicate row of this project first.
        return False


def claim_memberships(
    db: Session, user: AuthUser, *, project_id: int | None = None
) -> None:
    """Claim the invitations waiting for the caller's verified email.

    Nothing happens without a verified email. Callers read the membership
    again afterwards by ``sub``, so the loser of a race gets no access.
    """
    email = user.verified_email
    if email is None:
        return
    stmt = (
        select(ProjectMember.id, ProjectMember.project_id)
        .where(col(ProjectMember.user_sub).is_(None))
        .where(func.lower(col(ProjectMember.user_email)) == email.lower())
        .order_by(col(ProjectMember.id))
    )
    if project_id is not None:
        stmt = stmt.where(ProjectMember.project_id == project_id)
    for member_id, member_project_id in db.exec(stmt).all():
        if member_id is not None and not _claim(member_id, user):
            logger.warning(
                "Membership %s of project %s was not linked: the project already "
                "has a membership for this account or email address",
                member_id,
                member_project_id,
            )


def _linked_membership(
    db: Session, project_id: int, user: AuthUser
) -> ProjectMember | None:
    return db.exec(
        select(ProjectMember)
        .where(ProjectMember.project_id == project_id)
        .where(ProjectMember.user_sub == user.sub)
    ).first()


def find_membership(
    db: Session, project_id: int, user: AuthUser
) -> ProjectMember | None:
    """The caller's membership row for ``project_id`` (``None`` if not a member)."""
    member = _linked_membership(db, project_id, user)
    if member is None and user.verified_email is not None:
        claim_memberships(db, user, project_id=project_id)
        member = _linked_membership(db, project_id, user)
    return member


def member_project_ids(db: Session, user: AuthUser) -> list[int]:
    """Every project the caller is a member of, invitations claimed first."""
    claim_memberships(db, user)
    stmt = select(ProjectMember.project_id).where(ProjectMember.user_sub == user.sub)
    return list(db.exec(stmt).all())


def is_named_signer(
    db: Session, project_id: int, user: AuthUser, signer_email: str
) -> bool:
    """Whether the caller is the person a sign-off role names by email.

    The address must be verified, and must not belong to another account's
    membership of the project: sharing an email is not being that member.
    """
    email = user.verified_email
    if email is None or email.lower() != signer_email.lower():
        return False
    other_account = db.exec(
        select(ProjectMember.id)
        .where(ProjectMember.project_id == project_id)
        .where(func.lower(col(ProjectMember.user_email)) == email.lower())
        .where(col(ProjectMember.user_sub).is_not(None))
        .where(col(ProjectMember.user_sub) != user.sub)
        .limit(1)
    ).first()
    return other_account is None


def require_project_member(
    db: Session,
    project_id: int,
    user: AuthUser,
    *,
    roles: Iterable[str] | None = None,
    detail: str = "Project not found",
) -> ProjectMember:
    """404 unless the caller is a member of ``project_id``.

    With ``roles``, a member whose role is not in the set gets 403 (they can
    see the project, so hiding it would be wrong).
    """
    member = find_membership(db, project_id, user)
    if member is None:
        raise not_found(detail)
    if roles is not None and member.role not in set(roles):
        raise forbidden("Your project role does not allow this action")
    return member


def get_authorized_project(
    db: Session, project_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise not_found("Project not found")
    require_project_member(db, project_id, user, roles=roles)
    return project


def get_authorized_inspection(
    db: Session,
    inspection_id: int,
    user: AuthUser,
    *,
    roles: Iterable[str] | None = None,
) -> Inspection:
    inspection = db.get(Inspection, inspection_id)
    if inspection is None:
        raise not_found("Inspection not found")
    require_project_member(
        db, inspection.project_id, user, roles=roles, detail="Inspection not found"
    )
    return inspection


def get_authorized_finding(
    db: Session, finding_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> tuple[Finding, Inspection]:
    finding = db.get(Finding, finding_id)
    if finding is None:
        raise not_found("Finding not found")
    inspection = db.get(Inspection, finding.inspection_id)
    if inspection is None:  # pragma: no cover - FK guarantees the parent
        raise not_found("Finding not found")
    require_project_member(
        db, inspection.project_id, user, roles=roles, detail="Finding not found"
    )
    return finding, inspection


def get_authorized_photo(
    db: Session, photo_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> Photo:
    photo = db.get(Photo, photo_id)
    if photo is None:
        raise not_found("Photo not found")
    project_id: int | None = None
    if photo.inspection_id is not None:
        inspection = db.get(Inspection, photo.inspection_id)
        project_id = inspection.project_id if inspection is not None else None
    elif photo.itp_item_id is not None:  # increment 13.6: ITP line evidence
        item = db.get(ItpItem, photo.itp_item_id)
        itp = db.get(ProjectItp, item.project_itp_id) if item is not None else None
        project_id = itp.project_id if itp is not None else None
    if project_id is None:  # pragma: no cover - FKs + check guarantee a parent
        raise not_found("Photo not found")
    require_project_member(db, project_id, user, roles=roles, detail="Photo not found")
    return photo


def get_authorized_drawing(
    db: Session, drawing_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> Drawing:
    """Legacy ``_get_authorized_drawing``: drawings ⋈ project_members, else 404."""
    drawing = db.get(Drawing, drawing_id)
    if drawing is None:
        raise not_found("Drawing not found")
    require_project_member(
        db, drawing.project_id, user, roles=roles, detail="Drawing not found"
    )
    return drawing


def get_authorized_pin(
    db: Session, pin_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> tuple[InspectionPin, Drawing]:
    """Legacy ``_get_authorized_pin``: pins ⋈ drawings ⋈ project_members, else 404."""
    pin = db.get(InspectionPin, pin_id)
    if pin is None:
        raise not_found("Pin not found")
    drawing = db.get(Drawing, pin.drawing_id)
    if drawing is None:  # pragma: no cover - FK guarantees the parent
        raise not_found("Pin not found")
    require_project_member(
        db, drawing.project_id, user, roles=roles, detail="Pin not found"
    )
    return pin, drawing


def ensure_finding_in_project(db: Session, finding_id: int, project_id: int) -> None:
    """A pin may only link to a finding of an inspection in the same project.

    Rebuild addition (the legacy router relied on the FK alone): a finding from
    another project is indistinguishable from a missing one — 404.
    """
    finding = db.get(Finding, finding_id)
    inspection = (
        db.get(Inspection, finding.inspection_id) if finding is not None else None
    )
    if inspection is None or inspection.project_id != project_id:
        raise not_found("Finding not found")


def ensure_inspection_open(inspection: Inspection) -> None:
    """Block 8B: findings are locked once an inspection is signed off."""
    if inspection.inspection_status == "closed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Inspection is signed off; reopen it to change findings",
        )


# ── Block 9.5: ITPs, areas and sign-off roles (increment 13) ─────────────────
# Same object hiding: each row is reached through its project, and a row of a
# project the caller cannot see is "not found".


def get_authorized_area(
    db: Session, area_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> ProjectArea:
    area = db.get(ProjectArea, area_id)
    if area is None:
        raise not_found("Area not found")
    require_project_member(
        db, area.project_id, user, roles=roles, detail="Area not found"
    )
    return area


def get_authorized_itp(
    db: Session, itp_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> ProjectItp:
    itp = db.get(ProjectItp, itp_id)
    if itp is None:
        raise not_found("ITP not found")
    require_project_member(
        db, itp.project_id, user, roles=roles, detail="ITP not found"
    )
    return itp


def get_authorized_itp_item(
    db: Session, item_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> tuple[ItpItem, ProjectItp]:
    item = db.get(ItpItem, item_id)
    itp = db.get(ProjectItp, item.project_itp_id) if item is not None else None
    if item is None or itp is None:
        raise not_found("ITP item not found")
    require_project_member(
        db, itp.project_id, user, roles=roles, detail="ITP item not found"
    )
    return item, itp


def get_authorized_signoff_role(
    db: Session, role_id: int, user: AuthUser, *, roles: Iterable[str] | None = None
) -> SignoffRole:
    role = db.get(SignoffRole, role_id)
    if role is None:
        raise not_found("Sign-off role not found")
    require_project_member(
        db, role.project_id, user, roles=roles, detail="Sign-off role not found"
    )
    return role


def get_owned_template(db: Session, template_id: int, user: AuthUser) -> ItpTemplate:
    """Masters belong to the account that created them (owner decision 35)."""
    template = db.get(ItpTemplate, template_id)
    if template is None or template.created_by_sub != user.sub:
        raise not_found("Template not found")
    return template


def ensure_area_in_project(db: Session, area_id: int, project_id: int) -> ProjectArea:
    area = db.get(ProjectArea, area_id)
    if area is None or area.project_id != project_id:
        raise not_found("Area not found")
    return area


def ensure_itp_item_in_project(db: Session, item_id: int, project_id: int) -> None:
    """A pin may only mark an ITP item of the same project (else 404)."""
    item = db.get(ItpItem, item_id)
    itp = db.get(ProjectItp, item.project_itp_id) if item is not None else None
    if itp is None or itp.project_id != project_id:
        raise not_found("ITP item not found")
