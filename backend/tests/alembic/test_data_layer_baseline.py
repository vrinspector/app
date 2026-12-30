"""Increment 03 acceptance: the Alembic baseline matches the models and applies
cleanly both to an empty database and to a copy of the legacy (pre-Alembic)
staging schema without touching existing rows.
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, make_url, text
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.models import DOMAIN_TABLES, LEGACY_TABLES, SQLModel
from tests.utils.db import (
    LEGACY_SCHEMA_SQL,
    load_sql_file,
    run_alembic,
    scratch_database,
)

BASELINE_REVISION = "b7d3e9a1c204"
# The revision before the baseline: downgrading to it removes every domain table.
PRE_BASELINE_REVISION = "3f1c2d9a8b70"
# Head of the chain (later increments add tables on top of the baseline).
HEAD_REVISION = "d2a8f6c1e947"
OPERATIONS_REVISION = "c9f4e7a2b318"
# The measurement revision (increment 26), just below head.
MEASUREMENT_REVISION = "b6e1d4f9a207"
# The closed-records revision (increment 25), just below head.
CLOSED_REVISION = "a4c9e2f7d318"
# The signature-review revision (increment 24), just below head.
REVIEW_REVISION = "f8c3a6d1b725"
# The verified-photo revision (increment 23), just below head.
PHOTO_REVISION = "d7f2b9c4e183"
# The one-membership revision (increment 22), just below head.
MEMBERSHIP_REVISION = "c3d8e5b1f472"
# The PowerSync publication revision (increment 18), just below head.
PUBLICATION_REVISION = "a1f6c3d9e715"
# The public ITP generator revision (increment 17), just below head.
PUBLIC_ITP_REVISION = "b7d4e1f9a206"
# The AI report drafting + ITP import revision (increment 16), just below head.
AI_REPORT_IMPORT_REVISION = "a5e2c8f4d913"
# The AI capture revision (increment 15), just below head.
AI_CAPTURE_REVISION = "f1c7a3e8b524"
# The drawing-revision revision (increment 14.5), just below head.
DRAWING_REVISION = "e4a7c9b2d816"
# The external sign-off revision (increment 14), just below head.
SIGNOFF_REVISION = "d8b3f5a2c614"
# The release-result revision (increment 13.9), just below head.
RELEASE_REVISION = "c6f1a8d3e529"
# The document-number / three-shot revision (increment 13.8), just below head.
DOC_NUMBER_REVISION = "b2e6f9c4d817"
# The line-evidence revision (increment 13.6), just below head.
LINE_EVIDENCE_REVISION = "a9d4c2e7f318"
# The revision before the email log (increment 13.5).
PRE_EMAIL_REVISION = "e7c2a9f4b613"
# The revision before the ITP migration (increment 12).
PRE_ITP_REVISION = "d5a1b7c3e902"

LEGACY_SEED = """
INSERT INTO projects (name, client, location, status, created_by)
    VALUES ('Legacy Plant', 'PGE', 'Greenwood, SC', 'active', 'owner@example.com');
INSERT INTO project_members (project_id, user_email, role)
    VALUES (1, 'owner@example.com', 'owner'), (1, 'field@example.com', 'inspector');
INSERT INTO inspections (project_id, title, inspection_type, inspector)
    VALUES (1, 'Site walk 1', 'piping', 'owner@example.com');
INSERT INTO findings (inspection_id, title, priority, status)
    VALUES (1, 'Missing bolt', 'high', 'open');
INSERT INTO photos (inspection_id, s3_key, filename, uploaded_by)
    VALUES (1, 'photos/1/abc.jpg', 'abc.jpg', 'owner@example.com');
INSERT INTO drawings (project_id, title, drawing_number, discipline, filename,
                      s3_key, file_type, uploaded_by)
    VALUES (1, 'P&ID-001', 'P&ID-001', 'pid', 'pid.pdf',
            'drawings/projects/1/abc.pdf', 'pdf', 'owner@example.com');
INSERT INTO inspection_pins (drawing_id, finding_id, x_pct, y_pct, status, created_by)
    VALUES (1, 1, 42.5, 67.1, 'punch_item', 'owner@example.com'),
           (1, NULL, 10.0, 20.0, 'verified', 'owner@example.com');
"""


def _material_diffs(url: str) -> list[object]:
    """Autogenerate diff between the live DB and the models, minus cosmetics.

    Ignored: column comments (the legacy DB comment matches, other DBs may
    not carry one) and the *name* of an equivalent unique constraint (the
    legacy table has an unnamed `(project_id, user_email)` constraint).
    """
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            ctx = MigrationContext.configure(
                conn,
                opts={"compare_type": True, "compare_server_default": True},
            )
            diffs = compare_metadata(ctx, SQLModel.metadata)
    finally:
        engine.dispose()

    material: list[object] = []
    removed_unique: set[tuple[str, tuple[str, ...]]] = set()
    added_unique: set[tuple[str, tuple[str, ...]]] = set()
    for diff in diffs:
        if isinstance(diff, list):  # grouped column-level changes
            inner = [d for d in diff if d[0] != "modify_comment"]
            if inner:
                material.append(inner)
            continue
        kind = diff[0]
        if kind in {"remove_constraint", "add_constraint"}:
            constraint = diff[1]
            key = (
                constraint.table.name,
                tuple(c.name for c in constraint.columns),
            )
            (removed_unique if kind == "remove_constraint" else added_unique).add(key)
            continue
        material.append(diff)
    # A rename shows up as remove+add of the same column set: not material.
    for key in removed_unique ^ added_unique:
        material.append(("unique_constraint_mismatch", key))
    return material


def _columns(url: str, table: str) -> dict[str, dict[str, object]]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return {c["name"]: c for c in inspect(conn).get_columns(table)}
    finally:
        engine.dispose()


def _scalar(url: str, sql: str) -> object:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    finally:
        engine.dispose()


@pytest.fixture
def fresh_db() -> Iterator[str]:
    with scratch_database(f"vri_test_fresh_{os.getpid()}") as url:
        yield url


@pytest.fixture
def legacy_db() -> Iterator[str]:
    """A database shaped like staging before the rebuild, with sample rows."""
    with scratch_database(f"vri_test_legacy_{os.getpid()}") as url:
        load_sql_file(url, LEGACY_SCHEMA_SQL)
        engine = create_engine(url, isolation_level="AUTOCOMMIT")
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql(LEGACY_SEED)
        finally:
            engine.dispose()
        yield url


def test_migration_chain_has_one_head() -> None:
    # `alembic heads` needs no database; it reads the versions directory.
    result = run_alembic(str(settings.DATABASE_URL), "heads")
    assert result.returncode == 0, result.stderr
    assert HEAD_REVISION in result.stdout
    assert "(head)" in result.stdout and result.stdout.count("(head)") == 1


def test_fresh_database_upgrade_matches_models(fresh_db: str) -> None:
    result = run_alembic(fresh_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr

    engine = create_engine(fresh_db)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
    finally:
        engine.dispose()
    assert set(DOMAIN_TABLES) <= tables
    assert "user" not in tables  # identity is Auth0, no local users table

    assert _material_diffs(fresh_db) == []

    # Round trip: downgrade the (empty) domain tables and come back.
    result = run_alembic(fresh_db, "downgrade", PRE_BASELINE_REVISION)
    assert result.returncode == 0, result.stderr
    engine = create_engine(fresh_db)
    try:
        with engine.connect() as conn:
            assert not set(DOMAIN_TABLES) & set(inspect(conn).get_table_names())
    finally:
        engine.dispose()
    result = run_alembic(fresh_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert _material_diffs(fresh_db) == []


def test_legacy_database_upgrade_is_additive(legacy_db: str) -> None:
    # Only the legacy tables exist before the upgrade; the rebuild's own
    # tables (inspection_reports) are created by it.
    before = {
        table: _scalar(legacy_db, f"SELECT count(*) FROM {table}")
        for table in LEGACY_TABLES
    }
    assert before["inspection_pins"] == 2

    result = run_alembic(legacy_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr

    # No rows lost, legacy integer ids untouched.
    after = {
        table: _scalar(legacy_db, f"SELECT count(*) FROM {table}")
        for table in LEGACY_TABLES
    }
    assert after == before
    assert _scalar(legacy_db, "SELECT id FROM projects") == 1

    # Rebuild additions back-filled on existing rows.
    for table in DOMAIN_TABLES:
        cols = _columns(legacy_db, table)
        assert "public_id" in cols, table
        assert cols["public_id"]["nullable"] is False
        nulls = _scalar(
            legacy_db, f"SELECT count(*) FROM {table} WHERE public_id IS NULL"
        )
        assert nulls == 0, table
        distinct = _scalar(legacy_db, f"SELECT count(DISTINCT public_id) FROM {table}")
        assert distinct == after.get(table, 0), table
    pin_public_id = _scalar(
        legacy_db, "SELECT public_id FROM inspection_pins WHERE id = 1"
    )
    assert isinstance(pin_public_id, uuid.UUID)
    assert _scalar(legacy_db, "SELECT min(page_number) FROM inspection_pins") == 1
    assert "user_sub" in _columns(legacy_db, "project_members")
    assert (
        _scalar(
            legacy_db, "SELECT count(*) FROM project_members WHERE user_sub IS NULL"
        )
        == 2
    )

    # Legacy FK semantics intact: deleting a finding detaches its pin,
    # deleting a project cascades through everything.
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text("DELETE FROM findings WHERE id = 1"))
            assert (
                conn.execute(
                    text("SELECT finding_id FROM inspection_pins WHERE id = 1")
                ).scalar()
                is None
            )
            conn.execute(text("DELETE FROM projects WHERE id = 1"))
            for table in DOMAIN_TABLES:
                assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0
    finally:
        engine.dispose()

    # The reconciled legacy database now matches the models.
    assert _material_diffs(legacy_db) == []

    # Running the baseline again is a no-op (idempotent on an upgraded DB).
    result = run_alembic(legacy_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr


def test_itp_migration_is_additive_and_refuses_to_lose_itp_data(legacy_db: str) -> None:
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0

    # Existing pins are untouched and start unlinked.
    pins = _columns(legacy_db, "inspection_pins")
    assert pins["itp_item_id"]["nullable"] is True
    assert (
        _scalar(
            legacy_db, "SELECT count(*) FROM inspection_pins WHERE itp_item_id IS NULL"
        )
        == 2
    )

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO project_itps (project_id, title, body)
                       VALUES (1, 'Concrete pour', '{}');
                   INSERT INTO itp_items (project_itp_id, requirement, classification)
                       VALUES (1, 'Rebar checked', 'hold');
                   UPDATE inspection_pins SET itp_item_id = 1 WHERE id = 1;"""
            )
            result = run_alembic(legacy_db, "downgrade", PRE_ITP_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade" in (result.stderr + result.stdout)
            assert _scalar(legacy_db, "SELECT count(*) FROM project_itps") == 1

            # Once the link and the rows are cleared deliberately, the downgrade
            # goes through and removes the guards too.
            conn.execute(text("UPDATE inspection_pins SET itp_item_id = NULL"))
            conn.execute(text("DELETE FROM project_itps"))
    finally:
        engine.dispose()
    result = run_alembic(legacy_db, "downgrade", PRE_ITP_REVISION)
    assert result.returncode == 0, result.stderr
    assert "itp_item_id" not in _columns(legacy_db, "inspection_pins")
    assert (
        _scalar(
            legacy_db, "SELECT count(*) FROM pg_proc WHERE proname LIKE 'vri_guard_%'"
        )
        == 0
    )


def test_email_log_migration_is_additive_and_guarded(legacy_db: str) -> None:
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    cols = _columns(legacy_db, "email_send_log")
    assert cols["project_id"]["nullable"] is True
    assert cols["status"]["nullable"] is False

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO email_send_log
                       (project_id, email_type, related_id, recipient, subject)
                       VALUES (1, 'member_invite', 2, 'field@example.com', 'Hi')"""
            )
            # Unknown statuses are refused by the check constraint.
            try:
                conn.exec_driver_sql("UPDATE email_send_log SET status = 'bounced'")
            except Exception as exc:  # noqa: BLE001
                assert "ck_email_send_log_status" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("status check constraint missing")
            result = run_alembic(legacy_db, "downgrade", PRE_EMAIL_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade f3b8d1c6a425" in (
                result.stderr + result.stdout
            )
            conn.execute(text("DELETE FROM email_send_log"))
    finally:
        engine.dispose()
    result = run_alembic(legacy_db, "downgrade", PRE_EMAIL_REVISION)
    assert result.returncode == 0, result.stderr
    engine = create_engine(legacy_db)
    try:
        with engine.connect() as conn:
            assert "email_send_log" not in inspect(conn).get_table_names()
    finally:
        engine.dispose()
    # And back up again cleanly.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_downgrade_refuses_to_drop_populated_tables(legacy_db: str) -> None:
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0

    result = run_alembic(legacy_db, "downgrade", PRE_BASELINE_REVISION)
    assert result.returncode != 0
    assert "Refusing to downgrade" in (result.stderr + result.stdout)
    # Nothing was dropped: the refusal rolls the whole downgrade back, so even
    # the (empty) reports table is still there and the version is unchanged.
    assert _scalar(legacy_db, "SELECT count(*) FROM inspection_pins") == 2
    assert (
        _scalar(legacy_db, "SELECT version_num FROM alembic_version") == HEAD_REVISION
    )
    assert _scalar(legacy_db, "SELECT count(*) FROM inspection_reports") == 0

    # After a deliberate truncate the downgrade proceeds.
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text("TRUNCATE " + ", ".join(DOMAIN_TABLES) + " CASCADE"))
    finally:
        engine.dispose()
    result = run_alembic(legacy_db, "downgrade", PRE_BASELINE_REVISION)
    assert result.returncode == 0, result.stderr
    engine = create_engine(legacy_db)
    try:
        with engine.connect() as conn:
            assert not set(DOMAIN_TABLES) & set(inspect(conn).get_table_names())
    finally:
        engine.dispose()


def test_line_evidence_migration_renames_and_guards(legacy_db: str) -> None:
    """Increment 13.6: vocabulary rename, evidence columns, ITP photos."""
    assert run_alembic(legacy_db, "upgrade", PRE_EMAIL_REVISION).returncode == 0
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO project_itps (project_id, title, body)
                       VALUES (1, 'Concrete pour', '{}');
                   INSERT INTO itp_items (project_itp_id, requirement, classification)
                       VALUES (1, 'Formwork', 'surveillance'),
                              (1, 'Cover', 'record'),
                              (1, 'Rebar', 'hold');"""
            )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "upgrade", LINE_EVIDENCE_REVISION).returncode == 0

    rows = _scalar(
        legacy_db,
        "SELECT string_agg(classification, ',' ORDER BY id) FROM itp_items",
    )
    assert rows == "information,review,hold"
    assert _columns(legacy_db, "photos")["inspection_id"]["nullable"] is True
    assert _columns(legacy_db, "itp_items")["photo_required"]["nullable"] is False
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM itp_items WHERE photo_required") == 0
    )

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # A photo needs exactly one parent.
            for values in ("(NULL, NULL, 'x')", "(1, 1, 'x')"):
                try:
                    conn.exec_driver_sql(
                        "INSERT INTO photos (inspection_id, itp_item_id, s3_key) "
                        f"VALUES {values}"
                    )
                except Exception as exc:  # noqa: BLE001
                    assert "ck_photos_one_parent" in str(exc)
                else:  # pragma: no cover
                    raise AssertionError("photo parent check missing")
            conn.exec_driver_sql(
                "INSERT INTO photos (itp_item_id, s3_key) "
                "VALUES (3, 'photos/itp-items/3/a.jpg')"
            )
            result = run_alembic(legacy_db, "downgrade", "-1")
            assert result.returncode != 0
            assert "Refusing to downgrade a9d4c2e7f318" in (
                result.stderr + result.stdout
            )
            conn.execute(text("DELETE FROM photos WHERE itp_item_id IS NOT NULL"))
            conn.execute(text("UPDATE itp_items SET measured_value = '2' WHERE id = 2"))
            result = run_alembic(legacy_db, "downgrade", "-1")
            assert result.returncode != 0
            conn.execute(text("UPDATE itp_items SET measured_value = NULL"))
    finally:
        engine.dispose()
    result = run_alembic(legacy_db, "downgrade", "-1")
    assert result.returncode == 0, result.stderr
    rows = _scalar(
        legacy_db,
        "SELECT string_agg(classification, ',' ORDER BY id) FROM itp_items",
    )
    assert rows == "surveillance,record,hold"
    assert "itp_item_id" not in _columns(legacy_db, "photos")
    assert _columns(legacy_db, "photos")["inspection_id"]["nullable"] is False
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_doc_number_migration_numbers_and_guards(legacy_db: str) -> None:
    """Increment 13.8: ITP numbers backfilled per project; slot / code guards."""
    assert run_alembic(legacy_db, "upgrade", LINE_EVIDENCE_REVISION).returncode == 0
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO projects (name) VALUES ('Second');
                   INSERT INTO project_itps (project_id, title, body, created_at)
                       VALUES (1, 'B', '{}', '2026-11-02'),
                              (1, 'A', '{}', '2026-11-01'),
                              (2, 'C', '{}', '2026-11-03');
                   INSERT INTO itp_items (project_itp_id, requirement, classification)
                       VALUES (1, 'Rebar', 'hold');"""
            )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "upgrade", DOC_NUMBER_REVISION).returncode == 0
    assert (
        _scalar(
            legacy_db,
            "SELECT string_agg(title || seq, ',' ORDER BY project_id, seq) "
            "FROM project_itps",
        )
        == "A1,B2,C1"
    )
    assert _columns(legacy_db, "projects")["code"]["nullable"] is True
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM projects WHERE code IS NOT NULL") == 0
    )
    # Re-running is a no-op (idempotent upgrade keeps the numbers).
    assert run_alembic(legacy_db, "downgrade", LINE_EVIDENCE_REVISION).returncode == 0
    assert run_alembic(legacy_db, "upgrade", DOC_NUMBER_REVISION).returncode == 0

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            for sql, name in (
                (
                    "INSERT INTO project_itps (project_id, title, body, seq) "
                    "VALUES (1, 'Dup', '{}', 1)",
                    "uq_project_itps_seq",
                ),
                (
                    "INSERT INTO photos (inspection_id, s3_key, shot_slot) "
                    "VALUES (1, 'x', 'context')",
                    "ck_photos_shot_slot",
                ),
                (
                    "INSERT INTO photos (itp_item_id, s3_key, shot_slot) "
                    "VALUES (1, 'x', 'wide')",
                    "ck_photos_shot_slot",
                ),
            ):
                try:
                    conn.exec_driver_sql(sql)
                except Exception as exc:  # noqa: BLE001
                    assert name in str(exc)
                else:  # pragma: no cover
                    raise AssertionError(f"{name} missing")
            conn.exec_driver_sql("UPDATE projects SET code = 'LP' WHERE id = 1")
            result = run_alembic(legacy_db, "downgrade", "-1")
            assert result.returncode != 0
            assert "Refusing to downgrade b2e6f9c4d817" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("UPDATE projects SET code = NULL")
            conn.exec_driver_sql(
                "INSERT INTO photos (itp_item_id, s3_key, shot_slot, captured_at) "
                "VALUES (1, 'photos/itp-items/1/a.jpg', 'context', now())"
            )
            assert run_alembic(legacy_db, "downgrade", "-1").returncode != 0
            conn.exec_driver_sql("DELETE FROM photos WHERE shot_slot IS NOT NULL")
    finally:
        engine.dispose()
    result = run_alembic(legacy_db, "downgrade", "-1")
    assert result.returncode == 0, result.stderr
    assert "seq" not in _columns(legacy_db, "project_itps")
    assert "shot_slot" not in _columns(legacy_db, "photos")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_release_result_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 13.9: release lines (scale, approved label, conditions)."""
    assert run_alembic(legacy_db, "upgrade", DOC_NUMBER_REVISION).returncode == 0
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO project_itps (project_id, title, body)
                       VALUES (1, 'Concrete pour', '{}');
                   INSERT INTO itp_items (project_itp_id, requirement, classification)
                       VALUES (1, 'Pre-pour release', 'hold');"""
            )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    columns = _columns(legacy_db, "itp_items")
    for name in ("result_scale", "approved_label", "conditions"):
        assert columns[name]["nullable"] is True
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM itp_items WHERE result_scale IS NULL")
        == 1
    )
    # Idempotent: downgrading an empty column set and upgrading again is clean.
    assert run_alembic(legacy_db, "downgrade", DOC_NUMBER_REVISION).returncode == 0
    assert "result_scale" not in _columns(legacy_db, "itp_items")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("UPDATE itp_items SET result_scale = 'release'")
            result = run_alembic(legacy_db, "downgrade", DOC_NUMBER_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade c6f1a8d3e529" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql(
                "UPDATE itp_items SET result_scale = NULL, conditions = 'Clean joint'"
            )
            assert (
                run_alembic(legacy_db, "downgrade", DOC_NUMBER_REVISION).returncode != 0
            )
            conn.exec_driver_sql("UPDATE itp_items SET conditions = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", DOC_NUMBER_REVISION).returncode == 0
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_external_signoff_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 14: link bookkeeping columns + the sign-off pack versions table."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    columns = _columns(legacy_db, "external_sign_tokens")
    assert columns["revoked_at"]["nullable"] is True
    assert columns["revoked_reason"]["nullable"] is True
    assert columns["reminder_count"]["nullable"] is False
    packs = _columns(legacy_db, "itp_sign_packs")
    assert packs["content_hash"]["nullable"] is False

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO project_itps (project_id, title, body)
                       VALUES (1, 'Concrete pour', '{}');
                   INSERT INTO itp_sign_packs
                       (project_itp_id, version, s3_key, filename, file_size, content_hash)
                       VALUES (1, 1, 'packs/itps/1/v1.pdf', 'p-v1.pdf', 10, repeat('a', 64));"""
            )
            # One version number per document …
            try:
                conn.exec_driver_sql(
                    """INSERT INTO itp_sign_packs
                       (project_itp_id, version, s3_key, filename, file_size, content_hash)
                       VALUES (1, 1, 'k', 'f', 1, repeat('b', 64))"""
                )
            except Exception as exc:  # noqa: BLE001
                assert "uq_itp_sign_packs_itp_version" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("version uniqueness missing")
            # … and exactly one document per pack.
            try:
                conn.exec_driver_sql(
                    """INSERT INTO itp_sign_packs
                       (version, s3_key, filename, file_size, content_hash)
                       VALUES (1, 'k', 'f', 1, repeat('c', 64))"""
                )
            except Exception as exc:  # noqa: BLE001
                assert "ck_itp_sign_packs_one_document" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("one-document check missing")
            result = run_alembic(legacy_db, "downgrade", RELEASE_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade d8b3f5a2c614" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM itp_sign_packs")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", RELEASE_REVISION).returncode == 0
    assert "revoked_reason" not in _columns(legacy_db, "external_sign_tokens")
    # Idempotent and repeatable.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_drawing_revision_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 14.5: drawing revisions + carried pins, legacy rows untouched."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    drawings = _columns(legacy_db, "drawings")
    assert drawings["series_id"]["nullable"] is True
    assert drawings["revision"]["nullable"] is True
    assert drawings["superseded_at"]["nullable"] is True
    pins = _columns(legacy_db, "inspection_pins")
    assert pins["position_check"]["nullable"] is False
    assert pins["carried_from_pin_id"]["nullable"] is True
    # Every legacy drawing is a one-revision series of its own, still current.
    assert _scalar(legacy_db, "SELECT count(*) FROM drawings WHERE series_id = id") == 1
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM drawings WHERE superseded_at IS NULL")
        == 1
    )
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM inspection_pins WHERE position_check")
        == 0
    )

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # A second current revision of the same sheet is refused.
            try:
                conn.exec_driver_sql(
                    """INSERT INTO drawings (project_id, title, filename, s3_key,
                                            file_type, series_id, revision)
                           VALUES (1, 'P&ID-001', 'pid-b.pdf',
                                   'drawings/projects/1/b.pdf', 'pdf', 1, 'B')"""
                )
            except Exception as exc:  # noqa: BLE001
                assert "uq_drawings_series_current" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("one-current-revision index missing")
    finally:
        engine.dispose()

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                "UPDATE drawings SET superseded_at = now() WHERE id = 1"
            )
            conn.exec_driver_sql(
                """INSERT INTO drawings (project_id, title, filename, s3_key,
                                        file_type, series_id, revision)
                       VALUES (1, 'P&ID-001', 'pid-b.pdf',
                               'drawings/projects/1/b.pdf', 'pdf', 1, 'B')"""
            )
            result = run_alembic(legacy_db, "downgrade", SIGNOFF_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade e4a7c9b2d816" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM drawings WHERE revision = 'B'")
            conn.exec_driver_sql("UPDATE drawings SET superseded_at = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", SIGNOFF_REVISION).returncode == 0
    assert "series_id" not in _columns(legacy_db, "drawings")
    assert "position_check" not in _columns(legacy_db, "inspection_pins")
    # Idempotent and repeatable.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _scalar(legacy_db, "SELECT count(*) FROM drawings WHERE series_id = id") == 1


def test_ai_capture_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 15: AI suggestion log + photo filing + finding discipline."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert "ai_suggestions" in inspect(create_engine(legacy_db)).get_table_names()
    findings = _columns(legacy_db, "findings")
    assert findings["discipline"]["nullable"] is True
    assert findings["ai_suggestion_id"]["nullable"] is True
    photos = _columns(legacy_db, "photos")
    for column in ("category", "defect_tags", "severity", "ai_suggestion_id"):
        assert photos[column]["nullable"] is True
    # Legacy rows untouched.
    assert (
        _scalar(legacy_db, "SELECT count(*) FROM findings WHERE discipline IS NULL")
        == 1
    )
    assert _scalar(legacy_db, "SELECT count(*) FROM photos WHERE category IS NULL") == 1

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                """INSERT INTO ai_suggestions (kind, project_id, inspection_id, model,
                       prompt_version, system_prompt, user_prompt, requested_by,
                       requested_by_sub)
                   VALUES ('voice', 1, 1, 'claude-test', '10B-test', 's', 'u',
                           'owner@example.com', 'auth0|owner')"""
            )
            # The vocabulary is enforced.
            try:
                conn.exec_driver_sql(
                    """INSERT INTO ai_suggestions (kind, project_id, inspection_id,
                           model, prompt_version, system_prompt, user_prompt,
                           requested_by, requested_by_sub)
                       VALUES ('video', 1, 1, 'm', 'v', 's', 'u', 'a', 'b')"""
                )
            except Exception as exc:  # noqa: BLE001
                assert "ck_ai_suggestions_kind" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("kind check missing")
            # One finding per draft.
            conn.exec_driver_sql("UPDATE findings SET ai_suggestion_id = 1")
            try:
                conn.exec_driver_sql(
                    """INSERT INTO findings (inspection_id, title, ai_suggestion_id)
                       VALUES (1, 'Second', 1)"""
                )
            except Exception as exc:  # noqa: BLE001
                assert "uq_findings_ai_suggestion" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("one-finding-per-draft index missing")

            result = run_alembic(legacy_db, "downgrade", DRAWING_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade f1c7a3e8b524" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("UPDATE findings SET ai_suggestion_id = NULL")
            conn.exec_driver_sql("DELETE FROM ai_suggestions")
            conn.exec_driver_sql("UPDATE photos SET category = 'defect'")
            result = run_alembic(legacy_db, "downgrade", DRAWING_REVISION)
            assert result.returncode != 0
            conn.exec_driver_sql("UPDATE photos SET category = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", DRAWING_REVISION).returncode == 0
    assert "ai_suggestions" not in inspect(create_engine(legacy_db)).get_table_names()
    assert "discipline" not in _columns(legacy_db, "findings")
    assert "category" not in _columns(legacy_db, "photos")
    # Idempotent and repeatable.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0


def test_ai_report_import_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 16: report / ITP import suggestions + report summaries."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    suggestions = _columns(legacy_db, "ai_suggestions")
    assert suggestions["project_id"]["nullable"] is True
    assert suggestions["inspection_id"]["nullable"] is True
    assert suggestions["template_id"]["nullable"] is True
    assert suggestions["source_files"]["nullable"] is True
    reports = _columns(legacy_db, "inspection_reports")
    assert reports["summary"]["nullable"] is True
    assert reports["ai_suggestion_id"]["nullable"] is True

    insert = """INSERT INTO ai_suggestions (kind, project_id, inspection_id, model,
                    prompt_version, system_prompt, user_prompt, requested_by,
                    requested_by_sub)
                VALUES ('{kind}', {project}, {inspection}, 'm', 'v', 's', 'u',
                        'owner@example.com', 'auth0|owner')"""
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                insert.format(kind="itp_import", project="NULL", inspection="NULL")
            )
            # Every other kind still needs its project and inspection.
            try:
                conn.exec_driver_sql(
                    insert.format(kind="report", project="1", inspection="NULL")
                )
            except Exception as exc:  # noqa: BLE001
                assert "ck_ai_suggestions_scope" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("scope check missing")

            result = run_alembic(legacy_db, "downgrade", AI_CAPTURE_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade a5e2c8f4d913" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM ai_suggestions")
            conn.exec_driver_sql(
                """INSERT INTO inspection_reports (inspection_id, version, s3_key,
                       filename, summary)
                   VALUES (1, 1, 'reports/inspections/1/v1.pdf', 'r.pdf', 'Done.')"""
            )
            result = run_alembic(legacy_db, "downgrade", AI_CAPTURE_REVISION)
            assert result.returncode != 0
            conn.exec_driver_sql("UPDATE inspection_reports SET summary = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", AI_CAPTURE_REVISION).returncode == 0
    suggestions = _columns(legacy_db, "ai_suggestions")
    assert suggestions["project_id"]["nullable"] is False
    assert "template_id" not in suggestions
    assert "summary" not in _columns(legacy_db, "inspection_reports")
    # Idempotent and repeatable.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_public_itp_generator_migration_is_additive_and_guarded(
    legacy_db: str,
) -> None:
    """Increment 17: the public generator's usage log."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    columns = _columns(legacy_db, "public_itp_generations")
    assert columns["visitor_key"]["nullable"] is False
    assert columns["email"]["nullable"] is True
    assert columns["draft"]["nullable"] is True
    insert = """INSERT INTO public_itp_generations (status, visitor_key, scope,
                    email, email_consent_at, model, prompt_version,
                    system_prompt, user_prompt)
                VALUES ('draft', 'k', 'Pour a slab', {email}, {consent},
                        'm', 'v', 's', 'u')"""
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # An email is never kept without consent.
            try:
                conn.exec_driver_sql(
                    insert.format(email="'a@example.com'", consent="NULL")
                )
            except Exception as exc:  # noqa: BLE001
                assert "ck_public_itp_generations_consent" in str(exc)
            else:  # pragma: no cover
                raise AssertionError("consent check missing")
            conn.exec_driver_sql(insert.format(email="NULL", consent="NULL"))
            result = run_alembic(legacy_db, "downgrade", AI_REPORT_IMPORT_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade b7d4e1f9a206" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM public_itp_generations")
    finally:
        engine.dispose()
    assert (
        run_alembic(legacy_db, "downgrade", AI_REPORT_IMPORT_REVISION).returncode == 0
    )
    assert (
        _scalar(
            legacy_db,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'public_itp_generations'",
        )
        == 0
    )
    # Idempotent and repeatable.
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def _publication_tables(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT tablename FROM pg_publication_tables "
                    "WHERE pubname = 'powersync'"
                )
            )
            return {row[0] for row in rows}
    finally:
        engine.dispose()


def test_powersync_publication_migration(legacy_db: str) -> None:
    """Increment 18: the publication PowerSync replicates from; no data change."""
    before = _scalar(legacy_db, "SELECT count(*) FROM findings")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    tables = _publication_tables(legacy_db)
    assert {"projects", "project_members", "findings", "itp_items"} <= tables
    assert "external_sign_tokens" not in tables
    assert "ai_suggestions" not in tables
    assert len(tables) == 11
    assert _scalar(legacy_db, "SELECT count(*) FROM findings") == before
    # The app marks the publication it made (increment 27).
    assert _scalar(
        legacy_db,
        "SELECT obj_description(oid, 'pg_publication') FROM pg_publication "
        "WHERE pubname = 'powersync'",
    ) == ("vr-inspector: created by migration a1f6c3d9e715")
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("ALTER PUBLICATION powersync SET TABLE projects")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", PUBLIC_ITP_REVISION).returncode == 0
    assert _publication_tables(legacy_db) == set()
    assert (
        _scalar(
            legacy_db, "SELECT count(*) FROM pg_publication WHERE pubname = 'powersync'"
        )
        == 0
    )
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # The app's own publication left with another table list is reset,
            # not doubled. (Someone else's is never touched:
            # tests/test_preflight.py.)
            conn.exec_driver_sql("CREATE PUBLICATION powersync FOR TABLE projects")
            conn.exec_driver_sql(
                "COMMENT ON PUBLICATION powersync IS "
                "'vr-inspector: created by migration a1f6c3d9e715'"
            )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _publication_tables(legacy_db) == tables
    assert _material_diffs(legacy_db) == []


def test_powersync_publication_without_privilege_warns(legacy_db: str) -> None:
    """A role that may not create publications still migrates (warning only)."""
    assert run_alembic(legacy_db, "upgrade", PUBLIC_ITP_REVISION).returncode == 0
    role = f"vri_nopub_{os.getpid()}"
    db_name = legacy_db.rsplit("/", 1)[1]
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
            conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD 'placeholder'")
            conn.exec_driver_sql(f"GRANT CONNECT ON DATABASE {db_name} TO {role}")
            conn.exec_driver_sql(f"REVOKE CREATE ON DATABASE {db_name} FROM PUBLIC")
            conn.exec_driver_sql(f"GRANT ALL ON SCHEMA public TO {role}")
            conn.exec_driver_sql(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}")
        url = make_url(legacy_db).set(username=role, password="placeholder")
        result = run_alembic(
            url.render_as_string(hide_password=False), "upgrade", PUBLICATION_REVISION
        )
        assert result.returncode == 0, result.stderr
        assert "Publication powersync not created" in result.stderr + result.stdout
        assert _publication_tables(legacy_db) == set()
        assert _scalar(legacy_db, "SELECT version_num FROM alembic_version") == (
            PUBLICATION_REVISION
        )
    finally:
        with engine.connect() as conn:
            conn.exec_driver_sql(f"REASSIGN OWNED BY {role} TO CURRENT_USER")
            conn.exec_driver_sql(f"DROP OWNED BY {role}")
        engine.dispose()
        cleanup = create_engine(
            str(settings.DATABASE_URL), isolation_level="AUTOCOMMIT"
        )
        try:
            with cleanup.connect() as conn:
                conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        finally:
            cleanup.dispose()


def test_one_membership_per_account_migration(legacy_db: str) -> None:
    """Increment 22: duplicates stop the migration and are listed, not merged."""
    assert run_alembic(legacy_db, "upgrade", PUBLICATION_REVISION).returncode == 0
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("UPDATE project_members SET user_sub = 'auth0|one'")
            result = run_alembic(legacy_db, "upgrade", "head")
            assert result.returncode != 0
            assert "project 1: members [1, 2]" in result.stderr + result.stdout
            assert _scalar(legacy_db, "SELECT count(*) FROM project_members") == 2

            conn.exec_driver_sql("UPDATE project_members SET user_sub = NULL")
            assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
            assert _material_diffs(legacy_db) == []
            # Unclaimed rows are free to coexist; a second linked one is not.
            conn.exec_driver_sql(
                "UPDATE project_members SET user_sub = 'auth0|one' WHERE id = 1"
            )
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(
                    "UPDATE project_members SET user_sub = 'auth0|one'"
                )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", PUBLICATION_REVISION).returncode == 0
    assert _scalar(legacy_db, "SELECT count(*) FROM project_members") == 2


def test_verified_photo_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 23: photos on record stay, marked not verified."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    columns = _columns(legacy_db, "photos")
    for name in ("upload_key", "sha256", "file_size", "verified_at"):
        assert columns[name]["nullable"] is True
    assert _scalar(legacy_db, "SELECT s3_key FROM photos") == "photos/1/abc.jpg"
    assert _scalar(legacy_db, "SELECT count(verified_at) FROM photos") == 0

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # "Verified" without a checksum, or of an empty file, is impossible.
            for extra in ("", ", sha256 = repeat('a', 64), file_size = 0"):
                with pytest.raises(IntegrityError, match="ck_photos_verified"):
                    conn.exec_driver_sql(
                        f"UPDATE photos SET verified_at = now(){extra}"
                    )
            conn.exec_driver_sql(
                "UPDATE photos SET verified_at = now(), "
                "sha256 = repeat('a', 64), file_size = 10"
            )
            result = run_alembic(legacy_db, "downgrade", MEMBERSHIP_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade d7f2b9c4e183" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("UPDATE photos SET verified_at = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", MEMBERSHIP_REVISION).returncode == 0
    assert "sha256" not in _columns(legacy_db, "photos")
    assert _scalar(legacy_db, "SELECT count(*) FROM photos") == 1
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_signature_review_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 24: nothing on record changes; downgrade keeps reviews safe."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    columns = _columns(legacy_db, "itp_items")
    for name in ("result_recorded_by", "result_recorded_by_sub", "result_recorded_at"):
        assert columns[name]["nullable"] is True
    assert _columns(legacy_db, "itp_signatures")["review_id"]["nullable"] is True
    assert _scalar(legacy_db, "SELECT count(*) FROM sign_reviews") == 0
    assert _material_diffs(legacy_db) == []

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            project = conn.exec_driver_sql("SELECT id FROM projects LIMIT 1").scalar()
            with pytest.raises(IntegrityError, match="ck_sign_reviews_digest"):
                conn.exec_driver_sql(
                    "INSERT INTO sign_reviews (project_id, role_name, method, "
                    f"content, digest) VALUES ({project}, 'R', 'in_app', '[]', 'x')"
                )
            conn.exec_driver_sql(
                "INSERT INTO sign_reviews (project_id, role_name, method, content, "
                f"digest) VALUES ({project}, 'R', 'in_app', '[]', repeat('a', 64))"
            )
            result = run_alembic(legacy_db, "downgrade", PHOTO_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade f8c3a6d1b725" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM sign_reviews")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", PHOTO_REVISION).returncode == 0
    assert (
        _scalar(
            legacy_db,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'sign_reviews'",
        )
        == 0
    )
    assert "result_recorded_by" not in _columns(legacy_db, "itp_items")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_closed_records_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 25: two append-only tables and delete guards; no row changes."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []
    for table in ("inspection_amendments", "itp_item_comments"):
        assert _scalar(legacy_db, f"SELECT count(*) FROM {table}") == 0
    guards = _scalar(
        legacy_db,
        "SELECT count(*) FROM pg_trigger WHERE tgname IN ("
        "'vri_guard_project_delete', 'vri_guard_inspection_delete', "
        "'vri_guard_finding_delete', 'vri_guard_photo_delete', "
        "'vri_guard_drawing_delete', 'vri_guard_pin_delete', "
        "'vri_guard_amendment_delete', 'vri_guard_comment_delete', "
        "'vri_guard_amendment_update', 'vri_guard_comment_update')",
    )
    assert guards == 10

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # The seeded legacy inspection is open: its finding still deletes.
            # Signed off, the inspection, its finding, photo, pin, drawing
            # and project are guarded.
            conn.exec_driver_sql(
                "UPDATE inspections SET inspection_status = 'closed' WHERE id = 1"
            )
            for sql in (
                "DELETE FROM findings WHERE id = 1",
                "DELETE FROM photos WHERE inspection_id = 1",
                "DELETE FROM inspection_pins WHERE finding_id = 1",
                "DELETE FROM drawings WHERE id = 1",
                "DELETE FROM inspections WHERE id = 1",
                "DELETE FROM projects WHERE id = 1",
            ):
                with pytest.raises(IntegrityError):
                    conn.exec_driver_sql(sql)
            with pytest.raises(IntegrityError, match="ck_inspection_amendments_reason"):
                conn.exec_driver_sql(
                    "INSERT INTO inspection_amendments (inspection_id, reason, "
                    "reopened_by, signed_version, digest) "
                    "VALUES (1, '  ', 'a@example.com', '{}', repeat('a', 64))"
                )
            conn.exec_driver_sql(
                "INSERT INTO inspection_amendments (inspection_id, reason, "
                "reopened_by, signed_version, digest) "
                "VALUES (1, 'Correction', 'a@example.com', '{}', repeat('a', 64))"
            )
            result = run_alembic(legacy_db, "downgrade", REVIEW_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade a4c9e2f7d318" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("TRUNCATE inspection_amendments")
            conn.exec_driver_sql(
                "UPDATE inspections SET inspection_status = 'open' WHERE id = 1"
            )
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", REVIEW_REVISION).returncode == 0
    assert (
        _scalar(
            legacy_db,
            "SELECT count(*) FROM pg_proc WHERE proname IN "
            "('vri_guard_project_delete', 'vri_guard_amendment_update')",
        )
        == 0
    )
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_measurement_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 26: new reading columns; no row changes; downgrade guarded."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []
    columns = _columns(legacy_db, "itp_items")
    for name in (
        "measured_entry",
        "measured_unit",
        "measured_by",
        "measured_by_sub",
        "measured_at",
        "exception_reason",
        "exception_by",
        "exception_by_sub",
        "exception_at",
        "exception_value",
    ):
        assert columns[name]["nullable"] is True
    for name in ("value_required", "limit_blocking"):
        assert columns[name]["nullable"] is False

    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            itp = conn.exec_driver_sql("SELECT count(*) FROM itp_items").scalar()
            if not itp:
                project = conn.exec_driver_sql(
                    "SELECT id FROM projects LIMIT 1"
                ).scalar()
                itp_id = conn.exec_driver_sql(
                    "INSERT INTO project_itps (project_id, title, status, body) "
                    f"VALUES ({project}, 'T', 'in_progress', '{{}}') RETURNING id"
                ).scalar()
                conn.exec_driver_sql(
                    "INSERT INTO itp_items (project_itp_id, requirement, "
                    f"classification) VALUES ({itp_id}, 'Cover', 'hold')"
                )
            conn.exec_driver_sql(
                "UPDATE itp_items SET measured_entry = '1,250.50' "
                "WHERE id = (SELECT min(id) FROM itp_items)"
            )
            result = run_alembic(legacy_db, "downgrade", CLOSED_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade b6e1d4f9a207" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("UPDATE itp_items SET measured_entry = NULL")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", CLOSED_REVISION).returncode == 0
    assert "measured_entry" not in _columns(legacy_db, "itp_items")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_client_operation_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 29: a new table only; one id per account; downgrade guarded."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []
    assert _scalar(legacy_db, "SELECT count(*) FROM client_operations") == 0

    insert = (
        "INSERT INTO client_operations (user_sub, operation_id, kind, "
        "request_digest, result_id) VALUES ('auth0|a', 'local-0001', '{kind}', "
        "repeat('a', {length}), 1)"
    )
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            with pytest.raises(IntegrityError, match="ck_client_operations_kind"):
                conn.exec_driver_sql(insert.format(kind="drawing", length=64))
            with pytest.raises(IntegrityError, match="ck_client_operations_digest"):
                conn.exec_driver_sql(insert.format(kind="pin", length=3))
            conn.exec_driver_sql(insert.format(kind="pin", length=64))
            with pytest.raises(
                IntegrityError, match="uq_client_operations_user_operation"
            ):
                conn.exec_driver_sql(insert.format(kind="photo", length=64))
            result = run_alembic(legacy_db, "downgrade", MEASUREMENT_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade c9f4e7a2b318" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM client_operations")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", MEASUREMENT_REVISION).returncode == 0
    assert (
        _scalar(
            legacy_db,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'client_operations'",
        )
        == 0
    )
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []


def test_offline_conflict_migration_is_additive_and_guarded(legacy_db: str) -> None:
    """Increment 30: row versions start at 1 and only the server moves them on;
    kept conflicts block the downgrade."""
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []
    for table in ("inspections", "findings", "inspection_pins", "itp_items"):
        columns = _columns(legacy_db, table)
        assert columns["row_version"]["nullable"] is False
        assert "updated_by" in columns
    engine = create_engine(legacy_db, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            row = conn.exec_driver_sql(
                "SELECT id, row_version FROM inspections ORDER BY id LIMIT 1"
            ).one()
            assert row.row_version == 1
            # Whatever an update sets, the version moves on by one.
            conn.exec_driver_sql(
                f"UPDATE inspections SET notes = 'x', row_version = 99 "
                f"WHERE id = {row.id}"
            )
            after = conn.exec_driver_sql(
                f"SELECT row_version FROM inspections WHERE id = {row.id}"
            ).scalar()
            assert after == 2
            project = conn.exec_driver_sql("SELECT id FROM projects LIMIT 1").scalar()
            conn.exec_driver_sql(
                "INSERT INTO sync_conflicts (project_id, table_name, row_id, "
                "operation, reason, server_values, offline_values, offline_by_sub) "
                f"VALUES ({project}, 'inspections', {row.id}, 'edit', 'changed', "
                "'{}', '{}', 'auth0|a')"
            )
            with pytest.raises(IntegrityError, match="ck_sync_conflicts_table"):
                conn.exec_driver_sql(
                    "INSERT INTO sync_conflicts (project_id, table_name, row_id, "
                    "operation, reason, server_values, offline_values, "
                    f"offline_by_sub) VALUES ({project}, 'photos', 1, 'edit', "
                    "'changed', '{}', '{}', 'auth0|a')"
                )
            result = run_alembic(legacy_db, "downgrade", OPERATIONS_REVISION)
            assert result.returncode != 0
            assert "Refusing to downgrade d2a8f6c1e947" in (
                result.stderr + result.stdout
            )
            conn.exec_driver_sql("DELETE FROM sync_conflicts")
    finally:
        engine.dispose()
    assert run_alembic(legacy_db, "downgrade", OPERATIONS_REVISION).returncode == 0
    assert "row_version" not in _columns(legacy_db, "inspections")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    assert _material_diffs(legacy_db) == []
