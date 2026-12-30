import { describe, expect, it, vi } from "vitest"

import {
  type ApiRequest,
  type ApiResponse,
  isLocalId,
  newLocalId,
  planRequests,
  type QueuedChange,
  RetryUpload,
  type UploadStore,
  uploadChange,
} from "./upload"

function memoryStore(initial: Record<string, string> = {}) {
  const ids = new Map(Object.entries(initial))
  const rejections: { change: QueuedChange; status: number; detail: string }[] =
    []
  const store: UploadStore = {
    serverIdFor: async (table, localId) => ids.get(`${table}:${localId}`),
    remember: async (table, localId, serverId) => {
      ids.set(`${table}:${localId}`, serverId)
    },
    reject: async (change, status, detail) => {
      rejections.push({ change, status, detail })
    },
  }
  return { store, ids, rejections }
}

function fakeApi(
  answer: (request: ApiRequest) => ApiResponse = () => ({ status: 200 }),
) {
  const sent: ApiRequest[] = []
  const transport = vi.fn(async (request: ApiRequest) => {
    sent.push(request)
    return answer(request)
  })
  return { sent, transport }
}

describe("local ids", () => {
  it("are recognisable and unique", () => {
    const a = newLocalId()
    expect(isLocalId(a)).toBe(true)
    expect(a).not.toBe(newLocalId())
    expect(isLocalId("42")).toBe(false)
    expect(isLocalId(42)).toBe(false)
  })
})

describe("planRequests", () => {
  it("creates a finding with the existing endpoint and body", async () => {
    const { store } = memoryStore()
    const requests = await planRequests(
      {
        table: "findings",
        op: "PUT",
        id: "local-f1",
        opData: {
          inspection_id: "7",
          title: "Missing bolt",
          priority: "high",
          description: null,
          created_at: "2026-11-14T10:00:00Z",
        },
      },
      store,
    )
    expect(requests).toEqual([
      {
        method: "POST",
        path: "/findings",
        body: { inspection_id: 7, title: "Missing bolt", priority: "high" },
        creates: { table: "findings", localId: "local-f1" },
        operationId: "local-f1",
      },
    ])
  })

  it("routes a status change to the status and resolve endpoints", async () => {
    const { store } = memoryStore()
    expect(
      await planRequests(
        {
          table: "findings",
          op: "PATCH",
          id: "12",
          opData: { status: "in_progress", title: "Bolt missing (2)" },
        },
        store,
      ),
    ).toEqual([
      {
        method: "PUT",
        path: "/findings/12",
        body: { title: "Bolt missing (2)" },
      },
      {
        method: "PATCH",
        path: "/findings/12/status",
        body: { status: "in_progress" },
      },
    ])
    expect(
      await planRequests(
        {
          table: "findings",
          op: "PATCH",
          id: "12",
          opData: { status: "resolved", resolution_notes: "Bolt fitted" },
        },
        store,
      ),
    ).toEqual([
      {
        method: "PATCH",
        path: "/findings/12/resolve",
        body: { resolution_notes: "Bolt fitted" },
      },
    ])
  })

  it("creates a pin on its drawing with numbers, mapping offline ids", async () => {
    const { store } = memoryStore({ "findings:local-f1": "88" })
    const requests = await planRequests(
      {
        table: "inspection_pins",
        op: "PUT",
        id: "local-p1",
        opData: {
          drawing_id: "5",
          finding_id: "local-f1",
          x_pct: "42.5",
          y_pct: 10,
          page_number: "2",
          status: "punch_item",
        },
      },
      store,
    )
    expect(requests).toEqual([
      {
        method: "POST",
        path: "/drawings/5/pins",
        body: {
          finding_id: 88,
          x_pct: 42.5,
          y_pct: 10,
          page_number: 2,
          status: "punch_item",
        },
        creates: { table: "inspection_pins", localId: "local-p1" },
        operationId: "local-p1",
      },
    ])
  })

  it("keeps an explicit null that unlinks a pin", async () => {
    const { store } = memoryStore()
    expect(
      await planRequests(
        {
          table: "inspection_pins",
          op: "PATCH",
          id: "3",
          opData: { finding_id: null },
        },
        store,
      ),
    ).toEqual([{ method: "PUT", path: "/pins/3", body: { finding_id: null } }])
  })

  it("updates an ITP line through PUT /itp-items/{id}", async () => {
    const { store } = memoryStore()
    expect(
      await planRequests(
        {
          table: "itp_items",
          op: "PATCH",
          id: "40",
          opData: { status: "pass", measured_value: "2.5" },
        },
        store,
      ),
    ).toEqual([
      {
        method: "PUT",
        path: "/itp-items/40",
        body: { status: "pass", measured_value: "2.5" },
      },
    ])
  })

  it("sends a queued reading exactly as typed (increment 26)", async () => {
    const { store } = memoryStore()
    for (const entry of ["1,250.5", "1250.5", "1.00"]) {
      const [request] = await planRequests(
        {
          table: "itp_items",
          op: "PATCH",
          id: "40",
          opData: { measured_value: entry },
        },
        store,
      )
      expect(request.body).toEqual({ measured_value: entry })
    }
  })

  it("deletes with the existing endpoints", async () => {
    const { store } = memoryStore({ "inspections:local-i1": "9" })
    expect(
      await planRequests(
        { table: "inspections", op: "DELETE", id: "local-i1" },
        store,
      ),
    ).toEqual([{ method: "DELETE", path: "/inspections/9" }])
  })
})

describe("uploadChange", () => {
  it("logs a finding under an inspection created offline", async () => {
    const { store, ids } = memoryStore()
    let next = 100
    const { sent, transport } = fakeApi(() => ({
      status: 201,
      body: { id: next++ },
    }))
    await uploadChange(
      {
        table: "inspections",
        op: "PUT",
        id: "local-i1",
        opData: { project_id: "3", title: "Site walk" },
      },
      transport,
      store,
    )
    await uploadChange(
      {
        table: "findings",
        op: "PUT",
        id: "local-f1",
        opData: { inspection_id: "local-i1", title: "Crack" },
      },
      transport,
      store,
    )
    expect(sent.map((r) => [r.method, r.path, r.body])).toEqual([
      ["POST", "/inspections", { project_id: 3, title: "Site walk" }],
      ["POST", "/findings", { inspection_id: 100, title: "Crack" }],
    ])
    expect(ids.get("inspections:local-i1")).toBe("100")
    expect(ids.get("findings:local-f1")).toBe("101")
  })

  it("does not send a create twice when the queue is retried", async () => {
    const { store } = memoryStore({ "findings:local-f1": "55" })
    const { sent, transport } = fakeApi()
    const result = await uploadChange(
      {
        table: "findings",
        op: "PUT",
        id: "local-f1",
        opData: { inspection_id: "7", title: "Crack" },
      },
      transport,
      store,
    )
    expect(result).toBe("done")
    expect(sent).toEqual([])
  })

  it("records a refused change with the API's reason and moves on", async () => {
    const { store, rejections } = memoryStore()
    const { transport } = fakeApi(() => ({
      status: 409,
      body: { detail: "Inspection is signed off" },
    }))
    const change: QueuedChange = {
      table: "findings",
      op: "PATCH",
      id: "12",
      opData: { title: "Late edit" },
    }
    expect(await uploadChange(change, transport, store)).toBe("rejected")
    expect(rejections).toEqual([
      { change, status: 409, detail: "Inspection is signed off" },
    ])
  })

  it("keeps a refused offline reading with the server's example", async () => {
    for (const entry of ["1,5", "12,34"]) {
      const { store, rejections } = memoryStore()
      const detail =
        `“${entry}” is not read as a number: in US numbers a comma ` +
        "separates thousands, so it is not guessed. For a decimal type a " +
        "point (e.g. 1.5); for thousands use groups of three (e.g. 1,250.5)"
      const { transport } = fakeApi(() => ({ status: 422, body: { detail } }))
      const change: QueuedChange = {
        table: "itp_items",
        op: "PATCH",
        id: "40",
        opData: { measured_value: entry },
      }
      expect(await uploadChange(change, transport, store)).toBe("rejected")
      expect(rejections).toEqual([{ change, status: 422, detail }])
    }
  })

  it("records validation details that are not plain text", async () => {
    const { store, rejections } = memoryStore()
    const { transport } = fakeApi(() => ({
      status: 422,
      body: { detail: [{ loc: ["body", "title"], msg: "too short" }] },
    }))
    await uploadChange(
      { table: "findings", op: "PATCH", id: "12", opData: { title: "" } },
      transport,
      store,
    )
    expect(rejections[0].detail).toContain("too short")
  })

  it("never sends what cannot be written offline", async () => {
    const { store, rejections } = memoryStore()
    const { sent, transport } = fakeApi()
    for (const change of [
      { table: "projects", op: "PATCH", id: "1", opData: { name: "x" } },
      {
        table: "inspections",
        op: "PATCH",
        id: "1",
        opData: { inspection_status: "closed" },
      },
      { table: "itp_items", op: "DELETE", id: "4" },
      { table: "itp_items", op: "PUT", id: "local-x", opData: {} },
      { table: "findings", op: "PUT", id: "17", opData: { title: "x" } },
    ] satisfies QueuedChange[]) {
      expect(await uploadChange(change, transport, store)).toBe("rejected")
    }
    expect(sent).toEqual([])
    expect(rejections.map((r) => r.detail)).toEqual([
      "projects is read-only offline",
      "Cannot change inspection_status on inspections offline",
      "itp_items rows cannot be deleted offline",
      "New itp_items rows cannot be created offline",
      "New findings rows cannot be created offline",
    ])
  })

  it("refuses a child whose offline parent never reached the server", async () => {
    const { store, rejections } = memoryStore()
    const { sent, transport } = fakeApi()
    await uploadChange(
      {
        table: "findings",
        op: "PUT",
        id: "local-f2",
        opData: { inspection_id: "local-gone", title: "x" },
      },
      transport,
      store,
    )
    expect(sent).toEqual([])
    expect(rejections[0].detail).toMatch(/inspections row created offline/)
  })

  it.each([401, 408, 429, 500, 503])(
    "keeps the queue for a later retry on HTTP %i",
    async (status) => {
      const { store, rejections } = memoryStore()
      const { transport } = fakeApi(() => ({ status }))
      await expect(
        uploadChange(
          { table: "findings", op: "DELETE", id: "3" },
          transport,
          store,
        ),
      ).rejects.toBeInstanceOf(RetryUpload)
      expect(rejections).toEqual([])
    },
  )

  it("keeps the queue when the server cannot be reached", async () => {
    const { store } = memoryStore()
    const transport = vi.fn(async () => {
      throw new TypeError("Failed to fetch")
    })
    await expect(
      uploadChange(
        { table: "findings", op: "DELETE", id: "3" },
        transport,
        store,
      ),
    ).rejects.toThrow(/Could not reach the server/)
  })

  it("treats deleting something already gone as done", async () => {
    const { store } = memoryStore()
    const { transport } = fakeApi(() => ({ status: 404 }))
    expect(
      await uploadChange(
        { table: "inspection_pins", op: "DELETE", id: "3" },
        transport,
        store,
      ),
    ).toBe("done")
  })

  it("retries a create whose answer carried no id", async () => {
    const { store, ids } = memoryStore()
    const { transport } = fakeApi(() => ({ status: 201, body: {} }))
    await expect(
      uploadChange(
        {
          table: "findings",
          op: "PUT",
          id: "local-f1",
          opData: { inspection_id: "1", title: "x" },
        },
        transport,
        store,
      ),
    ).rejects.toBeInstanceOf(RetryUpload)
    expect(ids.size).toBe(0)
  })
})

/**
 * A server that keeps each create's operation id, as the API does from
 * increment 29: the same id and content give the first record back.
 */
function idempotentServer() {
  const records: { path: string; body: Record<string, unknown>; id: number }[] =
    []
  const operations = new Map<string, { content: string; id: number }>()
  let dropReplies = 0
  const sent: ApiRequest[] = []
  const transport = vi.fn(async (request: ApiRequest) => {
    sent.push(request)
    // Let a parallel request reach the server before this one is answered.
    await Promise.resolve()
    let response: ApiResponse
    if (request.method !== "POST") {
      response = { status: 200 }
    } else {
      const content = JSON.stringify([request.path, request.body])
      const known = request.operationId
        ? operations.get(request.operationId)
        : undefined
      if (known && known.content !== content) {
        response = { status: 409, body: { detail: "different content" } }
      } else if (known) {
        response = { status: 201, body: { id: known.id } }
      } else {
        const id = 100 + records.length
        records.push({ path: request.path, body: request.body ?? {}, id })
        if (request.operationId) {
          operations.set(request.operationId, { content, id })
        }
        response = { status: 201, body: { id } }
      }
    }
    if (dropReplies > 0) {
      dropReplies -= 1
      throw new TypeError("Failed to fetch")
    }
    return response
  })
  return {
    records,
    sent,
    transport,
    loseNextReplies(count: number) {
      dropReplies = count
    },
  }
}

const NEW_INSPECTION: QueuedChange = {
  table: "inspections",
  op: "PUT",
  id: "local-i1",
  opData: { project_id: "3", title: "Level 3 pour", status: "open" },
}
const NEW_FINDING: QueuedChange = {
  table: "findings",
  op: "PUT",
  id: "local-f1",
  opData: { inspection_id: "local-i1", title: "Honeycombing" },
}
const NEW_PIN: QueuedChange = {
  table: "inspection_pins",
  op: "PUT",
  id: "local-p1",
  opData: { drawing_id: "9", finding_id: "local-f1", x_pct: 10, y_pct: 20 },
}

describe("offline retries never duplicate (increment 29)", () => {
  it("sends the local id as the operation id on every try", async () => {
    const { store } = memoryStore()
    const server = idempotentServer()
    server.loseNextReplies(1)
    await expect(
      uploadChange(NEW_INSPECTION, server.transport, store),
    ).rejects.toBeInstanceOf(RetryUpload)
    expect(await uploadChange(NEW_INSPECTION, server.transport, store)).toBe(
      "done",
    )
    expect(server.sent.map((r) => r.operationId)).toEqual([
      "local-i1",
      "local-i1",
    ])
    expect(server.records).toHaveLength(1)
  })

  it("a lost reply leaves one record with its children attached once", async () => {
    const { store, ids } = memoryStore()
    const server = idempotentServer()
    for (const change of [NEW_INSPECTION, NEW_FINDING, NEW_PIN]) {
      server.loseNextReplies(1)
      await expect(
        uploadChange(change, server.transport, store),
      ).rejects.toBeInstanceOf(RetryUpload)
      expect(await uploadChange(change, server.transport, store)).toBe("done")
    }
    expect(server.records.map((r) => [r.path, r.id])).toEqual([
      ["/inspections", 100],
      ["/findings", 101],
      ["/drawings/9/pins", 102],
    ])
    expect(server.records[1].body.inspection_id).toBe(100)
    expect(server.records[2].body.finding_id).toBe(101)
    expect(Object.fromEntries(ids)).toEqual({
      "inspections:local-i1": "100",
      "findings:local-f1": "101",
      "inspection_pins:local-p1": "102",
    })
  })

  it("a retry after an app restart gets the first record back", async () => {
    const server = idempotentServer()
    server.loseNextReplies(1)
    const before = memoryStore()
    await expect(
      uploadChange(NEW_INSPECTION, server.transport, before.store),
    ).rejects.toBeInstanceOf(RetryUpload)
    // The app is closed and opened again: the queued change is still there,
    // nothing in memory is.
    const after = memoryStore()
    expect(
      await uploadChange(NEW_INSPECTION, server.transport, after.store),
    ).toBe("done")
    expect(server.records).toHaveLength(1)
    expect(after.ids.get("inspections:local-i1")).toBe("100")
  })

  it("a failed local save of the answer is retried without a second record", async () => {
    const { store, ids } = memoryStore()
    const server = idempotentServer()
    const remember = store.remember
    let failures = 1
    store.remember = async (...args) => {
      if (failures > 0) {
        failures -= 1
        throw new Error("database is locked")
      }
      return remember(...args)
    }
    await expect(
      uploadChange(NEW_INSPECTION, server.transport, store),
    ).rejects.toThrow("database is locked")
    expect(ids.size).toBe(0)
    expect(await uploadChange(NEW_INSPECTION, server.transport, store)).toBe(
      "done",
    )
    expect(await uploadChange(NEW_FINDING, server.transport, store)).toBe(
      "done",
    )
    expect(server.records).toHaveLength(2)
    expect(server.records[1].body.inspection_id).toBe(100)
  })

  it("two sync runs at once leave one record", async () => {
    const { store, ids } = memoryStore()
    const server = idempotentServer()
    const results = await Promise.all([
      uploadChange(NEW_INSPECTION, server.transport, store),
      uploadChange(NEW_INSPECTION, server.transport, store),
    ])
    expect(results).toEqual(["done", "done"])
    expect(server.sent).toHaveLength(2)
    expect(server.records).toHaveLength(1)
    expect(ids.get("inspections:local-i1")).toBe("100")
  })

  it("edits and deletes carry no operation id", async () => {
    const { store } = memoryStore()
    const server = idempotentServer()
    await uploadChange(
      { table: "findings", op: "PATCH", id: "5", opData: { title: "x" } },
      server.transport,
      store,
    )
    await uploadChange(
      { table: "findings", op: "DELETE", id: "5" },
      server.transport,
      store,
    )
    expect(server.sent.map((r) => r.operationId)).toEqual([
      undefined,
      undefined,
    ])
  })
})

describe("offline conflicts are never silent (increment 30)", () => {
  function versionedStore() {
    const base = memoryStore()
    const versions = new Map<string, number>()
    const records: { outcome: string; detail: string }[] = []
    const store: UploadStore = {
      ...base.store,
      versionAfter: async (table, id, from) =>
        versions.get(`${table}:${id}@${from}`),
      noteVersion: async (table, id, from, next) => {
        versions.set(`${table}:${id}@${from}`, next)
      },
      record: async (entry) => {
        records.push({ outcome: entry.outcome, detail: entry.detail })
      },
    }
    return { ...base, store, versions, records }
  }

  const edit = (overrides: Partial<QueuedChange> = {}): QueuedChange => ({
    table: "itp_items",
    op: "PATCH",
    id: "31",
    opData: { status: "pass" },
    previousValues: { row_version: 4 },
    metadata: JSON.stringify({
      queued_at: "2026-12-30T07:00:00.000Z",
      action: "Recorded Pass",
    }),
    ...overrides,
  })

  it("sends the version the inspector saw and when the change was made", async () => {
    const { store } = versionedStore()
    const { sent, transport } = fakeApi(() => ({
      status: 200,
      body: { id: 31, row_version: 5 },
    }))
    expect(await uploadChange(edit(), transport, store)).toBe("done")
    expect(sent[0]).toMatchObject({
      method: "PUT",
      path: "/itp-items/31",
      ifMatch: 4,
      changedAt: "2026-12-30T07:00:00.000Z",
    })
  })

  it("never reads the server first to overwrite it (no last write wins)", async () => {
    const { store, records } = versionedStore()
    const { sent, transport } = fakeApi(() => ({
      status: 200,
      body: { row_version: 3 },
    }))
    const change = edit({
      table: "findings",
      id: "9",
      opData: { title: "Crack" },
      previousValues: { row_version: 2, updated_at: "2026-12-01T00:00:00Z" },
    })
    await uploadChange(change, transport, store)
    expect(sent.map((r) => r.method)).toEqual(["PUT"])
    expect(records).toEqual([{ outcome: "applied", detail: "" }])
  })

  it("keeps a change the server held for review, and moves on", async () => {
    const { store, rejections, records } = versionedStore()
    const { transport } = fakeApi(() => ({
      status: 409,
      body: { detail: "Someone changed this on the server" },
      conflictId: "12",
    }))
    expect(await uploadChange(edit(), transport, store)).toBe("rejected")
    expect(rejections).toHaveLength(1)
    expect(records).toEqual([
      { outcome: "held", detail: "Someone changed this on the server" },
    ])
  })

  it("a device's own second edit is sent against the version its first made", async () => {
    const { store } = versionedStore()
    let version = 4
    const { sent, transport } = fakeApi((request) => {
      if (request.ifMatch !== version) {
        return { status: 409, body: { detail: "changed" }, conflictId: "1" }
      }
      version += 1
      return { status: 200, body: { row_version: version } }
    })
    // Both were queued against the copy's version 4.
    expect(await uploadChange(edit(), transport, store)).toBe("done")
    expect(
      await uploadChange(
        edit({ opData: { notes: "Checked twice" } }),
        transport,
        store,
      ),
    ).toBe("done")
    expect(sent.map((r) => r.ifMatch)).toEqual([4, 5])
  })

  it("a change with two requests sends the second against the first's version", async () => {
    const { store } = versionedStore()
    let version = 2
    const { sent, transport } = fakeApi(() => {
      version += 1
      return { status: 200, body: { row_version: version } }
    })
    const change = edit({
      table: "findings",
      id: "9",
      opData: { title: "Crack", status: "in-progress" },
      previousValues: { row_version: 2 },
    })
    expect(await uploadChange(change, transport, store)).toBe("done")
    expect(sent.map((r) => [r.method, r.ifMatch])).toEqual([
      ["PUT", 2],
      ["PATCH", 3],
    ])
  })

  it("a change queued before row versions were kept is sent as before", async () => {
    const { store } = versionedStore()
    const { sent, transport } = fakeApi(() => ({ status: 200, body: {} }))
    await uploadChange(edit({ previousValues: undefined }), transport, store)
    expect(sent[0].ifMatch).toBeUndefined()
  })

  it("creates carry no version", async () => {
    const { store } = versionedStore()
    const { sent, transport } = fakeApi(() => ({
      status: 201,
      body: { id: 3, row_version: 1 },
    }))
    await uploadChange(
      {
        table: "findings",
        op: "PUT",
        id: "local-a",
        opData: { inspection_id: "1", title: "New", priority: "low" },
        previousValues: { row_version: 1 },
      },
      transport,
      store,
    )
    expect(sent[0].ifMatch).toBeUndefined()
    expect(sent[0].operationId).toBe("local-a")
  })
})
