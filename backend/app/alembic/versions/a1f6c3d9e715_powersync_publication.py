"""PowerSync publication for offline sync (rebuild increment 18)

PRD v2.63 Block 11: phones keep a local SQLite copy of their projects through
PowerSync, which reads the app database's changes by logical replication. It
reads only the tables named in a publication; this revision creates that
publication, ``powersync``, for exactly the tables ``powersync/sync-config.yaml``
syncs. No table, column or row changes.

* Upgrade creates the publication and marks it with a comment (``MARKER``)
  so later runs know it is the app's. A publication of that name carrying the
  mark has its table list reset (idempotent). One without the mark was made
  by someone else and is **left exactly as it is** (increment 27): the
  migration logs a warning and the preflight (``python -m app.preflight``)
  reports it as an error until the owner decides. If the migrating role may
  not create publications (it needs CREATE on the database and ownership of
  the tables), it logs a warning and carries on, so the API still deploys;
  the preflight then reports the publication as missing, and the owner runs
  ``powersync/README.md`` → "Publication" as a privileged user at RG-3.
* Downgrade drops the publication only if it carries the mark.

Corrected in place in increment 27 (it used to reset any publication of that
name). No deployed database has run this revision (deployment is off); a
local database migrated before the change shows "not created by the app" in
the preflight until it is recreated (``docker compose down -v``).

Logical replication also needs ``wal_level = logical`` (on RDS:
``rds.logical_replication = 1``) and a role with REPLICATION for the service;
both are server settings, not migrations, and are owner actions at RG-3.

Revision ID: a1f6c3d9e715
Revises: b7d4e1f9a206
Create Date: 2026-11-14 07:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a1f6c3d9e715"
down_revision = "b7d4e1f9a206"
branch_labels = None
depends_on = None

PUBLICATION = "powersync"
# The mark on the publication this revision creates; the preflight reads it
# (app/preflight/schema.py, kept equal by a test).
MARKER = "vr-inspector: created by migration a1f6c3d9e715"

# Frozen copy of the synced tables (tests/alembic checks it against
# powersync/sync-config.yaml). Add a table here and in the sync config
# together, in a new revision.
TABLES = (
    "projects",
    "project_members",
    "inspections",
    "findings",
    "photos",
    "drawings",
    "inspection_pins",
    "project_areas",
    "project_itps",
    "itp_items",
    "signoff_roles",
)


def upgrade():
    table_list = ", ".join(f"public.{name}" for name in TABLES)
    op.execute(
        f"""
        DO $$
        DECLARE
            pub_oid oid;
        BEGIN
            SELECT oid INTO pub_oid FROM pg_publication
                WHERE pubname = '{PUBLICATION}';
            IF pub_oid IS NULL THEN
                EXECUTE 'CREATE PUBLICATION {PUBLICATION} FOR TABLE {table_list}';
                EXECUTE 'COMMENT ON PUBLICATION {PUBLICATION} IS ''{MARKER}''';
            ELSIF obj_description(pub_oid, 'pg_publication') = '{MARKER}' THEN
                EXECUTE 'ALTER PUBLICATION {PUBLICATION} SET TABLE {table_list}';
            ELSE
                RAISE WARNING 'Publication {PUBLICATION} exists but was not '
                    'created by this app; left unchanged. The preflight '
                    'reports it.';
            END IF;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE WARNING 'Publication {PUBLICATION} not created: the migrating '
                'role lacks the privilege. Offline sync needs it; see '
                'powersync/README.md (Publication).';
        END
        $$;
        """
    )
    row = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT obj_description(oid, 'pg_publication') FROM pg_publication "
                "WHERE pubname = :name"
            ),
            {"name": PUBLICATION},
        )
        .first()
    )
    log = logging.getLogger("alembic.runtime.migration")
    if row is None:
        log.warning(
            "Publication %s not created: the migrating role lacks the privilege. "
            "Offline sync needs it; see powersync/README.md (Publication).",
            PUBLICATION,
        )
    elif row[0] != MARKER:
        log.warning(
            "Publication %s exists but was not created by this app; left "
            "unchanged. Run python -m app.preflight.",
            PUBLICATION,
        )


def downgrade():
    # Only the app's own publication; someone else's stays.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_publication WHERE pubname = '{PUBLICATION}'
                AND obj_description(oid, 'pg_publication') = '{MARKER}'
            ) THEN
                EXECUTE 'DROP PUBLICATION {PUBLICATION}';
            END IF;
        END
        $$;
        """
    )
