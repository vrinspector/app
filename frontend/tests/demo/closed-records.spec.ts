import { expect, test } from "@playwright/test"

/*
 * Increment 25 — closed means closed (owner decision C), end to end against
 * the clickable demo build (in-browser API with the same rules as the real
 * one). Sign an inspection off, see it locked, reopen it with a reason and
 * find the sign-off in its history; add a dated comment to a signed ITP line
 * whose note is locked. Phone size.
 */

test.use({ viewport: { width: 412, height: 915 } })

async function openProject(page: import("@playwright/test").Page) {
  await page.goto("/demo.html")
  await expect(page.getByTestId("greeting")).toBeVisible()
  await page
    .getByTestId("project-health-cards")
    .getByRole("link", { name: "Cedar Hollow Landfill RNG" })
    .click()
}

test("sign off, locked, reopen with a reason, history kept", async ({
  page,
}) => {
  await openProject(page)
  await page.getByTestId("inspection-card").first().click()
  if (await page.getByTestId("reopen-inspection").isVisible()) {
    // Seeded signed off: reopen it first so the walk starts open.
    await page.getByTestId("reopen-inspection").click()
    await page.getByLabel("Reason for reopening").fill("Start of the walk")
    await page.getByTestId("reopen-submit").click()
  }

  await page.getByTestId("signoff-inspection").click()
  await page.getByTestId("confirm-button").click()
  await expect(page.getByTestId("signoff-bar")).toContainText(
    "Reopen it with a reason",
  )
  // Locked: no capture bar, delete greyed out with the reason.
  await expect(page.getByRole("button", { name: /take photo/i })).toHaveCount(0)
  await page.getByTestId("inspection-actions").click()
  await expect(page.getByTestId("delete-inspection")).toHaveAttribute(
    "data-disabled",
  )
  await expect(page.getByTestId("delete-inspection-locked")).toContainText(
    "kept on record",
  )
  await page.keyboard.press("Escape")

  // Reopen needs a reason.
  await page.getByTestId("reopen-inspection").click()
  await expect(page.getByTestId("reopen-submit")).toBeDisabled()
  await page
    .getByLabel("Reason for reopening")
    .fill("Torque recorded on the wrong flange")
  await page.getByTestId("reopen-submit").click()
  await expect(page.getByTestId("signoff-inspection")).toBeVisible()
  const entry = page.getByTestId("signoff-history-entry").last()
  await expect(entry).toContainText("Signed off by")
  await expect(entry).toContainText("Torque recorded on the wrong flange")
})

test("a signed ITP line keeps its note; comments go in a dated log", async ({
  page,
}) => {
  await openProject(page)
  await page
    .getByTestId("itp-card")
    .filter({ hasText: "Stage 1" })
    .first()
    .click()
  await expect(page.getByTestId("itp-summary")).toBeVisible()

  // The first signed line (only signed lines offer Add comment).
  const items = page.getByTestId("itp-item")
  await expect(page.getByTestId("itp-comment-toggle").first()).toBeAttached()
  const index = await items.evaluateAll((rows) =>
    rows.findIndex((row) =>
      row.querySelector('[data-testid="itp-comment-toggle"]'),
    ),
  )
  const line = items.nth(index)
  await line.scrollIntoViewIfNeeded()
  await expect(line.getByTestId("itp-note-toggle")).toHaveCount(0)
  await line.getByTestId("itp-comment-toggle").click()
  await line.getByTestId("itp-comment").fill("Slump retest 85 mm at 14:10")
  await line.getByTestId("itp-comment-save").click()
  await expect(line.getByTestId("itp-line-comment")).toContainText(
    "Slump retest 85 mm at 14:10",
  )
})
