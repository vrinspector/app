/**
 * Offline upload queue → existing API (rebuild increment 18).
 *
 * PowerSync records every local write (insert = PUT, update = PATCH, delete =
 * DELETE) in its upload queue. This module replays each one against the same
 * `/api/v1/` endpoints the screens call online, so the API stays the single
 * write authority: membership, roles, hold-point locks and sign-off locks are
 * checked exactly as they are for an online request.
 *
 * What can be written offline (everything else is read-only on the phone):
 *
 * | table           | create                          | change                                   | delete |
 * |-----------------|---------------------------------|------------------------------------------|--------|
 * | inspections     | POST /inspections               | PUT /inspections/{id}                    | yes    |
 * | findings        | POST /findings                  | PUT /findings/{id}, PATCH …/status, …/resolve | yes |
 * | inspection_pins | POST /drawings/{drawing_id}/pins | PUT /pins/{id}                          | yes    |
 * | itp_items       | —                               | PUT /itp-items/{id} (result, notes, value, conditions) | — |
 *
 * Sign-offs (inspection sign-off / reopen, ITP signatures) need a connection
 * on purpose: they are the legal record, so they are made against the live
 * state, never replayed later.
 *
 * Ids: a row created offline has a `local-…` id. When its POST succeeds, the
 * server id is remembered (`local_id_map`) and every later queued change that
 * names the local id — the row itself or a child's foreign key, e.g. a finding
 * logged under an inspection created offline — is sent with the server id.
 *
 * Retries never duplicate (increment 29): the local id, made on the device
 * before the first try and kept in the queue, is also the create's operation
 * id (`Idempotency-Key`). The server keeps it with what it created, so a try
 * whose reply was lost, a retry after the app was closed, two sync runs at
 * once, or a retry after this device failed to note the answer all get the
 * same record back; nothing is created twice and its children attach once.
 *
 * Conflicts are never silent (increment 30): every edit and deletion is sent
 * with the `row_version` of the copy it was made on (`If-Match`) and when it
 * was made (`X-Changed-At`). The server applies it only to that version; if
 * the record changed since (or was signed, or its drawing replaced), nothing
 * is applied or merged and the server keeps both versions for the project
 * team (409 with `X-Sync-Conflict`). The history records that as "held". A
 * device's own earlier edits to the same row are not a conflict: the version
 * each one produced is noted (`row_versions`) and the next edit is sent
 * against it.
 *
 * Outcomes per change (increment 19 records each one in the sync history,
 * `sync_audit`, through `UploadStore.record`):
 *  - 2xx (or 404 on a delete: already gone) → done ("applied").
 *  - 409 with `X-Sync-Conflict` → "held": kept on the server for review.
 *  - Last write wins, only for an edit queued before increment 30 (no
 *    `row_version` was kept with it): the queue reads the server's current
 *    row first; if someone changed it after this device's copy was taken,
 *    the edit is still applied but the history keeps the server's values it
 *    replaced ("overwrote").
 *  - Network failure, 401, 408, 425, 429, 5xx → thrown: PowerSync keeps the
 *    queue and retries later (after refreshing the token on 401).
 *  - Any other 4xx (validation, 403 role, 404 object-hiding, 409 locked) →
 *    recorded in `upload_rejections` with the API's reason and skipped, so
 *    one refused change cannot block everything queued behind it. The next
 *    sync brings the server's version back onto the phone.
 */

export const LOCAL_ID_PREFIX = "local-"

/** Header the API reads a create's operation id from (increment 29). */
export const OPERATION_HEADER = "Idempotency-Key"

export type UpdateKind = "PUT" | "PATCH" | "DELETE"

/** The parts of a PowerSync CrudEntry the queue needs. */
export interface QueuedChange {
  table: string
  op: UpdateKind
  id: string
  opData?: Record<string, unknown>
  /** Values before the change (tables with `trackPrevious`, see schema.ts). */
  previousValues?: Record<string, unknown>
  /** The write's `_metadata` (localWrites.ts: when, and what it was). */
  metadata?: string
}

export interface ApiRequest {
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
  /** Path under /api/v1 */
  path: string
  body?: Record<string, unknown>
  /** POST that creates the row: remember the server id it returns. */
  creates?: { table: string; localId: string }
  /**
   * Sent as `Idempotency-Key` (increment 29): the same on every try of one
   * create, so the server returns the first result instead of a second row.
   */
  operationId?: string
  /** Sent as `If-Match` (increment 30): the version this change was made on. */
  ifMatch?: number
  /** Sent as `X-Changed-At`: when the change was made on the device. */
  changedAt?: string
}

/** Request header names (increment 30). */
export const IF_MATCH_HEADER = "If-Match"
export const CHANGED_AT_HEADER = "X-Changed-At"
/** Response header naming the conflict the server kept the change in. */
export const CONFLICT_HEADER = "X-Sync-Conflict"

export interface ApiResponse {
  status: number
  body?: unknown
  /** `X-Sync-Conflict`: the change was kept on the server for review. */
  conflictId?: string
}

/** Sends one request; throws only when the request could not be made. */
export type Transport = (request: ApiRequest) => Promise<ApiResponse>

export type AuditOutcome = "applied" | "overwrote" | "refused" | "held"

/** One line of the sync history (increment 19). */
export interface AuditRecord {
  change: QueuedChange
  outcome: AuditOutcome
  /** The API's status (0 when the queue refused it before sending). */
  httpStatus: number
  detail: string
  /** "overwrote": the server's values this change replaced. */
  replaced?: Record<string, unknown>
}

export interface UploadStore {
  /** Server id a `local-…` id became, if its create has gone through. */
  serverIdFor(table: string, localId: string): Promise<string | undefined>
  remember(table: string, localId: string, serverId: string): Promise<void>
  reject(change: QueuedChange, status: number, detail: string): Promise<void>
  /** Adds a line to the sync history. */
  record?(entry: AuditRecord): Promise<void>
  /**
   * Increment 30: the version this device's own earlier edits moved a row on
   * to, from the version its copy had (`base`); undefined if none.
   */
  versionAfter?(
    table: string,
    id: string,
    base: number,
  ): Promise<number | undefined>
  noteVersion?(
    table: string,
    id: string,
    base: number,
    next: number,
  ): Promise<void>
}

/** Thrown to make PowerSync keep the queue and try again later. */
export class RetryUpload extends Error {
  constructor(
    message: string,
    readonly status?: number,
  ) {
    super(message)
    this.name = "RetryUpload"
  }
}

/** A change the queue refuses before sending (recorded, like a 4xx). */
class Refused extends Error {}

interface TableRules {
  /** Foreign keys → the table their ids belong to. */
  references: Record<string, string>
  create?: {
    path: (row: Record<string, unknown>) => string
    fields: readonly string[]
  }
  /** Fields a change sends with PUT {path}. */
  update?: { path: (id: string) => string; fields: readonly string[] }
  remove?: (id: string) => string
  /** GET path of one row, for the last-write-wins check (needs updated_at). */
  read?: (id: string) => string
}

const NUMERIC = new Set(["x_pct", "y_pct", "page_number"])

export const WRITABLE: Record<string, TableRules> = {
  inspections: {
    references: { project_id: "projects" },
    create: {
      path: () => "/inspections",
      fields: [
        "project_id",
        "title",
        "inspection_type",
        "inspector",
        "notes",
        "status",
      ],
    },
    update: {
      path: (id) => `/inspections/${id}`,
      fields: ["title", "inspection_type", "inspector", "notes"],
    },
    remove: (id) => `/inspections/${id}`,
    read: (id) => `/inspections/${id}`,
  },
  findings: {
    references: { inspection_id: "inspections" },
    create: {
      path: () => "/findings",
      fields: [
        "inspection_id",
        "title",
        "description",
        "priority",
        "location_ref",
        "status",
        "discipline",
      ],
    },
    update: {
      path: (id) => `/findings/${id}`,
      fields: [
        "title",
        "description",
        "priority",
        "location_ref",
        "discipline",
      ],
    },
    remove: (id) => `/findings/${id}`,
    read: (id) => `/findings/${id}`,
  },
  inspection_pins: {
    references: {
      drawing_id: "drawings",
      finding_id: "findings",
      itp_item_id: "itp_items",
    },
    create: {
      path: (row) => `/drawings/${row.drawing_id}/pins`,
      fields: [
        "finding_id",
        "itp_item_id",
        "tag_number",
        "label",
        "x_pct",
        "y_pct",
        "status",
        "notes",
        "page_number",
      ],
    },
    update: {
      path: (id) => `/pins/${id}`,
      fields: [
        "finding_id",
        "itp_item_id",
        "tag_number",
        "label",
        "status",
        "notes",
        "x_pct",
        "y_pct",
        "page_number",
      ],
    },
    remove: (id) => `/pins/${id}`,
  },
  itp_items: {
    references: {},
    update: {
      path: (id) => `/itp-items/${id}`,
      fields: ["status", "notes", "measured_value", "conditions"],
    },
  },
}

export function isLocalId(id: unknown): id is string {
  return typeof id === "string" && id.startsWith(LOCAL_ID_PREFIX)
}

export function newLocalId(): string {
  return `${LOCAL_ID_PREFIX}${crypto.randomUUID()}`
}

async function serverId(
  store: UploadStore,
  table: string,
  id: string,
): Promise<string> {
  if (!isLocalId(id)) return id
  const mapped = await store.serverIdFor(table, id)
  if (mapped === undefined) {
    throw new Refused(
      `Depends on a ${table} row created offline that the server did not accept`,
    )
  }
  return mapped
}

function toApiValue(field: string, value: unknown): unknown {
  if (value === null || value === undefined) return value
  if (field.endsWith("_id") || NUMERIC.has(field)) {
    const number = Number(value)
    if (!Number.isFinite(number)) {
      throw new Refused(`${field} is not a number: ${String(value)}`)
    }
    return number
  }
  return value
}

async function body(
  rules: TableRules,
  fields: readonly string[],
  data: Record<string, unknown>,
  store: UploadStore,
  { dropNulls }: { dropNulls: boolean },
): Promise<Record<string, unknown>> {
  const out: Record<string, unknown> = {}
  for (const field of fields) {
    if (!(field in data)) continue
    let value = data[field]
    if (value === null || value === undefined) {
      if (dropNulls) continue
      out[field] = null
      continue
    }
    const target = rules.references[field]
    if (target && typeof value === "string") {
      value = await serverId(store, target, value)
    }
    out[field] = toApiValue(field, value)
  }
  return out
}

/**
 * The API requests one queued change becomes, in order. Throws `Refused`
 * (recorded, not retried) when the change cannot be expressed offline.
 */
export async function planRequests(
  change: QueuedChange,
  store: UploadStore,
): Promise<ApiRequest[]> {
  const rules = WRITABLE[change.table]
  if (!rules) {
    throw new Refused(`${change.table} is read-only offline`)
  }
  const data = change.opData ?? {}

  if (change.op === "PUT") {
    if (!rules.create || !isLocalId(change.id)) {
      throw new Refused(`New ${change.table} rows cannot be created offline`)
    }
    const fields = await body(rules, rules.create.fields, data, store, {
      dropNulls: true,
    })
    let pathRow = data
    if (change.table === "inspection_pins") {
      const drawing = data.drawing_id
      if (typeof drawing !== "string" || !drawing) {
        throw new Refused("A pin needs its drawing")
      }
      pathRow = { drawing_id: await serverId(store, "drawings", drawing) }
    }
    return [
      {
        method: "POST",
        path: rules.create.path(pathRow),
        body: fields,
        creates: { table: change.table, localId: change.id },
        operationId: change.id,
      },
    ]
  }

  const id = await serverId(store, change.table, change.id)

  if (change.op === "DELETE") {
    if (!rules.remove) {
      throw new Refused(`${change.table} rows cannot be deleted offline`)
    }
    return [{ method: "DELETE", path: rules.remove(id) }]
  }

  // PATCH: route each changed column to the endpoint that owns it.
  const requests: ApiRequest[] = []
  const handled = new Set<string>(["updated_at"])
  if (rules.update) {
    const fields = await body(rules, rules.update.fields, data, store, {
      dropNulls: false,
    })
    for (const field of rules.update.fields) handled.add(field)
    if (Object.keys(fields).length > 0) {
      requests.push({
        method: "PUT",
        path: rules.update.path(id),
        body: fields,
      })
    }
  }
  if (change.table === "findings" && "status" in data) {
    handled.add("status")
    handled.add("resolution_notes")
    if (data.status === "resolved") {
      requests.push({
        method: "PATCH",
        path: `/findings/${id}/resolve`,
        body: { resolution_notes: data.resolution_notes ?? null },
      })
    } else {
      requests.push({
        method: "PATCH",
        path: `/findings/${id}/status`,
        body: { status: data.status },
      })
    }
  }
  const unsupported = Object.keys(data).filter((field) => !handled.has(field))
  if (unsupported.length > 0) {
    throw new Refused(
      `Cannot change ${unsupported.join(", ")} on ${change.table} offline`,
    )
  }
  return requests
}

const RETRY_STATUSES = new Set([401, 408, 425, 429])

function detailOf(response: ApiResponse): string {
  const payload = response.body as { detail?: unknown } | undefined
  const detail = payload?.detail
  if (typeof detail === "string") return detail
  if (detail !== undefined) return JSON.stringify(detail)
  return `HTTP ${response.status}`
}

/**
 * Epoch milliseconds of a timestamp as the API (`2026-11-14T06:00:00.123456`)
 * or the sync service (`2026-11-14 06:00:00.123456Z`) writes it; NaN when it
 * cannot be read.
 */
export function timestampMs(value: unknown): number {
  if (typeof value !== "string" || !value.trim()) return Number.NaN
  let text = value.trim().replace(" ", "T")
  text = text.replace(/(\.\d{3})\d+/, "$1")
  if (!/(Z|[+-]\d{2}:?\d{2})$/i.test(text)) text = `${text}Z`
  return Date.parse(text)
}

function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if ((a === null || a === undefined) && (b === null || b === undefined)) {
    return true
  }
  if (typeof a === "number" || typeof b === "number") {
    return Number(a) === Number(b)
  }
  return false
}

/**
 * The server values an edit is about to replace, when the server's row was
 * changed after this device's copy was taken; `undefined` when there is no
 * conflict (or it cannot be told). Throws `RetryUpload` when the server cannot
 * be reached.
 */
async function replacedServerValues(
  change: QueuedChange,
  rules: TableRules,
  transport: Transport,
  store: UploadStore,
): Promise<Record<string, unknown> | undefined> {
  if (change.op !== "PATCH" || !rules.read) return undefined
  const base = timestampMs(change.previousValues?.updated_at)
  if (Number.isNaN(base)) return undefined
  const id = await serverId(store, change.table, change.id)
  let response: ApiResponse
  try {
    response = await transport({ method: "GET", path: rules.read(id) })
  } catch (error) {
    throw new RetryUpload(`Could not reach the server: ${String(error)}`)
  }
  if (response.status >= 500 || RETRY_STATUSES.has(response.status)) {
    throw new RetryUpload(detailOf(response), response.status)
  }
  if (response.status < 200 || response.status >= 300) return undefined
  const server = (response.body ?? {}) as Record<string, unknown>
  const current = timestampMs(server.updated_at)
  if (Number.isNaN(current) || current <= base) return undefined
  const data = change.opData ?? {}
  const replaced: Record<string, unknown> = {}
  for (const field of Object.keys(data)) {
    if (field === "updated_at" || !(field in server)) continue
    if (!sameValue(server[field], data[field])) replaced[field] = server[field]
  }
  // Already the same as this edit (e.g. a retry after it went through).
  return Object.keys(replaced).length > 0 ? replaced : undefined
}

async function refuse(
  change: QueuedChange,
  store: UploadStore,
  status: number,
  detail: string,
): Promise<"rejected"> {
  await store.reject(change, status, detail)
  await store.record?.({
    change,
    outcome: "refused",
    httpStatus: status,
    detail,
  })
  return "rejected"
}

/** Tables whose rows carry `row_version` (increment 30). */
export const VERSIONED_TABLES = new Set([
  "inspections",
  "findings",
  "inspection_pins",
  "itp_items",
])

/** The `row_version` this change was made against, if it was kept. */
export function baseVersion(change: QueuedChange): number | undefined {
  if (change.op === "PUT" || !VERSIONED_TABLES.has(change.table))
    return undefined
  const raw = change.previousValues?.row_version
  if (raw === null || raw === undefined || raw === "") return undefined
  const value = Number(raw)
  return Number.isInteger(value) && value > 0 ? value : undefined
}

function returnedVersion(body: unknown): number | undefined {
  const value = (body as { row_version?: unknown } | undefined)?.row_version
  return typeof value === "number" && Number.isInteger(value)
    ? value
    : undefined
}

export const HELD_DETAIL =
  "Changed on the server since this device's copy was taken — not applied. Both versions are kept for the project team to choose."

/**
 * Sends one queued change. Resolves "done" or "rejected"; throws
 * `RetryUpload` when the whole queue should wait and try again.
 */
export async function uploadChange(
  change: QueuedChange,
  transport: Transport,
  store: UploadStore,
): Promise<"done" | "rejected"> {
  let requests: ApiRequest[]
  try {
    requests = await planRequests(change, store)
  } catch (error) {
    if (error instanceof Refused) {
      return refuse(change, store, 0, error.message)
    }
    throw error
  }
  const base = baseVersion(change)
  let version: number | undefined
  let changedAt: string | undefined
  if (base !== undefined) {
    version =
      (await store.versionAfter?.(change.table, change.id, base)) ?? base
    changedAt = parseQueuedAt(change.metadata)
  }
  let replaced: Record<string, unknown> | undefined
  if (base === undefined && store.record && requests.length > 0) {
    try {
      replaced = await replacedServerValues(
        change,
        WRITABLE[change.table],
        transport,
        store,
      )
    } catch (error) {
      if (error instanceof Refused) {
        return refuse(change, store, 0, error.message)
      }
      throw error
    }
  }
  let lastStatus = 0
  for (const request of requests) {
    // A create that went through before a retry is not sent twice.
    if (
      request.creates &&
      (await store.serverIdFor(
        request.creates.table,
        request.creates.localId,
      )) !== undefined
    ) {
      continue
    }
    if (version !== undefined) {
      request.ifMatch = version
      if (changedAt) request.changedAt = changedAt
    }
    let response: ApiResponse
    try {
      response = await transport(request)
    } catch (error) {
      throw new RetryUpload(`Could not reach the server: ${String(error)}`)
    }
    const { status } = response
    lastStatus = status
    if (status >= 200 && status < 300) {
      if (request.creates) {
        const created = (response.body as { id?: unknown } | undefined)?.id
        if (created === undefined || created === null) {
          throw new RetryUpload("The server did not return the new id", status)
        }
        await store.remember(
          request.creates.table,
          request.creates.localId,
          String(created),
        )
      }
      if (version !== undefined && base !== undefined) {
        const next = returnedVersion(response.body)
        if (next !== undefined && next !== version) {
          version = next
          await store.noteVersion?.(change.table, change.id, base, next)
        }
      }
      continue
    }
    if (status === 404 && request.method === "DELETE") continue
    if (RETRY_STATUSES.has(status) || status >= 500) {
      throw new RetryUpload(detailOf(response), status)
    }
    if (status === 409 && response.conflictId) {
      await store.reject(change, status, detailOf(response))
      await store.record?.({
        change,
        outcome: "held",
        httpStatus: status,
        detail: detailOf(response) || HELD_DETAIL,
      })
      return "rejected"
    }
    return refuse(change, store, status, detailOf(response))
  }
  await store.record?.(
    replaced
      ? {
          change,
          outcome: "overwrote",
          httpStatus: lastStatus,
          detail:
            "Someone changed this on the server after this device's copy was taken; this device's later change was applied (last change wins).",
          replaced,
        }
      : { change, outcome: "applied", httpStatus: lastStatus, detail: "" },
  )
  return "done"
}

/** When the change was made (`_metadata.queued_at`), if it was kept. */
function parseQueuedAt(metadata: string | undefined): string | undefined {
  if (!metadata) return undefined
  try {
    const value = (JSON.parse(metadata) as { queued_at?: unknown }).queued_at
    return typeof value === "string" ? value : undefined
  } catch {
    return undefined
  }
}
