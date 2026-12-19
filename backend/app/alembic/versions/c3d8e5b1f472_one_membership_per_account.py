"""One membership per Auth0 account and project (rebuild increment 22)

Adds the partial unique index ``uq_project_members_sub`` on
``project_members (project_id, user_sub)`` where ``user_sub`` is set, so an
account cannot hold two memberships (with two roles) of one project. No
column or row changes.

If the database already holds such duplicates the migration stops and lists
them instead of choosing one: which role is right is the owner's decision.
The live database cannot have any (``user_sub`` is new in the rebuild).

Revision ID: c3d8e5b1f472
Revises: a1f6c3d9e715
Create Date: 2026-12-18 07:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c3d8e5b1f472"
down_revision = "a1f6c3d9e715"
branch_labels = None
depends_on = None

INDEX = "uq_project_members_sub"


def upgrade():
    bind = op.get_bind()
    duplicates = bind.execute(
        sa.text(
            "SELECT project_id, array_agg(id ORDER BY id) FROM project_members "
            "WHERE user_sub IS NOT NULL GROUP BY project_id, user_sub "
            "HAVING count(*) > 1 ORDER BY project_id"
        )
    ).all()
    if duplicates:
        listed = "; ".join(f"project {p}: members {ids}" for p, ids in duplicates)
        raise RuntimeError(
            f"Duplicate memberships, nothing changed. Keep one of each: {listed}"
        )
    op.create_index(
        INDEX,
        "project_members",
        ["project_id", "user_sub"],
        unique=True,
        postgresql_where=sa.text("user_sub IS NOT NULL"),
        if_not_exists=True,
    )


def downgrade():
    op.drop_index(INDEX, table_name="project_members", if_exists=True)
