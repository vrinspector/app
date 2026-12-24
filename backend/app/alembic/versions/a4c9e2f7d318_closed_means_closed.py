"""Closed means closed (rebuild increment 25, owner decision C)

Additive and guarded; no existing row changes.

* ``inspection_amendments`` — one row per reopening of a signed-off
  inspection: the earlier sign-off (who, when), who reopened it, when and
  why, and the signed version (``signed_version`` JSONB) with its SHA-256.
* ``itp_item_comments`` — dated, attributed comments on ITP lines (a signed
  line's notes are locked; later remarks go here).
* Both are append-only: a ``BEFORE UPDATE`` guard refuses any change, and a
  ``BEFORE DELETE`` guard refuses removal while the parent row exists.
* ``BEFORE DELETE`` guards repeat the API's deletion rules, so a forgotten
  check fails closed: a project holding a signed-off inspection, sign-off
  history or an ITP signature; a signed-off inspection or one with history;
  a finding or photo of a signed-off inspection; a photo of a signed ITP line;
  a drawing or pin carrying a pin of a signed-off finding or a signed line.
  Child guards let a parent's own cascade through (as the increment 12
  guards do); the parent's guard decides.

Downgrade refuses while either table holds rows.

Revision ID: a4c9e2f7d318
Revises: f8c3a6d1b725
Create Date: 2026-12-23 02:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "a4c9e2f7d318"
down_revision = "f8c3a6d1b725"
branch_labels = None
depends_on = None

AMENDMENTS = "inspection_amendments"
COMMENTS = "itp_item_comments"

SIGNED_PIN = """(
    EXISTS (
        SELECT 1 FROM findings f JOIN inspections i ON i.id = f.inspection_id
        WHERE f.id = {pin}.finding_id AND i.inspection_status = 'closed'
    )
    OR EXISTS (
        SELECT 1 FROM itp_signatures s WHERE s.itp_item_id = {pin}.itp_item_id
    )
)"""

DELETE_GUARDS = (
    (
        "vri_guard_project_delete",
        "projects",
        """EXISTS (
               SELECT 1 FROM inspections i
               WHERE i.project_id = OLD.id AND (
                   i.inspection_status = 'closed'
                   OR EXISTS (
                       SELECT 1 FROM inspection_amendments a
                       WHERE a.inspection_id = i.id
                   )
               )
           )
           OR EXISTS (
               SELECT 1 FROM itp_signatures s
               JOIN project_itps p ON p.id = s.project_itp_id
               WHERE p.project_id = OLD.id
           )""",
        "project % holds signed records and cannot be deleted; archive it",
    ),
    (
        "vri_guard_inspection_delete",
        "inspections",
        """EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
           AND (
               OLD.inspection_status = 'closed'
               OR EXISTS (
                   SELECT 1 FROM inspection_amendments WHERE inspection_id = OLD.id
               )
           )""",
        "inspection % is signed off or has sign-off history and cannot be deleted",
    ),
    (
        "vri_guard_finding_delete",
        "findings",
        """EXISTS (
               SELECT 1 FROM inspections
               WHERE id = OLD.inspection_id AND inspection_status = 'closed'
           )""",
        "finding % belongs to a signed-off inspection and cannot be deleted",
    ),
    (
        "vri_guard_photo_delete",
        "photos",
        """EXISTS (
               SELECT 1 FROM inspections
               WHERE id = OLD.inspection_id AND inspection_status = 'closed'
           )
           OR (
               EXISTS (SELECT 1 FROM itp_items WHERE id = OLD.itp_item_id)
               AND EXISTS (
                   SELECT 1 FROM itp_signatures WHERE itp_item_id = OLD.itp_item_id
               )
           )""",
        "photo % is part of a signed record and cannot be deleted",
    ),
    (
        "vri_guard_drawing_delete",
        "drawings",
        """EXISTS (SELECT 1 FROM projects WHERE id = OLD.project_id)
           AND EXISTS (
               SELECT 1 FROM inspection_pins p
               WHERE p.drawing_id = OLD.id AND """
        + SIGNED_PIN.format(pin="p")
        + ")",
        "drawing % carries pins of signed records and cannot be deleted",
    ),
    (
        "vri_guard_pin_delete",
        "inspection_pins",
        "EXISTS (SELECT 1 FROM drawings WHERE id = OLD.drawing_id) AND "
        + SIGNED_PIN.format(pin="OLD"),
        "pin % marks a signed record and cannot be deleted",
    ),
    (
        "vri_guard_amendment_delete",
        AMENDMENTS,
        "EXISTS (SELECT 1 FROM inspections WHERE id = OLD.inspection_id)",
        "inspection amendment % is part of the record and cannot be deleted",
    ),
    (
        "vri_guard_comment_delete",
        COMMENTS,
        "EXISTS (SELECT 1 FROM itp_items WHERE id = OLD.itp_item_id)",
        "ITP line comment % is part of the record and cannot be deleted",
    ),
)

UPDATE_GUARDS = (
    (
        "vri_guard_amendment_update",
        AMENDMENTS,
        "inspection amendment % cannot be changed",
    ),
    ("vri_guard_comment_update", COMMENTS, "ITP line comment % cannot be changed"),
)


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _id_columns():
    return [
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "public_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
    ]


def _created_at(name):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def upgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    if AMENDMENTS not in tables:
        op.create_table(
            AMENDMENTS,
            *_id_columns(),
            sa.Column(
                "inspection_id",
                sa.Integer(),
                sa.ForeignKey("inspections.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("signed_off_by", sa.String(length=255), nullable=True),
            sa.Column("signed_off_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("reopened_by", sa.String(length=255), nullable=False),
            sa.Column("reopened_by_sub", sa.String(length=255), nullable=True),
            _created_at("reopened_at"),
            sa.Column("signed_version", postgresql.JSONB(), nullable=False),
            sa.Column("digest", sa.String(length=64), nullable=False),
            sa.UniqueConstraint(
                "public_id", name="inspection_amendments_public_id_key"
            ),
            sa.CheckConstraint(
                "char_length(btrim(reason)) > 0",
                name="ck_inspection_amendments_reason",
            ),
            sa.CheckConstraint(
                "char_length(digest) = 64", name="ck_inspection_amendments_digest"
            ),
        )
    op.create_index(
        "ix_inspection_amendments_inspection_id",
        AMENDMENTS,
        ["inspection_id"],
        if_not_exists=True,
    )
    if COMMENTS not in tables:
        op.create_table(
            COMMENTS,
            *_id_columns(),
            sa.Column(
                "itp_item_id",
                sa.Integer(),
                sa.ForeignKey("itp_items.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("author", sa.String(length=255), nullable=False),
            sa.Column("author_sub", sa.String(length=255), nullable=True),
            _created_at("created_at"),
            sa.UniqueConstraint("public_id", name="itp_item_comments_public_id_key"),
            sa.CheckConstraint(
                "char_length(btrim(body)) > 0", name="ck_itp_item_comments_body"
            ),
        )
    op.create_index(
        "ix_itp_item_comments_itp_item_id",
        COMMENTS,
        ["itp_item_id"],
        if_not_exists=True,
    )

    for function, table, condition, message in DELETE_GUARDS:
        op.execute(
            f"""
            CREATE OR REPLACE FUNCTION {function}() RETURNS trigger AS $$
            BEGIN
                IF {condition} THEN
                    RAISE EXCEPTION '{message}', OLD.id
                        USING ERRCODE = 'restrict_violation';
                END IF;
                RETURN OLD;
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(f"DROP TRIGGER IF EXISTS {function} ON {table}")
        op.execute(
            f"CREATE TRIGGER {function} BEFORE DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    for function, table, message in UPDATE_GUARDS:
        op.execute(
            f"""
            CREATE OR REPLACE FUNCTION {function}() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION '{message}', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(f"DROP TRIGGER IF EXISTS {function} ON {table}")
        op.execute(
            f"CREATE TRIGGER {function} BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )


def downgrade():
    bind = op.get_bind()
    tables = _tables(bind)
    for table in (AMENDMENTS, COMMENTS):
        if table in tables:
            count = bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar()
            if count:
                raise RuntimeError(
                    f"Refusing to downgrade a4c9e2f7d318: {table} holds {count} "
                    "rows (part of the signed record). Back it up and clear it "
                    "deliberately first."
                )
    for function, table, *_ in (*DELETE_GUARDS, *UPDATE_GUARDS):
        if table in tables:
            op.execute(f"DROP TRIGGER IF EXISTS {function} ON {table}")
        op.execute(f"DROP FUNCTION IF EXISTS {function}()")
    for table, index in (
        (COMMENTS, "ix_itp_item_comments_itp_item_id"),
        (AMENDMENTS, "ix_inspection_amendments_inspection_id"),
    ):
        if table in tables:
            op.drop_index(index, table_name=table, if_exists=True)
            op.drop_table(table)
