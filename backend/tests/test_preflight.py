"""Increment 27: the read-only database preflight.

Every test works on its own scratch database: a fresh one migrated to head,
or the reconstructed legacy staging schema (issue #7: the real schema dump is
still an owner action) with sample rows.
"""

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import InternalError

from app import preflight
from app.alembic.versions import a1f6c3d9e715_powersync_publication as pub_migration
from app.core.config import settings
from app.preflight import EXPECTED_FILE, head_revision, read_only_engine, run
from app.preflight import __main__ as cli
from app.preflight.schema import PUBLICATION_MARKER, public_view, read_schema
from tests.utils.db import (
    LEGACY_SCHEMA_SQL,
    load_sql_file,
    run_alembic,
    scratch_database,
)
from tests.utils.s3 import FakeS3

LEGACY_ROWS = """
INSERT INTO projects (name, status, created_by)
    VALUES ('Legacy Plant', 'active', 'owner@example.com');
INSERT INTO project_members (project_id, user_email, role)
    VALUES (1, 'owner@example.com', 'owner'), (1, 'Field@Example.com', 'inspector');
INSERT INTO inspections (project_id, title, inspector)
    VALUES (1, 'Site walk 1', 'owner@example.com');
INSERT INTO findings (inspection_id, title, priority, status)
    VALUES (1, 'Missing bolt', 'high', 'open');
INSERT INTO photos (inspection_id, s3_key, filename)
    VALUES (1, 'photos/1/a.jpg', 'a.jpg'), (1, 'photos/1/b.jpg', 'b.jpg');
INSERT INTO drawings (project_id, title, filename, s3_key, file_type)
    VALUES (1, 'P&ID-001', 'pid.pdf', 'drawings/projects/1/pid.pdf', 'pdf');
"""


def _sql(url: str, sql: str) -> None:
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(sql)
    finally:
        engine.dispose()


def _scalar(url: str, sql: str) -> object:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar()
    finally:
        engine.dispose()


def _messages(
    report: preflight.Report, level: str, area: str | None = None
) -> list[str]:
    return [
        f.message
        for f in report.findings
        if f.level == level and (area is None or f.area == area)
    ]


@pytest.fixture
def head_db() -> Iterator[str]:
    with scratch_database(f"vri_test_preflight_head_{os.getpid()}") as url:
        result = run_alembic(url, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        yield url


@pytest.fixture
def legacy_db() -> Iterator[str]:
    with scratch_database(f"vri_test_preflight_legacy_{os.getpid()}") as url:
        load_sql_file(url, LEGACY_SCHEMA_SQL)
        _sql(url, LEGACY_ROWS)
        yield url


def test_expected_schema_file_matches_a_fresh_database_at_head(head_db: str) -> None:
    """The committed expected shape is exactly what the migrations build.

    After adding a migration, regenerate it with
    ``UPDATE_EXPECTED_SCHEMA=1 pytest tests/test_preflight.py -k expected``.
    """
    engine = read_only_engine(head_db)
    with engine.connect() as conn:
        current = {"revision": head_revision(), **public_view(read_schema(conn))}
    engine.dispose()
    if os.environ.get("UPDATE_EXPECTED_SCHEMA") == "1":  # pragma: no cover
        preflight.write_expected(head_db)
    committed = json.loads(EXPECTED_FILE.read_text())
    assert committed == current, (
        "expected_schema.json is out of date: UPDATE_EXPECTED_SCHEMA=1 "
        "pytest tests/test_preflight.py -k expected"
    )


def test_fresh_database_at_head_is_clean_and_untouched(
    head_db: str, fake_s3: FakeS3
) -> None:
    _sql(
        head_db,
        "INSERT INTO projects (name, status) VALUES ('P', 'active');"
        "INSERT INTO inspections (project_id, title) VALUES (1, 'Walk');"
        "INSERT INTO photos (inspection_id, s3_key) VALUES (1, 'photos/1/x.jpg');",
    )
    fake_s3.objects["photos/1/x.jpg"] = (b"x", "image/jpeg")
    report = run(head_db)
    assert report.state.startswith("at head")
    assert report.errors == []
    assert _messages(report, "ok", "files") == [
        "Every file named is in the bucket (1 checked)."
    ]
    assert report.counts["photos"] == 1
    assert (
        _scalar(head_db, "SELECT version_num FROM alembic_version") == head_revision()
    )
    assert _scalar(head_db, "SELECT count(*) FROM photos") == 1


def test_preflight_connection_refuses_writes(head_db: str) -> None:
    engine = read_only_engine(head_db)
    try:
        with engine.connect() as conn, pytest.raises(InternalError):
            conn.execute(text("INSERT INTO projects (name, status) VALUES ('x', 'a')"))
    finally:
        engine.dispose()


def test_legacy_copy_before_migration_lists_pending_parts_and_no_errors(
    legacy_db: str, fake_s3: FakeS3
) -> None:
    for key in ("photos/1/a.jpg", "photos/1/b.jpg", "drawings/projects/1/pid.pdf"):
        fake_s3.objects[key] = (b"x", "application/octet-stream")
    report = run(legacy_db)
    assert report.revision is None
    assert report.state.startswith("not migrated yet")
    assert report.errors == []
    pending = _messages(report, "pending")
    assert "Table itp_items is missing." in pending
    assert "Column projects.public_id is missing." in pending
    assert any(m.startswith("Publication powersync is missing") for m in pending)
    # The duplicates rule is case-blind; these two addresses differ.
    assert _messages(report, "ok", "duplicates")


def test_legacy_copy_reports_trouble_before_the_move(
    legacy_db: str, fake_s3: FakeS3
) -> None:
    fake_s3.objects["photos/1/a.jpg"] = (b"x", "image/jpeg")
    _sql(
        legacy_db,
        # A type the app does not expect.
        "ALTER TABLE findings ALTER COLUMN priority TYPE varchar(50);"
        # Parents gone where the old database did not enforce the key.
        "ALTER TABLE findings DROP CONSTRAINT findings_inspection_id_fkey;"
        "INSERT INTO findings (inspection_id, title) VALUES (99, 'Orphan');"
        # The same person twice, and one file as two photos.
        "INSERT INTO project_members (project_id, user_email) "
        "VALUES (1, 'OWNER@example.com');"
        "INSERT INTO photos (inspection_id, s3_key) VALUES (1, 'photos/1/a.jpg');"
        # A restore that left a sequence behind.
        "SELECT setval('projects_id_seq', 1, false);"
        # A column nobody uses.
        "ALTER TABLE projects ADD COLUMN legacy_flag boolean;",
    )
    report = run(legacy_db)
    errors = [f"{f.area}: {f.message}" for f in report.errors]
    assert any(
        "findings.priority is character varying(50), expected character varying(10)"
        in e
        for e in errors
    )
    assert any(
        e.startswith(
            "orphans: 1 row(s) in findings (inspection_id) point at a missing row of inspections; first ids: 2"
        )
        for e in errors
    )
    assert any(
        "the same email is a member of one project more than once" in e for e in errors
    )
    assert any(
        "one stored file is recorded as more than one photo" in e for e in errors
    )
    assert any(
        e.startswith("sequences: projects.id: the next new row would get id 1")
        for e in errors
    )
    # photos/1/b.jpg and the drawing are not in the (fake) bucket.
    assert any(
        e.startswith("files: 1 file(s) named in photos.s3_key") and "b.jpg" in e
        for e in errors
    )
    assert any(
        e.startswith("files: 1 file(s) named in drawings.s3_key") for e in errors
    )
    assert (
        "Column projects.legacy_flag is not used by the app; the migrations leave it alone."
        in _messages(report, "warning")
    )
    text_report = report.as_text()
    assert "Settle every error before the move." in text_report
    assert "ERROR" in text_report


def test_unreachable_storage_is_an_error_not_a_pass(
    legacy_db: str, fake_s3: FakeS3
) -> None:
    fake_s3.get_error = "SlowDown"
    report = run(legacy_db)
    assert any(
        m.startswith("File storage could not be reached")
        for m in _messages(report, "error")
    )
    limited = run(legacy_db, check_files=False)
    assert _messages(limited, "warning", "files") == ["Not checked (--skip-files)."]


def test_legacy_copy_after_migration_is_clean_and_keeps_every_row(
    legacy_db: str, fake_s3: FakeS3
) -> None:
    for key in ("photos/1/a.jpg", "photos/1/b.jpg", "drawings/projects/1/pid.pdf"):
        fake_s3.objects[key] = (b"x", "application/octet-stream")
    before = run(legacy_db).counts
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    after = run(legacy_db, before_counts=before)
    assert after.errors == []
    assert after.state.startswith("at head")
    assert _messages(after, "ok", "counts") == ["Row counts match for all 7 tables."]
    assert _messages(after, "ok", "publication")
    # A row lost on the way is an error.
    _sql(legacy_db, "DELETE FROM drawings")
    lost = run(legacy_db, before_counts=before, check_files=False)
    assert "drawings: 0 rows, 1 before." in _messages(lost, "error", "counts")


def test_missing_parts_at_head_are_errors(head_db: str) -> None:
    _sql(
        head_db,
        "DROP PUBLICATION powersync;"
        "DROP INDEX ix_drawings_series_id;"
        "ALTER TABLE projects ALTER COLUMN status DROP DEFAULT;",
    )
    report = run(head_db, check_files=False)
    errors = _messages(report, "error")
    assert any(m.startswith("Publication powersync is missing") for m in errors)
    assert any(m.startswith("Index missing: CREATE INDEX ON drawings") for m in errors)
    assert (
        "Column projects.status defaults to None, expected 'active'::character varying."
        in errors
    )


def test_publication_with_every_table_or_other_tables_is_an_error(head_db: str) -> None:
    _sql(
        head_db,
        "ALTER PUBLICATION powersync SET TABLE projects, external_sign_tokens",
    )
    report = run(head_db, check_files=False)
    assert any(
        "missing" in m and "extra external_sign_tokens" in m
        for m in _messages(report, "error", "publication")
    )
    _sql(
        head_db,
        "DROP PUBLICATION powersync;"
        "CREATE PUBLICATION powersync FOR ALL TABLES;"
        f"COMMENT ON PUBLICATION powersync IS '{PUBLICATION_MARKER}'",
    )
    report = run(head_db, check_files=False)
    assert any(
        "publishes every table" in m for m in _messages(report, "error", "publication")
    )


def test_migration_never_takes_over_a_publication_it_did_not_create(
    legacy_db: str,
) -> None:
    # Someone (say, a replication tool) already uses the name.
    _sql(legacy_db, "CREATE PUBLICATION powersync FOR TABLE projects")
    result = run_alembic(legacy_db, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert "exists but was not created by this app" in result.stderr + result.stdout
    assert (
        _scalar(
            legacy_db,
            "SELECT string_agg(tablename, ',') FROM pg_publication_tables "
            "WHERE pubname = 'powersync'",
        )
        == "projects"
    )
    report = run(legacy_db, check_files=False)
    assert any(
        "was not created by the app" in m
        for m in _messages(report, "error", "publication")
    )
    # Downgrading past the revision leaves it in place too.
    assert run_alembic(legacy_db, "downgrade", "b7d4e1f9a206").returncode == 0
    assert (
        _scalar(
            legacy_db, "SELECT count(*) FROM pg_publication WHERE pubname = 'powersync'"
        )
        == 1
    )


def test_migration_marker_and_preflight_marker_agree() -> None:
    assert pub_migration.MARKER == PUBLICATION_MARKER


def test_unknown_revision_and_stale_expected_file(head_db: str) -> None:
    _sql(head_db, "UPDATE alembic_version SET version_num = 'ffffffffffff'")
    report = run(head_db, check_files=False)
    assert report.state.startswith("unknown revision")
    assert any(
        m.startswith("Revision ffffffffffff is not in this code")
        for m in _messages(report, "error", "revision")
    )
    stale = {**json.loads(EXPECTED_FILE.read_text()), "revision": "000000000000"}
    report = run(head_db, expected=stale, check_files=False)
    assert any(
        "expected_schema.json was written for revision 000000000000" in m
        for m in _messages(report, "error", "revision")
    )


def test_write_expected_needs_a_database_at_head(
    legacy_db: str, tmp_path: Path
) -> None:
    with pytest.raises(SystemExit, match="not head"):
        preflight.write_expected(legacy_db, tmp_path / "x.json")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    data = preflight.write_expected(legacy_db, tmp_path / "x.json")
    assert data["revision"] == head_revision()
    assert json.loads((tmp_path / "x.json").read_text())["tables"]["projects"]


def test_command_line_exit_codes_and_files(
    legacy_db: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", legacy_db)
    counts = tmp_path / "before.json"
    assert cli.main(["--skip-files", "--counts-out", str(counts)]) == 0
    assert "No errors: ready for the next rehearsal step." in capsys.readouterr().out
    saved = json.loads(counts.read_text())
    assert saved["revision"] is None and saved["counts"]["projects"] == 1

    _sql(legacy_db, "DELETE FROM drawings")
    assert cli.main(["--skip-files", "--json", "--compare-counts", str(counts)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["errors"] == 1
    assert {
        "level": "error",
        "area": "counts",
        "message": "drawings: 0 rows, 1 before.",
    } in out["findings"]

    monkeypatch.setattr(
        settings, "DATABASE_URL", "postgresql+psycopg://nobody:x@127.0.0.1:1/none"
    )
    assert cli.main(["--skip-files"]) == 2
    assert "Could not reach the database" in capsys.readouterr().err


def test_preflight_runs_under_the_guides_read_only_role(
    legacy_db: str, fake_s3: FakeS3
) -> None:
    """docs/DATABASE_REHEARSAL.md §7: the role the checks (and the current
    app, outside supervised runs) use can read everything and write nothing."""
    for key in ("photos/1/a.jpg", "photos/1/b.jpg", "drawings/projects/1/pid.pdf"):
        fake_s3.objects[key] = (b"x", "application/octet-stream")
    assert run_alembic(legacy_db, "upgrade", "head").returncode == 0
    role = f"vri_readonly_{os.getpid()}"
    db_name = legacy_db.rsplit("/", 1)[1]
    guide = (Path(__file__).parents[2] / "docs" / "DATABASE_REHEARSAL.md").read_text()
    block = guide.split("```sql\n", 1)[1].split("```", 1)[0]
    sql = (
        block.replace("vri_readonly", role)
        .replace("<set by the owner>", "placeholder")
        .replace("<database>", db_name)
    )
    _sql(legacy_db, f"DROP ROLE IF EXISTS {role}")
    try:
        _sql(legacy_db, sql)
        url = make_url(legacy_db).set(username=role, password="placeholder")
        ro_url = url.render_as_string(hide_password=False)
        report = run(ro_url)
        assert report.errors == [], report.as_text()
        engine = create_engine(ro_url)
        try:
            with engine.connect() as conn, pytest.raises(InternalError):
                conn.execute(text("UPDATE projects SET name = 'x'"))
        finally:
            engine.dispose()
    finally:
        _sql(legacy_db, f"DROP OWNED BY {role}; DROP ROLE IF EXISTS {role}")
