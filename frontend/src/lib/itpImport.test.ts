import { describe, expect, it } from "vitest"

import type { ItpImportDraft } from "@/client"
import { parseTemplateBody } from "./itp"
import { checkDraft, draftToBody, emptyLine, emptySection } from "./itpImport"

const draft = (): ItpImportDraft => ({
  name: "Pipe test",
  roles: [
    { name: "Contractor", party: "contractor" },
    { name: "Owner's representative", party: "client" },
  ],
  sections: [
    {
      title: "Before the test",
      lines: [
        {
          title: "Test pressure held",
          classification: "H",
          roles: ["Owner's representative"],
          acceptance_criteria: "  No drop   over 10 min ",
          photo_required: true,
        },
        { title: "Test pressure held", classification: "W" },
        {
          title: "Gauge reading",
          classification: "I",
          value_type: "number",
          unit: "psi",
        },
      ],
    },
    { title: "", lines: [] },
  ],
  notes: [],
})

describe("ITP import draft (increment 16)", () => {
  it("turns a draft into a valid template body", () => {
    const body = draftToBody(draft(), "Pipe test")
    expect(body.importedWithAi).toBe(true)
    const pages = body.pages as {
      name: string
      title: string
      elements: Record<string, unknown>[]
    }[]
    expect(pages).toHaveLength(1) // empty sections dropped
    expect(pages[0].elements.map((e) => e.name)).toEqual([
      "test-pressure-held",
      "test-pressure-held-2",
      "gauge-reading",
    ])
    expect(pages[0].elements[0]).toMatchObject({
      type: "radiogroup",
      classification: "hold",
      signoffRoles: ["Owner's representative"],
      acceptanceCriteria: "No drop over 10 min",
      photoRequired: true,
    })
    expect(pages[0].elements[2]).toMatchObject({
      type: "text",
      inputType: "number",
      unit: "psi",
    })
    const parsed = parseTemplateBody(body)
    expect(parsed.items).toHaveLength(3)
    expect(parsed.holdCount).toBe(1)
  })

  it("says what still stops saving", () => {
    expect(checkDraft(draft(), "Pipe test")).toEqual({
      ok: true,
      lines: 3,
      holds: 1,
      roles: 2,
    })
    expect(checkDraft(draft(), " ")).toMatchObject({ ok: false })

    const noSigner = draft()
    noSigner.sections![0].lines![0].roles = []
    expect(checkDraft(noSigner, "x")).toEqual({
      ok: false,
      error:
        "Hold point “Test pressure held” needs someone to release it — tick a role.",
    })

    const unknownRole = draft()
    unknownRole.sections![0].lines![1].roles = ["Engineer"]
    expect(checkDraft(unknownRole, "x")).toMatchObject({ ok: false })

    const blank = draft()
    blank.sections![0].lines!.push(emptyLine())
    expect(checkDraft(blank, "x")).toEqual({
      ok: false,
      error: "Line 4 needs a description.",
    })

    const twice = draft()
    twice.roles!.push({ name: "contractor", party: "contractor" })
    expect(checkDraft(twice, "x")).toMatchObject({ ok: false })

    expect(
      checkDraft({ ...draft(), sections: [{ title: "A", lines: [] }] }, "x"),
    ).toEqual({ ok: false, error: "Keep at least one line." })
    expect(emptySection().lines).toHaveLength(1)
  })
})

describe("ITP import limits (increment 26)", () => {
  const withLimits = (min: string | null, max: string | null) => {
    const d = draft()
    const gauge = d.sections?.[0].lines?.[2]
    if (gauge) Object.assign(gauge, { min_value: min, max_value: max })
    return d
  }

  it("keeps US-format limits as typed and reads them exactly", () => {
    for (const entry of ["1,250.5", "1250.5"]) {
      const body = draftToBody(withLimits(entry, "1,300"), "Pipe test")
      const pages = body.pages as { elements: Record<string, unknown>[] }[]
      expect(pages[0].elements[2]).toMatchObject({ min: entry, max: "1,300" })
      expect(checkDraft(withLimits(entry, "1,300"), "Pipe test").ok).toBe(true)
      const parsed = parseTemplateBody(body)
      expect(parsed.items[2].min).toBe(1250.5)
      expect(parsed.items[2].max).toBe(1300)
    }
  })

  it.each(["1,5", "12,34"])("refuses %s on save, never guessing", (entry) => {
    const check = checkDraft(withLimits(entry, null), "Pipe test")
    expect(check.ok).toBe(false)
    if (!check.ok) {
      expect(check.error).toContain(`“${entry}”`)
      expect(check.error).toContain("not guessed")
    }
  })

  it("puts limits only on number lines", () => {
    const d = withLimits("3", "4")
    const gauge = d.sections?.[0].lines?.[2]
    if (gauge) gauge.value_type = "text"
    const pages = draftToBody(d, "x").pages as {
      elements: Record<string, unknown>[]
    }[]
    expect(pages[0].elements[2].min).toBeUndefined()
    expect(emptyLine()).toMatchObject({ min_value: null, max_value: null })
  })
})
