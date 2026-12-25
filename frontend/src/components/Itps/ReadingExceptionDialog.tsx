import { useMutation } from "@tanstack/react-query"
import { FileSignature } from "lucide-react"
import { useEffect, useState } from "react"

import { type ItpItemPublic, ItpsService } from "@/client"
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
import { formatMeasured, toleranceLabel } from "@/lib/itp"
import { extractErrorMessage } from "@/utils"

/*
 * Increment 26 (owner decision B): a written exception for an out-of-range
 * reading on a line whose limit blocks Pass (every hold line with limits, or
 * a template's `limitBlocking` line). The person approving it is named, with
 * the date and the reason; it is kept with the line, shown to signers and
 * printed in the pack. The server refuses it from the person who took the
 * reading, and a new reading needs a new exception.
 */

interface ReadingExceptionDialogProps {
  item: ItpItemPublic
  open: boolean
  onOpenChange: (open: boolean) => void
  onSaved: () => void
}

export function ReadingExceptionDialog({
  item,
  open,
  onOpenChange,
  onSaved,
}: ReadingExceptionDialogProps) {
  const { showSuccessToast, showErrorToast } = useCustomToast()
  const [reason, setReason] = useState("")

  useEffect(() => {
    if (open) setReason("")
  }, [open])

  const mutation = useMutation({
    mutationFn: () =>
      ItpsService.approveReadingException({
        path: { item_id: item.id },
        body: { reason: reason.trim() },
      }),
    onSuccess: () => {
      showSuccessToast("Exception recorded")
      onSaved()
      onOpenChange(false)
    },
    onError: (error: Error) => showErrorToast(extractErrorMessage(error)),
  })

  const reading = formatMeasured(
    item.measured_entry ?? item.measured_value,
    item.measured_unit ?? item.value_unit,
  )
  const limits = toleranceLabel(item.value_min, item.value_max, item.value_unit)

  return (
    <Dialog
      open={open}
      onOpenChange={mutation.isPending ? undefined : onOpenChange}
    >
      <DialogContent data-testid="exception-dialog">
        <DialogHeader>
          <DialogTitle>Approve an exception?</DialogTitle>
          <DialogDescription>
            The reading <strong>{reading}</strong> is outside the limit
            {limits ? ` (required ${limits})` : ""}
            {item.measured_by ? `, taken by ${item.measured_by}` : ""}. Your
            name, the date and your reason are kept with the line, shown to the
            signer and printed in the pack. It covers this reading only.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-2">
          <Label htmlFor="exception-reason">Why the reading is accepted</Label>
          <Textarea
            id="exception-reason"
            rows={3}
            placeholder="For example: engineer of record accepts 1,150 psi for this test, RFI 12"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={4000}
            autoFocus
            data-testid="exception-reason"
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
            disabled={!reason.trim()}
            onClick={() => mutation.mutate()}
            data-testid="exception-submit"
          >
            <FileSignature />
            Approve exception
          </LoadingButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
