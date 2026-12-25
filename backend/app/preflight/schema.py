"""Read a PostgreSQL database's shape from the system catalogue (increment 27).

The result is plain JSON-ready data, so the shape of a database migrated to
head can be kept in the repository (``expected_schema.json``) and any other
database — a restored copy of staging, a preview — compared with it before a
migration runs. Only ``SELECT``s on the catalogue; nothing is written.

Names that PostgreSQL makes up (constraint and index names, sequence names
inside ``nextval``) are left out of the comparison keys, because a database
created by hand years ago and one created by Alembic name the same thing
differently.
"""

import re
from typing import Any

from sqlalchemy import Connection, text

SCHEMA = "public"
PUBLICATION = "powersync"
# Written by migration a1f6c3d9e715 on the publication it creates. A
# publication without it was made by someone else and is never taken over.
PUBLICATION_MARKER = "vr-inspector: created by migration a1f6c3d9e715"

_NEXTVAL = re.compile(r"nextval\('[^']*'::regclass\)")


def normalize_default(default: str | None) -> str | None:
    """A column default with the sequence name taken out."""
    if default is None:
        return None
    return _NEXTVAL.sub("nextval(<sequence>)", default)


def _strip_name(definition: str, name: str) -> str:
    """``CREATE INDEX name ON public.t ...`` → ``CREATE INDEX ON t ...``."""
    out = definition.replace(f" INDEX {name} ON ", " INDEX ON ", 1)
    out = out.replace(f' INDEX "{name}" ON ', " INDEX ON ", 1)
    out = out.replace(f" TRIGGER {name} ", " TRIGGER ", 1)
    return out.replace(f"{SCHEMA}.", "")


def read_schema(conn: Connection) -> dict[str, Any]:
    """Tables, columns, foreign keys, indexes, checks, triggers, sequences."""
    tables: dict[str, dict[str, Any]] = {}
    for (name,) in conn.execute(
        text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = :s "
            "AND c.relkind IN ('r', 'p') ORDER BY c.relname"
        ),
        {"s": SCHEMA},
    ):
        tables[name] = {
            "columns": {},
            "foreign_keys": [],
            "indexes": [],
            "checks": [],
            "triggers": [],
        }

    for row in conn.execute(
        text(
            "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), "
            "a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity, "
            "pg_get_serial_sequence(quote_ident(c.relname), a.attname) "
            "FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            "WHERE n.nspname = :s AND c.relkind IN ('r', 'p') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY c.relname, a.attnum"
        ),
        {"s": SCHEMA},
    ):
        table, column, type_, not_null, default, identity, sequence = row
        tables[table]["columns"][column] = {
            "type": type_,
            "nullable": not not_null,
            "default": normalize_default(default),
            # Serial and identity columns both hand out ids from a sequence.
            "sequence": bool(sequence),
            "_sequence_name": sequence,
            "_identity": identity or "",
        }

    for row in conn.execute(
        text(
            "SELECT c.relname, con.contype, con.conname, "
            "pg_get_constraintdef(con.oid), con.convalidated, "
            "array(SELECT a.attname FROM unnest(con.conkey) WITH ORDINALITY k(n, o) "
            "  JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.n "
            "  ORDER BY k.o), "
            "rc.relname, "
            "array(SELECT a.attname FROM unnest(con.confkey) WITH ORDINALITY k(n, o) "
            "  JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.n "
            "  ORDER BY k.o), "
            "con.confdeltype "
            "FROM pg_constraint con "
            "JOIN pg_class c ON c.oid = con.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_class rc ON rc.oid = con.confrelid "
            "WHERE n.nspname = :s AND con.contype IN ('f', 'c') "
            "ORDER BY c.relname, con.conname"
        ),
        {"s": SCHEMA},
    ):
        table, kind, _name, definition, validated, cols, ref, ref_cols, on_delete = row
        if table not in tables:  # pragma: no cover - constraint on a view
            continue
        if kind == "f":
            tables[table]["foreign_keys"].append(
                {
                    "columns": list(cols),
                    "references": ref,
                    "ref_columns": list(ref_cols),
                    "on_delete": _ON_DELETE.get(on_delete, on_delete),
                    "_validated": bool(validated),
                }
            )
        else:
            tables[table]["checks"].append(definition)

    for table, name, definition in conn.execute(
        text(
            "SELECT tablename, indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = :s ORDER BY tablename, indexname"
        ),
        {"s": SCHEMA},
    ):
        if table in tables:
            tables[table]["indexes"].append(_strip_name(definition, name))

    for table, name, definition in conn.execute(
        text(
            "SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid) "
            "FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND NOT t.tgisinternal "
            "ORDER BY c.relname, t.tgname"
        ),
        {"s": SCHEMA},
    ):
        tables[table]["triggers"].append(_strip_name(definition, name))

    for spec in tables.values():
        for key in ("indexes", "checks", "triggers"):
            spec[key].sort()
        spec["foreign_keys"].sort(key=lambda fk: (fk["columns"], fk["references"]))

    return {"tables": tables, "publication": read_publication(conn)}


_ON_DELETE = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


def read_publication(conn: Connection) -> dict[str, Any] | None:
    """The ``powersync`` publication: its tables and whether the app made it."""
    row = conn.execute(
        text(
            "SELECT p.puballtables, obj_description(p.oid, 'pg_publication') "
            "FROM pg_publication p WHERE p.pubname = :name"
        ),
        {"name": PUBLICATION},
    ).first()
    if row is None:
        return None
    all_tables, comment = row
    tables = sorted(
        r[0]
        for r in conn.execute(
            text("SELECT tablename FROM pg_publication_tables WHERE pubname = :name"),
            {"name": PUBLICATION},
        )
    )
    return {
        "tables": tables,
        "all_tables": bool(all_tables),
        "_managed": comment == PUBLICATION_MARKER,
    }


def public_view(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema without the per-database details (keys starting ``_``).

    This is what ``expected_schema.json`` holds.
    """

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if not k.startswith("_")}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    return clean(schema)  # type: ignore[no-any-return]
