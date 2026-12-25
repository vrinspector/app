"""Increment 26 (decision B): the US number rule and exact comparisons."""

from decimal import Decimal

import pytest

from app.core.itp import TemplateError, parse_template_body
from app.core.itp_import import ItpImportDraft, draft_to_body
from app.core.measure import (
    MeasureError,
    format_limit,
    limit_decimal,
    outside,
    parse_us_number,
    tolerance_text,
)

# The four examples of decision B, used in every path's tests.
ACCEPTED = {"1,250.5": "1250.5", "1250.5": "1250.5"}
REFUSED = ("1,5", "12,34")


@pytest.mark.parametrize(("entry", "value"), ACCEPTED.items())
def test_the_accepted_examples(entry: str, value: str) -> None:
    reading = parse_us_number(entry)
    assert (reading.entry, reading.value) == (entry, value)


@pytest.mark.parametrize("entry", REFUSED)
def test_the_refused_examples_are_not_guessed(entry: str) -> None:
    with pytest.raises(MeasureError) as exc:
        parse_us_number(entry)
    message = str(exc.value)
    assert f"“{entry}”" in message
    assert "not guessed" in message and "1.5" in message and "1,250.5" in message


@pytest.mark.parametrize(
    ("entry", "value", "places"),
    [
        ("1.00", "1.00", 2),
        ("1,250.50", "1250.50", 2),
        ("  2.500 ", "2.500", 3),
        ("0.375", "0.375", 3),
        (".5", "0.5", 1),
        ("-12", "-12", 0),
        ("+3.0", "3.0", 1),
        ("-0.0", "0.0", 1),
        ("1,234,567.125", "1234567.125", 3),
        ("007", "7", 0),
    ],
)
def test_decimal_places_are_kept(entry: str, value: str, places: int) -> None:
    reading = parse_us_number(entry)
    assert reading.value == value and reading.places == places
    assert reading.entry == entry.strip()


@pytest.mark.parametrize(
    ("entry", "words"),
    [
        ("1,2345", "comma in the wrong place"),
        ("12,34,567", "comma in the wrong place"),
        ("1,250,5", "not guessed"),
        ("1.250,5", "comma in the wrong place"),
        ("1,", "comma in the wrong place"),
        ("1 250", "not a number"),
        ("two", "not a number"),
        ("1e3", "not a number"),
        ("NaN", "not a number"),
        ("1..2", "not a number"),
        ("", "Enter a number"),
        ("9" * 41, "not a number"),
    ],
)
def test_other_entries_are_refused_with_an_example(entry: str, words: str) -> None:
    with pytest.raises(MeasureError, match=words) as exc:
        parse_us_number(entry)
    assert "1,250.5" in str(exc.value) or entry == "1,250,5"


def test_too_many_digits() -> None:
    with pytest.raises(MeasureError, match="too many digits"):
        parse_us_number("1" * 31)


def test_comparisons_are_exact_decimals() -> None:
    # 0.1 + 0.2 is 0.30000000000000004 in floating point; not here.
    assert outside("0.3", None, 0.3) is False
    assert outside("0.30", 0.3, 0.3) is False
    assert outside("0.3000000001", None, 0.3) is True
    assert outside("1.4999999", 1.5, None) is True
    assert outside("1.5", 1.5, 3) is False and outside("3.00", 1.5, 3) is False
    assert outside("3.01", 1.5, 3) is True
    assert outside("T-1", 1, 2) is None and outside("Infinity", 1, 2) is None
    assert limit_decimal(0.1) == Decimal("0.1") and limit_decimal(None) is None


def test_limits_are_shown_as_written() -> None:
    assert format_limit(1.5) == "1.5" and format_limit(3.0) == "3"
    assert format_limit(1250.0) == "1,250" and format_limit(1250.25) == "1,250.25"
    assert format_limit(-0.5) == "-0.5" and format_limit(-1.5) == "-1.5"
    assert tolerance_text(1.5, 3, "in") == "1.5–3 in"
    assert tolerance_text(1.5, None, None) == "≥ 1.5"
    assert tolerance_text(None, 3, "in") == "≤ 3 in"
    assert tolerance_text(None, None, "in") == ""


def _body(**question: object) -> dict[str, object]:
    return {
        "pages": [
            {
                "elements": [
                    {
                        "type": "text",
                        "inputType": "number",
                        "name": "q",
                        "title": "Cover",
                        "classification": "R",
                        **question,
                    }
                ]
            }
        ]
    }


def test_template_limits_follow_the_rule() -> None:
    item = parse_template_body(_body(min="1,250.5", max=2000)).items[0]
    assert (item.min_value, item.max_value) == (1250.5, 2000.0)
    assert parse_template_body(_body(min="1250.5")).items[0].min_value == 1250.5
    for entry in REFUSED:
        with pytest.raises(TemplateError, match="not guessed"):
            parse_template_body(_body(max=entry))
    with pytest.raises(TemplateError, match="must be a number"):
        parse_template_body(_body(min=float("nan")))


def test_template_reading_options() -> None:
    item = parse_template_body(
        _body(min=1, valueRequired=True, limitBlocking=True)
    ).items[0]
    assert item.value_required is True and item.limit_blocking is True
    plain = parse_template_body(_body(min=1)).items[0]
    assert plain.value_required is False and plain.limit_blocking is False
    with pytest.raises(TemplateError, match="limitBlocking needs"):
        parse_template_body(_body(limitBlocking=True))
    with pytest.raises(TemplateError, match="valueRequired needs a valueType"):
        parse_template_body(
            {
                "pages": [
                    {
                        "elements": [
                            {
                                "type": "radiogroup",
                                "name": "q",
                                "classification": "R",
                                "valueRequired": True,
                            }
                        ]
                    }
                ]
            }
        )


def _draft(min_value: object, max_value: object = None) -> ItpImportDraft:
    return ItpImportDraft.model_validate(
        {
            "name": "Pressure test",
            "sections": [
                {
                    "title": "Test",
                    "lines": [
                        {
                            "title": "Test pressure",
                            "classification": "H",
                            "value_type": "number",
                            "unit": "psi",
                            "min_value": min_value,
                            "max_value": max_value,
                        },
                        {
                            "title": "Gauge serial",
                            "classification": "R",
                            "value_type": "text",
                            "min_value": "3",
                        },
                    ],
                }
            ],
        }
    )


def test_import_limits_read_by_the_ai_are_never_guessed() -> None:
    for entry in REFUSED:
        draft = _draft(entry).clear_unreadable_limits()
        line = draft.sections[0].lines[0]
        assert line.min_value is None
        assert any(entry in note and "left blank" in note for note in draft.notes)
    draft = _draft("1,250.5", 1500).clear_unreadable_limits()
    pressure, serial = draft.sections[0].lines
    assert (pressure.min_value, pressure.max_value) == ("1,250.5", "1500")
    assert serial.min_value is None  # a text line has no limits
    assert not draft.notes
    parsed = parse_template_body(draft_to_body(draft.tidy(), name="T"))
    assert (parsed.items[0].min_value, parsed.items[0].max_value) == (1250.5, 1500.0)
    assert _draft(True).sections[0].lines[0].min_value is None
    assert _draft(2.5).sections[0].lines[0].min_value == "2.5"


def test_import_limits_typed_by_the_inspector_are_refused_on_save() -> None:
    for entry in REFUSED:
        body = draft_to_body(_draft(entry).tidy(), name="T")
        with pytest.raises(TemplateError, match="not guessed"):
            parse_template_body(body)
