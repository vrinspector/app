import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { GitCompareArrows } from "lucide-react"

import { ConflictsService, type SyncConflictPublic } from "@/client"
import { LoadingButton } from "@/components/ui/loading-button"
import useCustomToast from "@/hooks/useCustomToast"
import { formatDateTime } from "@/lib/format"
import { extractErrorMessage } from "@/utils"

/*
 * Offline changes to review (rebuild increment 30).
 *
 * When a change made with no signal reaches the server after someone else
 * changed the same record — or after it was signed, or its drawing replaced —
 * the server applies nothing and keeps both versions. This section lists
 * them on the project screen, each with what is on the server and what was
 * made offline, who made each and when. A project owner chooses which one
 * stands:
 *
 *   GET  /projects/{id}/sync-conflicts                  (members)
 *   POST /sync-conflicts/{id}/resolve {keep: server|offline}   (owner)
 *
 * A line with an open conflict takes no signature until it is settled.
 * Nothing is shown when there is nothing to review.
 */

export const syncConflictsKey = (projectId: number) =>
  ["projects", projectId, "sync-conflicts"] as const

const FIELD_LABELS: Record<string, string> = {
  status: "Result / status",
  measured_value: "Reading",
  conditions: "Conditions",
  notes: "Notes",
  title: "Title",
  description: "Description",
  priority: "Priority",
  location_ref: "Location",
  discipline: "Discipline",
  resolution_notes: "Resolution notes",
  inspection_type: "Type",
  inspector: "Inspector",
  x_pct: "Position across (%)",
  y_pct: "Position down (%)",
  page_number: "Page",
  label: "Label",
  tag_number: "Tag",
  finding_id: "Linked finding",
  itp_item_id: "Linked ITP line",
  deleted: "Deleted",
}

const VALUE_LABELS: Record<string, string> = {
  pass: "Pass",
  fail: "Fail",
  na: "N/A",
  pending: "Not recorded",
  open: "Open",
  "in-progress": "In progress",
  resolved: "Resolved",
}

const REASONS: Record<string, string> = {
  changed: "Changed by someone else first",
  signed: "Signed or signed off meanwhile",
  superseded: "Drawing replaced by a new revision",
}

function show(field: string, value: unknown): string {
  if (field === "deleted") return value ? "Yes — delete it" : "No"
  if (value === null || value === undefined || value === "") return "(blank)"
  const text = String(value)
  return VALUE_LABELS[text] ?? text
}

function Values({
  values,
  fields,
}: {
  values: Record<string, unknown>
  fields: string[]
}) {
  return (
    <ul className="pl-4 text-sm">
      {fields.map((field) => (
        <li key={field} className="list-disc">
          {FIELD_LABELS[field] ?? field}: {show(field, values[field])}
        </li>
      ))}
    </ul>
  )
}

function ConflictCard({
  conflict,
  canManage,
  projectId,
}: {
  conflict: SyncConflictPublic
  canManage: boolean
  projectId: number
}) {
  const queryClient = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()
  const resolve = useMutation({
    mutationFn: (keep: "server" | "offline") =>
      ConflictsService.resolveSyncConflict({
        path: { conflict_id: conflict.id },
        body: { keep },
      }),
    onSuccess: (_data, keep) => {
      showSuccessToast(
        keep === "offline"
          ? "The offline version is now on record"
          : "The server's version stands",
      )
      void queryClient.invalidateQueries({ queryKey: ["projects", projectId] })
    },
    onError: (error) => showErrorToast(extractErrorMessage(error)),
  })
  const deletion = conflict.operation === "delete"
  const fields = deletion
    ? ["deleted"]
    : Object.keys(conflict.offline_values ?? {})
  return (
    <li
      className="list-none rounded-md border border-l-4 border-l-vri-copper p-3"
      data-testid="sync-conflict"
    >
      <p className="font-medium">{conflict.label ?? conflict.table_name}</p>
      <p className="text-xs text-muted-foreground">
        {REASONS[conflict.reason] ?? conflict.reason}
      </p>
      <div className="mt-2 grid gap-3 sm:grid-cols-2">
        <div>
          <p className="text-sm font-medium">On the server</p>
          <p className="text-xs text-muted-foreground">
            {conflict.server_by ?? "Someone"}
            {conflict.server_at
              ? `, ${formatDateTime(conflict.server_at)}`
              : null}
          </p>
          {deletion ? (
            <p className="text-sm">Kept, as it is now</p>
          ) : (
            <Values values={conflict.server_values ?? {}} fields={fields} />
          )}
        </div>
        <div>
          <p className="text-sm font-medium">Made offline</p>
          <p className="text-xs text-muted-foreground">
            {conflict.offline_by ?? "Someone"}
            {conflict.offline_at
              ? `, ${formatDateTime(conflict.offline_at)}`
              : `, received ${formatDateTime(conflict.received_at)}`}
          </p>
          <Values values={conflict.offline_values ?? {}} fields={fields} />
        </div>
      </div>
      {canManage ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <LoadingButton
            variant="outline"
            size="sm"
            loading={resolve.isPending && resolve.variables === "server"}
            disabled={resolve.isPending}
            onClick={() => resolve.mutate("server")}
          >
            Keep the server's version
          </LoadingButton>
          {conflict.can_use_offline ? (
            <LoadingButton
              size="sm"
              loading={resolve.isPending && resolve.variables === "offline"}
              disabled={resolve.isPending}
              onClick={() => resolve.mutate("offline")}
            >
              Use the offline version
            </LoadingButton>
          ) : null}
        </div>
      ) : (
        <p className="mt-2 text-xs text-muted-foreground">
          A project owner chooses which version stands.
        </p>
      )}
    </li>
  )
}

export function SyncConflictsSection({
  projectId,
  canManage,
}: {
  projectId: number
  canManage: boolean
}) {
  const { data } = useQuery({
    queryKey: syncConflictsKey(projectId),
    queryFn: () =>
      ConflictsService.listSyncConflicts({ path: { project_id: projectId } }),
    select: (response) => response.data,
  })
  if (!data || data.length === 0) return null
  return (
    <section
      className="flex flex-col gap-3 rounded-lg border p-4"
      aria-labelledby="sync-conflicts-heading"
      data-testid="sync-conflicts"
    >
      <h2
        id="sync-conflicts-heading"
        className="flex items-center gap-2 text-lg font-semibold"
      >
        <GitCompareArrows className="size-5 text-vri-copper" aria-hidden />
        Offline changes to review ({data.length})
      </h2>
      <p className="text-sm text-muted-foreground">
        These changes were made with no signal and reached the server after the
        record had changed. Nothing was merged: both versions are kept. ITP
        lines listed here cannot be signed until a version is chosen.
      </p>
      <ul className="flex flex-col gap-2">
        {data.map((conflict) => (
          <ConflictCard
            key={conflict.id}
            conflict={conflict}
            canManage={canManage}
            projectId={projectId}
          />
        ))}
      </ul>
    </section>
  )
}
