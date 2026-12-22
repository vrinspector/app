"""Check every photo that is not verified yet (increment 23).

Photos registered before increment 23 are marked "Not verified" and do not
count as evidence until the server has checked their file. Run once after the
migration, and again whenever some could not be checked:

    python -m app.verify_photos

Nothing is ever deleted: a photo whose file is missing, empty or not a picture
stays on record with the reason. Running it is part of the RG-3 set-up (owner
action); nothing runs it automatically from this repository.
"""

import logging

from sqlmodel import Session, col, select

from app.core.db import engine
from app.core.evidence import verify_existing
from app.core.storage import StorageUnavailable
from app.models import Photo

logger = logging.getLogger(__name__)


def main() -> tuple[int, int]:
    """Returns ``(verified, still not verified)``."""
    verified = failed = 0
    with Session(engine) as session:
        ids = session.exec(
            select(Photo.id)
            .where(col(Photo.verified_at).is_(None))
            .order_by(col(Photo.id))
        ).all()
        for photo_id in ids:
            photo = session.get(Photo, photo_id)
            if photo is None:  # pragma: no cover - deleted while running
                continue
            try:
                ok = verify_existing(session, photo)
                reason = photo.verification_error
            except StorageUnavailable:
                ok, reason = False, "file storage could not be reached"
            if ok:
                verified += 1
            else:
                failed += 1
                logger.warning("Photo %s is not verified: %s", photo_id, reason)
    logger.info("Photos verified: %s; still not verified: %s", verified, failed)
    return verified, failed


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    main()
