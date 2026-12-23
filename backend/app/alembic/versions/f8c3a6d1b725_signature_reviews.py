"""Signatures cover exactly what was reviewed (rebuild increment 24)

Additive and guarded.

* ``sign_reviews`` — what a signer was shown: the ready lines' criteria,
  results, values, conditions, notes, recorder, roles, linked drawing
  revisions and evidence checksums (``content`` JSONB) and its SHA-256
  (``digest``). Written when a signing link is opened and for each in-app
  signature.
* ``itp_signatures.review_id`` — the review a signature covers (NULL on
  signatures made before this increment).
* ``itp_items.result_recorded_by`` / ``result_recorded_by_sub`` /
  ``result_recorded_at`` — who last recorded a line's result (owner decision A:
  that person cannot release the line's hold point). NULL on lines recorded
  before this increment: their hold points wait until the result is recorded
  again. No existing row changes.

Downgrade refuses while any review exists (signed records would lose what was
reviewed) or any line has a known recorder.

Revision ID: f8c3a6d1b725
Revises: d7f2b9c4e183
Create Date: 2026-12-22 07:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "f8c3a6d1b725"
down_revision = "d7f2b9c4e183"
branch_labels = None
depends_on = None

TABLE = "sign_reviews"
ITEM_COLUMNS = {
    "result_recorded_by": sa.String(length=255),
    "result_recorded_by_sub": sa.String(length=255),
    "result_recorded_at": sa.DateTime(timezone=True),
}
INDEXES = {
    "ix_sign_reviews_project_id": "project_id",
    "ix_sign_reviews_external_token_id": "external_token_id",
    "ix_sign_reviews_signoff_role_id": "signoff_role_id",
}
SIG_FK = "itp_signatures_review_id_fkey"
SIG_INDEX = "ix_itp_signatures_review_id"


def _columns(bind, table):
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    existing = _columns(bind, "itp_items")
    for name, type_ in ITEM_COLUMNS.items():
        if name not in existing:
            op.add_column("itp_items", sa.Column(name, type_, nullable=True))

    if TABLE not in set(sa.inspect(bind).get_table_names()):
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
            sa.Column(
                "external_token_id",
                sa.Integer(),
                sa.ForeignKey("external_sign_tokens.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "signoff_role_id",
                sa.Integer(),
                sa.ForeignKey("signoff_roles.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("role_name", sa.String(length=255), nullable=False),
            sa.Column("method", sa.String(length=20), nullable=False),
            sa.Column("content", postgresql.JSONB(), nullable=False),
            sa.Column("digest", sa.String(length=64), nullable=False),
            sa.Column(
                "line_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("reviewed_by", sa.String(length=255), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.UniqueConstraint("public_id", name="sign_reviews_public_id_key"),
            sa.CheckConstraint(
                "char_length(digest) = 64", name="ck_sign_reviews_digest"
            ),
        )
    for name, column in INDEXES.items():
        op.create_index(name, TABLE, [column], if_not_exists=True)

    if "review_id" not in _columns(bind, "itp_signatures"):
        op.add_column(
            "itp_signatures", sa.Column("review_id", sa.Integer(), nullable=True)
        )
        op.create_foreign_key(
            SIG_FK,
            "itp_signatures",
            TABLE,
            ["review_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index(SIG_INDEX, "itp_signatures", ["review_id"], if_not_exists=True)


def downgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if TABLE in tables:
        count = bind.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
        if count:
            raise RuntimeError(
                f"Refusing to downgrade f8c3a6d1b725: {TABLE} holds {count} rows "
                "(what signers reviewed). Back it up and clear it deliberately first."
            )
    existing = _columns(bind, "itp_items")
    if "result_recorded_by" in existing:
        count = bind.execute(
            sa.text(
                "SELECT count(*) FROM itp_items WHERE result_recorded_by IS NOT NULL "
                "OR result_recorded_by_sub IS NOT NULL"
            )
        ).scalar()
        if count:
            raise RuntimeError(
                f"Refusing to downgrade f8c3a6d1b725: {count} line(s) record who "
                "recorded their result. Clear them deliberately first."
            )
    op.drop_index(SIG_INDEX, table_name="itp_signatures", if_exists=True)
    if "review_id" in _columns(bind, "itp_signatures"):
        op.drop_constraint(SIG_FK, "itp_signatures", type_="foreignkey")
        op.drop_column("itp_signatures", "review_id")
    if TABLE in tables:
        for name in INDEXES:
            op.drop_index(name, table_name=TABLE, if_exists=True)
        op.drop_table(TABLE)
    for name in reversed(ITEM_COLUMNS):
        if name in existing:
            op.drop_column("itp_items", name)
