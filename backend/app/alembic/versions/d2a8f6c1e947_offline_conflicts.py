"""Offline conflicts are never silent (rebuild increment 30)

Additive and guarded; no existing value changes.

* ``row_version`` (INTEGER NOT NULL DEFAULT 1) and ``updated_by`` on the four
  tables a phone edits offline: ``inspections``, ``findings``,
  ``inspection_pins`` and ``itp_items``. A ``BEFORE UPDATE`` trigger moves
  ``row_version`` on by one on every update that changes the row, whatever
  the update sets it to, so the number is the server's and cannot be forged.
  Existing rows start at 1.
* New table ``sync_conflicts``: an offline edit that was made against a
  version the server has since moved past (or against a record that was
  signed or replaced meanwhile) is kept here with both values, who made each
  and when, until someone on the project decides. Nothing is merged
  automatically.

Downgrade refuses while any conflict is on record: dropping them would lose
the offline values they keep.

Revision ID: d2a8f6c1e947
Revises: c9f4e7a2b318
Create Date: 2026-12-30 02:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "d2a8f6c1e947"
down_revision = "c9f4e7a2b318"
branch_labels = None
depends_on = None

VERSIONED = ("inspections", "findings", "inspection_pins", "itp_items")
TABLE = "sync_conflicts"
FUNCTION = "vri_bump_row_version"

BUMP_FUNCTION = f"""
CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF ROW(NEW.*) IS DISTINCT FROM ROW(OLD.*) THEN
        NEW.row_version := OLD.row_version + 1;
    ELSE
        NEW.row_version := OLD.row_version;
    END IF;
    RETURN NEW;
END;
$$
"""


def _trigger(table: str) -> str:
    return f"trg_{table}_row_version"


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _has_trigger(bind, table: str) -> bool:
    return bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE c.relname = :table AND t.tgname = :name"
            ),
            {"table": table, "name": _trigger(table)},
        ).scalar()
    )


def upgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    op.execute(BUMP_FUNCTION)
    for table in VERSIONED:
        if table not in tables:
            continue
        columns = _columns(bind, table)
        if "row_version" not in columns:
            op.add_column(
                table,
                sa.Column(
                    "row_version",
                    sa.Integer(),
                    nullable=False,
                    server_default=sa.text("1"),
                ),
            )
        if "updated_by" not in columns:
            op.add_column(table, sa.Column("updated_by", sa.String(length=255)))
        if not _has_trigger(bind, table):
            op.execute(
                f"CREATE TRIGGER {_trigger(table)} BEFORE UPDATE ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()"
            )

    if TABLE in tables:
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
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("table_name", sa.String(length=30), nullable=False),
        sa.Column("row_id", sa.Integer(), nullable=False),
        sa.Column("operation", sa.String(length=10), nullable=False),
        sa.Column("reason", sa.String(length=20), nullable=False),
        sa.Column("label", sa.String(length=255)),
        sa.Column("base_version", sa.Integer()),
        sa.Column("server_version", sa.Integer()),
        sa.Column("server_values", postgresql.JSONB(), nullable=False),
        sa.Column("server_by", sa.String(length=255)),
        sa.Column("server_at", sa.DateTime(timezone=True)),
        sa.Column("offline_values", postgresql.JSONB(), nullable=False),
        sa.Column("offline_by", sa.String(length=255)),
        sa.Column("offline_by_sub", sa.String(length=255), nullable=False),
        sa.Column("offline_at", sa.DateTime(timezone=True)),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'open'"),
        ),
        sa.Column("resolution", sa.String(length=20)),
        sa.Column("resolution_note", sa.Text()),
        sa.Column("resolved_by", sa.String(length=255)),
        sa.Column("resolved_by_sub", sa.String(length=255)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("public_id", name="sync_conflicts_public_id_key"),
        sa.CheckConstraint(
            "table_name IN ('inspections', 'findings', 'inspection_pins', "
            "'itp_items')",
            name="ck_sync_conflicts_table",
        ),
        sa.CheckConstraint(
            "operation IN ('edit', 'delete')", name="ck_sync_conflicts_operation"
        ),
        sa.CheckConstraint(
            "reason IN ('changed', 'signed', 'superseded')",
            name="ck_sync_conflicts_reason",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'resolved')", name="ck_sync_conflicts_status"
        ),
        sa.CheckConstraint(
            "(status = 'open' AND resolution IS NULL AND resolved_at IS NULL) OR "
            "(status = 'resolved' AND resolution IN ('kept_server', 'used_offline') "
            "AND resolved_at IS NOT NULL)",
            name="ck_sync_conflicts_resolution",
        ),
    )
    op.create_index(
        "ix_sync_conflicts_project_status", TABLE, ["project_id", "status"]
    )
    op.create_index("ix_sync_conflicts_row", TABLE, ["table_name", "row_id"])


def downgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    if TABLE in tables:
        held = bind.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
        if held:
            raise RuntimeError(
                f"Refusing to downgrade d2a8f6c1e947: {held} offline conflict(s) "
                "are on record with values that exist nowhere else. Back them "
                "up and clear them deliberately first."
            )
        op.drop_table(TABLE)
    for table in VERSIONED:
        if table not in tables:
            continue
        op.execute(f"DROP TRIGGER IF EXISTS {_trigger(table)} ON {table}")
        columns = _columns(bind, table)
        if "updated_by" in columns:
            op.drop_column(table, "updated_by")
        if "row_version" in columns:
            op.drop_column(table, "row_version")
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")
