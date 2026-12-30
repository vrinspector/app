# VR Inspector — Data model (increment 03)

The rebuild's SQLModel tables live in `backend/app/models.py`; the Alembic
baseline that creates or reconciles them is
`backend/app/alembic/versions/b7d3e9a1c204_data_layer_baseline.py`.

Hard Rules applied (PRD v2.63 §3): INTEGER primary keys with an added external
`public_id` (UUID); Auth0 identity with **no users table** (attribution
columns hold the Auth0 email, exactly as the live schema does); S3-only file
storage (tables hold S3 keys only); API prefix unchanged.

## How the baseline behaves on the live database

The legacy Block 1–8E tables on staging were created without Alembic. The
baseline is therefore *reconciling*, not destructive:

| Database | What `alembic upgrade head` does |
|---|---|
| Fresh (CI, local Compose, new environment) | Creates all seven tables from the frozen definitions. |
| Live staging/production (tables already exist) | Adds only what is missing — `public_id` (back-filled per row with `gen_random_uuid()`), `project_members.user_sub`, `photos.content_type`, indexes, and the `public_id` unique constraints. Existing columns, types and rows are left exactly as they are. |

`alembic downgrade` refuses to drop a domain table that holds rows, so an
accidental downgrade on a live database stops instead of destroying records.

Tested in `backend/tests/alembic/test_data_layer_baseline.py` against an empty
database and against `backend/app/alembic/legacy/staging_schema_reconstructed.sql`
with sample rows. Both end states have **no autogenerate diff** against the
models (ignoring the column comment and the legacy constraint's name).

## Owner action: replace the reconstructed schema with the real one

`staging_schema_reconstructed.sql` is a *reconstruction*, not a dump. To close
the increment 03 acceptance criterion ("applies cleanly to a copy of the real
schema") against the real DDL, replace that file with the output of

```bash
pg_dump --schema-only --no-owner --no-privileges "$DATABASE_URL_SYNC" \
  > backend/app/alembic/legacy/staging_schema_reconstructed.sql
```

run from the staging server (it contains table definitions only — no data, no
secrets), then run the backend test suite. If the dump shows different column
names or types for the five inferred tables, adjust `models.py` and the
baseline's `_columns()` to match the live DDL (the legacy SQL is the spec).

## Column provenance

Legend — **verified**: byte-exact from the deployed router / migration or the
PRD v2.59 "deployed" schema tables; **contract**: name taken from the deployed
SPA's request/response fields (type and length are the rebuild's assumption);
**rebuild**: added by increment 03 for the Phase 2 baseline.

### projects

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | contract (`p.id`) |
| public_id | UUID, unique, default `gen_random_uuid()` | rebuild |
| name | VARCHAR(255) NOT NULL | contract |
| client | VARCHAR(255) | contract |
| location | VARCHAR(255) | contract |
| status | VARCHAR(20) NOT NULL default `active` (`active`/`on_hold`/`complete`) | contract |
| created_by | VARCHAR(255) (Auth0 email / display name) | contract (POST body) |
| created_at, updated_at | TIMESTAMPTZ NOT NULL default `now()` | contract / legacy pattern |

### project_members

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | contract (`m.id`) |
| public_id | UUID | rebuild |
| project_id | INTEGER FK → projects ON DELETE CASCADE | verified (router join) |
| user_email | VARCHAR(255) NOT NULL | **verified** — the deployed drawings router joins `project_members.user_email` |
| user_sub | VARCHAR(255) NULL, indexed | rebuild — Auth0 `sub` anchor, filled when the invited person first signs in with that address, verified; from then on the only thing that matches the membership (increment 22) |
| role | VARCHAR(20) NOT NULL default `inspector` (`owner`/`inspector`/`viewer`) | contract |
| invited_by | VARCHAR(255) | contract (assumed) |
| created_at | TIMESTAMPTZ | legacy pattern |
| unique (project_id, user_email) | | contract (one membership per email) |
| unique (project_id, user_sub) where `user_sub` is set — `uq_project_members_sub`, migration `c3d8e5b1f472` | | rebuild — increment 22 (one membership per account; the migration stops and lists duplicates instead of merging them) |

### inspections

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | contract |
| public_id | UUID | rebuild |
| project_id | INTEGER FK → projects CASCADE | contract (`?project_id=`) |
| title | VARCHAR(255) NOT NULL | contract |
| inspection_type | VARCHAR(30) (`civil`/`structural`/`mechanical`/`electrical`/`piping`/`general`) | contract (POST sends `inspection_type`; the list card reads `type` — the port in increment 04 returns both) |
| inspector | VARCHAR(255) | contract |
| notes | TEXT | contract |
| status | VARCHAR(20) NOT NULL default `open` | contract (POST) |
| inspection_status | VARCHAR(20) NOT NULL default `open` (`open`/`closed`, Block 8B sign-off) | contract (`inspection_status === 'closed'`) |
| signed_off_by | VARCHAR(255) | contract |
| signed_off_at | TIMESTAMPTZ | contract |
| created_at, updated_at | TIMESTAMPTZ | contract / legacy pattern |

### findings

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | contract |
| public_id | UUID | rebuild |
| inspection_id | INTEGER FK → inspections CASCADE | contract |
| title | VARCHAR(255) NOT NULL | contract |
| description | TEXT | contract |
| priority | VARCHAR(10) NOT NULL default `medium` (`high`/`medium`/`low`) | contract |
| location_ref | VARCHAR(255) | contract |
| status | VARCHAR(20) NOT NULL default `open` (`open`/`in-progress`/`resolved`) | contract |
| resolved_by | VARCHAR(255) | contract |
| resolved_at | TIMESTAMPTZ | contract |
| resolution_notes | TEXT | contract |
| created_at, updated_at | TIMESTAMPTZ | legacy pattern |

### photos

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | contract |
| public_id | UUID | rebuild |
| inspection_id | INTEGER FK → inspections CASCADE | contract |
| finding_id | INTEGER NULL FK → findings SET NULL, indexed (migration `d5a1b7c3e902`) | rebuild (increment 11a: a photo taken in the capture loop is filed under its finding; site photos stay NULL) |
| s3_key | VARCHAR(512) NOT NULL (`photos/…`, S3 only; the final copy once verified) | contract |
| upload_key, sha256, file_size, verified_at, verification_error | see "Verified photo evidence" below | rebuild (increment 23) |
| filename | VARCHAR(255) | contract |
| content_type | VARCHAR(100) | rebuild (presign request carries it) |
| uploaded_by | VARCHAR(255) | contract |
| created_at | TIMESTAMPTZ | legacy pattern |

`view_url` on photo responses is a presigned S3 GET URL generated by the API,
not a stored column.

### drawings — verified (PRD v2.59 deployed schema + Block 8E)

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | verified |
| public_id | UUID | rebuild |
| project_id | INTEGER FK → projects CASCADE | verified |
| title | VARCHAR(255) NOT NULL | verified |
| drawing_number | VARCHAR(100) | verified |
| discipline | VARCHAR(30) NOT NULL default `general` | verified (router default) |
| filename | VARCHAR(255) NOT NULL | verified |
| s3_key | VARCHAR(512) NOT NULL (`drawings/projects/{project_id}/{uuid}{ext}`) | verified |
| file_type | VARCHAR(16) NOT NULL default `png` | verified |
| file_size | BIGINT | verified (router INSERT column; type assumed) |
| view_url, thumbnail_url | TEXT | verified |
| page_width_pts, page_height_pts | NUMERIC | **verified** — Block 8E migration |
| uploaded_by | VARCHAR(255) | verified |
| created_at, updated_at | TIMESTAMPTZ default `now()` | verified |

### inspection_pins — verified (PRD v2.59 deployed schema + Block 8E)

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | verified |
| public_id | UUID | rebuild |
| drawing_id | INTEGER FK → drawings CASCADE | verified |
| finding_id | INTEGER FK → findings SET NULL | verified |
| tag_number | VARCHAR(100) | verified |
| label | VARCHAR(255) | verified |
| x_pct, y_pct | NUMERIC(6,3) NOT NULL (0–100, zoom-independent) | verified |
| status | VARCHAR(20) NOT NULL default `not_started` | verified (router default) |
| notes | TEXT | verified |
| discipline_data | JSONB | verified |
| page_number | INTEGER NOT NULL default 1 (+ byte-exact column comment) | **verified** — Block 8E migration |
| created_by | VARCHAR(255) | verified |
| created_at | TIMESTAMPTZ | verified |
| itp_item_id | INTEGER FK → itp_items SET NULL, indexed | rebuild — increment 12, the drawing-anchored hold point |

### inspection_reports (rebuild, increment 10 — migration `c4e8f2a7b911`)

Not a legacy table: the deployed `POST /reports/generate` wrote a PDF to S3
and returned a presigned URL without recording it. The rebuild keeps every
generated report as a numbered version (ADR-009 "versions kept in S3").
Purely additive; the migration skips the table if it already exists and the
downgrade refuses to drop it while it holds rows.

| Column | Type | Source |
|---|---|---|
| id | SERIAL PK | rebuild |
| public_id | UUID | rebuild |
| inspection_id | INTEGER FK → inspections CASCADE, indexed | rebuild |
| version | INTEGER NOT NULL; unique (inspection_id, version) | rebuild — 1, 2, 3 … per inspection |
| s3_key | VARCHAR(512) NOT NULL (`reports/inspections/{inspection_id}/v{n}-{uuid}.pdf`) | rebuild |
| filename | VARCHAR(255) NOT NULL (download name) | rebuild |
| file_size | BIGINT | rebuild |
| finding_count, photo_count | INTEGER NOT NULL default 0 (what the PDF covers) | rebuild |
| generated_by | VARCHAR(255) (verified Auth0 email) | rebuild |
| created_at | TIMESTAMPTZ | rebuild |

`LEGACY_TABLES` in `app/models.py` names the seven tables above that exist
on the live database; `DOMAIN_TABLES` adds this one and the ITP tables below.

## Block 9.5 — ITP / hold points and Areas (increment 12, migration `e7c2a9f4b613`)

Eight new tables (PRD v2.63 §5, owner decision 2026-11-08 for Areas) and one
new nullable column on `inspection_pins`. Purely additive on the live database.
Routes and screens: increment 13 (`docs/API_PORT.md`, `docs/SCREENS.md`). `id` (SERIAL PK) and
`public_id` (UUID) are on every table and omitted below.

| Table | Purpose | Columns |
|---|---|---|
| `project_areas` | Level / lot / stage / chainage of a project | `project_id` (CASCADE), `parent_area_id` (self, SET NULL), `name`, `area_type` (level, lot, stage, chainage, other), `sort_order`, `created_by`, timestamps |
| `itp_templates` | Master ITP, one row per version | `template_key` (groups the versions), `version` (unique per key), `name`, `description`, `status` (draft, published, archived), `body` (SurveyJS JSON), `created_by`, `created_by_sub`, timestamps |
| `project_itps` | Frozen copy for a project, optionally one area | `project_id` (CASCADE), `area_id` (SET NULL), `template_id` (SET NULL), `template_version`, `title`, `status` (not_started, in_progress, complete, voided), `body` (copied at import), `pack_s3_key`, `pack_version`, `created_by`, timestamps |
| `itp_items` | One checklist line | `project_itp_id` (CASCADE), `section`, `element_name` (SurveyJS element in `body`), `requirement`, `classification` (hold, witness, surveillance, record; required, no default), `status` (pending, pass, fail, na), `notes`, `sort_order`, timestamps |
| `signoff_roles` | Role on a project | `project_id` (CASCADE), `role_name` (unique per project), `party` (contractor, client, engineer), `signer_email`, `created_at` |
| `itp_item_required_roles` | Which roles an item needs | `itp_item_id` (CASCADE), `signoff_role_id` (CASCADE), unique together |
| `external_sign_tokens` | No-account signing link | `token_hash` (SHA-256 hex, unique, must be 64 characters), `project_itp_id` / `area_id` (CASCADE; exactly one set), `signoff_role_id` (CASCADE), `signer_email`, `expires_at` (default 14 days), `used_at`, `revoked`, `created_by`, `created_at` |
| `itp_signatures` | One stamped signature | `project_itp_id` (CASCADE), `itp_item_id` (CASCADE; NULL = whole pack), `signoff_role_id` and `external_token_id` (SET NULL), `role_name` and `party` (copied), `signer_name`, `signer_email`, `signer_sub`, `method` (in_app, external_link), `signed_at`, `gps_lat`, `gps_lng`, `weather` (JSONB), `signature_s3_key` |

`itp_item_required_roles` is not named in the plan's list: PRD §5 gives an item
"required sign-off roles", and a link table lets "every required role has
signed" be an ordinary query with real foreign keys.

Rules the database enforces:

* **Frozen copies.** `project_itps.body` is its own JSON, so editing or deleting
  a master cannot reach it. Editing a master adds the next `version`.
* **At most one area.** `project_itps.area_id` is a single nullable column.
* **Signed evidence cannot be deleted piecemeal.** `BEFORE DELETE` triggers
  (`vri_guard_area_delete`, `vri_guard_project_itp_delete`,
  `vri_guard_itp_item_delete`) refuse with `restrict_violation` (IntegrityError)
  to delete an area with a signed ITP, an ITP with any signature, or an item with
  a signature. Deleting the whole **project** still cascades: each guard first
  checks that the parent still exists, and in a cascade it no longer does.
  This is why the ITP tables have no ORM `Relationship`s: an ORM cascade deletes
  children while the parent still exists and would trip the guard.
* **Tokens are stored only as a hash**, and every token opens exactly one ITP or
  one area.

Enforced in the API layer (increment 13; external tokens in 14), like `photos.finding_id` and the
value vocabularies: an ITP's area, an area's parent, a role and a pin's item
must belong to the same project; no parent-area cycles; a role that items still
require cannot be deleted (it would quietly clear the hold point); a hold point
blocks completion until every required role has signed.

Decisions for the owner (non-blocking; say if any should change):

35. **Masters belong to the account that created them.** PRD §5 says
    "company-level", but the app has no company record, so the template list in
    increment 13 is per account until one exists.
36. **Sign-off roles are per project**, not per ITP, so "Client engineer" and
    their email are entered once and reused across all 40 lots.
37. **Deleting an area with only unsigned ITPs keeps them** as whole-project
    ITPs rather than deleting them. Child areas move to the top level.
38. ~~**Deleting a whole project still deletes its signed ITPs**~~ — replaced
    by owner decision C (increment 25): a project holding signed-off
    inspections, sign-off history or ITP signatures is never deleted; it is
    archived. See "Closed means closed" below.

## Outbound email send log (increment 13.5, migration `f3b8d1c6a425`)

`email_send_log` — one row per email the app tries to send. Additive and
idempotent; downgrade refuses while rows exist.

| Column | Notes |
|---|---|
| `id`, `public_id` | INTEGER PK + UUID, as everywhere |
| `project_id` | FK `projects.id` **ON DELETE SET NULL** — the log outlives the project |
| `email_type` | `member_invite`; increment 14 adds `sign_request`, `sign_reminder` and `witness_notice` (`related_id` = the link, or the ITP line for a notice) |
| `related_id` | the row the email is about (the member for an invite); no FK, so removing the member keeps the history |
| `recipient`, `subject` | what was sent and to whom — the body is never stored |
| `status` | `queued` → `sent` / `failed`; `skipped` when SMTP is not configured (check constraint) |
| `message_id` | the SMTP `Message-ID` we generated, to trace an SES bounce back to the row |
| `error` | failure reason (≤ 500 chars), never credentials |
| `triggered_by` | the signed-in email that caused the send |
| `created_at`, `updated_at`, `sent_at` | timestamps |

## ITP line evidence (increment 13.6, migration `a9d4c2e7f318`)

| Table | Column | Type | Notes |
|---|---|---|---|
| itp_items | acceptance_criteria | text NULL | From the template question's `acceptanceCriteria` |
| itp_items | reference_doc | varchar(255) NULL | `reference` |
| itp_items | record_required | text NULL | `recordRequired` |
| itp_items | photo_required | boolean NOT NULL DEFAULT false | `photoRequired`; Pass and sign-off need a photo on file |
| itp_items | value_type | varchar(10) NULL | `number` / `text`; NULL = result only |
| itp_items | value_unit | varchar(40) NULL | e.g. in, psi, °F |
| itp_items | value_min / value_max | double precision NULL | Number lines only; outside → `out_of_tolerance` |
| itp_items | measured_value | text NULL | The reading used for checks. Since increment 26: a number without grouping commas, decimal places kept (`1,250.50` → `1250.50`); before it, normalised (`1,250.0` → `1250`) |
| photos | itp_item_id | integer NULL FK → itp_items ON DELETE CASCADE, indexed | Evidence photo of one line |
| photos | inspection_id | now NULL-able | Check `ck_photos_one_parent`: `num_nonnulls(inspection_id, itp_item_id) = 1` |

`itp_items.classification` values renamed: `surveillance` → `information`,
`record` → `review` (now hold / witness / review / information). Template
bodies are not rewritten; the parser still reads the old words.

Upgrade is idempotent and every existing row stays valid. Downgrade refuses
while any photo is ITP evidence or any line holds a measured value, otherwise
maps the classification words back and drops the added columns.

## ITP document numbers + three-shot photos (increment 13.8, migration `b2e6f9c4d817`)

Additive and guarded (idempotent upgrade; the downgrade refuses while any
project has a code, any line asks for the three-shot set or any photo fills a
slot).

| Table | Column | Type | Notes |
| --- | --- | --- | --- |
| `projects` | `code` | VARCHAR(20) NULL | Owner-set PROJECT CODE for ITP numbers; NULL → derived from the name (`app/core/doc_numbers.py`). Returned with the effective `itp_code`. |
| `project_itps` | `seq` | INTEGER NULL, UNIQUE (`project_id`, `seq`) | 1, 2, 3 … per project; given at creation with the project row locked; existing ITPs backfilled in creation order. `doc_number` = `ITP-<itp_code>-<seq, 3 digits>` is computed, not stored. |
| `itp_items` | `photo_set` | VARCHAR(20) NULL | `three_shot` when the template question sets `photoSet`; the line is evidenced only with a Context, Intermediate and Close-up photo. |
| `photos` | `shot_slot` | VARCHAR(20) NULL, CHECK `ck_photos_shot_slot` | `context` / `intermediate` / `closeup`, only on ITP line photos. |
| `photos` | `captured_at` | TIMESTAMPTZ NULL | When the device says the picture was taken (the file in S3 keeps its own EXIF). |

## ITP release lines (increment 13.9, migration `c6f1a8d3e529`)

Additive and guarded (idempotent upgrade; the downgrade refuses while any line
is a release line or carries conditions). The result itself stays in
`itp_items.status` (`pass` / `fail`), so hold points, completion and sign-off
rules are unchanged.

| Table | Column | Type | Notes |
| --- | --- | --- | --- |
| `itp_items` | `result_scale` | VARCHAR(20) NULL | `release` when the template question sets `resultScale: "release"`: recorded as Approved / Approved with conditions / Rejected instead of Pass / Fail / N/A. |
| `itp_items` | `approved_label` | VARCHAR(60) NULL | The approval's wording on that line (`approvedLabel`, e.g. "Approved to pour"). |
| `itp_items` | `conditions` | TEXT NULL | The written conditions of "Approved with conditions"; only while `status = 'pass'`. |

## Not ported (by design)

* `voice_notes` (Block 1) — the deployed SPA uses browser speech recognition
  only; no route reads or writes the table. Block 10B (increment 15) keeps it
  that way: the transcript a finding was drafted from is stored with the AI
  log row (`ai_suggestions.input_text`), not as a separate voice note.
* Weather — the SPA calls `GET /weather?location&inspection_id`; no stored
  schema is evidenced. The route is ported in increment 10.5 as a lookup
  with an in-process cache (`app/core/weather.py`), still with no table; a
  stored reading per inspection can follow if the real dump shows one.


## External sign-off (increment 14, migration `d8b3f5a2c614`)

Additive and guarded (downgrade refuses while pack versions or link history
exist):

| Table | Change |
|---|---|
| `external_sign_tokens` | + `revoked_at` (timestamptz), `revoked_reason` (`withdrawn` / `replaced`), `reminder_count` (int, default 0). A reminder issues a new row and marks the old one `replaced`: the raw token is never stored, so it cannot be re-sent |
| `itp_sign_packs` (new) | one row per generated pack PDF: `project_itp_id` / `area_id` (CASCADE; exactly one set — `ck_itp_sign_packs_one_document`), `version` (unique per document, two partial unique indexes), `s3_key`, `filename`, `file_size`, `content_hash` (SHA-256 of what the PDF shows), `signature_count`, `generated_by`, `created_at` |

Existing increment-12 columns now in use: `itp_signatures.weather` (the stamp),
`signature_s3_key` (the drawn PNG in S3), `external_token_id`, `method =
external_link`; a row with `itp_item_id` NULL is the signer's signature on the
pack. `project_itps.pack_s3_key` / `pack_version` follow the latest ITP pack.
Deleting an unsigned ITP or an area removes its pack rows; the PDFs stay in S3.

## Drawing revisions (increment 14.5, migration `e4a7c9b2d816`)

Additive and guarded (downgrade refuses while a drawing is superseded or a
pin was carried from another revision):

| Table | Change |
|---|---|
| `drawings` | + `series_id` (int, indexed, no FK so the group survives deleting its first row; backfilled to `id`), `revision` (varchar 20, upper-case label, NULL = never labelled), `superseded_at` (timestamptz, NULL = current); partial unique index `uq_drawings_series_current` — one current revision per sheet |
| `inspection_pins` | + `carried_from_pin_id` (FK `inspection_pins.id` ON DELETE SET NULL, indexed), `position_check` (bool, default false), `position_confirmed_by` (varchar 255), `position_confirmed_at` (timestamptz) |

A new revision is a new `drawings` row in the same series; the previous row
gets `superseded_at` and keeps its pins untouched. Pins on the new row are
copies (`created_by` and links kept, `created_at` new).

## AI capture assistance (increment 15, migration `f1c7a3e8b524`)

Additive and guarded (downgrade refuses while any AI suggestion is logged,
any photo is filed, or any finding has a discipline):

| Table | Change |
|---|---|
| `ai_suggestions` (new) | `id`, `public_id`, `kind` (`photo` / `voice`), `status` (`draft` / `confirmed` / `dismissed` / `failed`), `project_id` (FK CASCADE), `inspection_id` (FK CASCADE), `photo_id` (FK SET NULL), `model` (the version that answered), `prompt_version`, `system_prompt`, `user_prompt`, `input_text` (10B transcript), `draft` (JSONB), `error`, `input_tokens`, `output_tokens`, `edited`, `requested_by` / `requested_by_sub`, `decided_by` / `decided_at`, `created_at` |
| `findings` | + `discipline` (varchar 40, drawing vocabulary), `ai_suggestion_id` (FK SET NULL; partial unique index `uq_findings_ai_suggestion` — a draft backs at most one finding) |
| `photos` | + `category` (varchar 30), `defect_tags` (JSONB list), `severity` (varchar 10), `tags_confirmed_by`, `tags_confirmed_at`, `ai_suggestion_id` (FK SET NULL) |

The photo itself is never copied into the log — only its id; the model is
sent a downscaled copy read from S3 at request time.


## AI report drafting + ITP import (increment 16, migration `a5e2c8f4d913`)

Additive and guarded (downgrade refuses while any report / ITP-import
suggestion is logged or any report version carries a summary):

| Table | Change |
|---|---|
| `ai_suggestions` | `kind` widened to varchar 20 and may also be `report` (10C) or `itp_import` (10E); `project_id` / `inspection_id` nullable, with check `ck_ai_suggestions_scope` keeping them required for every kind but `itp_import` (an import belongs to the account that asked); + `template_id` (FK `itp_templates` SET NULL, indexed — the master a confirmed import became), `source_files` (JSONB `[{name, content_type, size, s3_key}]`; the originals live in S3 under `imports/itp/<public_id>/`) |
| `inspection_reports` | + `summary` (text, the inspector's summary printed on that version), `ai_suggestion_id` (FK `ai_suggestions` SET NULL — the report draft it began as) |

## Public ITP generator (increment 17, migration `b7d4e1f9a206`)

Additive and guarded (downgrade refuses while any row is logged):

| Table | Change |
|---|---|
| `public_itp_generations` (new) | One row per public generator request let through to the model (PRD v2.63 Block 10D "usage logged"): `id` INTEGER PK, `public_id` UUID (the draft's link), `status` (`draft` / `failed`; a request in flight is `failed` with error "in progress" until it finishes), `visitor_key` (HMAC-SHA256 of the visitor's address — never the address; indexed), `scope`, `email` + `email_consent_at` (check `ck_public_itp_generations_consent`: no email without consent), `user_agent`, `model`, `prompt_version`, `system_prompt`, `user_prompt`, `draft` (JSONB, the ITP-import draft shape), `error`, `input_tokens`, `output_tokens`, `pdf_s3_key` (the watermarked PDF in S3), `created_at` (indexed). Not tied to any account, project or `ai_suggestions` row. The rate limits count these rows |

## Offline sync publication (increment 18, migration `a1f6c3d9e715`)

No table, column or row changes. The migration creates the PostgreSQL
publication `powersync` that the PowerSync service replicates from, for
exactly the tables `powersync/sync-config.yaml` syncs: `projects`,
`project_members`, `inspections`, `findings`, `photos`, `drawings`,
`inspection_pins`, `project_areas`, `project_itps`, `itp_items`,
`signoff_roles`. Upgrade creates it and marks it with the comment
`vr-inspector: created by migration a1f6c3d9e715`; a marked publication has its
table list reset (idempotent). Since increment 27 a `powersync` publication
**without** the mark is someone else's and is left exactly as it is (warning in
the migration log, error in `python -m app.preflight`). When the migrating role
lacks the privilege it logs a warning and the migration still succeeds (the
owner creates it at RG-3, see `powersync/README.md`); the preflight then
reports the publication as missing. Downgrade drops it only if it carries the
mark. Logical replication itself
(`wal_level = logical`, RDS `rds.logical_replication = 1`) and the
replication role are server settings, not migrations. A test keeps the
migration's table list, the sync config and the models in step
(`tests/core/test_powersync_config.py`).

## Verified photo evidence (increment 23, migration `d7f2b9c4e183`)

Additive; no existing row changes. Photos already on record have
`verified_at` NULL ("not verified") until they are checked. Downgrade refuses
while any photo is verified, because the checksums would be lost.

| `photos` column | Type | Meaning |
|---|---|---|
| `upload_key` | VARCHAR(512) NULL, unique (`uq_photos_upload_key`) | Where the browser uploaded the file; one upload is one photo |
| `sha256` | VARCHAR(64) NULL | Of the exact bytes checked and kept at `s3_key`. Unique per ITP line (`uq_photos_line_sha256`, partial) |
| `file_size` | INTEGER NULL | Bytes |
| `verified_at` | TIMESTAMPTZ NULL | When the server checked the file. Check `ck_photos_verified`: only with a checksum and a size above zero |
| `verification_error` | VARCHAR(255) NULL | Why the last check failed |

## Signature reviews and result recorder (increment 24, migration `f8c3a6d1b725`)

Additive; no existing row changes. Downgrade refuses while any review exists
or any line has a known recorder.

| Table / column | Type | Meaning |
|---|---|---|
| `sign_reviews` | table | What a signer was shown (`app/core/review.py`) |
| `sign_reviews.project_id` | INTEGER NOT NULL → projects (CASCADE) | Scope |
| `sign_reviews.external_token_id` | INTEGER NULL → external_sign_tokens (SET NULL) | The link it was shown through; NULL for in-app |
| `sign_reviews.signoff_role_id`, `role_name` | INTEGER NULL (SET NULL), VARCHAR(255) | The role being signed |
| `sign_reviews.method` | VARCHAR(20) | `external_link` or `in_app` |
| `sign_reviews.content` | JSONB NOT NULL | The reviewed lines: criteria, result, value, limits, conditions, notes, recorder, roles, drawing revisions, verified photo ids with SHA-256 |
| `sign_reviews.digest` | VARCHAR(64) NOT NULL (`ck_sign_reviews_digest`: 64 characters) | SHA-256 of `content` as canonical JSON |
| `sign_reviews.line_count`, `reviewed_by`, `created_at` | | |
| `itp_signatures.review_id` | INTEGER NULL → sign_reviews (SET NULL) | The review the signature covers; NULL on older signatures |
| `itp_items.result_recorded_by`, `result_recorded_by_sub`, `result_recorded_at` | VARCHAR(255), VARCHAR(255), TIMESTAMPTZ, all NULL | Who last recorded the result (decision A). NULL on lines recorded before increment 24: their hold points wait until the result is recorded again |


## Closed means closed (increment 25, migration `a4c9e2f7d318`)

Owner decision C: nothing signed or signed off is deleted, including by
deleting its parent. One rule in `backend/app/api/records.py`, used by every
write route; the database repeats the deletion rules as `BEFORE DELETE`
guards so a forgotten check fails closed.

`inspection_amendments` — one row per reopening of a signed-off inspection.

| Column | Notes |
|---|---|
| `inspection_id` | FK → inspections (CASCADE; an inspection with history cannot be deleted) |
| `signed_off_by`, `signed_off_at` | the earlier sign-off |
| `reason` | required (not blank) |
| `reopened_by`, `reopened_by_sub`, `reopened_at` | who reopened it, when |
| `signed_version` | JSONB: the inspection's details, findings, photos (with checksums) and finding pins as they stood while signed off |
| `digest` | SHA-256 of `signed_version` |

`itp_item_comments` — dated comments on ITP lines (`itp_item_id`, `body`,
`author`, `author_sub`, `created_at`). A signed line's notes are locked;
later remarks go here.

Both tables are append-only: a `BEFORE UPDATE` guard refuses any change and a
`BEFORE DELETE` guard refuses removal while the parent row exists.

Delete guards (each lets its parent's own cascade through; the parent's guard
decides): `projects` (holds a signed-off inspection, sign-off history or an
ITP signature), `inspections` (signed off, or has history), `findings` and
inspection `photos` (inspection signed off), ITP line `photos` (line signed),
`drawings` and `inspection_pins` (a pin of a signed-off finding or a signed
line). The increment 12 guards on areas, ITPs and ITP items stay.

`projects.status` takes `archived` (API only; the column is free text).

## Measurements (increment 26, migration `b6e1d4f9a207`)

Owner decision B. One rule in `backend/app/core/measure.py` (mirrored in
`frontend/src/lib/measure.ts`): a number is written the US way — commas only
between groups of three digits, a point before decimals. `1,250.5` and
`1250.5` are accepted; `1,5` and `12,34` are refused with an example, never
guessed. The value used for checks keeps its decimal places (`1.00` stays
`1.00`) and is compared with `Decimal`, not floating point. Template limits
stay in the `double precision` columns (their JSON is parsed as a float) and
are turned back into the decimal that was written with the shortest
round-trip text (`repr`), exact for limits of up to 15 significant digits.

| Column (`itp_items`) | Type | Notes |
|---|---|---|
| `measured_entry` | text NULL | The reading exactly as typed |
| `measured_unit` | varchar(40) NULL | The line's unit at the time of the reading |
| `measured_by`, `measured_by_sub`, `measured_at` | varchar(255), varchar(255), timestamptz, NULL | Who took the reading. NULL on readings entered before increment 26: an exception for one needs the reading entered again |
| `value_required` | boolean NOT NULL DEFAULT false | Template `valueRequired`: the line cannot pass without a reading |
| `limit_blocking` | boolean NOT NULL DEFAULT false | Template `limitBlocking`: out of range blocks Pass. Hold lines with limits always block, whatever this says |
| `exception_reason`, `exception_by`, `exception_by_sub`, `exception_at` | text, varchar(255), varchar(255), timestamptz, NULL | The written exception (who, when, why). Never the person who took the reading |
| `exception_value` | text NULL | The reading the exception covers; a new reading needs a new exception |

Upgrade is additive and idempotent; no row changes. Downgrade refuses while
any line holds a reading entry, an exception or one of the two options.

## Offline operations (increment 29, migration `c9f4e7a2b318`)

`client_operations` — one row per create sent with an operation id
(`Idempotency-Key`), written in the same transaction as the record it made, so
a retry gets that record back instead of a second one. Rows are only ever
added; none is deleted automatically.

| Column | Type | Notes |
|---|---|---|
| `id`, `public_id` | integer PK, uuid | As every table |
| `user_sub` | varchar(255) NOT NULL | Auth0 `sub` of the caller; ids are per account |
| `operation_id` | varchar(100) NOT NULL | Made on the device before the first try. Unique with `user_sub` (`uq_client_operations_user_operation`) |
| `kind` | varchar(20) NOT NULL | `inspection`, `finding`, `pin` or `photo` (checked) |
| `request_digest` | char(64) NOT NULL | SHA-256 of what was asked (for photos, everything but the upload key); a different one under the same id is refused |
| `result_id` | integer NOT NULL | The record made, in the table of `kind`. No foreign key: deleting the record keeps this row |
| `created_at` | timestamptz NOT NULL | |

Upgrade is additive and idempotent; no row changes. Downgrade refuses while
any operation is on record.

## Offline conflicts (increment 30, migration `d2a8f6c1e947`)

`row_version` (integer NOT NULL, default 1) and `updated_by` (varchar(255),
who last changed the row through an edit route) on `inspections`, `findings`,
`inspection_pins` and `itp_items`. A `BEFORE UPDATE` trigger on each
(`trg_<table>_row_version`, function `vri_bump_row_version`) moves
`row_version` on by one with every update that changes the row, whatever the
update sets it to: only the server sets it. Synced to devices.

`sync_conflicts` — an offline edit the server did not apply because the row
had moved on (or was signed, or its drawing replaced), with both versions.

| Column | Type | Notes |
|---|---|---|
| `id`, `public_id` | integer PK, uuid | As every table |
| `project_id` | integer NOT NULL → projects (CASCADE) | |
| `table_name` | varchar(30) NOT NULL | One of the four tables above (checked) |
| `row_id` | integer NOT NULL | The record; no foreign key, so the conflict outlives it |
| `operation` | varchar(10) NOT NULL | `edit` or `delete` |
| `reason` | varchar(20) NOT NULL | `changed`, `signed` or `superseded` |
| `label` | varchar(255) | What the record is called on screen |
| `base_version` / `server_version` | integer | The version the device saw / the server had |
| `server_values` / `offline_values` | jsonb NOT NULL | Same fields, both sides (`{"deleted": true}` for a deletion) |
| `server_by`, `server_at` | varchar, timestamptz | Who last changed it on the server, when |
| `offline_by`, `offline_by_sub`, `offline_at` | varchar, varchar NOT NULL, timestamptz | Who made the offline change; when, per the device (ignored if more than 10 minutes ahead of the server) |
| `received_at` | timestamptz NOT NULL | |
| `status` | varchar(20) NOT NULL | `open` or `resolved` |
| `resolution` | varchar(20) | `kept_server` or `used_offline` (checked with `status`) |
| `resolution_note`, `resolved_by`, `resolved_by_sub`, `resolved_at` | | Who chose, why, when |

Upgrade is additive and idempotent; existing rows start at version 1.
Downgrade refuses while any conflict is on record.
