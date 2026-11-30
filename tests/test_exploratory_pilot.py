"""Exercise exploratory selection and return arithmetic with synthetic data only."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "exploratory_pilot_test", ROOT / "tools/corporate_events/exploratory_pilot.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def candidate(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "gvkey": "000001",
        "lpermno": 12345.0,
        "lpermco": 7654.0,
        "permno": 12345,
        "permco": 7654,
        "linktype": "LC",
        "usincflg": "Y",
        "securitytype": "EQTY",
        "securitysubtype": "COM",
        "primaryexch": "Q",
        "issuertype": "CORP",
        "sharetype": "NS",
        "conditionaltype": "RW",
        "tradingstatusflg": "A",
    }
    row.update(changes)
    return row


def daily(day: date, previous: date, value: Any) -> dict[str, Any]:
    return {
        "dlycaldt": day,
        "dlyprevdt": previous,
        "dlyret": value,
        "dlyretmissflg": "NA",
        "dlyretdurflg": "D1",
        "dlyprcflg": "TR",
        "dlyprevprcflg": "TR",
    }


def test_unique_identity_is_resolved_without_future_return_information() -> None:
    result = m.resolve_identity([candidate(), candidate()])
    assert (result.status, result.gvkey, result.permno, result.permco) == (
        "RESOLVED_FOR_PILOT_ONLY",
        "000001",
        12345,
        7654,
    )


@pytest.mark.parametrize(
    ("rows", "status"),
    [
        ([], "NO_DATED_CANDIDATE"),
        ([candidate(lpermno=12345.5)], "INCOMPLETE_DATED_CANDIDATE"),
        ([candidate(permco=1111)], "INCOMPLETE_DATED_CANDIDATE"),
        ([candidate(securitytype=None)], "INCOMPLETE_DATED_CANDIDATE"),
        ([candidate(usincflg="X")], "INCOMPLETE_DATED_CANDIDATE"),
        ([candidate(usincflg="N")], "NO_ELIGIBLE_DATED_SECURITY"),
        ([candidate(securitytype="FUND")], "NO_ELIGIBLE_DATED_SECURITY"),
        ([candidate(), candidate(gvkey="000002")], "AMBIGUOUS_DATED_SECURITY"),
        ([candidate(), candidate(permno=None)], "INCOMPLETE_DATED_CANDIDATE"),
    ],
)
def test_identity_gaps_and_conflicts_fail_closed(rows: list[dict[str, Any]], status: str) -> None:
    assert m.resolve_identity(rows).status == status


def test_unknown_identifier_values_are_not_coerced() -> None:
    for value in (None, True, 0, -1, 1.5, "NaN", "inf", "invalid"):
        assert m.positive_integer(value) is None
    assert m.positive_integer("12345.0") == 12345


def test_window_starts_after_anchor_and_has_exact_following_sessions() -> None:
    sessions = [date(2020, 1, day) for day in (6, 3, 8, 7)]
    window = m.session_window(sessions, date(2020, 1, 3), 2)
    assert window.baseline == date(2020, 1, 6)
    assert window.sessions == (date(2020, 1, 7), date(2020, 1, 8))


def test_calendar_gaps_and_duplicates_do_not_shift_the_window() -> None:
    with pytest.raises(ValueError, match="DUPLICATE_CALENDAR_SESSION"):
        m.session_window([date(2020, 1, 2)] * 2, date(2020, 1, 1), 1)
    with pytest.raises(ValueError, match="INCOMPLETE_CALENDAR_WINDOW"):
        m.session_window([date(2020, 1, 2)], date(2020, 1, 1), 1)


def test_compounding_uses_total_returns_once() -> None:
    window = m.Window(date(2020, 1, 6), (date(2020, 1, 7), date(2020, 1, 8)))
    rows = [
        daily(date(2020, 1, 7), date(2020, 1, 6), "0.10"),
        daily(date(2020, 1, 8), date(2020, 1, 7), "-0.05"),
    ]
    result = m.compound_window(window, rows)
    assert result.status == "COMPLETE_DESCRIPTIVE_WINDOW"
    assert result.cumulative == Decimal("0.045")


@pytest.mark.parametrize(
    ("field", "value", "status"),
    [
        ("dlyprevdt", date(2020, 1, 3), "NONCONTIGUOUS_RETURN_SPAN"),
        ("dlyretmissflg", "MV", "MISSING_OR_UNRESOLVED_RETURN_FLAG"),
        ("dlyretdurflg", "P1", "MULTIPERIOD_OR_UNRESOLVED_RETURN"),
        ("dlyprcflg", "BA", "NONTRADE_OR_UNRESOLVED_PRICE_BASIS"),
        ("dlyprevprcflg", None, "NONTRADE_OR_UNRESOLVED_PRICE_BASIS"),
        ("dlyret", None, "INVALID_DAILY_RETURN"),
        ("dlyret", "-1.01", "INVALID_DAILY_RETURN"),
        ("dlyret", "-1", "TOTAL_LOSS_BEFORE_WINDOW_END_UNRESOLVED"),
    ],
)
def test_unresolved_daily_data_are_not_imputed(field: str, value: Any, status: str) -> None:
    window = m.Window(date(2020, 1, 6), (date(2020, 1, 7), date(2020, 1, 8)))
    rows = [
        daily(date(2020, 1, 7), date(2020, 1, 6), "0.10"),
        daily(date(2020, 1, 8), date(2020, 1, 7), "0.02"),
    ]
    rows[0][field] = value
    result = m.compound_window(window, rows)
    assert result.status == status and result.cumulative is None


def test_duplicate_or_absent_observations_are_not_silently_skipped() -> None:
    window = m.Window(date(2020, 1, 6), (date(2020, 1, 7), date(2020, 1, 8)))
    row = daily(date(2020, 1, 7), date(2020, 1, 6), "0.01")
    assert m.compound_window(window, [row]).status == "MISSING_OR_EXTRA_DAILY_OBSERVATIONS"
    assert m.compound_window(window, [row, row]).status == "INVALID_OR_DUPLICATE_DAILY_DATE"
