"""Offline retries never duplicate (rebuild increment 29)

Additive and guarded; no existing row changes.

New table ``client_operations``: one row per create (inspection, finding,
pin, photo) sent with an operation id, written in the same transaction as the
record it made. Unique per account (``user_sub``, ``operation_id``), so two
tries of one create can never both commit. ``result_id`` has no foreign key:
deleting the record keeps the row.

Downgrade refuses while any operation is on record: without them a device
still retrying an old create could make it twice.

Revision ID: c9f4e7a2b318
Revises: b6e1d4f9a207
Create Date: 2026-12-29 02:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "c9f4e7a2b318"
down_revision = "b6e1d4f9a207"
branch_labels = None
depends_on = None

TABLE = "client_operations"


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def upgrade():
    bind = op.get_bind()
    if TABLE in _tables(bind):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "public_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_sub", sa.String(length=255), nullable=False),
        sa.Column("operation_id", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("result_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("public_id", name="client_operations_public_id_key"),
        sa.UniqueConstraint(
            "user_sub", "operation_id", name="uq_client_operations_user_operation"
        ),
        sa.CheckConstraint(
            "kind IN ('inspection', 'finding', 'pin', 'photo')",
            name="ck_client_operations_kind",
        ),
        sa.CheckConstraint(
            "char_length(request_digest) = 64",
            name="ck_client_operations_digest",
        ),
    )


def downgrade():
    bind = op.get_bind()
    if TABLE not in _tables(bind):
        return
    held = bind.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
    if held:
        raise RuntimeError(
            f"Refusing to downgrade c9f4e7a2b318: {held} offline operation(s) "
            "are on record; without them a device still retrying could create "
            "a record twice. Back them up and clear them deliberately first."
        )
    op.drop_table(TABLE)
