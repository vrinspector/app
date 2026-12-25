import { useMutation, useQuery } from "@tanstack/react-query"
import {
  AlertTriangle,
  BookOpen,
  Camera,
  CheckCircle2,
  ClipboardList,
  FileSignature,
  ImagePlus,
  Loader2,
  RotateCcw,
  Ruler,
  Target,
} from "lucide-react"
import { useEffect, useId, useState } from "react"

import {
  type ItpItemPublic,
  ItpsService,
  type PhotoPublic,
  PhotosService,
} from "@/client"
import { usePhotoPicker } from "@/components/Photos/PhotoCapture"
import {
  isVerified,
  UnverifiedMark,
} from "@/components/Photos/PhotoVerification"
import { PhotoViewerDialog } from "@/components/Photos/PhotoViewerDialog"
import { QueuedPhotoTile } from "@/components/Photos/QueuedPhotoTile"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import useCustomToast from "@/hooks/useCustomToast"
import { useItpPhotoUpload } from "@/hooks/useItpPhotoUpload"
import { formatMeasured, THREE_SHOT_SLOTS, toleranceLabel } from "@/lib/itp"
import { parseUsNumber } from "@/lib/measure"
import {
  isItpItemPhoto,
  type QueuedPhotoMeta,
  useQueuedPhotos,
} from "@/lib/photoQueue"
import { itpKeys } from "@/lib/queries"
import { cn } from "@/lib/utils"
import { extractErrorMessage } from "@/utils"
import { ReadingExceptionDialog } from "./ReadingExceptionDialog"

/*
 * Increment 13.6 — what a line asks for and the evidence that answers it.
 *
 * `LineCriteria` prints the template's acceptance criteria, reference
 * document and record required under the line title. `MeasuredValue` is the
 * number / text entry for lines that record a value (unit label, tolerance,
 * out-of-tolerance flag), entered alongside Pass / Fail. `LinePhotos` is
 * Take photo / Upload on any line, using the same presign → S3 → register
 * flow as site photos; a line whose template sets `photoRequired` shows
 * "Photo required" until one is on file, and the API refuses Pass and
 * sign-off until then.
 *
 * Increment 13.8: a line whose template sets `photoSet: "three_shot"` shows
 * three labelled slots — Context, Intermediate, Close-up with scale — each
 * with its own one-line hint and Take / Upload, and counts as evidenced only
 * when every slot has a photo.
 *
 * Increment 23: only photos the server has verified count. Photos from before
 * that rule show a "Not verified" mark until someone checks them.
 */

export function LineCriteria({ item }: { item: ItpItemPublic }) {
  const rows = [
    {
      key: "criteria",
      icon: Target,
      label: "Acceptance criteria",
      value: item.acceptance_criteria,
    },
    {
      key: "reference",
      icon: BookOpen,
      label: "Reference",
      value: item.reference_doc,
    },
    {
      key: "record",
      icon: ClipboardList,
      label: "Record required",
      value: item.record_required,
    },
  ].filter((row) => row.value)
  if (!rows.length) return null
  return (
    <dl
      className="grid gap-1 text-sm sm:grid-cols-[auto_1fr] sm:gap-x-3"
      data-testid="itp-line-criteria"
    >
      {rows.map(({ key, icon: Icon, label, value }) => (
        <div key={key} className="contents" data-testid={`itp-criteria-${key}`}>
          <dt className="flex items-center gap-1.5 text-muted-foreground">
            <Icon className="size-3.5 shrink-0" aria-hidden="true" />
            {label}
          </dt>
          <dd className="mb-1 whitespace-pre-wrap sm:mb-0">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function MeasuredValue({
  item,
  canRecord,
  onSaved,
  userEmail,
}: {
  item: ItpItemPublic
  canRecord: boolean
  onSaved: () => void
  /** Who is signed in: the person who took a reading cannot approve its exception. */
  userEmail?: string | null
}) {
  const id = useId()
  const { showErrorToast } = useCustomToast()
  const shown = item.measured_entry ?? item.measured_value ?? ""
  const [draft, setDraft] = useState(shown)
  const [problem, setProblem] = useState<string | null>(null)
  const [exceptionOpen, setExceptionOpen] = useState(false)
  useEffect(() => {
    setDraft(shown)
    setProblem(null)
  }, [shown])

  const save = useMutation({
    mutationFn: (value: string | null) =>
      ItpsService.updateItpItem({
        path: { item_id: item.id },
        body: { measured_value: value },
      }),
    onSuccess: onSaved,
    onError: (error: Error) => {
      showErrorToast(extractErrorMessage(error))
      setDraft(shown)
    },
  })

  if (!item.value_type) return null
  const isNumber = item.value_type === "number"
  const tolerance = toleranceLabel(
    item.value_min,
    item.value_max,
    item.value_unit,
  )
  const commit = () => {
    const value = draft.trim()
    if (value === shown) {
      setProblem(null)
      return
    }
    // Increment 26: the same US-number rule as the server, before sending.
    if (value && isNumber) {
      const parsed = parseUsNumber(value)
      if (!parsed.ok) {
        setProblem(parsed.message)
        return
      }
    }
    setProblem(null)
    save.mutate(value || null)
  }
  const blocking = item.limit_blocking && item.out_of_tolerance === true
  const needsException = blocking && !item.exception_current
  const ownReading =
    !!userEmail &&
    !!item.measured_by &&
    item.measured_by.toLowerCase() === userEmail.toLowerCase()

  return (
    <div className="flex flex-col gap-1" data-testid="itp-measured">
      <label
        htmlFor={id}
        className="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground"
      >
        <Ruler className="size-3.5" aria-hidden="true" />
        {isNumber ? "Measured value" : "Recorded value"}
        {item.value_required ? (
          <span data-testid="itp-reading-required">· required</span>
        ) : null}
        {tolerance ? (
          <span data-testid="itp-tolerance">
            · {item.limit_blocking ? "limit" : "required"} {tolerance}
          </span>
        ) : null}
      </label>
      {canRecord ? (
        <div className="flex items-center gap-2 sm:max-w-md">
          <Input
            id={id}
            value={draft}
            inputMode={isNumber ? "decimal" : "text"}
            placeholder={isNumber ? "e.g. 1,250.5" : "Enter what was recorded"}
            onChange={(e) => {
              setDraft(e.target.value)
              if (problem) setProblem(null)
            }}
            onBlur={commit}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault()
                commit()
              }
            }}
            className={cn(
              "h-11 text-base",
              (item.out_of_tolerance || problem) && "border-destructive",
            )}
            aria-invalid={item.out_of_tolerance === true || problem !== null}
            aria-describedby={problem ? `${id}-problem` : undefined}
            data-testid="itp-measured-input"
          />
          {item.value_unit ? (
            <span
              className="min-w-8 text-sm font-medium"
              data-testid="itp-measured-unit"
            >
              {item.value_unit}
            </span>
          ) : null}
          {save.isPending ? (
            <Loader2
              className="size-4 animate-spin text-muted-foreground"
              aria-label="Saving"
            />
          ) : null}
        </div>
      ) : (
        <p className="font-medium" data-testid="itp-measured-readonly">
          {formatMeasured(
            item.measured_entry ?? item.measured_value,
            item.measured_unit ?? item.value_unit,
          ) || "—"}
        </p>
      )}
      {problem ? (
        <p
          id={`${id}-problem`}
          role="alert"
          className="text-sm font-medium text-status-critical-fg"
          data-testid="itp-measured-problem"
        >
          {problem}
        </p>
      ) : null}
      {item.measured_by && item.measured_value ? (
        <p
          className="text-xs text-muted-foreground"
          data-testid="itp-measured-by"
        >
          Reading by {item.measured_by}
        </p>
      ) : null}
      {item.out_of_tolerance ? (
        <p
          className="flex items-center gap-1.5 text-sm font-medium text-status-critical-fg"
          data-testid="itp-out-of-tolerance"
        >
          <AlertTriangle className="size-4" aria-hidden="true" />
          Out of tolerance{tolerance ? ` (required ${tolerance})` : ""}
          {needsException ? " — blocks Pass without a written exception" : ""}
        </p>
      ) : null}
      {blocking && item.exception_current ? (
        <p
          className="rounded-md border border-vri-copper/40 bg-vri-copper/10 px-2 py-1 text-sm"
          data-testid="itp-exception"
        >
          <strong>Exception</strong> approved by {item.exception_by}
          {item.exception_at
            ? ` on ${new Date(item.exception_at).toLocaleDateString()}`
            : ""}
          : {item.exception_reason}
        </p>
      ) : null}
      {needsException && canRecord ? (
        ownReading ? (
          <p
            className="text-sm text-muted-foreground"
            data-testid="itp-exception-own"
          >
            You took this reading, so someone else approves an exception.
          </p>
        ) : (
          <div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setExceptionOpen(true)}
              data-testid="itp-exception-open"
            >
              <FileSignature />
              Approve exception
            </Button>
            <ReadingExceptionDialog
              item={item}
              open={exceptionOpen}
              onOpenChange={setExceptionOpen}
              onSaved={onSaved}
            />
          </div>
        )
      ) : null}
    </div>
  )
}

export function LinePhotos({
  item,
  canAdd,
  onChanged,
}: {
  item: ItpItemPublic
  canAdd: boolean
  onChanged: () => void
}) {
  const [viewing, setViewing] = useState<number | null>(null)
  const count = item.photo_count ?? 0
  const photos = useQuery({
    queryKey: itpKeys.photos(item.id),
    queryFn: async () =>
      (await PhotosService.listPhotos({ query: { itp_item_id: item.id } }))
        .data ?? [],
    enabled: count > 0,
  })
  const upload = useItpPhotoUpload(
    item.id,
    onChanged,
    item.element_name ?? undefined,
  )
  const picker = usePhotoPicker(upload.addFiles)
  const queued = useQueuedPhotos(isItpItemPhoto(item.id))
  const list = count > 0 ? (photos.data ?? []) : []
  const unverified = item.unverified_photo_count ?? 0
  const verified = count - unverified
  const onFile = verified > 0

  if (item.photo_set === "three_shot") {
    return (
      <ThreeShotPhotos
        item={item}
        photos={list}
        queued={queued}
        canAdd={canAdd}
        upload={upload}
        onChanged={onChanged}
      />
    )
  }
  if (!count && !canAdd && !item.photo_required && !queued.length) {
    return null
  }

  return (
    <div className="flex flex-col gap-2" data-testid="itp-line-photos">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {onFile ? (
          <span
            className="inline-flex items-center gap-1 font-medium text-status-positive-fg"
            data-testid="itp-photo-on-file"
          >
            <CheckCircle2 className="size-4" aria-hidden="true" />
            Photo on file
            {verified > 1 ? ` (${verified})` : ""}
          </span>
        ) : item.photo_required ? (
          <span
            className="inline-flex items-center gap-1 font-medium text-status-critical-fg"
            data-testid="itp-photo-required"
          >
            <Camera className="size-4" aria-hidden="true" />
            Photo required before Pass
          </span>
        ) : null}
        {unverified ? <UnverifiedNote count={unverified} /> : null}
        {canAdd ? (
          <>
            {picker.inputs}
            <Button
              size="sm"
              variant="outline"
              onClick={picker.openCamera}
              data-testid="itp-take-photo"
            >
              <Camera />
              Take photo
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={picker.openLibrary}
              data-testid="itp-upload-photo"
            >
              <ImagePlus />
              Upload
            </Button>
          </>
        ) : null}
      </div>

      {queued.length ? <QueuedNote count={queued.length} /> : null}

      {list.length || upload.uploads.length || queued.length ? (
        <ul className="flex flex-wrap gap-2" aria-label="Line photos">
          {queued.map((photo) => (
            <QueuedPhotoTile key={photo.id} photo={photo} variant="strip" />
          ))}
          {upload.uploads.map((u) => (
            <li
              key={u.id}
              className="relative size-16 overflow-hidden rounded-md border"
              data-testid="itp-photo-upload"
            >
              <img
                src={u.previewUrl}
                alt="Uploading"
                className="size-full object-cover opacity-60"
              />
              {u.status === "error" ? (
                <button
                  type="button"
                  className="absolute inset-0 flex items-center justify-center bg-destructive/70 text-white"
                  onClick={() => upload.retry(u.id)}
                  title={u.error}
                  aria-label={`Retry upload: ${u.error ?? "failed"}`}
                >
                  <RotateCcw className="size-4" />
                </button>
              ) : (
                <span className="absolute inset-x-0 bottom-0 h-1 bg-muted">
                  <span
                    className="block h-full bg-vri-green"
                    style={{ width: `${u.progress}%` }}
                  />
                </span>
              )}
            </li>
          ))}
          {list.map((photo, index) => (
            <li key={photo.id}>
              <button
                type="button"
                className="relative size-16 overflow-hidden rounded-md border hover:border-vri-gold"
                onClick={() => setViewing(index)}
                data-testid="itp-photo"
              >
                {photo.view_url ? (
                  <img
                    src={photo.view_url}
                    alt={photo.filename ?? "Line photo"}
                    className="size-full object-cover"
                    loading="lazy"
                  />
                ) : (
                  <Camera className="m-auto size-5 text-muted-foreground" />
                )}
                <UnverifiedMark photo={photo} />
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      <PhotoViewerDialog
        photos={list}
        index={viewing}
        onIndexChange={setViewing}
        canWrite={canAdd}
        onDeleted={onChanged}
        onVerified={onChanged}
      />
    </div>
  )
}

type ItpUpload = ReturnType<typeof useItpPhotoUpload>

/** Increment 20: photos for this line kept on the device count once uploaded. */
function QueuedNote({ count }: { count: number }) {
  return (
    <p className="text-xs text-vri-copper" data-testid="itp-photos-on-device">
      {count === 1
        ? "1 photo is on this device and not uploaded yet; it counts as evidence once uploaded."
        : `${count} photos are on this device and not uploaded yet; they count as evidence once uploaded.`}
    </p>
  )
}

/** Increment 23: photos from before files were checked do not count yet. */
function UnverifiedNote({ count }: { count: number }) {
  return (
    <span
      className="text-xs text-status-critical-fg"
      data-testid="itp-photos-unverified"
    >
      {count === 1 ? "1 photo not verified" : `${count} photos not verified`}:
      open it and tap Check photo
    </span>
  )
}

function ThreeShotPhotos({
  item,
  photos,
  queued,
  canAdd,
  upload,
  onChanged,
}: {
  item: ItpItemPublic
  photos: PhotoPublic[]
  queued: QueuedPhotoMeta[]
  canAdd: boolean
  upload: ItpUpload
  onChanged: () => void
}) {
  const [viewing, setViewing] = useState<number | null>(null)
  const filled = new Set(item.shot_slots ?? [])
  const complete = THREE_SHOT_SLOTS.every((slot) => filled.has(slot.value))
  const extras = photos.filter((p) => !p.shot_slot)
  const queuedSlot = (slot: string | null) =>
    queued.filter(
      (photo) =>
        photo.target.kind === "itp_item" &&
        (photo.target.slot ?? null) === slot,
    )
  const open = (photo: PhotoPublic) => setViewing(photos.indexOf(photo))

  return (
    <div className="flex flex-col gap-2" data-testid="itp-three-shot">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        {complete ? (
          <span
            className="inline-flex items-center gap-1 font-medium text-status-positive-fg"
            data-testid="itp-three-shot-complete"
          >
            <CheckCircle2 className="size-4" aria-hidden="true" />
            Three-shot set on file
          </span>
        ) : (
          <span
            className="inline-flex items-center gap-1 font-medium text-status-critical-fg"
            data-testid="itp-three-shot-needed"
          >
            <Camera className="size-4" aria-hidden="true" />
            Three-shot set: {filled.size} of 3 — needed before Pass
          </span>
        )}
        {item.unverified_photo_count ? (
          <UnverifiedNote count={item.unverified_photo_count} />
        ) : null}
      </p>
      {queued.length ? <QueuedNote count={queued.length} /> : null}
      <ol className="grid grid-cols-1 gap-2 min-[420px]:grid-cols-3">
        {THREE_SHOT_SLOTS.map((slot, n) => (
          <ShotSlotTile
            key={slot.value}
            number={n + 1}
            slot={slot}
            photos={photos.filter((p) => p.shot_slot === slot.value)}
            uploads={upload.uploads.filter((u) => u.slot === slot.value)}
            queued={queuedSlot(slot.value)}
            canAdd={canAdd}
            onFiles={(files) => upload.addFiles(files, slot.value)}
            onRetry={upload.retry}
            onOpen={open}
          />
        ))}
      </ol>
      {extras.length || queuedSlot(null).length ? (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>Other photos</span>
          <ul className="contents">
            {queuedSlot(null).map((photo) => (
              <QueuedPhotoTile key={photo.id} photo={photo} variant="strip" />
            ))}
          </ul>
          {extras.map((photo) => (
            <Thumb key={photo.id} photo={photo} onOpen={open} small />
          ))}
        </div>
      ) : null}
      <PhotoViewerDialog
        photos={photos}
        index={viewing}
        onIndexChange={setViewing}
        canWrite={canAdd}
        onDeleted={onChanged}
        onVerified={onChanged}
      />
    </div>
  )
}

function ShotSlotTile({
  number,
  slot,
  photos,
  uploads,
  queued,
  canAdd,
  onFiles,
  onRetry,
  onOpen,
}: {
  number: number
  slot: (typeof THREE_SHOT_SLOTS)[number]
  photos: PhotoPublic[]
  uploads: ItpUpload["uploads"]
  queued: QueuedPhotoMeta[]
  canAdd: boolean
  onFiles: (files: FileList | null) => void
  onRetry: (id: string) => void
  onOpen: (photo: PhotoPublic) => void
}) {
  const picker = usePhotoPicker(onFiles)
  const has = photos.some(isVerified)
  return (
    <li
      className={cn(
        "flex flex-col gap-1.5 rounded-md border p-2",
        has
          ? "border-status-positive-fg/40 bg-status-positive-bg/40"
          : "border-dashed",
      )}
      data-testid="itp-shot-slot"
      data-slot={slot.value}
      data-filled={has ? "true" : "false"}
    >
      <p className="flex items-center gap-1.5 text-sm font-medium">
        <span className="inline-flex size-5 items-center justify-center rounded-full bg-vri-green text-xs text-vri-offwhite">
          {number}
        </span>
        {slot.label}
        {has ? (
          <CheckCircle2
            className="size-4 text-status-positive-fg"
            aria-label="On file"
          />
        ) : null}
      </p>
      <p className="text-xs leading-snug text-muted-foreground">{slot.hint}</p>
      {queued.length ? (
        <ul className="flex flex-wrap gap-1.5" aria-label="On this device">
          {queued.map((photo) => (
            <QueuedPhotoTile key={photo.id} photo={photo} variant="strip" />
          ))}
        </ul>
      ) : null}
      {photos.length || uploads.length ? (
        <div className="flex flex-wrap gap-1.5">
          {uploads.map((u) => (
            <span
              key={u.id}
              className="relative size-14 overflow-hidden rounded-md border"
              data-testid="itp-photo-upload"
            >
              <img
                src={u.previewUrl}
                alt="Uploading"
                className="size-full object-cover opacity-60"
              />
              {u.status === "error" ? (
                <button
                  type="button"
                  className="absolute inset-0 flex items-center justify-center bg-destructive/70 text-white"
                  onClick={() => onRetry(u.id)}
                  title={u.error}
                  aria-label={`Retry upload: ${u.error ?? "failed"}`}
                >
                  <RotateCcw className="size-4" />
                </button>
              ) : (
                <span className="absolute inset-x-0 bottom-0 h-1 bg-muted">
                  <span
                    className="block h-full bg-vri-green"
                    style={{ width: `${u.progress}%` }}
                  />
                </span>
              )}
            </span>
          ))}
          {photos.map((photo) => (
            <Thumb key={photo.id} photo={photo} onOpen={onOpen} />
          ))}
        </div>
      ) : null}
      {canAdd ? (
        <div className="mt-auto flex gap-1">
          {picker.inputs}
          <Button
            size="sm"
            variant={has ? "ghost" : "outline"}
            className="flex-1"
            onClick={picker.openCamera}
            aria-label={`Take ${slot.label} photo`}
            data-testid={`itp-shot-take-${slot.value}`}
          >
            <Camera />
            {has ? "Another" : "Take"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={picker.openLibrary}
            aria-label={`Upload ${slot.label} photo`}
            data-testid={`itp-shot-upload-${slot.value}`}
          >
            <ImagePlus />
          </Button>
        </div>
      ) : null}
    </li>
  )
}

function Thumb({
  photo,
  onOpen,
  small = false,
}: {
  photo: PhotoPublic
  onOpen: (photo: PhotoPublic) => void
  small?: boolean
}) {
  return (
    <button
      type="button"
      className={cn(
        "relative overflow-hidden rounded-md border hover:border-vri-gold",
        small ? "size-10" : "size-14",
      )}
      onClick={() => onOpen(photo)}
      data-testid="itp-photo"
      data-slot={photo.shot_slot ?? ""}
    >
      {photo.view_url ? (
        <img
          src={photo.view_url}
          alt={photo.filename ?? "Line photo"}
          className="size-full object-cover"
          loading="lazy"
        />
      ) : (
        <Camera className="m-auto size-5 text-muted-foreground" />
      )}
      <UnverifiedMark photo={photo} />
    </button>
  )
}
