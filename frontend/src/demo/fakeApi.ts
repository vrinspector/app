/*
 * Demo build only: an in-browser stand-in for the VR Inspector API.
 *
 * The generated client sends every request through an axios instance; the
 * demo gives it one whose adapter answers from an in-memory copy of the
 * sample data (seed.ts) instead of the network. It mirrors the real API's
 * routes, shapes and 404 object-hiding closely enough for every screen to
 * work. Changes last until the page is reloaded.
 */
import axios, {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios"

import type {
  DashboardPublic,
  DrawingPublic,
  EmailLogPublic,
  FindingPublic,
  InspectionAmendmentPublic,
  InspectionPublic,
  MemberPublic,
  PhotoPublic,
  PinPublic,
  ProjectPublic,
  ReportPublic,
} from "@/client"

import { derivedProjectCode, normaliseProjectCode } from "@/lib/itp"
import { nextRevisionLabel, normaliseRevisionLabel } from "@/lib/pinView"

import { DEMO_USER } from "./auth0-stub"
import { registerAiRoutes } from "./fakeAi"
import { registerGeneratorRoutes } from "./fakeGenerator"
import { registerItpRoutes } from "./fakeItp"
import {
  demoUploadUrl,
  forgetStoredFile,
  storedFile,
  storedFileUrl,
} from "./fakeS3"
import {
  ASSET_URLS,
  createSeed,
  type DemoDb,
  nextPublicId,
  SAMPLE_GENERATOR_PDF_URL,
  SAMPLE_PACK_URL,
  SAMPLE_REPORT_URL,
  SAMPLE_SHA256,
} from "./seed"

const db: DemoDb = createSeed()
const me = DEMO_USER.email

const nextId = (rows: { id: number }[]) =>
  rows.reduce((max, row) => Math.max(max, row.id), 0) + 1
const stamp = () => new Date().toISOString()

class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(detail)
  }
}
const notFound = (what: string): never => {
  throw new HttpError(404, `${what} not found`)
}

function fileUrl(s3Key: string): string | null {
  return storedFileUrl(s3Key) ?? ASSET_URLS[s3Key] ?? null
}

function find<T extends { id: number }>(rows: T[], id: number, what: string) {
  return rows.find((row) => row.id === id) ?? notFound(what)
}

function remove<T>(rows: T[], keep: (row: T) => boolean): void {
  const kept = rows.filter(keep)
  rows.splice(0, rows.length, ...kept)
}

type Body = Record<string, unknown>
type Query = URLSearchParams

function withPhotoUrl(photo: PhotoPublic): PhotoPublic {
  return { ...photo, view_url: fileUrl(photo.s3_key) }
}

function deleteInspection(id: number) {
  const findingIds = new Set(
    db.findings.filter((f) => f.inspection_id === id).map((f) => f.id),
  )
  remove(db.findings, (f) => f.inspection_id !== id)
  remove(db.photos, (p) => p.inspection_id !== id)
  remove(db.reports, (r) => r.inspection_id !== id)
  for (const pin of db.pins) {
    if (pin.finding_id !== null && findingIds.has(pin.finding_id)) {
      pin.finding_id = null
    }
  }
  remove(db.inspections, (i) => i.id !== id)
}

// Increment 25 (owner decision C): closed means closed, as the API's
// `app/api/records.py`. Reopenings are kept with the signed version.
const amendments: InspectionAmendmentPublic[] = []
const SIGNED_OFF =
  "This inspection is signed off. Reopen it with a reason before changing it"

function ensureOpen(inspectionId: number | null | undefined) {
  const inspection = db.inspections.find((i) => i.id === inspectionId)
  if (inspection?.inspection_status === "closed") {
    throw new HttpError(409, SIGNED_OFF)
  }
}

function findingInspection(findingId: number | null | undefined) {
  return db.findings.find((f) => f.id === findingId)?.inspection_id
}

function ensurePinOpen(findingId: number | null | undefined) {
  const inspectionId = findingInspection(findingId)
  if (
    db.inspections.find((i) => i.id === inspectionId)?.inspection_status ===
    "closed"
  ) {
    throw new HttpError(
      409,
      "This pin marks a finding of a signed-off inspection. Reopen the inspection with a reason before changing it",
    )
  }
}

function plural(count: number, one: string, many: string) {
  return `${count} ${count === 1 ? one : many}`
}

function dashboard(): DashboardPublic {
  const openFindings = db.findings.filter((f) => f.status !== "resolved")
  const projects = db.projects.map((project) => {
    const inspections = db.inspections.filter(
      (i) => i.project_id === project.id,
    )
    const ids = new Set(inspections.map((i) => i.id))
    const open = openFindings.filter((f) => ids.has(f.inspection_id))
    const dates = inspections.map((i) => i.created_at).sort()
    const last = dates[dates.length - 1]
    return {
      id: project.id,
      name: project.name,
      client: project.client,
      status: project.status,
      inspection_count: inspections.length,
      open_finding_count: open.length,
      high_finding_count: open.filter((f) => f.priority === "high").length,
      photo_count: db.photos.filter(
        (p) => p.inspection_id !== null && ids.has(p.inspection_id),
      ).length,
      last_inspected: last ? last.slice(0, 10) : "Never",
    }
  })
  const recent = [...db.inspections]
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, 6)
    .map((i) => ({
      id: i.id,
      project_id: i.project_id,
      project_name:
        db.projects.find((p) => p.id === i.project_id)?.name ?? "Project",
      title: i.title,
      inspector: i.inspector,
      created_at: i.created_at,
      finding_count: db.findings.filter((f) => f.inspection_id === i.id).length,
    }))
  return {
    summary: {
      total_projects: db.projects.length,
      total_inspections: db.inspections.length,
      open_findings: openFindings.length,
      high_priority_findings: openFindings.filter((f) => f.priority === "high")
        .length,
      total_photos: db.photos.length,
    },
    projects,
    recent_inspections: recent,
  }
}

type Handler = (args: { params: string[]; query: Query; body: Body }) => unknown

const routes: Array<[string, RegExp, Handler]> = []
const on = (method: string, pattern: string, handler: Handler) => {
  const regex = new RegExp(
    `^/api/v1${pattern
      // {token} (the signing link, increment 14) is text; every other
      // parameter is an integer id.
      .replace(/\{token\}/g, "([A-Za-z0-9_-]+)")
      // {public_id} (the public generator's draft, increment 17) is a UUID.
      .replace(/\{public_id\}/g, "([0-9a-fA-F-]{36})")
      .replace(/\{[a-z_]+\}/g, "(\\d+)")}/?$`,
  )
  for (const m of method.split("|")) routes.push([m, regex, handler])
}
const num = (value: string) => Number.parseInt(value, 10)

// --- Users / utils ---------------------------------------------------------
on("GET", "/users/me", () => ({
  sub: DEMO_USER.sub,
  email: DEMO_USER.email,
  email_verified: true,
  name: DEMO_USER.name,
  picture: null,
  permissions: [],
}))
on("GET", "/utils/health-check", () => true)
on("GET", "/dashboard", () => dashboard())
// Weather badge (increment 10.5): a fixed, plausible reading for the demo.
on("GET", "/weather", ({ query }) => ({
  description: "Partly cloudy",
  temp_f: 61,
  humidity: 58,
  wind_mph: 7,
  weather_code: 2,
  location: query.get("location") ?? "Sample County, NC",
  observed_at: stamp(),
}))

// --- Projects & members ----------------------------------------------------
on("GET", "/projects", () => db.projects)
/** Increment 13.8: the code ITP numbers use, as the API works it out. */
function projectCode(raw: unknown): string | null {
  const { code, error } = normaliseProjectCode(
    typeof raw === "string" ? raw : "",
  )
  if (error) throw new HttpError(422, `Project code: ${error}`)
  return code
}
function refreshItpCode(project: ProjectPublic) {
  ;(project as { itp_code: string }).itp_code =
    project.code ?? derivedProjectCode(project.name, project.id)
}
on("POST", "/projects", ({ body }) => {
  const project: ProjectPublic = {
    id: nextId(db.projects),
    public_id: nextPublicId(),
    name: String(body.name ?? "Untitled project"),
    client: (body.client as string) ?? null,
    location: (body.location as string) ?? null,
    status: (body.status as string) ?? "active",
    created_by: me,
    created_at: stamp(),
    updated_at: stamp(),
    code: projectCode(body.code),
    itp_code: "",
  }
  refreshItpCode(project)
  db.projects.push(project)
  db.members.push({
    id: nextId(db.members),
    public_id: nextPublicId(),
    project_id: project.id,
    email: me,
    user_email: me,
    user_sub: DEMO_USER.sub,
    role: "owner",
    invited_by: null,
    created_at: stamp(),
  })
  return project
})
on("GET", "/projects/{project_id}", ({ params }) =>
  find(db.projects, num(params[0]), "Project"),
)
on("PUT|PATCH", "/projects/{project_id}", ({ params, body }) => {
  const project = find(db.projects, num(params[0]), "Project")
  const { code, itp_code: _, ...rest } = body
  Object.assign(project, rest, { updated_at: stamp() })
  if ("code" in body) project.code = projectCode(code)
  refreshItpCode(project)
  return project
})
on("DELETE", "/projects/{project_id}", ({ params }) => {
  const id = num(params[0])
  find(db.projects, id, "Project")
  const mine = db.inspections.filter((i) => i.project_id === id)
  const signedOff = mine.filter((i) => i.inspection_status === "closed").length
  const amended = mine.filter((i) =>
    amendments.some((a) => a.inspection_id === i.id),
  ).length
  const signatures = itpRoutes.projectSignatureCount(id)
  const parts = [
    signedOff
      ? plural(signedOff, "signed-off inspection", "signed-off inspections")
      : "",
    amended
      ? plural(
          amended,
          "inspection with sign-off history",
          "inspections with sign-off history",
        )
      : "",
    signatures ? plural(signatures, "ITP signature", "ITP signatures") : "",
  ].filter(Boolean)
  if (parts.length) {
    throw new HttpError(
      409,
      `This project holds ${parts.join(", ")}, and signed records are never deleted. Archive it instead.`,
    )
  }
  for (const i of db.inspections.filter((x) => x.project_id === id)) {
    deleteInspection(i.id)
  }
  const drawingIds = new Set(
    db.drawings.filter((d) => d.project_id === id).map((d) => d.id),
  )
  remove(db.pins, (p) => !drawingIds.has(p.drawing_id))
  remove(db.drawings, (d) => d.project_id !== id)
  remove(db.members, (m) => m.project_id !== id)
  remove(db.projects, (p) => p.id !== id)
  return null
})
on("GET", "/projects/{project_id}/members", ({ params }) => {
  const id = num(params[0])
  find(db.projects, id, "Project")
  return db.members.filter((m) => m.project_id === id)
})
on("POST", "/projects/{project_id}/members", ({ params, body }) => {
  const id = num(params[0])
  find(db.projects, id, "Project")
  const email = String(body.email ?? "")
    .trim()
    .toLowerCase()
  if (db.members.some((m) => m.project_id === id && m.email === email)) {
    throw new HttpError(409, "That person is already a member of this project")
  }
  const created: MemberPublic = {
    id: nextId(db.members),
    public_id: nextPublicId(),
    project_id: id,
    email,
    user_email: email,
    user_sub: null,
    role: (body.role as string) ?? "inspector",
    invited_by: me,
    created_at: stamp(),
  }
  db.members.push(created)
  logInvite(id, created)
  return created
})
// Increment 13.5: the demo never sends mail; it records what would be sent.
function logInvite(projectId: number, member: MemberPublic): EmailLogPublic {
  const project = db.projects.find((p) => p.id === projectId)
  const row: EmailLogPublic = {
    id: nextId(db.emails),
    public_id: nextPublicId(),
    project_id: projectId,
    email_type: "member_invite",
    related_id: member.id,
    recipient: member.user_email,
    subject: `You've been added to ${project?.name ?? "a project"} on VR Inspector`,
    status: "sent",
    error: null,
    triggered_by: me,
    created_at: stamp(),
    sent_at: stamp(),
  }
  db.emails.unshift(row)
  return row
}
on("GET", "/projects/{project_id}/emails", ({ params, query }) => {
  const id = num(params[0])
  find(db.projects, id, "Project")
  const type = query.get("email_type")
  return db.emails.filter(
    (e) => e.project_id === id && (!type || e.email_type === type),
  )
})
on(
  "POST",
  "/projects/{project_id}/members/{member_id}/invite-email",
  ({ params }) => {
    const id = num(params[0])
    const member = find(db.members, num(params[1]), "Member")
    if (member.project_id !== id) notFound("Member")
    if (member.role === "owner") {
      throw new HttpError(400, "Project owners are not sent invites")
    }
    const last = db.emails.find((e) => e.related_id === member.id)
    if (last && Date.now() - Date.parse(last.created_at) < 60_000) {
      throw new HttpError(
        429,
        "An invite was just sent to this member. Try again in a minute.",
      )
    }
    return logInvite(id, member)
  },
)
on("DELETE", "/projects/{project_id}/members/{member_id}", ({ params }) => {
  find(db.members, num(params[1]), "Member")
  remove(db.members, (m) => m.id !== num(params[1]))
  return null
})

// --- Inspections -----------------------------------------------------------
on("GET", "/inspections", ({ query }) => {
  const projectId = num(query.get("project_id") ?? "0")
  find(db.projects, projectId, "Project")
  return db.inspections
    .filter((i) => i.project_id === projectId)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
})
on("POST", "/inspections", ({ body }) => {
  const projectId = Number(body.project_id)
  find(db.projects, projectId, "Project")
  const type = (body.inspection_type as string) ?? "general"
  const created: InspectionPublic = {
    id: nextId(db.inspections),
    public_id: nextPublicId(),
    project_id: projectId,
    title: String(body.title ?? "Inspection"),
    inspection_type: type,
    type,
    inspector: (body.inspector as string) ?? DEMO_USER.name,
    notes: (body.notes as string) ?? null,
    status: "open",
    inspection_status: "open",
    signed_off_by: null,
    signed_off_at: null,
    created_at: stamp(),
    updated_at: stamp(),
  }
  db.inspections.push(created)
  return created
})
on("GET", "/inspections/{inspection_id}", ({ params }) =>
  find(db.inspections, num(params[0]), "Inspection"),
)
on("PUT|PATCH", "/inspections/{inspection_id}", ({ params, body }) => {
  const inspection = find(db.inspections, num(params[0]), "Inspection")
  ensureOpen(inspection.id)
  Object.assign(inspection, body, { updated_at: stamp() })
  if (body.inspection_type) inspection.type = String(body.inspection_type)
  return inspection
})
on("DELETE", "/inspections/{inspection_id}", ({ params }) => {
  const inspection = find(db.inspections, num(params[0]), "Inspection")
  const history = amendments.some((a) => a.inspection_id === inspection.id)
  if (inspection.inspection_status === "closed" || history) {
    throw new HttpError(
      409,
      `This inspection holds ${
        inspection.inspection_status === "closed"
          ? "1 signed-off inspection"
          : "1 inspection with sign-off history"
      }, and signed records are never deleted. Its findings and photos stay on record.`,
    )
  }
  deleteInspection(num(params[0]))
  return null
})
on("PATCH|POST|PUT", "/inspections/{inspection_id}/signoff", ({ params }) => {
  const inspection = find(db.inspections, num(params[0]), "Inspection")
  if (inspection.inspection_status === "closed") {
    throw new HttpError(409, "This inspection is already signed off")
  }
  Object.assign(inspection, {
    inspection_status: "closed",
    signed_off_by: me,
    signed_off_at: stamp(),
    updated_at: stamp(),
  })
  return inspection
})
on("GET", "/inspections/{inspection_id}/amendments", ({ params }) => {
  const inspection = find(db.inspections, num(params[0]), "Inspection")
  return amendments.filter((a) => a.inspection_id === inspection.id)
})
on(
  "PATCH|POST|PUT",
  "/inspections/{inspection_id}/reopen",
  ({ params, body }) => {
    const inspection = find(db.inspections, num(params[0]), "Inspection")
    const reason = String(body.reason ?? "").trim()
    if (!reason)
      throw new HttpError(422, "Say why the inspection is being reopened")
    if (inspection.inspection_status !== "closed") {
      throw new HttpError(409, "This inspection is not signed off")
    }
    const findings = db.findings.filter(
      (f) => f.inspection_id === inspection.id,
    )
    const photos = db.photos.filter((p) => p.inspection_id === inspection.id)
    amendments.push({
      id: nextId(amendments),
      public_id: nextPublicId(),
      inspection_id: inspection.id,
      signed_off_by: inspection.signed_off_by,
      signed_off_at: inspection.signed_off_at,
      reason,
      reopened_by: me,
      reopened_at: stamp(),
      signed_version: {
        inspection: { ...inspection },
        findings: findings.map((f) => ({ ...f })),
        photos: photos.map((p) => ({ id: p.id, sha256: p.sha256 })),
      },
      digest: "0".repeat(64),
    })
    Object.assign(inspection, {
      inspection_status: "open",
      signed_off_by: null,
      signed_off_at: null,
      updated_at: stamp(),
    })
    return inspection
  },
)

// --- Findings --------------------------------------------------------------
on("GET", "/findings", ({ query }) => {
  const inspectionId = num(query.get("inspection_id") ?? "0")
  find(db.inspections, inspectionId, "Inspection")
  return db.findings
    .filter((f) => f.inspection_id === inspectionId)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
})
on("POST", "/findings", ({ body }) => {
  const inspectionId = Number(body.inspection_id)
  find(db.inspections, inspectionId, "Inspection")
  ensureOpen(inspectionId)
  const suggestionId =
    body.ai_suggestion_id !== undefined && body.ai_suggestion_id !== null
      ? Number(body.ai_suggestion_id)
      : null
  const created: FindingPublic = {
    id: nextId(db.findings),
    public_id: nextPublicId(),
    inspection_id: inspectionId,
    title: String(body.title ?? "Finding"),
    description: (body.description as string) ?? null,
    priority: (body.priority as string) ?? "medium",
    location_ref: (body.location_ref as string) ?? null,
    status: (body.status as string) ?? "open",
    resolved_by: null,
    resolved_at: null,
    resolution_notes: null,
    discipline: (body.discipline as string | null) ?? null,
    ai_suggestion_id: suggestionId,
    created_at: stamp(),
    updated_at: stamp(),
  }
  // Increment 15: saving from an AI draft is the confirmation.
  if (suggestionId !== null) {
    aiRoutes.confirm(
      suggestionId,
      aiRoutes.findingDiffers(suggestionId, body),
      created.id,
    )
  }
  db.findings.push(created)
  return created
})
on("GET", "/findings/{finding_id}", ({ params }) =>
  find(db.findings, num(params[0]), "Finding"),
)
on("PUT|PATCH", "/findings/{finding_id}", ({ params, body }) => {
  const f = find(db.findings, num(params[0]), "Finding")
  ensureOpen(f.inspection_id)
  Object.assign(f, body, { updated_at: stamp() })
  return f
})
on("DELETE", "/findings/{finding_id}", ({ params }) => {
  const id = num(params[0])
  ensureOpen(find(db.findings, id, "Finding").inspection_id)
  remove(db.findings, (f) => f.id !== id)
  for (const pin of db.pins) if (pin.finding_id === id) pin.finding_id = null
  for (const photo of db.photos) {
    if (photo.finding_id === id) photo.finding_id = null
  }
  return null
})
on("PATCH|POST|PUT", "/findings/{finding_id}/status", ({ params, body }) => {
  const f = find(db.findings, num(params[0]), "Finding")
  ensureOpen(f.inspection_id)
  const status = String(body.status ?? "open")
  Object.assign(f, { status, updated_at: stamp() })
  if (status !== "resolved") {
    Object.assign(f, {
      resolved_by: null,
      resolved_at: null,
      resolution_notes: null,
    })
  }
  return f
})
on("PATCH|POST|PUT", "/findings/{finding_id}/resolve", ({ params, body }) => {
  const f = find(db.findings, num(params[0]), "Finding")
  ensureOpen(f.inspection_id)
  Object.assign(f, {
    status: "resolved",
    resolved_by: me,
    resolved_at: stamp(),
    resolution_notes: (body.resolution_notes as string) ?? null,
    updated_at: stamp(),
  })
  return f
})

// --- Photos ----------------------------------------------------------------
// Increment 13.6: a photo is filed under exactly one of an inspection or an
// ITP line; the line's rules (hold points, signed, closed ITP) live in fakeItp.
function photoParent(source: {
  inspection_id?: unknown
  itp_item_id?: unknown
}): { itpItemId: number } | null {
  const hasInspection =
    source.inspection_id !== undefined && source.inspection_id !== null
  const hasItem =
    source.itp_item_id !== undefined && source.itp_item_id !== null
  if (hasInspection === hasItem) {
    throw new HttpError(422, "Give exactly one of inspection_id or itp_item_id")
  }
  return hasItem ? { itpItemId: Number(source.itp_item_id) } : null
}

/** Increment 23: the API's check of an uploaded file, as far as a demo can. */
function checkUpload(s3Key: string) {
  const file = storedFile(s3Key)
  if (!file) {
    throw new HttpError(
      409,
      "The photo file is not in storage; upload it again",
    )
  }
  if (!file.size) {
    throw new HttpError(422, "The photo file is empty; take or upload it again")
  }
  return {
    verified_at: stamp(),
    verification_error: null,
    sha256: file.sha256 || null,
    file_size: file.size,
  }
}

on("POST", "/photos/presign", ({ body }) => {
  const line = photoParent(body)
  if (line) {
    itpRoutes.checkEvidence(line.itpItemId)
    const name = String(body.filename ?? "photo.jpg").replace(/[^\w.-]/g, "_")
    const key = `photos/itp-items/${line.itpItemId}/${Date.now()}-${name}`
    return { upload_url: demoUploadUrl(key), s3_key: key }
  }
  const inspectionId = Number(body.inspection_id)
  find(db.inspections, inspectionId, "Inspection")
  ensureOpen(inspectionId)
  const name = String(body.filename ?? "photo.jpg").replace(/[^\w.-]/g, "_")
  const key = `photos/inspections/${inspectionId}/${Date.now()}-${name}`
  return { upload_url: demoUploadUrl(key), s3_key: key }
})
on("GET", "/photos", ({ query }) => {
  const line = photoParent({
    inspection_id: query.get("inspection_id"),
    itp_item_id: query.get("itp_item_id"),
  })
  if (line) {
    itpRoutes.checkEvidence(line.itpItemId, { read: true })
    return db.photos
      .filter((p) => p.itp_item_id === line.itpItemId)
      .sort((a, b) => b.created_at.localeCompare(a.created_at))
      .map(withPhotoUrl)
  }
  const inspectionId = num(query.get("inspection_id") ?? "0")
  find(db.inspections, inspectionId, "Inspection")
  const findingId = query.get("finding_id")
  return db.photos
    .filter((p) => p.inspection_id === inspectionId)
    .filter((p) => findingId === null || p.finding_id === num(findingId))
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .map(withPhotoUrl)
})
on("POST", "/photos", ({ body }) => {
  const line = photoParent(body)
  if (line) {
    itpRoutes.checkEvidence(line.itpItemId)
    const s3Key = String(body.s3_key)
    if (!s3Key.startsWith(`photos/itp-items/${line.itpItemId}/`)) {
      notFound("Photo")
    }
    const slot = (body.shot_slot as string | null | undefined) ?? null
    if (slot !== null) itpRoutes.checkShotSlot(line.itpItemId, slot)
    const checked = checkUpload(s3Key)
    const same = db.photos.find(
      (p) =>
        p.itp_item_id === line.itpItemId &&
        checked.sha256 !== null &&
        p.sha256 === checked.sha256,
    )
    if (same && (same.shot_slot ?? null) === slot) return withPhotoUrl(same)
    if (same) {
      throw new HttpError(
        409,
        "The same picture is already on this line; each photo must be its own picture",
      )
    }
    const created: PhotoPublic = {
      id: nextId(db.photos),
      public_id: nextPublicId(),
      inspection_id: null,
      itp_item_id: line.itpItemId,
      finding_id: null,
      s3_key: s3Key,
      filename: (body.filename as string) ?? null,
      content_type: (body.content_type as string) ?? "image/jpeg",
      uploaded_by: me,
      created_at: stamp(),
      shot_slot: slot,
      captured_at: (body.captured_at as string | null | undefined) ?? null,
      ...checked,
      view_url: fileUrl(s3Key),
    }
    db.photos.push(created)
    return created
  }
  const inspectionId = Number(body.inspection_id)
  find(db.inspections, inspectionId, "Inspection")
  ensureOpen(inspectionId)
  if (body.shot_slot) {
    throw new HttpError(
      422,
      "Only a line that asks for the three-shot set takes a shot slot",
    )
  }
  // Increment 11a: a photo may be filed under a finding of the same inspection.
  let findingId: number | null = null
  if (body.finding_id !== undefined && body.finding_id !== null) {
    const finding = db.findings.find((f) => f.id === Number(body.finding_id))
    if (!finding || finding.inspection_id !== inspectionId) {
      notFound("Finding")
    }
    findingId = Number(body.finding_id)
  }
  const s3Key = String(body.s3_key)
  const created: PhotoPublic = {
    id: nextId(db.photos),
    public_id: nextPublicId(),
    inspection_id: inspectionId,
    finding_id: findingId,
    s3_key: s3Key,
    filename: (body.filename as string) ?? null,
    content_type: (body.content_type as string) ?? "image/jpeg",
    uploaded_by: me,
    created_at: stamp(),
    captured_at: (body.captured_at as string | null | undefined) ?? null,
    ...checkUpload(s3Key),
    view_url: fileUrl(s3Key),
  }
  db.photos.push(created)
  return created
})
// Increment 15 (Block 10A): file a photo, by hand or confirming an AI draft.
on("PUT", "/photos/{photo_id}/tags", ({ params, body }) => {
  const photo = find(db.photos, num(params[0]), "Photo")
  ensureOpen(photo.inspection_id)
  if (photo.inspection_id === null) {
    throw new HttpError(422, "Only inspection photos are filed this way")
  }
  const tags = [...new Set((body.defect_tags as string[] | undefined) ?? [])]
  const values = { ...body, defect_tags: tags }
  if (body.ai_suggestion_id) {
    const id = Number(body.ai_suggestion_id)
    aiRoutes.confirm(id, aiRoutes.tagsDiffer(id, values))
    photo.ai_suggestion_id = id
  }
  const cleared = !body.category && tags.length === 0 && !body.severity
  photo.category = (body.category as string | null) ?? null
  photo.defect_tags = tags.length ? tags : null
  photo.severity = (body.severity as string | null) ?? null
  photo.tags_confirmed_by = cleared ? null : me
  photo.tags_confirmed_at = cleared ? null : stamp()
  if (cleared) photo.ai_suggestion_id = null
  return withPhotoUrl(photo)
})
// Increment 23: check a photo from before files were checked.
on("POST", "/photos/{photo_id}/verify", ({ params }) => {
  const photo = find(db.photos, num(params[0]), "Photo")
  photo.verified_at ??= stamp()
  photo.sha256 ??= SAMPLE_SHA256
  return withPhotoUrl(photo)
})
on("GET", "/photos/{photo_id}", ({ params }) =>
  withPhotoUrl(find(db.photos, num(params[0]), "Photo")),
)
on("DELETE", "/photos/{photo_id}", ({ params }) => {
  const photo = find(db.photos, num(params[0]), "Photo")
  ensureOpen(photo.inspection_id)
  if (photo.itp_item_id) itpRoutes.checkEvidenceDelete(photo)
  forgetStoredFile(photo.s3_key)
  remove(db.photos, (p) => p.id !== photo.id)
  return null
})

// --- Drawings & pins -------------------------------------------------------
// Increment 14.5: revisions. Each revision is its own row grouped by
// `series_id`; the derived fields (count, pins to check) are computed here
// as the API computes them.
const seriesOf = (d: DrawingPublic) => d.series_id ?? d.id
function drawingOut(d: DrawingPublic): DrawingPublic {
  return {
    ...d,
    series_id: seriesOf(d),
    is_current: !d.superseded_at,
    revision_count: db.drawings.filter((x) => seriesOf(x) === seriesOf(d))
      .length,
    pins_to_check: db.pins.filter(
      (p) => p.drawing_id === d.id && p.position_check,
    ).length,
  }
}
function pinOut(pin: PinPublic): PinPublic {
  const source = pin.carried_from_pin_id
    ? db.pins.find((p) => p.id === pin.carried_from_pin_id)
    : undefined
  const from = source
    ? db.drawings.find((d) => d.id === source.drawing_id)
    : undefined
  return { ...pin, carried_from_revision: from?.revision ?? null }
}
function currentOnly(d: DrawingPublic): void {
  if (d.superseded_at) {
    throw new HttpError(
      409,
      "This is an old revision of the drawing; it is kept read-only. Open the current revision to make changes.",
    )
  }
}
on("POST", "/drawings/presign", ({ body }) => {
  const projectId = Number(body.project_id)
  find(db.projects, projectId, "Project")
  const name = String(body.filename ?? "drawing.pdf").replace(/[^\w.-]/g, "_")
  const key = `drawings/projects/${projectId}/${Date.now()}-${name}`
  return { upload_url: demoUploadUrl(key), s3_key: key }
})
on("GET", "/drawings", ({ query }) => {
  const projectId = num(query.get("project_id") ?? "0")
  find(db.projects, projectId, "Project")
  const discipline = query.get("discipline")
  const all = query.get("include_superseded") === "true"
  return db.drawings
    .filter(
      (d) =>
        d.project_id === projectId &&
        (!discipline || d.discipline === discipline) &&
        (all || !d.superseded_at),
    )
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .map(drawingOut)
})
on("POST", "/drawings", ({ body }) => {
  const projectId = Number(body.project_id)
  find(db.projects, projectId, "Project")
  const id = nextId(db.drawings)
  const created: DrawingPublic = {
    id,
    public_id: nextPublicId(),
    project_id: projectId,
    title: String(body.title ?? body.filename ?? "Drawing"),
    drawing_number: (body.drawing_number as string) ?? null,
    discipline: (body.discipline as string) ?? "general",
    filename: String(body.filename ?? "drawing"),
    s3_key: String(body.s3_key),
    file_type: (body.file_type as string) ?? "pdf",
    file_size: (body.file_size as number) ?? null,
    view_url: null,
    thumbnail_url: null,
    page_width_pts: null,
    page_height_pts: null,
    uploaded_by: me,
    created_at: stamp(),
    updated_at: stamp(),
    series_id: id,
    revision: normaliseRevisionLabel(body.revision),
    superseded_at: null,
    is_current: true,
  }
  db.drawings.push(created)
  return drawingOut(created)
})
on("GET", "/drawings/{drawing_id}", ({ params }) =>
  drawingOut(find(db.drawings, num(params[0]), "Drawing")),
)
on("GET", "/drawings/{drawing_id}/revisions", ({ params }) => {
  const d = find(db.drawings, num(params[0]), "Drawing")
  return db.drawings
    .filter((x) => seriesOf(x) === seriesOf(d))
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id - a.id)
    .map(drawingOut)
})
on("POST", "/drawings/{drawing_id}/revisions", ({ params, body }) => {
  const old = find(db.drawings, num(params[0]), "Drawing")
  currentOnly(old)
  const series = db.drawings.filter((x) => seriesOf(x) === seriesOf(old))
  if (!old.revision && series.every((x) => !x.revision)) old.revision = "A"
  const label =
    normaliseRevisionLabel(body.revision) ?? nextRevisionLabel(old.revision)
  if (series.some((x) => x.revision === label)) {
    throw new HttpError(
      409,
      `Revision ${label} already exists for this drawing`,
    )
  }
  const now = stamp()
  old.superseded_at = now
  old.series_id = seriesOf(old)
  const id = nextId(db.drawings)
  const revised: DrawingPublic = {
    ...old,
    id,
    public_id: nextPublicId(),
    title: (body.title as string) || old.title,
    filename: String(body.filename ?? "drawing"),
    s3_key: String(body.s3_key),
    file_type: (body.file_type as string) ?? old.file_type,
    file_size: (body.file_size as number) ?? null,
    page_width_pts: null,
    page_height_pts: null,
    uploaded_by: me,
    created_at: now,
    updated_at: now,
    revision: label,
    superseded_at: null,
    is_current: true,
  }
  db.drawings.push(revised)
  for (const pin of db.pins.filter((p) => p.drawing_id === old.id)) {
    db.pins.push({
      ...pin,
      id: nextId(db.pins),
      public_id: nextPublicId(),
      drawing_id: id,
      created_at: now,
      carried_from_pin_id: pin.id,
      position_check: true,
      position_confirmed_by: null,
      position_confirmed_at: null,
    })
  }
  return drawingOut(revised)
})
on("PUT|PATCH", "/drawings/{drawing_id}", ({ params, body }) => {
  const d = find(db.drawings, num(params[0]), "Drawing")
  currentOnly(d)
  for (const [key, value] of Object.entries(body)) {
    if (value !== null && value !== undefined) {
      ;(d as Record<string, unknown>)[key] = value
    }
  }
  d.updated_at = stamp()
  return drawingOut(d)
})
on("DELETE", "/drawings/{drawing_id}", ({ params, query }) => {
  const d = find(db.drawings, num(params[0]), "Drawing")
  currentOnly(d)
  const series = db.drawings
    .filter((x) => seriesOf(x) === seriesOf(d))
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id - a.id)
  const revisionOnly = query.get("revision_only") === "true"
  const doomed = new Set(revisionOnly ? [d.id] : series.map((x) => x.id))
  const signedPins = db.pins.filter(
    (p) =>
      doomed.has(p.drawing_id) &&
      db.inspections.find((i) => i.id === findingInspection(p.finding_id))
        ?.inspection_status === "closed",
  ).length
  if (signedPins) {
    throw new HttpError(
      409,
      `This ${revisionOnly ? "drawing revision" : "drawing"} holds ${plural(signedPins, "pin on a signed record", "pins on signed records")}, and signed records are never deleted. Upload a new revision instead; earlier revisions stay on record.`,
    )
  }
  for (const row of series) if (doomed.has(row.id)) forgetStoredFile(row.s3_key)
  remove(db.pins, (p) => !doomed.has(p.drawing_id))
  remove(db.drawings, (x) => !doomed.has(x.id))
  if (revisionOnly) {
    const previous = series.find((x) => x.id !== d.id)
    if (previous) {
      previous.superseded_at = null
    }
  }
  return null
})
on("PATCH|PUT", "/drawings/{drawing_id}/dimensions", ({ params, body }) => {
  const d = find(db.drawings, num(params[0]), "Drawing")
  d.page_width_pts = Number(body.page_width_pts)
  d.page_height_pts = Number(body.page_height_pts)
  return {
    id: d.id,
    page_width_pts: d.page_width_pts,
    page_height_pts: d.page_height_pts,
  }
})
on("GET", "/drawings/{drawing_id}/view-url", ({ params }) => {
  const d = find(db.drawings, num(params[0]), "Drawing")
  return { view_url: fileUrl(d.s3_key) ?? notFound("Drawing") }
})
on("GET", "/drawings/{drawing_id}/pins", ({ params }) => {
  const id = num(params[0])
  find(db.drawings, id, "Drawing")
  return db.pins.filter((p) => p.drawing_id === id).map(pinOut)
})
on("POST", "/drawings/{drawing_id}/pins", ({ params, body }) => {
  const drawingId = num(params[0])
  currentOnly(find(db.drawings, drawingId, "Drawing"))
  const created: PinPublic = {
    id: nextId(db.pins),
    public_id: nextPublicId(),
    drawing_id: drawingId,
    finding_id: (body.finding_id as number) ?? null,
    tag_number: (body.tag_number as string) ?? null,
    label: (body.label as string) ?? null,
    x_pct: Number(body.x_pct),
    y_pct: Number(body.y_pct),
    status: (body.status as string) ?? "not_started",
    notes: (body.notes as string) ?? null,
    discipline_data: null,
    page_number: Number(body.page_number ?? 1),
    created_by: me,
    created_at: stamp(),
    itp_item_id: (body.itp_item_id as number) ?? null,
    carried_from_pin_id: null,
    position_check: false,
    position_confirmed_by: null,
    position_confirmed_at: null,
  }
  itpRoutes.checkPinItem(drawingId, created.itp_item_id)
  db.pins.push(created)
  return pinOut(created)
})
on("GET", "/pins/{pin_id}", ({ params }) =>
  pinOut(find(db.pins, num(params[0]), "Pin")),
)
on("PUT|PATCH", "/pins/{pin_id}", ({ params, body }) => {
  const pin = find(db.pins, num(params[0]), "Pin")
  ensurePinOpen(pin.finding_id)
  currentOnly(find(db.drawings, pin.drawing_id, "Drawing"))
  itpRoutes.checkPinItem(pin.drawing_id, body.itp_item_id)
  const { position_confirmed: confirmed, ...changes } = body
  const moved = ["x_pct", "y_pct", "page_number"].some(
    (key) => changes[key] !== undefined && changes[key] !== null,
  )
  if ((moved || confirmed) && pin.position_check) {
    pin.position_check = false
    pin.position_confirmed_by = me
    pin.position_confirmed_at = stamp()
  }
  for (const [key, value] of Object.entries(changes)) {
    if (value !== undefined) (pin as Record<string, unknown>)[key] = value
  }
  return pinOut(pin)
})
on("DELETE", "/pins/{pin_id}", ({ params }) => {
  const pin = find(db.pins, num(params[0]), "Pin")
  ensurePinOpen(pin.finding_id)
  currentOnly(find(db.drawings, pin.drawing_id, "Drawing"))
  remove(db.pins, (p) => p.id !== num(params[0]))
  return null
})

// --- Reports ---------------------------------------------------------------
on("GET", "/reports", ({ query }) => {
  const inspectionId = num(query.get("inspection_id") ?? "0")
  find(db.inspections, inspectionId, "Inspection")
  return db.reports
    .filter((r) => r.inspection_id === inspectionId)
    .sort((a, b) => b.version - a.version)
})
on("POST", "/reports/generate", ({ body }) => {
  const inspectionId = Number(body.inspection_id)
  const inspection = find(db.inspections, inspectionId, "Inspection")
  // Increment 16 (Block 10C): optional summary, maybe confirmed from a draft.
  const summary =
    String(body.summary ?? "")
      .replace(/\r/g, "")
      .split("\n")
      .map((p) => p.replace(/\s+/g, " ").trim())
      .filter(Boolean)
      .join("\n\n") || null
  const aiSuggestionId =
    body.ai_suggestion_id == null ? null : Number(body.ai_suggestion_id)
  if (aiSuggestionId !== null) {
    if (!summary)
      throw new HttpError(422, "An AI draft needs the summary text with it")
    aiRoutes.confirmReport(aiSuggestionId, inspectionId, summary)
  }
  const version =
    db.reports
      .filter((r) => r.inspection_id === inspectionId)
      .reduce((max, r) => Math.max(max, r.version), 0) + 1
  const slug = inspection.title.replace(/[^\w]+/g, "-").replace(/^-|-$/g, "")
  const created: ReportPublic = {
    id: nextId(db.reports),
    public_id: nextPublicId(),
    inspection_id: inspectionId,
    version,
    s3_key: `reports/demo/inspection-${inspectionId}-v${version}.pdf`,
    filename: `${slug}-v${version}.pdf`,
    file_size: 171843,
    finding_count: db.findings.filter((f) => f.inspection_id === inspectionId)
      .length,
    photo_count: db.photos.filter((p) => p.inspection_id === inspectionId)
      .length,
    generated_by: me,
    created_at: stamp(),
    summary,
    ai_suggestion_id: aiSuggestionId,
    download_url: SAMPLE_REPORT_URL,
  }
  db.reports.push(created)
  return created
})
on("GET", "/reports/{report_id}", ({ params }) =>
  find(db.reports, num(params[0]), "Report"),
)
on("DELETE", "/reports/{report_id}", ({ params }) => {
  find(db.reports, num(params[0]), "Report")
  remove(db.reports, (r) => r.id !== num(params[0]))
  return null
})

// --- AI capture assistance (increment 15) ------------------------------------
const aiRoutes = registerAiRoutes({
  on,
  fail: (status, detail) => {
    throw new HttpError(status, detail)
  },
  me,
  photos: () => db.photos,
  findings: () => db.findings,
  projectOfInspection: (inspectionId) =>
    find(db.inspections, inspectionId, "Inspection").project_id,
  inspection: (inspectionId) =>
    find(db.inspections, inspectionId, "Inspection"),
  photoCount: (inspectionId) =>
    db.photos.filter((p) => p.inspection_id === inspectionId).length,
  // Registered below; only called when a request arrives.
  createTemplate: (name, description, body) =>
    itpRoutes.createTemplate(name, description, body),
})

// --- ITPs, sign-off roles, areas (increment 13) ------------------------------
const itpRoutes = registerItpRoutes({
  on,
  fail: (status, detail) => {
    throw new HttpError(status, detail)
  },
  me,
  isOwner: (projectId) =>
    db.members.some(
      (m) =>
        m.project_id === projectId && m.user_email === me && m.role === "owner",
    ),
  projectExists: (projectId) => db.projects.some((p) => p.id === projectId),
  projectCode: (projectId) =>
    db.projects.find((p) => p.id === projectId)?.itp_code ?? `P${projectId}`,
  pins: db.pins,
  photos: db.photos,
  drawingTitle: (id) => db.drawings.find((d) => d.id === id)?.title ?? null,
  drawingCurrent: (id) => !db.drawings.find((d) => d.id === id)?.superseded_at,
  drawingProject: (id) => db.drawings.find((d) => d.id === id)?.project_id,
  nextPublicId,
  projectName: (id) => db.projects.find((p) => p.id === id)?.name ?? "Project",
  projectClient: (id) => db.projects.find((p) => p.id === id)?.client ?? null,
  projectLocation: (id) =>
    db.projects.find((p) => p.id === id)?.location ?? null,
  canWrite: (projectId) =>
    db.members.some(
      (m) =>
        m.project_id === projectId &&
        m.user_email === me &&
        (m.role === "owner" || m.role === "inspector"),
    ),
  packUrl: SAMPLE_PACK_URL,
})

// --- Offline changes to review (increment 30) ------------------------------

// One sample: a finding two inspectors changed with no signal. Built on
// first use from the seed, so it names a real sample finding.
type DemoConflict = Record<string, unknown> & {
  id: number
  project_id: number
  status: string
}
let demoConflicts: DemoConflict[] | null = null
function conflicts(): DemoConflict[] {
  if (demoConflicts) return demoConflicts
  demoConflicts = []
  const finding = db.findings[0]
  const inspection = finding
    ? db.inspections.find((i) => i.id === finding.inspection_id)
    : undefined
  if (finding && inspection) {
    const hour = 60 * 60 * 1000
    demoConflicts.push({
      id: 1,
      public_id: "00000000-0000-4000-8000-000000000301",
      project_id: inspection.project_id,
      table_name: "findings",
      row_id: finding.id,
      operation: "edit",
      reason: "changed",
      label: `Finding “${finding.title}”`,
      base_version: 1,
      server_version: 2,
      server_values: { priority: finding.priority },
      server_by: "owner@example.com",
      server_at: new Date(Date.now() - 3 * hour).toISOString(),
      offline_values: {
        priority: finding.priority === "high" ? "low" : "high",
      },
      offline_by: "inspector@example.com",
      offline_at: new Date(Date.now() - 2 * hour).toISOString(),
      received_at: new Date(Date.now() - hour).toISOString(),
      status: "open",
      resolution: null,
      resolution_note: null,
      resolved_by: null,
      resolved_at: null,
      can_use_offline: true,
    })
  }
  return demoConflicts
}
on("GET", "/projects/{project_id}/sync-conflicts", ({ params, query }) => {
  const id = num(params[0])
  find(db.projects, id, "Project")
  const state = query.get("state") ?? "open"
  return conflicts().filter(
    (c) => c.project_id === id && (state === "all" || c.status === state),
  )
})
on("POST", "/sync-conflicts/{conflict_id}/resolve", ({ params, body }) => {
  const row = find(conflicts(), num(params[0]), "Conflict")
  if (row.status !== "open") {
    throw new HttpError(409, "This conflict was already settled")
  }
  const keep = (body as { keep?: string } | undefined)?.keep
  if (keep === "offline") {
    const finding = db.findings.find((f) => f.id === row.row_id)
    if (finding) {
      Object.assign(finding, row.offline_values, { updated_at: stamp() })
    }
  }
  Object.assign(row, {
    status: "resolved",
    resolution: keep === "offline" ? "used_offline" : "kept_server",
    resolved_by: "inspector@example.com",
    resolved_at: stamp(),
    can_use_offline: false,
  })
  return row
})

// --- Public ITP generator, no account (increment 17) -----------------------
registerGeneratorRoutes({
  on,
  fail: (status, detail) => {
    throw new HttpError(status, detail)
  },
  pdfUrl: SAMPLE_GENERATOR_PDF_URL,
})

// --- Adapter ---------------------------------------------------------------
const delay = (ms: number) => new Promise((r) => window.setTimeout(r, ms))

function parseBody(data: unknown): Body {
  if (typeof data === "string" && data.length > 0) {
    try {
      return JSON.parse(data) as Body
    } catch {
      return {}
    }
  }
  if (data && typeof data === "object") return data as Body
  return {}
}

async function demoAdapter(
  config: InternalAxiosRequestConfig,
): Promise<AxiosResponse> {
  const method = (config.method ?? "get").toUpperCase()
  const url = new URL(config.url ?? "/", "https://demo.invalid")
  if (config.params && typeof config.params === "object") {
    for (const [k, v] of Object.entries(config.params)) {
      if (v !== undefined && v !== null) url.searchParams.set(k, String(v))
    }
  }
  // Small, varied latency so loading states show the way they do on site.
  await delay(120 + Math.random() * 220)

  const respond = (status: number, data: unknown): AxiosResponse => ({
    data,
    status,
    statusText: String(status),
    headers: {},
    config,
    request: {},
  })

  for (const [m, regex, handler] of routes) {
    if (m !== method) continue
    const match = regex.exec(url.pathname)
    if (!match) continue
    try {
      const data = handler({
        params: match.slice(1),
        query: url.searchParams,
        body: parseBody(config.data),
      })
      const status = data === null ? 204 : method === "POST" ? 201 : 200
      return respond(status, data === null ? "" : structuredClone(data))
    } catch (error) {
      if (error instanceof HttpError) {
        const response = respond(error.status, { detail: error.detail })
        throw new AxiosError(
          error.detail,
          AxiosError.ERR_BAD_REQUEST,
          config,
          {},
          response,
        )
      }
      throw error
    }
  }
  const response = respond(404, { detail: "Not Found" })
  throw new AxiosError(
    `Demo API has no route for ${method} ${url.pathname}`,
    AxiosError.ERR_BAD_REQUEST,
    config,
    {},
    response,
  )
}

export const demoAxios = axios.create({ adapter: demoAdapter })
