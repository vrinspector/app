/**
 * Measured values: US numbers only (rebuild increment 26, owner decision B).
 *
 * The same rule as the server (`backend/app/core/measure.py`), used on the
 * line form, before an offline change is sent, and in the ITP import form, so
 * a person sees the refusal at once instead of after a round trip:
 *
 * - commas only between groups of three digits, a point before decimals:
 *   `1,250.5` and `1250.5` are accepted; `1,5` and `12,34` are refused with
 *   a plain example, never guessed;
 * - the entry is kept as typed; the value used for checks drops the grouping
 *   commas and keeps the decimal places (`1.00` stays `1.00`);
 * - limits are compared as exact decimals, not floating point.
 */

const US_NUMBER = /^[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)$/
const DECIMAL_COMMA = /^[+-]?[\d,]*\d,\d{1,2}$/
const MAX_ENTRY = 40
const MAX_DIGITS = 30

export const NUMBER_EXAMPLE =
  "Use a point for decimals and commas only between thousands, e.g. 1,250.5"

export interface Reading {
  /** Trimmed, exactly as typed. */
  entry: string
  /** No grouping commas, decimal places kept: "1250.50". */
  value: string
}

export type ParsedNumber =
  | { ok: true; reading: Reading }
  | { ok: false; message: string }

function refusal(entry: string): string {
  const shown =
    entry.length <= MAX_ENTRY ? entry : `${entry.slice(0, MAX_ENTRY - 1)}…`
  if (DECIMAL_COMMA.test(entry)) {
    return (
      `“${shown}” is not read as a number: in US numbers a comma separates ` +
      "thousands, so it is not guessed. For a decimal type a point " +
      "(e.g. 1.5); for thousands use groups of three (e.g. 1,250.5)"
    )
  }
  if (entry.includes(",")) {
    return `“${shown}” has a comma in the wrong place. ${NUMBER_EXAMPLE}`
  }
  return `“${shown}” is not a number. ${NUMBER_EXAMPLE}`
}

/** Read a US-format number; never guesses. */
export function parseUsNumber(text: string): ParsedNumber {
  const entry = (text ?? "").trim()
  if (!entry) return { ok: false, message: `Enter a number. ${NUMBER_EXAMPLE}` }
  if (entry.length > MAX_ENTRY || !US_NUMBER.test(entry)) {
    return { ok: false, message: refusal(entry) }
  }
  let compact = entry.replace(/,/g, "")
  if (compact.startsWith("+")) compact = compact.slice(1)
  if ((compact.match(/\d/g) ?? []).length > MAX_DIGITS) {
    return { ok: false, message: `“${entry}” has too many digits` }
  }
  const negative = compact.startsWith("-")
  if (negative) compact = compact.slice(1)
  let [whole, decimals] = compact.split(".") as [string, string | undefined]
  whole = whole.replace(/^0+(?=\d)/, "")
  if (whole === "") whole = "0"
  const digits = decimals === undefined ? whole : `${whole}.${decimals}`
  const zero = /^[0.]+$/.test(digits)
  return {
    ok: true,
    reading: { entry, value: negative && !zero ? `-${digits}` : digits },
  }
}

/** Exact comparison of two decimal strings: -1, 0 or 1. */
export function compareDecimal(a: string, b: string): number {
  const split = (s: string) => {
    const negative = s.startsWith("-")
    const body = negative ? s.slice(1) : s
    const [whole, decimals = ""] = body.split(".")
    return { negative, whole: whole.replace(/^0+(?=\d)/, ""), decimals }
  }
  const x = split(a)
  const y = split(b)
  const isZero = (n: typeof x) => /^0*$/.test(n.whole + n.decimals)
  if (isZero(x) && isZero(y)) return 0
  if (x.negative !== y.negative) {
    if (isZero(x)) return y.negative ? 1 : -1
    if (isZero(y)) return x.negative ? -1 : 1
    return x.negative ? -1 : 1
  }
  const width = Math.max(x.decimals.length, y.decimals.length)
  const xd = x.decimals.padEnd(width, "0")
  const yd = y.decimals.padEnd(width, "0")
  let order = 0
  if (x.whole.length !== y.whole.length) {
    order = x.whole.length > y.whole.length ? 1 : -1
  } else if (x.whole !== y.whole) {
    order = x.whole > y.whole ? 1 : -1
  } else if (xd !== yd) {
    order = xd > yd ? 1 : -1
  }
  return x.negative ? -order : order
}

/** A limit (a JSON number) as the decimal that was written: 1.5 → "1.5". */
export function limitText(limit: number): string {
  // Shortest round-trip text, as the server's repr(); expand exponents.
  const text = String(limit)
  if (!/e/i.test(text)) return text
  if (Number.isInteger(limit)) return BigInt(limit).toString()
  return limit.toFixed(20).replace(/\.?0+$/, "")
}

/** Is the reading (a stored value) outside the limits? null if not a number. */
export function isOutside(
  value: string,
  min: number | null | undefined,
  max: number | null | undefined,
): boolean | null {
  if (!/^-?\d+(?:\.\d+)?$/.test(value)) return null
  if (min != null && compareDecimal(value, limitText(min)) < 0) return true
  if (max != null && compareDecimal(value, limitText(max)) > 0) return true
  return false
}

/** "1.5" → "1.5", 3 → "3", 1250 → "1,250" (as the pack prints limits). */
export function formatLimit(limit: number): string {
  const text = limitText(limit)
  const negative = text.startsWith("-")
  const [whole, decimals] = (negative ? text.slice(1) : text).split(".")
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",")
  return `${negative ? "-" : ""}${grouped}${decimals ? `.${decimals}` : ""}`
}
