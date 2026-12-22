import { expect, test } from "@playwright/test"

/*
 * Increment 23 — verified photo evidence, on the demo build at phone size:
 * a photo from before files were checked is marked Not verified, stays on
 * record, and is verified with Check photo.
 */

test.use({ viewport: { width: 390, height: 844 } })

test("an older photo is marked, then checked", async ({ page }) => {
  await page.goto("/demo.html?start=/projects/1/inspections/2")
  const thumb = page.getByTestId("photo-thumb").first()
  await expect(thumb.getByTestId("photo-unverified")).toBeVisible()
  await thumb.click()
  const viewer = page.getByTestId("photo-viewer")
  await expect(viewer.getByTestId("photo-not-verified")).toContainText(
    "does not count as evidence",
  )
  await viewer.getByTestId("verify-photo").click()
  await expect(viewer.getByTestId("photo-verified")).toContainText(
    "Original verified",
  )
  await page.keyboard.press("Escape")
  await expect(page.getByTestId("photo-unverified")).toHaveCount(0)
})
