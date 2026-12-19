import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Loader2, ShieldAlert, ShieldCheck } from "lucide-react"

import { type PhotoPublic, PhotosService } from "@/client"
import { Button } from "@/components/ui/button"
import useCustomToast from "@/hooks/useCustomToast"
import { formatDateTime } from "@/lib/format"
import { inspectionKeys, itpKeys } from "@/lib/queries"
import { extractErrorMessage } from "@/utils"

/*
 * Increment 23 — whether the server has checked a photo's file.
 *
 * New photos are checked as they are saved, so "Not verified" is only ever
 * seen on photos from before that rule. They stay on record; they count as
 * evidence once someone taps Check photo and the file turns out to be there
 * and to be a picture.
 */

export function isVerified(photo: PhotoPublic): boolean {
  return Boolean(photo.verified_at)
}

/** A small corner mark on a thumbnail; nothing on a verified photo. */
export function UnverifiedMark({ photo }: { photo: PhotoPublic }) {
  if (isVerified(photo)) return null
  return (
    <span
      className="absolute top-0.5 right-0.5 rounded-full bg-background/90 p-0.5 text-status-critical-fg"
      data-testid="photo-unverified"
      title="Not verified"
    >
      <ShieldAlert className="size-3.5" aria-hidden="true" />
      <span className="sr-only">Not verified</span>
    </span>
  )
}

/** The line under the full-size photo: the checksum, or Check photo. */
export function PhotoVerification({
  photo,
  canWrite,
  onVerified,
}: {
  photo: PhotoPublic
  canWrite: boolean
  onVerified?: (photo: PhotoPublic) => void
}) {
  const queryClient = useQueryClient()
  const { showSuccessToast, showErrorToast } = useCustomToast()
  const check = useMutation({
    mutationFn: async () =>
      (await PhotosService.verifyPhoto({ path: { photo_id: photo.id } }))
        .data as PhotoPublic,
    onSuccess: (updated) => {
      const key =
        updated.inspection_id !== null
          ? inspectionKeys.photos(updated.inspection_id)
          : itpKeys.photos(updated.itp_item_id ?? 0)
      queryClient.setQueryData<PhotoPublic[]>(key, (current) =>
        current?.map((item) => (item.id === updated.id ? updated : item)),
      )
      if (isVerified(updated)) {
        showSuccessToast("Photo verified")
        onVerified?.(updated)
      }
    },
    onError: (error: Error) => showErrorToast(extractErrorMessage(error)),
  })

  if (isVerified(photo)) {
    return (
      <p
        className="flex items-start gap-1.5 text-xs text-white/70"
        data-testid="photo-verified"
      >
        <ShieldCheck className="size-4 shrink-0" aria-hidden="true" />
        <span className="min-w-0">
          Original verified {formatDateTime(photo.verified_at)}
          {photo.sha256 ? (
            <>
              {" "}
              · checksum{" "}
              <span className="font-mono" title={photo.sha256}>
                {photo.sha256.slice(0, 12)}…
              </span>
            </>
          ) : null}
        </span>
      </p>
    )
  }
  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-md bg-white/10 p-2 text-sm"
      data-testid="photo-not-verified"
    >
      <ShieldAlert className="size-4 shrink-0" aria-hidden="true" />
      <p className="min-w-0 flex-1">
        <strong>Not verified.</strong>{" "}
        {photo.verification_error
          ? `Last check: ${photo.verification_error}.`
          : "This photo was added before files were checked. It does not count as evidence until it is."}
      </p>
      {canWrite ? (
        <Button
          type="button"
          size="sm"
          variant="secondary"
          onClick={() => check.mutate()}
          disabled={check.isPending}
          data-testid="verify-photo"
        >
          {check.isPending ? <Loader2 className="animate-spin" /> : null}
          Check photo
        </Button>
      ) : null}
    </div>
  )
}
