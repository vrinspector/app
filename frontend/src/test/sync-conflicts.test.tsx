import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"

import { SyncConflictsSection } from "@/components/Sync/SyncConflictsSection"

/*
 * Increment 30: offline changes the server kept for review are listed on the
 * project screen with both versions; a project owner chooses one.
 */

const api = vi.hoisted(() => ({
  listSyncConflicts: vi.fn(),
  resolveSyncConflict: vi.fn(),
}))
vi.mock("@/client", () => ({ ConflictsService: api }))
vi.mock("@/hooks/useCustomToast", () => ({
  default: () => ({ showSuccessToast: vi.fn(), showErrorToast: vi.fn() }),
}))

const conflict = (extra: Record<string, unknown> = {}) => ({
  id: 7,
  public_id: "00000000-0000-4000-8000-000000000007",
  project_id: 3,
  table_name: "itp_items",
  row_id: 31,
  operation: "edit",
  reason: "changed",
  label: "ITP line “Reinforcement inspected”",
  base_version: 1,
  server_version: 2,
  server_values: { status: "pass" },
  server_by: "first@example.com",
  server_at: "2026-12-01T08:00:00Z",
  offline_values: { status: "fail" },
  offline_by: "second@example.com",
  offline_at: "2026-12-01T08:05:00Z",
  received_at: "2026-12-01T09:00:00Z",
  status: "open",
  resolution: null,
  resolution_note: null,
  resolved_by: null,
  resolved_at: null,
  can_use_offline: true,
  ...extra,
})

function renderSection(canManage: boolean) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <SyncConflictsSection projectId={3} canManage={canManage} />
    </QueryClientProvider>,
  )
}

describe("offline changes to review", () => {
  beforeEach(() => {
    api.listSyncConflicts.mockReset()
    api.resolveSyncConflict.mockReset()
  })

  it("shows nothing when there is nothing to review", async () => {
    api.listSyncConflicts.mockResolvedValue({ data: [] })
    const { container } = renderSection(true)
    await waitFor(() => expect(api.listSyncConflicts).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it("shows both versions with who made each, and lets an owner choose", async () => {
    api.listSyncConflicts.mockResolvedValue({ data: [conflict()] })
    api.resolveSyncConflict.mockResolvedValue({ data: conflict() })
    renderSection(true)
    expect(
      await screen.findByText("Offline changes to review (1)"),
    ).toBeVisible()
    expect(screen.getByText("Result / status: Pass")).toBeVisible()
    expect(screen.getByText("Result / status: Fail")).toBeVisible()
    expect(screen.getByText(/first@example\.com/)).toBeVisible()
    expect(screen.getByText(/second@example\.com/)).toBeVisible()
    await userEvent.click(
      screen.getByRole("button", { name: "Use the offline version" }),
    )
    await waitFor(() =>
      expect(api.resolveSyncConflict).toHaveBeenCalledWith({
        path: { conflict_id: 7 },
        body: { keep: "offline" },
      }),
    )
  })

  it("a signed record can only be noted, and only owners choose", async () => {
    api.listSyncConflicts.mockResolvedValue({
      data: [conflict({ reason: "signed", can_use_offline: false })],
    })
    renderSection(false)
    expect(
      await screen.findByText("Signed or signed off meanwhile"),
    ).toBeVisible()
    expect(screen.queryByRole("button")).toBeNull()
    expect(
      screen.getByText("A project owner chooses which version stands."),
    ).toBeVisible()
  })
})
