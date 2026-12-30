"""Offline retries never duplicate (rebuild increment 29).

A phone that saved something with no signal sends it later, and may have to
send it again: the reply was lost, the app was closed before it could note
the answer, or two sync runs overlapped. Each of those tries carries the same
**operation id**, made on the device before the first try, in the
``Idempotency-Key`` header:

* the first try that commits stores the id with what it created
  (``client_operations``), in the same transaction, per account;
* a later try with that id and the same content gets that first record back
  (same status, header ``Idempotent-Replayed: true``) and creates nothing;
* the same id with different content is refused (409) and nothing changes;
* two tries at the same moment: the unique index lets one commit, the other
  rolls back and answers with the winner's record.

Used by the four creates a phone makes offline: ``POST /inspections``,
``POST /findings``, ``POST /drawings/{id}/pins`` and ``POST /photos``. Without
the header those routes behave exactly as before. The record is answered as
it is now (a finding resolved since, say), and only to someone who may still
read it.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Header, HTTPException, Response, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.auth import AuthUser
from app.models import OPERATION_KINDS, ClientOperation

OPERATION_HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotent-Replayed"

_VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,99}$")

INVALID_ID = (
    "The operation id (Idempotency-Key) must be 8 to 100 letters, digits, "
    "'.', '_', ':' or '-'"
)
DIFFERENT_CONTENT = (
    "This change was already sent under the same operation id with different "
    "content; it was not applied again. Nothing was changed"
)
RESULT_GONE = (
    "This change was already applied, but what it created has since been deleted"
)

OperationIdHeader = Annotated[
    str | None,
    Header(
        alias=OPERATION_HEADER,
        description=(
            "Operation id made on the device before the first try and kept for "
            "every retry (8 to 100 letters, digits, '.', '_', ':' or '-'). A "
            "retry with the same id and content returns the first result; "
            "different content under the same id is refused with 409."
        ),
    ),
]


def request_digest(kind: str, content: dict[str, Any]) -> str:
    """SHA-256 of what a create asked for, independent of key order."""
    text = json.dumps(
        {"kind": kind, "content": content},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Operation:
    """One create's operation id, for one account."""

    user_sub: str
    operation_id: str
    kind: str
    digest: str

    def previous(self, session: Session) -> int | None:
        """Id of what an earlier try of this operation created, if any.

        Raises 409 when the id was used for anything else.
        """
        row = session.exec(
            select(ClientOperation).where(
                ClientOperation.user_sub == self.user_sub,
                ClientOperation.operation_id == self.operation_id,
            )
        ).first()
        if row is None:
            return None
        if row.kind != self.kind or row.request_digest != self.digest:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=DIFFERENT_CONTENT
            )
        return row.result_id

    def record(self, session: Session, result_id: int) -> None:
        session.add(
            ClientOperation(
                user_sub=self.user_sub,
                operation_id=self.operation_id,
                kind=self.kind,
                request_digest=self.digest,
                result_id=result_id,
            )
        )


def begin(
    user: AuthUser,
    operation_id: str | None,
    kind: str,
    content: dict[str, Any],
) -> Operation | None:
    """The operation a request names, or ``None`` when it sends no id."""
    if operation_id is None:
        return None
    assert kind in OPERATION_KINDS
    if not _VALID_ID.match(operation_id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=INVALID_ID
        )
    return Operation(
        user_sub=user.sub,
        operation_id=operation_id,
        kind=kind,
        digest=request_digest(kind, content),
    )


def mark_replayed(response: Response) -> None:
    response.headers[REPLAYED_HEADER] = "true"


def result_gone() -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=RESULT_GONE)


def save(session: Session, operation: Operation | None, record: Any) -> int | None:
    """Commit a new record together with its operation.

    Returns ``None`` when this try's record was saved, or the id of the record
    a parallel try of the same operation saved first (this try's work is
    rolled back). Any other integrity error is raised as it was.
    """
    try:
        if operation is not None:
            session.flush()
            operation.record(session, record.id)
        session.commit()
    except IntegrityError:
        session.rollback()
        if operation is None:
            raise
        winner = operation.previous(session)
        if winner is None:
            raise
        return winner
    return None
