"""Database preflight (rebuild increment 27).

Read-only check of a database before it is migrated or run side by side:

    python -m app.preflight                       # report, exit 1 on any error
    python -m app.preflight --counts-out before.json
    python -m app.preflight --compare-counts before.json

See ``docs/DATABASE_REHEARSAL.md`` for when to run what.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from app.preflight import checks
from app.preflight.checks import Finding
from app.preflight.schema import public_view, read_schema

BACKEND_DIR = Path(__file__).resolve().parents[2]
EXPECTED_FILE = Path(__file__).with_name("expected_schema.json")


def head_revision() -> str:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "app" / "alembic"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def known_revisions() -> set[str]:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "app" / "alembic"))
    return {s.revision for s in ScriptDirectory.from_config(config).walk_revisions()}


def read_only_engine(url: str) -> Any:
    """Every transaction on this engine is READ ONLY (PostgreSQL enforces it)."""
    return create_engine(
        url,
        poolclass=NullPool,
        connect_args={
            "options": "-c default_transaction_read_only=on -c statement_timeout=300000"
        },
    )


def database_revision(conn: Connection, schema: dict[str, Any]) -> str | None:
    if "alembic_version" not in schema["tables"]:
        return None
    return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


@dataclass
class Report:
    revision: str | None
    head: str
    state: str
    findings: list[Finding] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "error"]

    def as_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "head": self.head,
            "state": self.state,
            "errors": len(self.errors),
            "findings": [f.as_dict() for f in self.findings],
            "counts": self.counts,
        }

    def as_text(self) -> str:
        lines = [
            "VR Inspector database preflight (read-only)",
            f"Database revision: {self.revision or 'none (never migrated by Alembic)'}",
            f"Code head:         {self.head}",
            f"State:             {self.state}",
            "",
        ]
        areas: list[str] = []
        for f in self.findings:
            if f.area not in areas:
                areas.append(f.area)
        for area in areas:
            lines.append(f"[{area}]")
            for f in self.findings:
                if f.area == area:
                    lines.append(f"  {f.level.upper():8} {f.message}")
            lines.append("")
        warnings = sum(1 for f in self.findings if f.level == "warning")
        pending = sum(1 for f in self.findings if f.level == "pending")
        lines.append(
            f"Result: {len(self.errors)} error(s), {warnings} warning(s), "
            f"{pending} pending (added by the migrations)."
        )
        lines.append(
            "Settle every error before the move."
            if self.errors
            else "No errors: ready for the next rehearsal step."
        )
        return "\n".join(lines) + "\n"


def run(
    url: str,
    *,
    expected: dict[str, Any] | None = None,
    check_files: bool = True,
    file_limit: int | None = None,
    exists: Any = None,
    before_counts: dict[str, int] | None = None,
) -> Report:
    """Run every check against the database at ``url``; writes nothing."""
    expected = expected or json.loads(EXPECTED_FILE.read_text())
    head = head_revision()
    engine = read_only_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW transaction_read_only")).scalar() == "on"
            actual = read_schema(conn)
            revision = database_revision(conn, actual)
            at_head = revision == head
            if revision is None:
                state = "not migrated yet: missing parts are listed as pending"
            elif at_head:
                state = "at head: everything the app expects must be there"
            elif revision in known_revisions():
                state = "behind head: missing parts are listed as pending"
            else:
                state = "unknown revision: this database is newer than this code"
            report = Report(revision=revision, head=head, state=state)
            if revision is not None and revision not in known_revisions():
                report.findings.append(
                    Finding(
                        "error",
                        "revision",
                        f"Revision {revision} is not in this code; use the code "
                        "the database was migrated with.",
                    )
                )
            if expected.get("revision") != head:
                report.findings.append(
                    Finding(
                        "error",
                        "revision",
                        "expected_schema.json was written for revision "
                        f"{expected.get('revision')}, not head {head}.",
                    )
                )
            report.findings += checks.compare_schema(actual, expected, at_head=at_head)
            report.findings += checks.check_sequences(conn, actual)
            report.findings += checks.check_publication(
                actual.get("publication"), expected.get("publication"), at_head=at_head
            )
            report.findings += checks.check_orphans(conn, actual, expected)
            report.findings += checks.check_duplicates(conn, actual)
            if check_files:
                report.findings += _files(conn, actual, exists, file_limit)
            else:
                report.findings.append(
                    Finding("warning", "files", "Not checked (--skip-files).")
                )
            report.counts = checks.table_counts(conn, actual["tables"])
            if before_counts is not None:
                report.findings += checks.compare_counts(before_counts, report.counts)
    finally:
        engine.dispose()
    return report


def _files(
    conn: Connection, actual: dict[str, Any], exists: Any, limit: int | None
) -> list[Finding]:
    from app.core.storage import StorageUnavailable, storage

    try:
        return checks.check_files(conn, actual, exists or storage.exists, limit=limit)
    except StorageUnavailable:
        return [
            Finding(
                "error",
                "files",
                "File storage could not be reached, so files were not checked. "
                "Give the run read access to the bucket, or pass --skip-files "
                "and check files separately.",
            )
        ]


def write_expected(url: str, path: Path = EXPECTED_FILE) -> dict[str, Any]:
    """Write the shape of a database at head (a fresh one) as the expected file."""
    head = head_revision()
    engine = read_only_engine(url)
    try:
        with engine.connect() as conn:
            schema = read_schema(conn)
            revision = database_revision(conn, schema)
    finally:
        engine.dispose()
    if revision != head:
        raise SystemExit(
            f"The database is at {revision}, not head {head}; migrate a fresh "
            "database to head first."
        )
    data = {"revision": head, **public_view(schema)}
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    return data
