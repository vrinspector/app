"""Verified photo evidence (rebuild increment 23)

Additive and guarded. New nullable columns on ``photos``:

* ``upload_key`` — the key the browser uploaded to (``s3_key`` becomes the
  final copy that upload links cannot reach); unique, so one upload is
  registered once.
* ``sha256``, ``file_size`` — of the exact bytes the server checked.
* ``verified_at`` — when the server checked them. NULL means "not verified".
* ``verification_error`` — why the last check failed.

``ck_photos_verified`` keeps ``verified_at`` from being set without a checksum
and a non-empty size. ``uq_photos_line_sha256`` stops one file being used twice
on an ITP line.

No existing row changes: every photo already on record is "not verified" until
``python -m app.verify_photos`` (or someone in the app) has checked it.

Downgrade refuses while any photo is verified (the checksums would be lost).

Revision ID: d7f2b9c4e183
Revises: c3d8e5b1f472
Create Date: 2026-12-19 07:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "d7f2b9c4e183"
down_revision = "c3d8e5b1f472"
branch_labels = None
depends_on = None

COLUMNS = {
    "upload_key": sa.String(length=512),
    "sha256": sa.String(length=64),
    "file_size": sa.Integer(),
    "verified_at": sa.DateTime(timezone=True),
    "verification_error": sa.String(length=255),
}
CHECK = "ck_photos_verified"
CHECK_SQL = "verified_at IS NULL OR (sha256 IS NOT NULL AND file_size > 0)"
UPLOAD_INDEX = "uq_photos_upload_key"
LINE_INDEX = "uq_photos_line_sha256"


def _columns(bind):
    return {c["name"] for c in sa.inspect(bind).get_columns("photos")}


def _checks(bind):
    return {c["name"] for c in sa.inspect(bind).get_check_constraints("photos")}


def upgrade():
    bind = op.get_bind()
    existing = _columns(bind)
    for name, type_ in COLUMNS.items():
        if name not in existing:
            op.add_column("photos", sa.Column(name, type_, nullable=True))
    if CHECK not in _checks(bind):
        op.create_check_constraint(CHECK, "photos", CHECK_SQL)
    op.create_index(
        UPLOAD_INDEX, "photos", ["upload_key"], unique=True, if_not_exists=True
    )
    op.create_index(
        LINE_INDEX,
        "photos",
        ["itp_item_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("itp_item_id IS NOT NULL AND sha256 IS NOT NULL"),
        if_not_exists=True,
    )


def downgrade():
    bind = op.get_bind()
    existing = _columns(bind)
    if "verified_at" in existing:
        count = bind.execute(
            sa.text("SELECT count(*) FROM photos WHERE verified_at IS NOT NULL")
        ).scalar()
        if count:
            raise RuntimeError(
                f"Refusing to downgrade d7f2b9c4e183: {count} photo(s) are verified "
                "and their checksums would be lost. Clear them deliberately first."
            )
    op.drop_index(LINE_INDEX, table_name="photos", if_exists=True)
    op.drop_index(UPLOAD_INDEX, table_name="photos", if_exists=True)
    if CHECK in _checks(bind):
        op.drop_constraint(CHECK, "photos", type_="check")
    for name in reversed(COLUMNS):
        if name in existing:
            op.drop_column("photos", name)
