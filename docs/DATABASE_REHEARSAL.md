# Database move: preflight and rehearsal

Increment 27. How the staging database is moved onto the rebuilt app's schema
without losing anything, and how to prove that **before** it is done for real.
Every step on a real database is an **owner action** (session rule 5: the
automated sessions never touch AWS, the staging server or its secrets).

The short version: restore a copy, check it, migrate the copy, check it
again, prove the backup restores, and only then repeat on staging.

## The preflight command

```bash
cd backend
python -m app.preflight                            # report; exit code 1 if any error
python -m app.preflight --counts-out before.json   # also save every table's row count
python -m app.preflight --compare-counts before.json
python -m app.preflight --skip-files               # do not ask S3 about files
python -m app.preflight --json                     # the same report as JSON
```

It reads the database named by `DATABASE_URL` (the usual setting, so no
password goes on the command line) and **never writes to it**: every
transaction it opens is read-only, enforced by PostgreSQL itself, and it only
sends `HEAD` requests to S3. Exit codes: `0` no errors, `1` errors found,
`2` the database could not be reached.

What it checks:

| Area | What it looks at | When it is an error |
|---|---|---|
| revision | the Alembic revision the database is at | the revision is not in this code (the database is newer than the code) |
| schema | every table and column (type, empty allowed, default), foreign keys and their delete rule, index definitions, checks and triggers, against `backend/app/preflight/expected_schema.json` (the shape a fresh database has at head; a test keeps it current) | a column of another type (no migration changes an existing column's type, so the app would read it wrongly); an id column with no sequence; on a database **at head**, anything missing or different |
| sequences | each id sequence against the highest id already in its table | the next new row would get an id that is taken (typical after a copy or restore that skipped `setval`) |
| publication | the `powersync` publication offline sync reads from | missing on a database at head; made by someone else (no `vr-inspector:` comment); publishing every table; at head, another table list |
| orphans | every foreign key the app expects, where the database does not enforce it | a row names a parent that is not there (first ids listed) |
| duplicates | the same email twice in one project, one account with two memberships of a project, one file recorded as two photos or two drawings, two current revisions of a sheet, two ITPs with one document number | any case found (ids listed) |
| files | every file named by photos, drawings, reports, sign packs and signatures is in the bucket | a file is not there; S3 could not be asked (so "not checked" is never a pass) |
| counts | with `--compare-counts`, each table's rows against the saved counts | a table has fewer rows, or is gone |

On a database that has not been migrated yet (the current staging database
has no Alembic revision at all) whatever the migrations will add is listed as
**pending**, not as an error. Columns and tables the app does not use are
**warnings**: the migrations leave them alone.

### What to do about an error

| Error | What it means | What to do |
|---|---|---|
| Column … is X, expected Y | The real column differs from what the rebuild was built on (issue #7: the rebuild was tested on a reconstruction of the schema) | Stop. Attach the preflight report and `pg_dump --schema-only` to issue #7; a session adjusts the models and migrations |
| … point at a missing row of … | Rows whose parent was deleted while the old database did not enforce the link | Decide per row: delete the orphan, or point it at the right parent. Do it on staging (not only on the copy) and restore a new copy |
| … case(s) where the same email is a member … / one account holds two memberships | Duplicate memberships; the membership migration stops on them | Keep one membership of each and remove the others in Members, then restore a new copy |
| … one stored file is recorded as more than one photo / drawing | One upload was registered twice | Decide which record to keep; the other is deleted in the app |
| … the next new row would get id … | A sequence was left behind | On the copy: run the `setval` the report gives. If staging itself shows it, run it there in the quiet window, before the migration |
| … file(s) … are not in the bucket | A record names a file that S3 does not have | Look the keys up in the bucket (and its versions). Records whose file is gone are kept; photos among them will stay "not verified" (increment 23) |
| File storage could not be reached | The run had no read access to the bucket | Give the run read access (`s3:GetObject` on the bucket) or check files separately with `--skip-files` noted in the record |
| Publication powersync exists but was not created by the app | Something else already uses that name | Find out what made it before anything else; the migrations will not touch it. If it is a left-over of the app, drop it and let the migration recreate it |
| Publication powersync is missing (at head) | The migrating role could not create it | `powersync/README.md` → Publication, as the tables' owner |
| … rows, … before | A migration lost rows | Stop. Keep both reports and the logs; nothing goes to staging |

## Rehearsal (on a restored copy)

Never on staging itself, and never on the production database. Use a database
server that no running app points at.

1. **Restore a copy.** Restore the newest staging snapshot to a separate RDS
   instance (or `pg_dump -Fc` staging and `pg_restore` it into an empty
   database on a test server). Write down the snapshot id and the time.
2. **Read-only role for the checks.** On the copy, create the role from §7
   below. Point `DATABASE_URL` at the copy **with that role** while running
   the preflight, so even a mistake cannot write.
3. **Check before.** `python -m app.preflight --counts-out before.json >
   preflight-before.txt`. Settle every error (table above); after a fix on
   staging, go back to step 1 with a fresh copy.
4. **Backup of the copy.** `pg_dump -Fc --no-owner -f before-migration.dump
   <copy>` — this is the file the recovery test restores.
5. **Migrate the copy.** With the normal (owner) role:
   `cd backend && alembic upgrade head`, timing it (`time …`). Keep the log;
   the line "Publication powersync not created" or "… not created by this
   app" needs §"What to do".
6. **Check after.** With the read-only role again:
   `python -m app.preflight --compare-counts before.json >
   preflight-after.txt`. It must end with **0 error(s)**: the database is at
   head, every legacy row is still there, every file is found, and the
   publication is in order. Run `python -m app.verify_photos` (owner role)
   to check the photos on record (increment 23); it changes no rows except
   marking photos verified.
7. **Tested recovery.** Restore `before-migration.dump` into another empty
   database (`createdb vri_recovery && pg_restore --no-owner -d vri_recovery
   before-migration.dump`), point `DATABASE_URL` at it and run
   `python -m app.preflight --compare-counts before.json`. The counts must
   match exactly and the revision must be "none" again: this proves the way
   back works. Time it; that is how long a rollback would take.
8. **Record the rehearsal** (below) and keep the three reports with it.
   Then drop the copy and the recovery database.

### Rehearsal record

| Item | Value |
|---|---|
| Date, who ran it | |
| Snapshot restored (id, time taken) | |
| Code version (commit) | |
| Preflight before: errors / warnings / pending | |
| Errors settled (what, where) | |
| Migration time | |
| Preflight after: errors (must be 0) | |
| Rows before / after (from the two reports) | |
| Recovery restore time, counts matched (yes / no) | |
| `verify_photos`: verified / not verified | |

## The real move (later, at RG-3)

Only after a rehearsal with 0 errors after the migration, on the same code
version. In a quiet window: take a fresh RDS snapshot (the way back), run the
preflight on staging (read-only role) and compare it with the rehearsal's
"before", migrate, run the preflight with `--compare-counts`, run
`verify_photos`. If the "after" report has any error, restore the snapshot
and stop. Deployment itself stays switched off until RG-3 (session rule 9).

## §7 Read-only database role

For the preflight, and for the current app outside supervised side-by-side
runs (`docs/PARITY_CHECKLIST.md`, "The current app is read-only outside
supervised runs"). Run as the database owner; put the password in the
server's secret store, never in the repository:

```sql
CREATE ROLE vri_readonly LOGIN PASSWORD '<set by the owner>';
GRANT CONNECT ON DATABASE <database> TO vri_readonly;
GRANT USAGE ON SCHEMA public TO vri_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO vri_readonly;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO vri_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO vri_readonly;
ALTER ROLE vri_readonly SET default_transaction_read_only = on;
```

With the current app's backend on this role it shows everything but every
save fails with a database error, which is the point. A test
(`tests/test_preflight.py`) runs the preflight under exactly this role.

## Keeping the expected shape current

`backend/app/preflight/expected_schema.json` is generated, not written by
hand. After adding a migration, regenerate it from a fresh database:

```bash
cd backend
UPDATE_EXPECTED_SCHEMA=1 pytest tests/test_preflight.py -k expected
```

CI fails while the file is out of date, so a migration and its expected shape
always land together.
