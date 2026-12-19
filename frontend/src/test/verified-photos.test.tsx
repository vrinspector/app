import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"

import { type ItpItemPublic, type PhotoPublic, PhotosService } from "@/client"
import { LinePhotos } from "@/components/Itps/ItpLineEvidence"
import { Toaster } from "@/components/ui/sonner"

/*
 * Increment 23: only photos the server has verified count as evidence. An
 * older photo is marked, says why, and can be checked by someone who may edit.
 */

vi.mock("@auth0/auth0-react", () => ({
  useAuth0: () => ({
    isAuthenticated: true,
    isLoading: false,
    user: { sub: "auth0|stacey", name: "Stacey", email: "s@example.com" },
    error: undefined,
    getAccessTokenSilently: async () => "token",
  }),
}))

const photo: PhotoPublic = {
  id: 9,
  public_id: "p-9",
  inspection_id: null,
  itp_item_id: 5,
  finding_id: null,
  s3_key: "photos/itp-items/5/a.jpg",
  filename: "rebar.jpg",
  content_type: "image/jpeg",
  uploaded_by: "s@example.com",
  created_at: "2026-11-14T09:00:00Z",
  shot_slot: null,
  verified_at: null,
  view_url: "https://files.example.com/a.jpg",
}
const verified: PhotoPublic = {
  ...photo,
  verified_at: "2026-12-19T09:00:00Z",
  sha256: "ab12".repeat(16),
}

function line(changes: Partial<ItpItemPublic>): ItpItemPublic {
  return {
    id: 5,
    photo_required: true,
    photo_count: 1,
    unverified_photo_count: 1,
    photo_set: null,
    shot_slots: [],
    element_name: "Rebar",
    ...changes,
  } as ItpItemPublic
}

const ok = (data: unknown) => ({ data }) as never

function show(item: ItpItemPublic, photos: PhotoPublic[], canAdd = true) {
  vi.spyOn(PhotosService, "listPhotos").mockResolvedValue(ok(photos))
  const onChanged = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LinePhotos item={item} canAdd={canAdd} onChanged={onChanged} />
      <Toaster />
    </QueryClientProvider>,
  )
  return onChanged
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe("photos that are not verified", () => {
  it("do not satisfy Photo required until checked", async () => {
    const verify = vi
      .spyOn(PhotosService, "verifyPhoto")
      .mockResolvedValue(ok(verified))
    const onChanged = show(line({}), [photo])
    expect(screen.getByTestId("itp-photo-required")).toBeVisible()
    expect(screen.queryByTestId("itp-photo-on-file")).toBeNull()
    expect(screen.getByTestId("itp-photos-unverified")).toHaveTextContent(
      "1 photo not verified: open it and tap Check photo",
    )

    await userEvent.click(await screen.findByTestId("itp-photo"))
    await userEvent.click(await screen.findByTestId("verify-photo"))
    expect(verify).toHaveBeenCalledWith({ path: { photo_id: 9 } })
    expect(await screen.findByTestId("photo-verified")).toHaveTextContent(
      "checksum ab12ab12ab12…",
    )
    expect(onChanged).toHaveBeenCalledOnce()
  })

  it("keep the reason when the check fails", async () => {
    vi.spyOn(PhotosService, "verifyPhoto").mockResolvedValue(
      ok({ ...photo, verification_error: "The photo file is empty" }),
    )
    const onChanged = show(line({}), [photo])
    await userEvent.click(await screen.findByTestId("itp-photo"))
    await userEvent.click(await screen.findByTestId("verify-photo"))
    expect(
      await screen.findByText(/Last check: The photo file is empty\./),
    ).toBeVisible()
    expect(onChanged).not.toHaveBeenCalled()
  })

  it("are shown to a reader without the Check button", async () => {
    show(line({}), [photo], false)
    await userEvent.click(await screen.findByTestId("itp-photo"))
    expect(await screen.findByTestId("photo-not-verified")).toBeVisible()
    expect(screen.queryByTestId("verify-photo")).toBeNull()
  })

  it("do not fill a three-shot slot", async () => {
    show(
      line({
        photo_set: "three_shot",
        photo_count: 2,
        shot_slots: ["closeup"],
      }),
      [
        { ...photo, shot_slot: "context" },
        { ...verified, id: 10, shot_slot: "closeup" },
      ],
    )
    expect(await screen.findAllByTestId("itp-photo")).toHaveLength(2)
    const filled = screen
      .getAllByTestId("itp-shot-slot")
      .map((slot) => slot.getAttribute("data-filled"))
    expect(filled).toEqual(["false", "false", "true"])
    expect(screen.getAllByTestId("photo-unverified")).toHaveLength(1)
  })
})
