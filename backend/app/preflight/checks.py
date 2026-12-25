"""The preflight checks (increment 27): compare, count, look for trouble.

Every check reads; none writes. Each one returns :class:`Finding` rows:

* ``error`` — must be settled before the move (exit code 1);
* ``warning`` — worth a look, does not block;
* ``pending`` — not there yet, and the migrations will add it (only on a
  database that is not at head yet);
* ``ok`` — the check ran and found nothing.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Connection, text

from app.preflight.schema import PUBLICATION, PUBLICATION_MARKER

Level = Literal["error", "warning", "pending", "ok"]


@dataclass(frozen=True)
class Finding:
    level: Level
    area: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "area": self.area, "message": self.message}


def _q(name: str) -> str:
    """Quote an identifier that came from the catalogue or the expected file."""
    return '"' + name.replace('"', '""') + '"'


# --- schema -----------------------------------------------------------------


def compare_schema(
    actual: dict[str, Any], expected: dict[str, Any], *, at_head: bool
) -> list[Finding]:
    """Tables, columns (type, null, default, id sequence), keys, indexes,
    checks and triggers of ``actual`` against ``expected``.

    Something missing is ``pending`` before the migrations ran and an
    ``error`` after. A column of another type is always an error: no
    migration changes the type of an existing column, so the app would read
    it wrongly.
    """
    out: list[Finding] = []
    missing: Level = "error" if at_head else "pending"
    differs: Level = "error" if at_head else "warning"
    have, want = actual["tables"], expected["tables"]

    for table in sorted(set(want) - set(have)):
        out.append(Finding(missing, "schema", f"Table {table} is missing."))
    for table in sorted(set(have) - set(want)):
        out.append(
            Finding(
                "warning",
                "schema",
                f"Table {table} is not part of the app; the migrations leave it alone.",
            )
        )

    for table in sorted(set(want) & set(have)):
        a, e = have[table], want[table]
        for column in e["columns"]:
            ec = e["columns"][column]
            ac = a["columns"].get(column)
            where = f"{table}.{column}"
            if ac is None:
                out.append(Finding(missing, "schema", f"Column {where} is missing."))
                continue
            if ac["type"] != ec["type"]:
                out.append(
                    Finding(
                        "error",
                        "schema",
                        f"Column {where} is {ac['type']}, expected {ec['type']}. "
                        "No migration changes an existing column's type.",
                    )
                )
            if ac["nullable"] != ec["nullable"]:
                state = "allows" if ac["nullable"] else "refuses"
                out.append(
                    Finding(
                        differs,
                        "schema",
                        f"Column {where} {state} empty values; expected the opposite.",
                    )
                )
            if ec["sequence"] and not ac["sequence"]:
                out.append(
                    Finding(
                        "error",
                        "schema",
                        f"Column {where} has no id sequence: new rows get no id.",
                    )
                )
            elif ac["default"] != ec["default"] and not (
                ec["sequence"] and ac["sequence"]
            ):
                out.append(
                    Finding(
                        differs,
                        "schema",
                        f"Column {where} defaults to {ac['default']}, "
                        f"expected {ec['default']}.",
                    )
                )
        for column in a["columns"]:
            if column not in e["columns"]:
                out.append(
                    Finding(
                        "warning",
                        "schema",
                        f"Column {table}.{column} is not used by the app; "
                        "the migrations leave it alone.",
                    )
                )

        a_fks = {tuple(fk["columns"]): fk for fk in a["foreign_keys"]}
        e_fks = {tuple(fk["columns"]): fk for fk in e["foreign_keys"]}
        for cols, efk in e_fks.items():
            label = f"{table}({', '.join(cols)})"
            target = f"{efk['references']}({', '.join(efk['ref_columns'])})"
            afk = a_fks.get(cols)
            if afk is None:
                out.append(
                    Finding(
                        missing,
                        "schema",
                        f"Foreign key {label} → {target} is missing.",
                    )
                )
            elif (afk["references"], afk["ref_columns"], afk["on_delete"]) != (
                efk["references"],
                efk["ref_columns"],
                efk["on_delete"],
            ):
                out.append(
                    Finding(
                        differs,
                        "schema",
                        f"Foreign key {label} points to {afk['references']}"
                        f"({', '.join(afk['ref_columns'])}) ON DELETE "
                        f"{afk['on_delete']}; expected {target} ON DELETE "
                        f"{efk['on_delete']}.",
                    )
                )
        for cols, afk in a_fks.items():
            if cols not in e_fks:
                out.append(
                    Finding(
                        "warning",
                        "schema",
                        f"Foreign key {table}({', '.join(cols)}) → "
                        f"{afk['references']} is not part of the app.",
                    )
                )

        for key, noun in (
            ("indexes", "Index"),
            ("checks", "Check"),
            ("triggers", "Trigger"),
        ):
            got, exp = set(a[key]), set(e[key])
            for item in sorted(exp - got):
                out.append(Finding(missing, "schema", f"{noun} missing: {item}"))
            for item in sorted(got - exp):
                out.append(
                    Finding("warning", "schema", f"{noun} not part of the app: {item}")
                )

    if not any(f.area == "schema" and f.level != "warning" for f in out):
        out.append(Finding("ok", "schema", "Tables and columns match."))
    return out


def check_sequences(conn: Connection, actual: dict[str, Any]) -> list[Finding]:
    """Each id sequence must be past the highest id already in its table.

    A sequence left behind (rows copied in with their ids, a restore that
    skipped ``setval``) hands out an id that is taken, and the next insert
    fails.
    """
    out: list[Finding] = []
    for table, spec in sorted(actual["tables"].items()):
        for column, col in spec["columns"].items():
            sequence = col.get("_sequence_name")
            if not sequence:
                continue
            last, called = conn.execute(
                text(f"SELECT last_value, is_called FROM {sequence}")  # catalogue name
            ).one()
            highest = conn.execute(
                text(f"SELECT max({_q(column)}) FROM {_q(table)}")
            ).scalar()
            next_value = last + 1 if called else last
            if highest is not None and next_value <= highest:
                out.append(
                    Finding(
                        "error",
                        "sequences",
                        f"{table}.{column}: the next new row would get id "
                        f"{next_value}, but ids go up to {highest}. Run "
                        f"SELECT setval('{sequence}', {highest}); on the copy.",
                    )
                )
    if not out:
        out.append(
            Finding("ok", "sequences", "Every id sequence is ahead of its table.")
        )
    return out


# --- publication -------------------------------------------------------------


def check_publication(
    actual: dict[str, Any] | None,
    expected: dict[str, Any] | None,
    *,
    at_head: bool,
) -> list[Finding]:
    """The ``powersync`` publication offline sync reads from.

    Missing on a migrated database is an error, not just the warning the
    migration logs: phones would never receive changes.
    """
    if expected is None:  # pragma: no cover - the expected file always has one
        return []
    if actual is None:
        level: Level = "error" if at_head else "pending"
        return [
            Finding(
                level,
                "publication",
                f"Publication {PUBLICATION} is missing: offline sync cannot work. "
                "See powersync/README.md, Publication.",
            )
        ]
    out: list[Finding] = []
    if not actual.get("_managed"):
        out.append(
            Finding(
                "error",
                "publication",
                f"Publication {PUBLICATION} exists but was not created by the app "
                f"(no comment '{PUBLICATION_MARKER}'). The migration leaves it "
                "alone; decide who owns it before the move.",
            )
        )
    if actual.get("all_tables"):
        out.append(
            Finding(
                "error",
                "publication",
                f"Publication {PUBLICATION} publishes every table, including "
                "signing links and email logs that must never reach phones.",
            )
        )
    else:
        got, want = set(actual["tables"]), set(expected["tables"])
        if got != want:
            parts = []
            if want - got:
                parts.append("missing " + ", ".join(sorted(want - got)))
            if got - want:
                parts.append("extra " + ", ".join(sorted(got - want)))
            out.append(
                Finding(
                    "error" if at_head else "warning",
                    "publication",
                    f"Publication {PUBLICATION} tables differ: {'; '.join(parts)}.",
                )
            )
    if not out:
        out.append(
            Finding("ok", "publication", f"Publication {PUBLICATION} is in order.")
        )
    return out


# --- data --------------------------------------------------------------------


def check_orphans(
    conn: Connection, actual: dict[str, Any], expected: dict[str, Any]
) -> list[Finding]:
    """Rows that point at a parent that is not there.

    Checked for every foreign key the app expects, wherever the database does
    not already enforce that key (old tables made by hand often do not).
    """
    out: list[Finding] = []
    have = actual["tables"]
    for table, spec in sorted(expected["tables"].items()):
        if table not in have:
            continue
        enforced = {
            (tuple(fk["columns"]), fk["references"], tuple(fk["ref_columns"]))
            for fk in have[table]["foreign_keys"]
            if fk.get("_validated")
        }
        for fk in spec["foreign_keys"]:
            cols, parent, ref_cols = fk["columns"], fk["references"], fk["ref_columns"]
            if (tuple(cols), parent, tuple(ref_cols)) in enforced:
                continue
            if parent not in have:
                continue
            if not set(cols) <= set(have[table]["columns"]) or not set(ref_cols) <= set(
                have[parent]["columns"]
            ):
                continue
            present = " AND ".join(f"c.{_q(c)} IS NOT NULL" for c in cols)
            match = " AND ".join(
                f"p.{_q(r)} = c.{_q(c)}" for c, r in zip(cols, ref_cols, strict=True)
            )
            id_col = "c.id" if "id" in have[table]["columns"] else "NULL"
            rows = conn.execute(
                text(
                    f"SELECT count(*) OVER (), {id_col} FROM {_q(table)} c "
                    f"WHERE {present} AND NOT EXISTS "
                    f"(SELECT 1 FROM {_q(parent)} p WHERE {match}) "
                    "ORDER BY 2 LIMIT 5"
                )
            ).all()
            if rows:
                ids = ", ".join(str(r[1]) for r in rows if r[1] is not None)
                out.append(
                    Finding(
                        "error",
                        "orphans",
                        f"{rows[0][0]} row(s) in {table} ({', '.join(cols)}) point "
                        f"at a missing row of {parent}"
                        + (f"; first ids: {ids}" if ids else "")
                        + ".",
                    )
                )
    if not out:
        out.append(Finding("ok", "orphans", "Every row's parent is there."))
    return out


@dataclass(frozen=True)
class DuplicateRule:
    table: str
    columns: tuple[str, ...]
    key: tuple[str, ...]  # SQL expressions grouped on
    where: str
    meaning: str


DUPLICATE_RULES: tuple[DuplicateRule, ...] = (
    DuplicateRule(
        "project_members",
        ("project_id", "user_email"),
        ("project_id", "lower(user_email)"),
        "user_email IS NOT NULL",
        "the same email is a member of one project more than once",
    ),
    DuplicateRule(
        "project_members",
        ("project_id", "user_sub"),
        ("project_id", "user_sub"),
        "user_sub IS NOT NULL",
        "one account holds two memberships of one project (the migration stops)",
    ),
    DuplicateRule(
        "photos",
        ("s3_key",),
        ("s3_key",),
        "s3_key IS NOT NULL",
        "one stored file is recorded as more than one photo",
    ),
    DuplicateRule(
        "drawings",
        ("s3_key",),
        ("s3_key",),
        "s3_key IS NOT NULL",
        "one stored file is recorded as more than one drawing",
    ),
    DuplicateRule(
        "drawings",
        ("series_id", "superseded_at"),
        ("series_id",),
        "superseded_at IS NULL",
        "a sheet has more than one current revision",
    ),
    DuplicateRule(
        "project_itps",
        ("project_id", "seq"),
        ("project_id", "seq"),
        "seq IS NOT NULL",
        "two ITPs of one project share a document number",
    ),
)


def check_duplicates(conn: Connection, actual: dict[str, Any]) -> list[Finding]:
    out: list[Finding] = []
    have = actual["tables"]
    for rule in DUPLICATE_RULES:
        if rule.table not in have or not set(rule.columns) <= set(
            have[rule.table]["columns"]
        ):
            continue
        key = ", ".join(rule.key)
        groups = conn.execute(
            text(
                f"SELECT count(*) OVER (), array_agg(id ORDER BY id) "
                f"FROM {_q(rule.table)} WHERE {rule.where} "
                f"GROUP BY {key} HAVING count(*) > 1 ORDER BY min(id) LIMIT 5"
            )
        ).all()
        if groups:
            listed = "; ".join(
                "ids " + ", ".join(str(i) for i in ids) for _, ids in groups
            )
            out.append(
                Finding(
                    "error",
                    "duplicates",
                    f"{groups[0][0]} case(s) where {rule.meaning} "
                    f"({rule.table}): {listed}.",
                )
            )
    if not out:
        out.append(Finding("ok", "duplicates", "No duplicates found."))
    return out


# Columns that name a file in S3 (Hard Rule 8: every file lives there).
FILE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("photos", "s3_key"),
    ("drawings", "s3_key"),
    ("inspection_reports", "s3_key"),
    ("itp_sign_packs", "s3_key"),
    ("itp_signatures", "signature_s3_key"),
)


def check_files(
    conn: Connection,
    actual: dict[str, Any],
    exists: Callable[[str], bool],
    *,
    limit: int | None = None,
) -> list[Finding]:
    """Every file a row names is in the bucket (``HEAD`` requests only).

    ``exists`` raises when storage cannot be asked; the caller reports that.
    """
    out: list[Finding] = []
    have = actual["tables"]
    checked = 0
    for table, column in FILE_COLUMNS:
        if table not in have or column not in have[table]["columns"]:
            continue
        sql = (
            f"SELECT id, {_q(column)} FROM {_q(table)} "
            f"WHERE {_q(column)} IS NOT NULL ORDER BY id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        missing: list[tuple[int, str]] = []
        for row_id, key in conn.execute(text(sql)):
            checked += 1
            if not exists(key):
                missing.append((row_id, key))
        if missing:
            shown = "; ".join(f"id {i}: {k}" for i, k in missing[:5])
            out.append(
                Finding(
                    "error",
                    "files",
                    f"{len(missing)} file(s) named in {table}.{column} are not in "
                    f"the bucket: {shown}.",
                )
            )
    if not out:
        note = f" ({checked} checked" + (
            f", at most {limit} per column)" if limit else ")"
        )
        out.append(
            Finding("ok", "files", "Every file named is in the bucket" + note + ".")
        )
    return out


# --- counts ------------------------------------------------------------------


def table_counts(conn: Connection, tables: Iterable[str]) -> dict[str, int]:
    return {
        table: int(conn.execute(text(f"SELECT count(*) FROM {_q(table)}")).scalar_one())
        for table in sorted(tables)
    }


def compare_counts(before: dict[str, int], now: dict[str, int]) -> list[Finding]:
    """Row counts after a migration against the counts taken before it.

    Fewer rows, or a table gone, is an error: migrations only add.
    """
    out: list[Finding] = []
    for table, count in sorted(before.items()):
        if table not in now:
            out.append(
                Finding(
                    "error", "counts", f"Table {table} is gone ({count} rows before)."
                )
            )
        elif now[table] < count:
            out.append(
                Finding(
                    "error",
                    "counts",
                    f"{table}: {now[table]} rows, {count} before.",
                )
            )
        elif now[table] > count:
            out.append(
                Finding(
                    "warning",
                    "counts",
                    f"{table}: {now[table]} rows, {count} before (rows added).",
                )
            )
    if not out:
        out.append(
            Finding("ok", "counts", f"Row counts match for all {len(before)} tables.")
        )
    return out
