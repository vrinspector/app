import { useMutation, useQueryClient } from "@tanstack/react-query"
import { RotateCcw } from "lucide-react"
import { useEffect, useState } from "react"

import { type InspectionPublic, InspectionsService } from "@/client"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { LoadingButton } from "@/components/ui/loading-button"
import { Textarea } from "@/components/ui/textarea"
import useCustomToast from "@/hooks/useCustomToast"
import { inspectionKeys, projectKeys } from "@/lib/queries"
import { extractErrorMessage } from "@/utils"

/*
 * Increment 25 (owner decision C): reopening a signed-off inspection needs a
 * reason. `PATCH /inspections/{id}/reopen {reason}`; the server keeps the
 * earlier sign-off (who, when) and the signed version in the inspection's
 * sign-off history, shown under the details.
 */

interface ReopenInspectionDialogProps {
  inspection: InspectionPublic
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ReopenInspectionDialog({
  inspection,
  open,
  onOpenChange,
}: ReopenInspectionDialogProps) {
  const queryClient = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()
  const [reason, setReason] = useState("")

  useEffect(() => {
    if (open) setReason("")
  }, [open])

  const mutation = useMutation({
    mutationFn: async () =>
      (
        await InspectionsService.reopenInspection({
          path: { inspection_id: inspection.id },
          body: { reason: reason.trim() },
        })
      ).data as InspectionPublic,
    onSuccess: (updated) => {
      showSuccessToast("Inspection reopened")
      queryClient.setQueryData(inspectionKeys.detail(updated.id), updated)
      queryClient.invalidateQueries({
        queryKey: inspectionKeys.amendments(updated.id),
      })
      queryClient.invalidateQueries({
        queryKey: projectKeys.inspections(updated.project_id),
      })
      onOpenChange(false)
    },
    onError: (error: Error) => showErrorToast(extractErrorMessage(error)),
  })

  const ready = reason.trim().length > 0

  return (
    <Dialog
      open={open}
      onOpenChange={mutation.isPending ? undefined : onOpenChange}
    >
      <DialogContent data-testid="reopen-dialog">
        <DialogHeader>
          <DialogTitle>Reopen this inspection?</DialogTitle>
          <DialogDescription>
            The sign-off by{" "}
            <strong>{inspection.signed_off_by || "unknown"}</strong> and the
            inspection exactly as it was signed are kept in its sign-off
            history. Say why it needs to change.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-2">
          <Label htmlFor="reopen-reason">Reason for reopening</Label>
          <Textarea
            id="reopen-reason"
            rows={3}
            placeholder="For example: torque recorded on the wrong flange"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={2000}
            autoFocus
          />
        </div>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={mutation.isPending}
          >
            Cancel
          </Button>
          <LoadingButton
            type="button"
            loading={mutation.isPending}
            disabled={!ready}
            onClick={() => mutation.mutate()}
            data-testid="reopen-submit"
          >
            <RotateCcw />
            Reopen
          </LoadingButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
