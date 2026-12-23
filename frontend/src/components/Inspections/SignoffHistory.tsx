import { useQuery } from "@tanstack/react-query"
import { History } from "lucide-react"

import { formatDateTime } from "@/lib/format"
import { amendmentsQuery } from "@/lib/queries"

/**
 * Increment 25: every time this inspection was reopened after a sign-off —
 * who had signed it and when, who reopened it, when and why, and how many
 * findings and photos the signed version held. Nothing is shown for an
 * inspection that was never reopened.
 */
export function SignoffHistory({ inspectionId }: { inspectionId: number }) {
  const query = useQuery(amendmentsQuery(inspectionId))
  const rows = query.data ?? []
  if (rows.length === 0) return null

  return (
    <section
      aria-labelledby="signoff-history-title"
      data-testid="signoff-history"
      className="flex flex-col gap-2 rounded-lg border bg-card p-4 text-sm"
    >
      <h2
        id="signoff-history-title"
        className="flex items-center gap-2 font-serif text-base font-semibold"
      >
        <History className="size-4 text-vri-copper" aria-hidden="true" />
        Sign-off history
      </h2>
      <ol className="flex flex-col gap-3">
        {rows.map((row) => {
          const version = row.signed_version as {
            findings?: unknown[]
            photos?: unknown[]
          }
          const findings = version.findings?.length ?? 0
          const photos = version.photos?.length ?? 0
          return (
            <li
              key={row.id}
              className="border-l-2 border-vri-gold pl-3"
              data-testid="signoff-history-entry"
            >
              <p>
                Signed off by <strong>{row.signed_off_by || "unknown"}</strong>
                {row.signed_off_at
                  ? ` — ${formatDateTime(row.signed_off_at)}`
                  : ""}
              </p>
              <p>
                Reopened by <strong>{row.reopened_by}</strong> —{" "}
                {formatDateTime(row.reopened_at)}
              </p>
              <p className="whitespace-pre-wrap">
                <span className="text-muted-foreground">Reason: </span>
                {row.reason}
              </p>
              <p className="text-xs text-muted-foreground">
                Signed version kept: {findings}{" "}
                {findings === 1 ? "finding" : "findings"}, {photos}{" "}
                {photos === 1 ? "photo" : "photos"}
              </p>
            </li>
          )
        })}
      </ol>
    </section>
  )
}
