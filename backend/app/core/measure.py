"""Measured values: US numbers, exact decimals (rebuild increment 26, decision B).

One rule for every path that takes a number from a person or a document — the
ITP line form, an offline change replayed later, a template's limits, the ITP
import and the PDF pack:

* A number is written the US way: an optional sign, digits, commas only
  between groups of three digits counted from the decimal point, and a point
  before the decimals. ``1,250.5``, ``1250.5``, ``0.375`` and ``-12`` are
  accepted. ``1,5`` and ``12,34`` are **refused**, with a plain example,
  instead of guessing whether the comma was a decimal comma or a slip.
* What was typed is kept as typed (``entry``). The value used for checks is
  the same number without grouping commas and with its decimal places kept
  (``1,250.50`` → ``1250.50``; ``1.00`` stays ``1.00``).
* Comparisons use :class:`decimal.Decimal`, never binary floating point.
  Template limits are stored in ``float`` columns (their JSON was parsed as a
  float already); ``limit_decimal`` turns one back into the decimal that was
  written, using the shortest text that round-trips (``repr``), which is
  exact for any limit of up to 15 significant digits.

The frontend mirrors this in ``src/lib/measure.ts``; the two are kept in step
by tests on the same examples.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# Digits with commas exactly every three places, or plain digits; optional
# decimals. A bare ".5" is accepted too (read as 0.5).
_US_NUMBER = re.compile(r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)")
# A comma followed by one or two digits at the end ("1,5", "12,34") reads
# like a decimal comma.
_DECIMAL_COMMA = re.compile(r"[+-]?[\d,]*\d,\d{1,2}")
MAX_ENTRY = 40
MAX_DIGITS = 30

EXAMPLE = "Use a point for decimals and commas only between thousands, e.g. 1,250.5"


class MeasureError(ValueError):
    """A number that does not follow the US rule (message is user-facing)."""


@dataclass(frozen=True)
class Reading:
    """A number as typed and as used."""

    entry: str  # trimmed, exactly as typed
    value: str  # no grouping commas, decimal places kept: "1250.50"

    @property
    def decimal(self) -> Decimal:
        return Decimal(self.value)

    @property
    def places(self) -> int:
        _, _, decimals = self.value.partition(".")
        return len(decimals)


def refusal(entry: str) -> str:
    """Why ``entry`` is refused, in plain words with an example."""
    shown = entry if len(entry) <= MAX_ENTRY else entry[: MAX_ENTRY - 1] + "…"
    if _DECIMAL_COMMA.fullmatch(entry):
        return (
            f"“{shown}” is not read as a number: in US numbers a comma separates "
            "thousands, so it is not guessed. For a decimal type a point "
            "(e.g. 1.5); for thousands use groups of three (e.g. 1,250.5)"
        )
    if "," in entry:
        return f"“{shown}” has a comma in the wrong place. {EXAMPLE}"
    return f"“{shown}” is not a number. {EXAMPLE}"


def parse_us_number(text: str) -> Reading:
    """The reading for ``text``, or :class:`MeasureError` with an example."""
    entry = (text or "").strip()
    if not entry:
        raise MeasureError(f"Enter a number. {EXAMPLE}")
    if len(entry) > MAX_ENTRY or not _US_NUMBER.fullmatch(entry):
        raise MeasureError(refusal(entry))
    compact = entry.replace(",", "").lstrip("+")
    if sum(ch.isdigit() for ch in compact) > MAX_DIGITS:
        raise MeasureError(f"“{entry}” has too many digits")
    try:
        number = Decimal(compact)
    except InvalidOperation as exc:  # pragma: no cover - the pattern rules it out
        raise MeasureError(refusal(entry)) from exc
    value = format(number, "f")
    if value.startswith("-") and number.is_zero():
        value = value[1:]
    return Reading(entry=entry, value=value)


def limit_decimal(limit: float | None) -> Decimal | None:
    """A template limit (stored as a float) as the decimal that was written."""
    if limit is None:
        return None
    return Decimal(repr(float(limit)))


def format_limit(limit: float) -> str:
    """``1.5`` → "1.5", ``3.0`` → "3", ``1250.0`` → "1,250"."""
    number = limit_decimal(limit)
    assert number is not None
    if number == number.to_integral_value():
        return f"{int(number):,}"
    whole, _, decimals = format(number, "f").partition(".")
    return f"{int(whole):,}.{decimals}" if whole != "-0" else f"-0.{decimals}"


def tolerance_text(low: float | None, high: float | None, unit: str | None) -> str:
    """ "1.5–3 in", "≥ 1.5 in", "≤ 3 in", or "" (the screens use the same)."""
    u = f" {unit}" if unit else ""
    if low is not None and high is not None:
        return f"{format_limit(low)}–{format_limit(high)}{u}"
    if low is not None:
        return f"≥ {format_limit(low)}{u}"
    if high is not None:
        return f"≤ {format_limit(high)}{u}"
    return ""


def outside(value: str, low: float | None, high: float | None) -> bool | None:
    """Is the stored reading ``value`` outside the limits? None if not a number."""
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    lo, hi = limit_decimal(low), limit_decimal(high)
    return (lo is not None and number < lo) or (hi is not None and number > hi)
