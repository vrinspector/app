"""Photos (Block 3): presigned S3 upload + registration, ported to SQLModel.

Legacy contract (deployed SPA, July 2026):

    POST   /photos/presign          body {inspection_id, filename, content_type}
                                    → {upload_url, s3_key}
    POST   /photos                  body {inspection_id, s3_key, filename, uploaded_by}
                                    → 201 photo
    GET    /photos?inspection_id=N  → list, each with a presigned ``view_url``

Increment 11a (capture loop) adds an optional ``finding_id`` to the register
body and the list filter: a photo taken for a finding is stored against it
(``photos.finding_id``, SET NULL when the finding goes). The finding must
belong to the same inspection; any other id is indistinguishable from a
missing one — 404 ``Finding not found``.
    GET    /photos/{id}             → photo with ``view_url``
    DELETE /photos/{id}             → 204 (S3 object deleted best-effort)

Increment 13.6 (ITP line evidence) lets the same three steps file a photo
against an ITP line instead: send ``itp_item_id`` in place of
``inspection_id`` to presign and register, and list with
``GET /photos?itp_item_id=N``. Exactly one of the two is given (422
otherwise). The key is bound to the line
(``photos/itp-items/{itp_item_id}/…``); evidence can be added or removed only
while the line can still be recorded — not on a complete or voided ITP, not
past an unreleased hold point, not once the line is signed — and the last
photo of a passed line that requires one cannot be deleted (set the line back
to pending first).

Increment 13.8 (three-shot set) adds two optional register fields:
``shot_slot`` (``context`` / ``intermediate`` / ``closeup``) — only for a
photo of an ITP line whose template asks for the three-shot set, 422
otherwise — and ``captured_at``, when the device says the picture was taken.
The uploaded file itself is never re-encoded, so its own EXIF metadata stays
in S3 as it was taken. The last photo that keeps a passed line evidenced
(its only photo, or the only one in a three-shot slot) cannot be deleted.

Increment 15 (Block 10A) files a photo:

    PUT    /photos/{id}/tags        body {category, defect_tags, severity,
                                          ai_suggestion_id?} → photo

by hand, or confirming the AI draft for that photo (``ai_suggestion_id``;
the draft is marked ``confirmed``, ``edited`` when the inspector changed it).
Inspection photos only; refused (409) once the inspection is signed off. An
empty body (no category, no tags, no severity) clears the filing.

Increment 23 (verified evidence, ``app/core/evidence.py``):

* ``POST /photos`` reads the uploaded object, checks it is a whole image of an
  accepted type and size, and copies those bytes to a final key no upload link
  can reach; ``s3_key`` in the response is that final key. 409 when the file
  is not in storage, 422 when it is empty, too large or not a photo, 503 when
  storage cannot be reached. Nothing is registered in any of those cases.
* One upload is one photo: registering the same upload again returns the same
  photo, and 409 if it is for something else. On an ITP line the same picture
  cannot be used twice (409).
* ``POST /photos/{id}/verify`` checks a photo registered before this rule.
* The stored files are deleted only after the database has committed.

Increment 29 (``app/api/operations.py``): ``POST /photos`` takes an optional
``Idempotency-Key``. A retry with the same key, the same details and the same
picture (it may name a fresh upload) returns the first photo; a different
picture or different details under the same key are refused with 409.

Hardening carried over from the drawings router: the presigned key is bound
to the inspection (``photos/inspections/{inspection_id}/{uuid}{ext}``) and a
registration whose ``s3_key`` is outside that prefix is refused with 404.
Browsers never send files through the API, and nothing is kept on the server
(Hard Rule 8).
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.api import operations
from app.api.authz import (
    WRITE_ROLES,
    current_email,
    get_authorized_inspection,
    get_authorized_itp_item,
    get_authorized_photo,
    not_found,
)
from app.api.deps import CurrentUser, SessionDep
from app.api.itp_state import evidence_met, load_itp_state
from app.api.operations import OperationIdHeader
from app.api.records import ensure_inspection_open
from app.api.routes.ai import claim_suggestion, mark_confirmed, tags_differ
from app.core.auth import AuthUser
from app.core.evidence import (
    SAME_FILE,
    EvidenceError,
    file_evidence,
    mark_verified,
    read_upload,
    same_file_on_line,
    verify_existing,
)
from app.core.storage import PHOTO_EXTENSIONS, StorageUnavailable, storage
from app.models import (
    Finding,
    Inspection,
    ItpItem,
    Photo,
    PhotoCreate,
    PhotoPresignRequest,
    PhotoPresignResponse,
    PhotoPublic,
    PhotoTagsUpdate,
    ProjectItp,
)

router = APIRouter(prefix="/photos", tags=["photos"])


def _public(photo: Photo) -> PhotoPublic:
    data = photo.model_dump()
    data["view_url"] = storage.presign_get(photo.s3_key)
    return PhotoPublic.model_validate(data)


def _ensure_finding_in_inspection(
    session: Session, finding_id: int, inspection_id: int
) -> None:
    """A photo may only be filed under a finding of its own inspection."""
    finding = session.get(Finding, finding_id)
    if finding is None or finding.inspection_id != inspection_id:
        raise not_found("Finding not found")


def _one_parent(inspection_id: int | None, itp_item_id: int | None) -> None:
    if (inspection_id is None) == (itp_item_id is None):
        raise HTTPException(
            status_code=422,
            detail="Give exactly one of inspection_id or itp_item_id",
        )


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _ensure_evidence_editable(session: Session, item: ItpItem, itp: ProjectItp) -> None:
    """Line evidence changes only while the line itself could be recorded."""
    if itp.status == "complete":
        raise _conflict("This ITP is complete; reopen it to change its photos")
    if itp.status == "voided":
        raise _conflict("This ITP is voided")
    assert item.id is not None
    state = load_itp_state(session, itp).item(item.id)
    if state.blocked_by is not None:
        raise _conflict(
            f"Waiting for hold point “{state.blocked_by.requirement}” to be "
            "signed off before this line can be recorded"
        )
    if state.signatures:
        raise _conflict("This line is signed; its photos can no longer change")


def _storage_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="File storage could not be reached; try again in a moment",
    )


def _already_registered(
    session: Session, payload: PhotoCreate, user: AuthUser, sha256: str | None = None
) -> Photo | None:
    """The photo this request already made, if its reply was lost.

    Found by the upload key, or on an ITP line by the same picture. If that
    photo is anything but the one being asked for (another slot, finding or
    person) the request would use one object twice: 409.
    """
    photo = session.exec(
        select(Photo).where(
            (col(Photo.upload_key) == payload.s3_key)
            | (col(Photo.s3_key) == payload.s3_key)
        )
    ).first()
    reason = "This upload is already filed as a photo; upload the picture again"
    if photo is None and sha256 is not None and payload.itp_item_id is not None:
        photo = same_file_on_line(session, payload.itp_item_id, sha256)
        reason = SAME_FILE
    if photo is None:
        return None
    if (
        photo.inspection_id == payload.inspection_id
        and photo.itp_item_id == payload.itp_item_id
        and photo.finding_id == payload.finding_id
        and photo.shot_slot == payload.shot_slot
        and photo.uploaded_by == current_email(user)
    ):
        return photo
    raise _conflict(reason)


def _authorized_line(
    session: Session, item_id: int, user: AuthUser, *, write: bool
) -> tuple[ItpItem, ProjectItp]:
    item, itp = get_authorized_itp_item(
        session, item_id, user, roles=WRITE_ROLES if write else None
    )
    if write:
        _ensure_evidence_editable(session, item, itp)
    return item, itp


@router.post("/presign", response_model=PhotoPresignResponse)
def presign_photo_upload(
    payload: PhotoPresignRequest, session: SessionDep, current_user: CurrentUser
) -> Any:
    _one_parent(payload.inspection_id, payload.itp_item_id)
    if payload.itp_item_id is not None:
        _authorized_line(session, payload.itp_item_id, current_user, write=True)
        prefix = storage.itp_photo_prefix(payload.itp_item_id)
    else:
        assert payload.inspection_id is not None
        inspection = get_authorized_inspection(
            session, payload.inspection_id, current_user, roles=WRITE_ROLES
        )
        # Increment 25: a signed-off inspection takes no more photos.
        ensure_inspection_open(inspection, session)
        prefix = storage.photo_prefix(payload.inspection_id)
    ext = storage.safe_extension(payload.filename, PHOTO_EXTENSIONS)
    key = f"{prefix}{uuid.uuid4().hex}{ext}"
    return PhotoPresignResponse(
        upload_url=storage.presign_put(key, payload.content_type), s3_key=key
    )


@router.post("", response_model=PhotoPublic, status_code=status.HTTP_201_CREATED)
def register_photo(
    payload: PhotoCreate,
    session: SessionDep,
    current_user: CurrentUser,
    response: Response,
    idempotency_key: OperationIdHeader = None,
) -> Any:
    _one_parent(payload.inspection_id, payload.itp_item_id)
    # Increment 29: a retry presigns again, so its upload key differs; the
    # picture itself is compared instead (``_replay``).
    op = operations.begin(
        current_user,
        idempotency_key,
        "photo",
        payload.model_dump(mode="json", exclude={"s3_key"}),
    )
    if op is not None and (first := op.previous(session)) is not None:
        return _replay(session, first, payload, current_user, response)
    inspection: Inspection | None = None
    if payload.itp_item_id is not None:
        _authorized_line(session, payload.itp_item_id, current_user, write=True)
        if payload.finding_id is not None:
            raise HTTPException(
                status_code=422, detail="An ITP line photo cannot have a finding"
            )
        prefix = storage.itp_photo_prefix(payload.itp_item_id)
    else:
        assert payload.inspection_id is not None
        inspection = get_authorized_inspection(
            session, payload.inspection_id, current_user, roles=WRITE_ROLES
        )
        prefix = storage.photo_prefix(payload.inspection_id)
    if payload.shot_slot is not None:
        line = (
            session.get(ItpItem, payload.itp_item_id)
            if payload.itp_item_id is not None
            else None
        )
        if line is None or line.photo_set != "three_shot":
            raise HTTPException(
                status_code=422,
                detail="Only a line that asks for the three-shot set takes a shot slot",
            )
    if not payload.s3_key.startswith(prefix):
        # Project-bound upload keys: a key outside the inspection's (or line's)
        # prefix is treated like an object the caller cannot see.
        raise not_found("Photo not found")
    if payload.finding_id is not None and payload.inspection_id is not None:
        _ensure_finding_in_inspection(
            session, payload.finding_id, payload.inspection_id
        )
    known = _already_registered(session, payload, current_user)
    if known is not None:
        return _public(known)
    if inspection is not None:
        # Increment 25: a signed-off inspection takes no more photos (a retry
        # of one registered before the sign-off still gets its answer above).
        ensure_inspection_open(inspection, session)
    try:
        image = read_upload(payload.s3_key)
        known = _already_registered(session, payload, current_user, image.sha256)
        if known is not None:
            return _public(known)
        key = file_evidence(
            image,
            inspection_id=payload.inspection_id,
            itp_item_id=payload.itp_item_id,
        )
    except EvidenceError as exc:
        if not exc.missing:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Gone because a parallel try of this same request has just filed it?
        if op is not None and (first := op.previous(session)) is not None:
            return _replay(session, first, payload, current_user, response)
        known = _already_registered(session, payload, current_user)
        if known is None:
            raise _conflict(str(exc)) from exc
        return _public(known)
    except StorageUnavailable as exc:
        raise _storage_unavailable() from exc
    photo = Photo(
        inspection_id=payload.inspection_id,
        itp_item_id=payload.itp_item_id,
        finding_id=payload.finding_id,
        s3_key=key,
        filename=payload.filename,
        uploaded_by=current_email(current_user),
        shot_slot=payload.shot_slot,
        captured_at=payload.captured_at,
    )
    mark_verified(photo, image, key=key, upload=payload.s3_key)
    session.add(photo)
    try:
        if op is not None:
            session.flush()
            op.record(session, _id(photo))
        session.commit()
    except IntegrityError:
        # The same upload, picture or operation was registered at the same moment.
        session.rollback()
        storage.delete_object(key)
        if op is not None and (first := op.previous(session)) is not None:
            return _replay(session, first, payload, current_user, response)
        known = _already_registered(session, payload, current_user, image.sha256)
        if known is None:
            raise
        return _public(known)
    except Exception:
        session.rollback()
        storage.delete_object(key)  # the upload is still there for a retry
        raise
    session.refresh(photo)
    # The final copy is on record; the upload itself is no longer needed.
    storage.delete_object(payload.s3_key)
    return _public(photo)


def _id(photo: Photo) -> int:
    assert photo.id is not None
    return photo.id


def _replay(
    session: Session,
    photo_id: int,
    payload: PhotoCreate,
    user: AuthUser,
    response: Response,
) -> PhotoPublic:
    """The photo an earlier try of this operation registered (increment 29).

    After a lost reply the device presigns and uploads the picture again, so
    this try names a new upload. It must hold the same picture (SHA-256) as
    the photo on record, else 409 and nothing changes; when it does, the
    repeat upload is deleted and the first photo is the answer.
    """
    if session.get(Photo, photo_id) is None:
        raise operations.result_gone()
    photo = get_authorized_photo(session, photo_id, user)
    repeat = payload.s3_key
    if repeat not in (photo.upload_key, photo.s3_key):
        prefix = (
            storage.itp_photo_prefix(photo.itp_item_id)
            if photo.itp_item_id is not None
            else storage.photo_prefix(photo.inspection_id or 0)
        )
        if repeat.startswith(prefix):
            try:
                image = read_upload(repeat)
            except EvidenceError as exc:
                if not exc.missing:
                    raise _conflict(operations.DIFFERENT_CONTENT) from exc
                image = None  # nothing left to compare: the details matched
            except StorageUnavailable as exc:
                raise _storage_unavailable() from exc
            if image is not None:
                if photo.sha256 is not None and image.sha256 != photo.sha256:
                    raise _conflict(operations.DIFFERENT_CONTENT)
                in_use = session.exec(
                    select(Photo.id).where(Photo.upload_key == repeat)
                ).first()
                if in_use is None:
                    storage.delete_object(repeat)
    operations.mark_replayed(response)
    return _public(photo)


@router.get("", response_model=list[PhotoPublic])
def list_photos(
    session: SessionDep,
    current_user: CurrentUser,
    inspection_id: int | None = Query(default=None),
    finding_id: int | None = Query(default=None),
    itp_item_id: int | None = Query(default=None),
) -> Any:
    _one_parent(inspection_id, itp_item_id)
    if itp_item_id is not None:
        _authorized_line(session, itp_item_id, current_user, write=False)
        stmt = select(Photo).where(Photo.itp_item_id == itp_item_id)
    else:
        assert inspection_id is not None
        get_authorized_inspection(session, inspection_id, current_user)
        stmt = select(Photo).where(Photo.inspection_id == inspection_id)
        if finding_id is not None:
            stmt = stmt.where(Photo.finding_id == finding_id)
    stmt = stmt.order_by(col(Photo.created_at).desc(), col(Photo.id).desc())
    return [_public(p) for p in session.exec(stmt).all()]


@router.get("/{photo_id}", response_model=PhotoPublic)
def read_photo(photo_id: int, session: SessionDep, current_user: CurrentUser) -> Any:
    return _public(get_authorized_photo(session, photo_id, current_user))


@router.post("/{photo_id}/verify", response_model=PhotoPublic)
def verify_photo(photo_id: int, session: SessionDep, current_user: CurrentUser) -> Any:
    """Check the file of a photo that is not verified yet (increment 23).

    The answer is the photo either way: verified, or still not, with the reason
    in ``verification_error``. The picture itself never changes, so this is
    allowed on signed and completed records too.
    """
    photo = get_authorized_photo(session, photo_id, current_user, roles=WRITE_ROLES)
    try:
        verify_existing(session, photo)
    except StorageUnavailable as exc:
        raise _storage_unavailable() from exc
    session.refresh(photo)
    return _public(photo)


@router.delete("/{photo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_photo(photo_id: int, session: SessionDep, current_user: CurrentUser) -> None:
    photo = get_authorized_photo(session, photo_id, current_user, roles=WRITE_ROLES)
    if photo.inspection_id is not None:
        # Increment 25: a signed-off inspection's photos stay.
        inspection = get_authorized_inspection(
            session, photo.inspection_id, current_user, roles=WRITE_ROLES
        )
        ensure_inspection_open(inspection, session)
    if photo.itp_item_id is not None:
        item, _ = _authorized_line(session, photo.itp_item_id, current_user, write=True)
        if item.status == "pass" and (item.photo_required or item.photo_set):
            others = session.exec(
                select(Photo.shot_slot)
                .where(Photo.itp_item_id == item.id)
                .where(Photo.id != photo.id)
                .where(col(Photo.verified_at).is_not(None))
            ).all()
            slots = {slot for slot in others if slot is not None}
            if not evidence_met(item, len(others), slots):
                raise _conflict(
                    "This line passed with its required photo; set it back to "
                    "pending before removing the last photo"
                )
    keys = [photo.s3_key]
    if photo.upload_key is not None:
        keys.append(photo.upload_key)
    session.delete(photo)
    session.commit()
    # Only now: a delete that did not commit must leave the photo readable.
    for key in keys:
        storage.delete_object(key)


@router.put("/{photo_id}/tags", response_model=PhotoPublic)
def file_photo(
    photo_id: int,
    payload: PhotoTagsUpdate,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Block 10A: set (or clear) the photo's category, defect tags and severity."""
    photo = get_authorized_photo(session, photo_id, current_user, roles=WRITE_ROLES)
    if photo.inspection_id is None:
        raise HTTPException(
            status_code=422, detail="Only inspection photos are filed this way"
        )
    inspection = get_authorized_inspection(
        session, photo.inspection_id, current_user, roles=WRITE_ROLES
    )
    ensure_inspection_open(inspection, session)
    tags: list[str] = list(dict.fromkeys(payload.defect_tags))
    values = {
        "category": payload.category,
        "defect_tags": tags,
        "severity": payload.severity,
    }
    if payload.ai_suggestion_id is not None:
        suggestion = claim_suggestion(
            session,
            payload.ai_suggestion_id,
            inspection_id=photo.inspection_id,
            kinds=("photo",),
            photo_id=photo.id,
        )
        mark_confirmed(
            suggestion, user=current_user, edited=tags_differ(suggestion.draft, values)
        )
        session.add(suggestion)
        photo.ai_suggestion_id = suggestion.id
    cleared = payload.category is None and not tags and payload.severity is None
    photo.category = payload.category
    photo.defect_tags = tags or None
    photo.severity = payload.severity
    if cleared:
        photo.tags_confirmed_by = None
        photo.tags_confirmed_at = None
        photo.ai_suggestion_id = None
    else:
        photo.tags_confirmed_by = current_email(current_user)
        photo.tags_confirmed_at = datetime.now(UTC)
    session.add(photo)
    session.commit()
    session.refresh(photo)
    return _public(photo)
