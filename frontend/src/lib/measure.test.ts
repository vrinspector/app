import { describe, expect, it } from "vitest"

import { toleranceLabel } from "./itp"
import {
  compareDecimal,
  formatLimit,
  isOutside,
  limitText,
  parseUsNumber,
} from "./measure"

// The four examples of decision B (the same as the server's tests).
const ACCEPTED: Record<string, string> = {
  "1,250.5": "1250.5",
  "1250.5": "1250.5",
}
const REFUSED = ["1,5", "12,34"]

function reading(text: string) {
  const parsed = parseUsNumber(text)
  if (!parsed.ok) throw new Error(parsed.message)
  return parsed.reading
}

function refusal(text: string): string {
  const parsed = parseUsNumber(text)
  if (parsed.ok) throw new Error(`accepted ${text}`)
  return parsed.message
}

describe("parseUsNumber", () => {
  it.each(Object.entries(ACCEPTED))("accepts %s", (entry, value) => {
    expect(reading(entry)).toEqual({ entry, value })
  })

  it.each(REFUSED)("refuses %s with an example, never guessing", (entry) => {
    const message = refusal(entry)
    expect(message).toContain(`“${entry}”`)
    expect(message).toContain("not guessed")
    expect(message).toContain("1.5")
    expect(message).toContain("1,250.5")
  })

  it.each([
    ["1.00", "1.00"],
    ["1,250.50", "1250.50"],
    [" 2.500 ", "2.500"],
    [".5", "0.5"],
    ["-.5", "-0.5"],
    ["-12", "-12"],
    ["+3.0", "3.0"],
    ["-0.0", "0.0"],
    ["007", "7"],
    ["1,234,567.125", "1234567.125"],
  ])("keeps the decimal places of %s", (entry, value) => {
    expect(reading(entry).value).toBe(value)
    expect(reading(entry).entry).toBe(entry.trim())
  })

  it.each([
    ["1,2345", "comma in the wrong place"],
    ["1.250,5", "comma in the wrong place"],
    ["1,", "comma in the wrong place"],
    ["1 250", "not a number"],
    ["two", "not a number"],
    ["1e3", "not a number"],
    ["", "Enter a number"],
    ["1".repeat(31), "too many digits"],
  ])("refuses %s", (entry, words) => {
    expect(refusal(entry)).toContain(words)
  })
})

describe("exact comparisons", () => {
  it("compares decimal strings without floating point", () => {
    expect(compareDecimal("0.3", "0.30")).toBe(0)
    expect(compareDecimal("0.3000000001", "0.3")).toBe(1)
    expect(compareDecimal("1250.5", "999.99")).toBe(1)
    expect(compareDecimal("-1.5", "-1.25")).toBe(-1)
    expect(compareDecimal("-0.0", "0")).toBe(0)
    expect(compareDecimal("0", "-2")).toBe(1)
    expect(compareDecimal("-2", "0")).toBe(-1)
    expect(compareDecimal("007", "7")).toBe(0)
  })

  it("flags out-of-range readings at the boundary", () => {
    expect(isOutside("0.30", null, 0.3)).toBe(false)
    expect(isOutside("1.5", 1.5, 3)).toBe(false)
    expect(isOutside("3.00", 1.5, 3)).toBe(false)
    expect(isOutside("3.01", 1.5, 3)).toBe(true)
    expect(isOutside("1.4999", 1.5, null)).toBe(true)
    expect(isOutside("T-1", 1, 2)).toBeNull()
  })

  it("writes limits as they were written", () => {
    expect(limitText(0.1)).toBe("0.1")
    expect(limitText(1e21)).toBe("1000000000000000000000")
    expect(limitText(1e-7)).toBe("0.0000001")
    expect(formatLimit(1250)).toBe("1,250")
    expect(formatLimit(1250.25)).toBe("1,250.25")
    expect(formatLimit(-1.5)).toBe("-1.5")
    expect(toleranceLabel(1200, 1300, "psi")).toBe("1,200–1,300 psi")
    expect(toleranceLabel(1.5, null, "in")).toBe("≥ 1.5 in")
  })
})
