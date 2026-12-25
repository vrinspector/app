"""Measurements (rebuild increment 26, owner decision B)

Additive and guarded; no existing row changes.

New nullable columns on ``itp_items``:

* ``measured_entry`` — the reading exactly as typed (``1,250.50``), next to
  ``measured_value`` (the value used for checks, decimal places kept);
* ``measured_unit`` — the unit at the time of the reading;
* ``measured_by`` / ``measured_by_sub`` / ``measured_at`` — who took it;
* ``exception_reason`` / ``exception_by`` / ``exception_by_sub`` /
  ``exception_at`` / ``exception_value`` — the written exception for an
  out-of-range reading on a blocking line, and the reading it covers.

Two template options copied onto the line, ``NOT NULL DEFAULT false``:
``value_required`` and ``limit_blocking``.

Readings already on file keep their value; who took them is unknown (NULL),
so an exception for one needs the reading entered again.

Downgrade refuses while any line holds a reading entry, an exception or one
of the new options (they would be lost).

Revision ID: b6e1d4f9a207
Revises: a4c9e2f7d318
Create Date: 2026-12-24 02:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "b6e1d4f9a207"
down_revision = "a4c9e2f7d318"
branch_labels = None
depends_on = None

TABLE = "itp_items"

TEXT_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("measured_entry", sa.Text()),
    ("measured_unit", sa.String(length=40)),
    ("measured_by", sa.String(length=255)),
    ("measured_by_sub", sa.String(length=255)),
    ("measured_at", sa.DateTime(timezone=True)),
    ("exception_reason", sa.Text()),
    ("exception_by", sa.String(length=255)),
    ("exception_by_sub", sa.String(length=255)),
    ("exception_at", sa.DateTime(timezone=True)),
    ("exception_value", sa.Text()),
)
FLAGS = ("value_required", "limit_blocking")


def _columns(bind) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}


def upgrade():
    bind = op.get_bind()
    existing = _columns(bind)
    for name, kind in TEXT_COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))
    for name in FLAGS:
        if name not in existing:
            op.add_column(
                TABLE,
                sa.Column(
                    name, sa.Boolean(), nullable=False, server_default=sa.false()
                ),
            )


def downgrade():
    bind = op.get_bind()
    existing = _columns(bind)
    checks = [
        f"{name} IS NOT NULL"
        for name in ("measured_entry", "exception_at")
        if name in existing
    ] + [f"{name}" for name in FLAGS if name in existing]
    if checks:
        held = bind.execute(
            sa.text(f"SELECT count(*) FROM {TABLE} WHERE " + " OR ".join(checks))
        ).scalar()
        if held:
            raise RuntimeError(
                f"Refusing to downgrade b6e1d4f9a207: {held} ITP line(s) hold a "
                "reading as typed, a written exception or a reading rule. Back "
                "them up and clear them deliberately first."
            )
    for name in (*FLAGS, *(n for n, _ in reversed(TEXT_COLUMNS))):
        if name in existing:
            op.drop_column(TABLE, name)
