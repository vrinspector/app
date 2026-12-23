"""Closed means closed (increment 25, owner decision C).

One rule, used by every route that writes:

* A **signed-off inspection** refuses edits, deletion, photo and finding
  changes, changes to the pins of its findings and a second sign-off. New
  inspections always start open. Reopening needs a reason and keeps the
  earlier sign-off and the signed version (``inspection_amendments``).
* A **signed ITP line** keeps its notes; later comments go in the line's dated
  log (``itp_item_comments``). Its result, photos and pins were already
  locked (increments 13–24).
* **Signed records are never deleted**, not even by deleting their parent:
  a project, area, inspection, drawing or finding whose deletion would remove
  a signed-off inspection, an inspection's amendment history, an ITP
  signature, or a pin that belongs to one of them is refused (409) with a
  plain reason. Projects are archived instead.

Offline changes replay through the same routes, so they obey the same rule;
the device keeps a refused change with the reason (``lib/sync/upload.ts``,
``lib/photoQueue/``).

Every refusal is a 409 whose ``detail`` is a sentence a person can act on.
The database repeats the deletion rules as ``BEFORE DELETE`` guards
(migration ``a4c9e2f7d318``), so a forgotten check fails closed.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, or_, text
from sqlmodel import Session, col, select

from app.api.itp_state import digest_of
from app.models import (
    Finding,
    Inspection,
    InspectionAmendment,
    InspectionPin,
    ItpItem,
    ItpSignature,
    Photo,
    ProjectItp,
)

SIGNED_OFF = "This inspection is signed off. Reopen it with a reason before changing it"


def conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def lock_inspection(db: Session, inspection: Inspection) -> Inspection:
    """Hold the inspection's row to the end of the transaction and re-read it.

    A sign-off and a change to the inspection (or one of its findings or
    photos) then happen one after the other, never interleaved: whichever
    comes second sees the other's result.
    """
    db.exec(
        select(Inspection.id).where(Inspection.id == inspection.id).with_for_update()
    ).one()
    db.refresh(inspection)
    return inspection


def ensure_inspection_open(
    inspection: Inspection, db: Session | None = None, *, detail: str = SIGNED_OFF
) -> None:
    """409 while the inspection is signed off (with ``db``: lock it first)."""
    if db is not None:
        lock_inspection(db, inspection)
    if inspection.inspection_status == "closed":
        raise conflict(detail)


# ── Reopening: the signed version is kept ───────────────────────────────────


def _json(row: Any, fields: Iterable[str]) -> dict[str, Any]:
    data = row.model_dump(mode="json")
    return {name: data.get(name) for name in fields}


INSPECTION_FIELDS = (
    "id",
    "public_id",
    "title",
    "inspection_type",
    "inspector",
    "notes",
    "signed_off_by",
    "signed_off_at",
)
FINDING_FIELDS = (
    "id",
    "public_id",
    "title",
    "description",
    "priority",
    "location_ref",
    "status",
    "resolved_by",
    "resolved_at",
    "resolution_notes",
    "discipline",
)
PHOTO_FIELDS = (
    "id",
    "public_id",
    "finding_id",
    "filename",
    "content_type",
    "captured_at",
    "category",
    "defect_tags",
    "severity",
    "sha256",
    "file_size",
    "verified_at",
    "s3_key",
)
PIN_FIELDS = (
    "id",
    "drawing_id",
    "finding_id",
    "page_number",
    "x_pct",
    "y_pct",
    "label",
    "tag_number",
    "status",
)


def signed_version(db: Session, inspection: Inspection) -> dict[str, Any]:
    """The inspection as it stands, in a fixed shape (what was signed off)."""
    findings = db.exec(
        select(Finding)
        .where(Finding.inspection_id == inspection.id)
        .order_by(col(Finding.id))
    ).all()
    photos = db.exec(
        select(Photo)
        .where(Photo.inspection_id == inspection.id)
        .order_by(col(Photo.id))
    ).all()
    finding_ids = [f.id for f in findings]
    pins = (
        db.exec(
            select(InspectionPin)
            .where(col(InspectionPin.finding_id).in_(finding_ids))
            .order_by(col(InspectionPin.id))
        ).all()
        if finding_ids
        else []
    )
    return {
        "inspection": _json(inspection, INSPECTION_FIELDS),
        "findings": [_json(f, FINDING_FIELDS) for f in findings],
        "photos": [_json(p, PHOTO_FIELDS) for p in photos],
        "pins": [_json(p, PIN_FIELDS) for p in pins],
    }


def record_reopening(
    db: Session,
    inspection: Inspection,
    *,
    reason: str,
    reopened_by: str,
    reopened_by_sub: str | None,
) -> InspectionAmendment:
    content = signed_version(db, inspection)
    assert inspection.id is not None
    amendment = InspectionAmendment(
        inspection_id=inspection.id,
        signed_off_by=inspection.signed_off_by,
        signed_off_at=inspection.signed_off_at,
        reason=reason,
        reopened_by=reopened_by,
        reopened_by_sub=reopened_by_sub,
        signed_version=content,
        digest=digest_of(content),
    )
    db.add(amendment)
    return amendment


# ── What a deletion would remove ────────────────────────────────────────────


@dataclass
class SignedRecords:
    """Counts of signed records a deletion would remove (all zero: free)."""

    signed_off: int = 0
    amended: int = 0
    signatures: int = 0
    pins: int = 0

    def __bool__(self) -> bool:
        return bool(self.signed_off or self.amended or self.signatures or self.pins)

    def describe(self) -> str:
        parts: list[str] = []

        def add(count: int, one: str, many: str) -> None:
            if count:
                parts.append(f"{count} {one if count == 1 else many}")

        add(self.signed_off, "signed-off inspection", "signed-off inspections")
        add(
            self.amended,
            "inspection with sign-off history",
            "inspections with sign-off history",
        )
        add(self.signatures, "ITP signature", "ITP signatures")
        add(
            self.pins,
            "pin on a signed record",
            "pins on signed records",
        )
        if len(parts) > 1:
            return ", ".join(parts[:-1]) + " and " + parts[-1]
        return parts[0] if parts else "no signed records"


def _count(db: Session, stmt: Any) -> int:
    return int(db.exec(stmt).one() or 0)


def inspection_records(db: Session, inspection_ids: list[int]) -> SignedRecords:
    if not inspection_ids:
        return SignedRecords()
    return SignedRecords(
        signed_off=_count(
            db,
            select(func.count())
            .select_from(Inspection)
            .where(col(Inspection.id).in_(inspection_ids))
            .where(Inspection.inspection_status == "closed"),
        ),
        amended=_count(
            db,
            select(func.count(func.distinct(InspectionAmendment.inspection_id))).where(
                col(InspectionAmendment.inspection_id).in_(inspection_ids)
            ),
        ),
    )


def project_records(db: Session, project_id: int) -> SignedRecords:
    inspection_ids = [
        i
        for i in db.exec(
            select(Inspection.id).where(Inspection.project_id == project_id)
        ).all()
        if i is not None
    ]
    records = inspection_records(db, inspection_ids)
    records.signatures = _count(
        db,
        select(func.count())
        .select_from(ItpSignature)
        .join(ProjectItp, col(ProjectItp.id) == col(ItpSignature.project_itp_id))
        .where(ProjectItp.project_id == project_id),
    )
    return records


def area_records(db: Session, area_id: int) -> SignedRecords:
    return SignedRecords(
        signatures=_count(
            db,
            select(func.count())
            .select_from(ItpSignature)
            .join(ProjectItp, col(ProjectItp.id) == col(ItpSignature.project_itp_id))
            .where(ProjectItp.area_id == area_id),
        )
    )


def itp_records(db: Session, itp_id: int) -> SignedRecords:
    return SignedRecords(
        signatures=_count(
            db,
            select(func.count())
            .select_from(ItpSignature)
            .where(ItpSignature.project_itp_id == itp_id),
        )
    )


def _signed_pin_filter() -> Any:
    """A pin belongs to a signed record: its finding's inspection is signed
    off, or its ITP line has a signature."""
    closed_finding = (
        select(Finding.id)
        .join(Inspection, col(Inspection.id) == col(Finding.inspection_id))
        .where(Inspection.inspection_status == "closed")
    )
    signed_line = select(ItpSignature.itp_item_id).where(
        col(ItpSignature.itp_item_id).is_not(None)
    )
    return or_(
        col(InspectionPin.finding_id).in_(closed_finding),
        col(InspectionPin.itp_item_id).in_(signed_line),
    )


def drawing_records(db: Session, drawing_ids: list[int]) -> SignedRecords:
    if not drawing_ids:
        return SignedRecords()
    pins = _count(
        db,
        select(func.count())
        .select_from(InspectionPin)
        .where(col(InspectionPin.drawing_id).in_(drawing_ids))
        .where(_signed_pin_filter()),
    )
    # A signature's review names the drawing revisions the signer was shown
    # (increment 24); that revision is part of the signed record.
    reviewed = int(
        db.execute(
            text(
                "SELECT count(*) FROM sign_reviews r "
                "WHERE EXISTS (SELECT 1 FROM itp_signatures s WHERE s.review_id = r.id) "
                "AND EXISTS ("
                "  SELECT 1 FROM jsonb_path_query(r.content, '$.**.drawing_id') d"
                "  WHERE d::text = ANY(:ids))"
            ).bindparams(ids=[str(i) for i in drawing_ids])
        ).scalar()
        or 0
    )
    return SignedRecords(pins=pins, signatures=reviewed)


def refuse_deletion(what: str, records: SignedRecords, *, instead: str) -> None:
    """409 when ``records`` is not empty, naming what would be lost."""
    if records:
        raise conflict(
            f"This {what} holds {records.describe()}, and signed records are "
            f"never deleted. {instead}"
        )


# ── Pins and lines ──────────────────────────────────────────────────────────


def finding_is_locked(db: Session, finding_id: int | None) -> bool:
    if finding_id is None:
        return False
    finding = db.get(Finding, finding_id)
    inspection = (
        db.get(Inspection, finding.inspection_id) if finding is not None else None
    )
    return inspection is not None and inspection.inspection_status == "closed"


def line_is_signed(db: Session, item_id: int | None) -> bool:
    if item_id is None:
        return False
    return (
        db.exec(
            select(ItpSignature.id).where(ItpSignature.itp_item_id == item_id).limit(1)
        ).first()
        is not None
    )


def ensure_pin_changeable(
    db: Session,
    pin: InspectionPin | None,
    *,
    finding_id: int | None = None,
    itp_item_id: int | None = None,
    deleting: bool = False,
    relinking: bool = False,
) -> None:
    """A pin on a signed-off inspection's finding never changes; a pin on a
    signed ITP line may be moved on its sheet but not removed or relinked.
    ``finding_id`` / ``itp_item_id``: what the pin is about to be linked to."""
    current_finding = pin.finding_id if pin is not None else None
    current_item = pin.itp_item_id if pin is not None else None
    for target in {current_finding, finding_id}:
        if finding_is_locked(db, target):
            raise conflict(
                "This pin marks a finding of a signed-off inspection. Reopen the "
                "inspection with a reason before changing it"
            )
    if (deleting or relinking) and line_is_signed(db, current_item):
        raise conflict(
            "This pin marks a signed ITP line, so it stays on the drawing. Add "
            "a comment to the line instead"
        )
    if itp_item_id is not None and itp_item_id != current_item:
        if line_is_signed(db, itp_item_id):
            raise conflict(
                "This ITP line is signed; a pin can no longer be added to it"
            )


def ensure_notes_unlocked(db: Session, item: ItpItem, notes: str | None) -> None:
    if (notes or None) == (item.notes or None):
        return
    if line_is_signed(db, item.id):
        raise conflict(
            "This line is signed, so its notes are locked. Add a dated comment instead"
        )
