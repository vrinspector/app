import { queryOptions } from "@tanstack/react-query"

import {
  type AreaPublic,
  AreasService,
  type DashboardPublic,
  DashboardService,
  type DrawingPublic,
  DrawingsService,
  type EmailLogPublic,
  EmailsService,
  type FindingPublic,
  FindingsService,
  GeneratorService,
  type InspectionAmendmentPublic,
  type InspectionPublic,
  InspectionsService,
  type ItpItemCommentPublic,
  type ItpItemRef,
  ItpsService,
  type ItpTemplatePublic,
  type ItpTemplateSummary,
  type MemberPublic,
  type PhotoPublic,
  PhotosService,
  type PinPublic,
  type ProjectItpPublic,
  type ProjectItpSummary,
  type ProjectPublic,
  ProjectsService,
  type PublicItpDraft,
  type PublicItpGeneratorStatus,
  type ReportPublic,
  ReportsService,
  type SignLinkPublic,
  type SignoffRolePublic,
  SignoffService,
  type SignPackPublic,
  type SignSessionPublic,
  type WeatherReading,
  WeatherService,
} from "@/client"
import {
  readLocalDrawing,
  readLocalDrawings,
  readLocalFindings,
  readLocalInspection,
  readLocalInspections,
  readLocalMembers,
  readLocalPins,
  readLocalProject,
  readLocalProjects,
  withLocalFallback,
  withOfflineMessage,
} from "@/lib/sync/offlineRead"

/**
 * Increment 21: the field screens read the device's synced copy when the
 * API cannot be reached (lib/sync/offlineRead.ts). They run even while the
 * browser reports no connection ("always"), so an app opened from the home
 * screen with no signal shows that copy instead of waiting for signal.
 */
const OFFLINE_READ = { networkMode: "always" } as const

/*
 * Query keys and options for the project → inspection hierarchy, in one
 * place so screens, dialogs and mutations invalidate the same keys.
 *
 *   ["dashboard"]                      the Block 6 roll-up (increment 10)
 *   ["projects"]                       the caller's project list
 *   ["projects", id]                   one project
 *   ["projects", id, "members"]        its members (role lookup + the members panel)
 *   ["projects", id, "inspections"]    its inspections
 *   ["projects", id, "drawings"]       its drawings (increment 09)
 *   ["inspections", id]                one inspection
 *   ["inspections", id, "findings"]    its findings (increment 08)
 *   ["inspections", id, "photos"]      its photos, each with a presigned view_url
 *   ["inspections", id, "reports"]     its report versions (increment 10)
 *   ["drawings", id]                   one drawing
 *   ["drawings", id, "view-url"]       its presigned view URL (1 hour)
 *   ["drawings", id, "pins"]           its pins, every page
 *   ["projects", id, "areas"]          its areas with ITP roll-ups (increment 13)
 *   ["projects", id, "itps"]           its ITPs (summaries)
 *   ["projects", id, "itp-items"]      every ITP line, for the pin dialog
 *   ["projects", id, "signoff-roles"]  its sign-off roles
 *   ["areas", id]                      one area
 *   ["itps", id]                       one ITP with lines, signatures, pins
 *   ["itp-templates"]                  the caller's master templates
 *   ["itp-templates", id]              one template version
 *
 * Invalidating ["projects", id] therefore also refreshes that project's
 * members, inspections and drawings — what the legacy SPA did by reloading
 * the screen. Likewise ["inspections", id] covers the inspection, its
 * findings and its photos (the legacy `loadFindingsScreen` re-fetched all
 * three), and ["drawings", id] the drawing with its pins. The dashboard is
 * re-read on every visit (as the legacy `loadDashboard` did) rather than
 * invalidated by each mutation that moves a count.
 */

export const dashboardKeys = {
  all: ["dashboard"] as const,
}

export const projectKeys = {
  all: ["projects"] as const,
  detail: (projectId: number) => ["projects", projectId] as const,
  members: (projectId: number) => ["projects", projectId, "members"] as const,
  inviteEmails: (projectId: number) =>
    ["projects", projectId, "emails", "member_invite"] as const,
  inspections: (projectId: number) =>
    ["projects", projectId, "inspections"] as const,
  drawings: (projectId: number) => ["projects", projectId, "drawings"] as const,
  areas: (projectId: number) => ["projects", projectId, "areas"] as const,
  itps: (projectId: number) => ["projects", projectId, "itps"] as const,
  itpItems: (projectId: number) =>
    ["projects", projectId, "itp-items"] as const,
  signoffRoles: (projectId: number) =>
    ["projects", projectId, "signoff-roles"] as const,
}

export const itpKeys = {
  detail: (itpId: number) => ["itps", itpId] as const,
  area: (areaId: number) => ["areas", areaId] as const,
  templates: ["itp-templates"] as const,
  template: (templateId: number) => ["itp-templates", templateId] as const,
  /** Evidence photos of one ITP line (increment 13.6). */
  photos: (itemId: number) => ["itp-items", itemId, "photos"] as const,
  /** Increment 25: the dated line comments of one ITP. */
  comments: (itpId: number) => ["itps", itpId, "comments"] as const,
}

/** Increment 14: signing links and sign-off packs of an ITP or an area. */
export type SignoffKind = "itp" | "area"
export const signoffKeys = {
  links: (kind: SignoffKind, id: number) =>
    ["signoff", kind, id, "links"] as const,
  packs: (kind: SignoffKind, id: number) =>
    ["signoff", kind, id, "packs"] as const,
  session: (token: string) => ["sign", token] as const,
}

export const drawingKeys = {
  detail: (drawingId: number) => ["drawings", drawingId] as const,
  viewUrl: (drawingId: number) => ["drawings", drawingId, "view-url"] as const,
  pins: (drawingId: number) => ["drawings", drawingId, "pins"] as const,
  /** Increment 14.5: every revision of the sheet, newest first. */
  revisions: (drawingId: number) =>
    ["drawings", drawingId, "revisions"] as const,
}

export const inspectionKeys = {
  detail: (inspectionId: number) => ["inspections", inspectionId] as const,
  findings: (inspectionId: number) =>
    ["inspections", inspectionId, "findings"] as const,
  photos: (inspectionId: number) =>
    ["inspections", inspectionId, "photos"] as const,
  reports: (inspectionId: number) =>
    ["inspections", inspectionId, "reports"] as const,
  weather: (inspectionId: number) =>
    ["inspections", inspectionId, "weather"] as const,
  /** Increment 25: every reopening, with the signed version kept. */
  amendments: (inspectionId: number) =>
    ["inspections", inspectionId, "amendments"] as const,
}

export const dashboardQuery = () =>
  queryOptions<DashboardPublic>({
    queryKey: dashboardKeys.all,
    queryFn: () =>
      withOfflineMessage(
        async () =>
          (await DashboardService.readDashboard()).data as DashboardPublic,
        "No signal. The dashboard needs a connection; the projects saved on this device are under All projects.",
      ),
    staleTime: 0,
    networkMode: "always",
  })

export const projectsQuery = () =>
  queryOptions<ProjectPublic[]>({
    queryKey: projectKeys.all,
    queryFn: () =>
      withLocalFallback(
        async () => (await ProjectsService.listProjects()).data ?? [],
        readLocalProjects,
      ),
    ...OFFLINE_READ,
  })

export const projectQuery = (projectId: number) =>
  queryOptions<ProjectPublic>({
    queryKey: projectKeys.detail(projectId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await ProjectsService.readProject({
              path: { project_id: projectId },
            })
          ).data as ProjectPublic,
        (db) => readLocalProject(db, projectId),
      ),
    ...OFFLINE_READ,
  })

export const membersQuery = (projectId: number) =>
  queryOptions<MemberPublic[]>({
    queryKey: projectKeys.members(projectId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await ProjectsService.listMembers({
              path: { project_id: projectId },
            })
          ).data ?? [],
        (db) => readLocalMembers(db, projectId),
      ),
    ...OFFLINE_READ,
  })

/** Owner-only: the member-invite rows of the project's email send log
 * (newest first). While any row is still `queued` the list re-reads every
 * two seconds so "Sending invite…" settles into "emailed" or "failed". */
export const inviteEmailsQuery = (projectId: number) =>
  queryOptions<EmailLogPublic[]>({
    queryKey: projectKeys.inviteEmails(projectId),
    queryFn: async () =>
      (
        await EmailsService.listProjectEmails({
          path: { project_id: projectId },
          query: { email_type: "member_invite" },
        })
      ).data ?? [],
    refetchInterval: (query) =>
      query.state.data?.some((row) => row.status === "queued") ? 2000 : false,
  })

export const inspectionsQuery = (projectId: number) =>
  queryOptions<InspectionPublic[]>({
    queryKey: projectKeys.inspections(projectId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await InspectionsService.listInspections({
              query: { project_id: projectId },
            })
          ).data ?? [],
        (db) => readLocalInspections(db, projectId),
      ),
    ...OFFLINE_READ,
  })

export const inspectionQuery = (inspectionId: number) =>
  queryOptions<InspectionPublic>({
    queryKey: inspectionKeys.detail(inspectionId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await InspectionsService.readInspection({
              path: { inspection_id: inspectionId },
            })
          ).data as InspectionPublic,
        (db) => readLocalInspection(db, inspectionId),
      ),
    ...OFFLINE_READ,
  })

export const findingsQuery = (inspectionId: number) =>
  queryOptions<FindingPublic[]>({
    queryKey: inspectionKeys.findings(inspectionId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await FindingsService.listFindings({
              query: { inspection_id: inspectionId },
            })
          ).data ?? [],
        (db) => readLocalFindings(db, inspectionId),
      ),
    ...OFFLINE_READ,
  })

/**
 * Photos carry a presigned `view_url` minted per response; the API's URLs
 * outlive a screen visit comfortably, but the list is still re-read on every
 * mount so a thumbnail never points at an expired link.
 */
export const photosQuery = (inspectionId: number) =>
  queryOptions<PhotoPublic[]>({
    queryKey: inspectionKeys.photos(inspectionId),
    queryFn: async () =>
      (
        await PhotosService.listPhotos({
          query: { inspection_id: inspectionId },
        })
      ).data ?? [],
    staleTime: 0,
  })

/**
 * Report versions, newest first, each with a presigned `download_url` (one
 * hour). Re-read on every mount like the photos so a link is never stale.
 */
export const reportsQuery = (inspectionId: number) =>
  queryOptions<ReportPublic[]>({
    queryKey: inspectionKeys.reports(inspectionId),
    queryFn: async () =>
      (
        await ReportsService.listReports({
          query: { inspection_id: inspectionId },
        })
      ).data ?? [],
    staleTime: 0,
  })

/**
 * The Block 5 weather badge (legacy `GET /weather?location&inspection_id`).
 * The API resolves the project's location itself when none is passed; the
 * reading is cached server-side for ten minutes, so the same staleTime here
 * keeps a crew's repeated opens to one request. Never retried and never a
 * toast: the legacy SPA treated weather as non-blocking.
 */
export const weatherQuery = (inspectionId: number) =>
  queryOptions<WeatherReading>({
    queryKey: inspectionKeys.weather(inspectionId),
    queryFn: async () =>
      (
        await WeatherService.readWeather({
          query: { inspection_id: inspectionId },
        })
      ).data as WeatherReading,
    staleTime: 10 * 60 * 1000,
    retry: false,
  })

export const drawingsQuery = (projectId: number) =>
  queryOptions<DrawingPublic[]>({
    queryKey: projectKeys.drawings(projectId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await DrawingsService.listDrawings({
              query: { project_id: projectId },
            })
          ).data ?? [],
        (db) => readLocalDrawings(db, projectId),
      ),
    ...OFFLINE_READ,
  })

export const drawingQuery = (drawingId: number) =>
  queryOptions<DrawingPublic>({
    queryKey: drawingKeys.detail(drawingId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (
            await DrawingsService.readDrawing({
              path: { drawing_id: drawingId },
            })
          ).data as DrawingPublic,
        (db) => readLocalDrawing(db, drawingId),
      ),
    ...OFFLINE_READ,
  })

/**
 * The presigned GET for the file itself (`GET /drawings/{id}/view-url`,
 * one hour). Re-read on every viewer visit, as the legacy `openDrawingViewer`
 * did, so a link is never used past its expiry; cached for the visit so a
 * zoom or page change does not mint another.
 */
export const drawingViewUrlQuery = (drawingId: number) =>
  queryOptions<string>({
    queryKey: drawingKeys.viewUrl(drawingId),
    queryFn: async () =>
      (
        (
          await DrawingsService.readDrawingViewUrl({
            path: { drawing_id: drawingId },
          })
        ).data as { view_url: string }
      ).view_url,
    staleTime: 0,
    gcTime: 0,
  })

export const pinsQuery = (drawingId: number) =>
  queryOptions<PinPublic[]>({
    queryKey: drawingKeys.pins(drawingId),
    queryFn: () =>
      withLocalFallback(
        async () =>
          (await DrawingsService.listPins({ path: { drawing_id: drawingId } }))
            .data ?? [],
        (db) => readLocalPins(db, drawingId),
      ),
    ...OFFLINE_READ,
  })

/** Increment 14.5: the sheet's revisions, newest first (current one marked). */
export const drawingRevisionsQuery = (drawingId: number) =>
  queryOptions<DrawingPublic[]>({
    queryKey: drawingKeys.revisions(drawingId),
    queryFn: async () =>
      (
        await DrawingsService.listDrawingRevisions({
          path: { drawing_id: drawingId },
        })
      ).data ?? [],
  })

// ── Block 9.5 ITPs and areas (increment 13) ─────────────────────────────────

export const templatesQuery = (includeArchived = false) =>
  queryOptions<ItpTemplateSummary[]>({
    queryKey: [...itpKeys.templates, { includeArchived }],
    queryFn: async () =>
      (
        await ItpsService.listTemplates({
          query: { include_archived: includeArchived },
        })
      ).data ?? [],
  })

export const templateQuery = (templateId: number) =>
  queryOptions<ItpTemplatePublic>({
    queryKey: itpKeys.template(templateId),
    queryFn: async () =>
      (await ItpsService.readTemplate({ path: { template_id: templateId } }))
        .data as ItpTemplatePublic,
  })

export const areasQuery = (projectId: number) =>
  queryOptions<AreaPublic[]>({
    queryKey: projectKeys.areas(projectId),
    queryFn: async () =>
      (await AreasService.listAreas({ path: { project_id: projectId } }))
        .data ?? [],
  })

export const areaQuery = (areaId: number) =>
  queryOptions<AreaPublic>({
    queryKey: itpKeys.area(areaId),
    queryFn: async () =>
      (await AreasService.readArea({ path: { area_id: areaId } }))
        .data as AreaPublic,
  })

export const projectItpsQuery = (projectId: number) =>
  queryOptions<ProjectItpSummary[]>({
    queryKey: projectKeys.itps(projectId),
    queryFn: async () =>
      (await ItpsService.listProjectItps({ path: { project_id: projectId } }))
        .data ?? [],
  })

/** Increment 25: every reopening of an inspection, oldest first. */
export const amendmentsQuery = (inspectionId: number) =>
  queryOptions<InspectionAmendmentPublic[]>({
    queryKey: inspectionKeys.amendments(inspectionId),
    queryFn: async () =>
      (
        await InspectionsService.listAmendments({
          path: { inspection_id: inspectionId },
        })
      ).data as InspectionAmendmentPublic[],
  })

/** Increment 25: the dated comments on the lines of one ITP, oldest first. */
export const itpCommentsQuery = (itpId: number) =>
  queryOptions<ItpItemCommentPublic[]>({
    queryKey: itpKeys.comments(itpId),
    queryFn: async () =>
      (await ItpsService.listItpComments({ path: { itp_id: itpId } }))
        .data as ItpItemCommentPublic[],
  })

export const itpQuery = (itpId: number) =>
  queryOptions<ProjectItpPublic>({
    queryKey: itpKeys.detail(itpId),
    queryFn: async () =>
      (await ItpsService.readProjectItp({ path: { itp_id: itpId } }))
        .data as ProjectItpPublic,
  })

export const itpItemsQuery = (projectId: number) =>
  queryOptions<ItpItemRef[]>({
    queryKey: projectKeys.itpItems(projectId),
    queryFn: async () =>
      (
        await ItpsService.listProjectItpItems({
          path: { project_id: projectId },
        })
      ).data ?? [],
  })

export const signoffRolesQuery = (projectId: number) =>
  queryOptions<SignoffRolePublic[]>({
    queryKey: projectKeys.signoffRoles(projectId),
    queryFn: async () =>
      (await ItpsService.listSignoffRoles({ path: { project_id: projectId } }))
        .data ?? [],
  })

export const signLinksQuery = (kind: SignoffKind, id: number) =>
  queryOptions<SignLinkPublic[]>({
    queryKey: signoffKeys.links(kind, id),
    queryFn: async () =>
      (kind === "itp"
        ? (await SignoffService.listItpSignLinks({ path: { itp_id: id } })).data
        : (await SignoffService.listAreaSignLinks({ path: { area_id: id } }))
            .data) ?? [],
  })

export const signPacksQuery = (kind: SignoffKind, id: number) =>
  queryOptions<SignPackPublic[]>({
    queryKey: signoffKeys.packs(kind, id),
    queryFn: async () =>
      (kind === "itp"
        ? (await SignoffService.listItpPacks({ path: { itp_id: id } })).data
        : (await SignoffService.listAreaPacks({ path: { area_id: id } }))
            .data) ?? [],
  })

/** The no-account signing page (the link is the credential). */
export const signSessionQuery = (token: string) =>
  queryOptions<SignSessionPublic>({
    queryKey: signoffKeys.session(token),
    queryFn: async () =>
      (await SignoffService.openSigningLink({ path: { token } }))
        .data as SignSessionPublic,
    // 404 / 410 are answers, not blips.
    retry: false,
  })

/** Increment 17: the public, no-account ITP generator. */
export const generatorKeys = {
  status: ["itp-generator", "status"] as const,
  draft: (publicId: string) => ["itp-generator", "draft", publicId] as const,
}

export const generatorStatusQuery = () =>
  queryOptions<PublicItpGeneratorStatus>({
    queryKey: generatorKeys.status,
    queryFn: async () =>
      (await GeneratorService.readStatus()).data as PublicItpGeneratorStatus,
    staleTime: 5 * 60 * 1000,
  })

export const generatorDraftQuery = (publicId: string) =>
  queryOptions<PublicItpDraft>({
    queryKey: generatorKeys.draft(publicId),
    queryFn: async () =>
      (await GeneratorService.readDraft({ path: { public_id: publicId } }))
        .data as PublicItpDraft,
    retry: false,
    // The PDF link inside is short-lived; refetch when the page is reopened.
    staleTime: 10 * 60 * 1000,
  })

/** Route params arrive as strings; anything that is not a positive integer is a 404. */
export function parseId(value: string): number | undefined {
  if (!/^\d+$/.test(value)) return undefined
  const id = Number(value)
  return Number.isSafeInteger(id) && id > 0 ? id : undefined
}
