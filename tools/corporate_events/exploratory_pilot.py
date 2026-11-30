"""Pure, conservative helpers for a separate descriptive repurchase pilot.

Importing this module never opens a database, reads market data or writes output.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

ONE_SESSION_FLAGS = frozenset({"D1", "D2", "D3", "D4", "DU"})
TARGET_LINK_TYPES = frozenset({"LC", "LU", "LS"})


@dataclass(frozen=True)
class IdentityResult:
    status: str
    gvkey: str | None = None
    permno: int | None = None
    permco: int | None = None


@dataclass(frozen=True)
class Window:
    baseline: date
    sessions: tuple[date, ...]


@dataclass(frozen=True)
class ReturnResult:
    status: str
    cumulative: Decimal | None = None


def positive_integer(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or result <= 0 or result != result.to_integral_value():
        return None
    return int(result)


def eligibility(row: dict[str, Any]) -> str:
    """Separate clearly ineligible observations from incomplete classifications."""
    fields = (
        "usincflg",
        "securitytype",
        "securitysubtype",
        "primaryexch",
        "issuertype",
        "sharetype",
        "conditionaltype",
        "tradingstatusflg",
    )
    values = {key: str(row.get(key) or "").strip().upper() for key in fields}
    if (
        values["usincflg"] == "N"
        or values["securitytype"] not in {"", "N/A", "X", "EQTY"}
        or values["securitysubtype"] not in {"", "N/A", "X", "COM"}
        or values["primaryexch"] not in {"", "N/A", "X", "N", "A", "Q"}
        or values["conditionaltype"] not in {"", "N/A", "X", "RW"}
        or values["tradingstatusflg"] not in {"", "N/A", "X", "A"}
    ):
        return "INELIGIBLE"
    if any(value in {"", "N/A", "X"} for value in values.values()):
        return "UNRESOLVED"
    if values["usincflg"] != "Y":
        return "UNRESOLVED"
    if (values["issuertype"] in {"CORP", "ACOR"} and values["sharetype"] == "NS") or (
        values["issuertype"] == "REIT" and values["sharetype"] in {"NS", "SB"}
    ):
        return "ELIGIBLE"
    return "INELIGIBLE"


def resolve_identity(rows: list[dict[str, Any]]) -> IdentityResult:
    """Require a unique fully specified dated company and security identity."""
    if not rows:
        return IdentityResult("NO_DATED_CANDIDATE")
    identities: set[tuple[str, int, int]] = set()
    uncertain = False
    for row in rows:
        gvkey = str(row.get("gvkey") or "").strip()
        link_type = str(row.get("linktype") or "").strip().upper()
        linked_no = positive_integer(row.get("lpermno"))
        linked_co = positive_integer(row.get("lpermco"))
        history_no = positive_integer(row.get("permno"))
        history_co = positive_integer(row.get("permco"))
        if (
            not gvkey
            or link_type not in TARGET_LINK_TYPES
            or None in (linked_no, linked_co, history_no, history_co)
        ):
            uncertain = True
            continue
        if linked_no != history_no or linked_co != history_co:
            uncertain = True
            continue
        status = eligibility(row)
        if status == "UNRESOLVED":
            uncertain = True
        elif status == "ELIGIBLE":
            assert linked_no is not None and linked_co is not None
            identities.add((gvkey, linked_no, linked_co))
    if uncertain:
        return IdentityResult("INCOMPLETE_DATED_CANDIDATE")
    if not identities:
        return IdentityResult("NO_ELIGIBLE_DATED_SECURITY")
    if len(identities) != 1:
        return IdentityResult("AMBIGUOUS_DATED_SECURITY")
    gvkey, permno, permco = next(iter(identities))
    return IdentityResult("RESOLVED_FOR_PILOT_ONLY", gvkey, permno, permco)


def session_window(sessions: list[date], anchor: date, horizon: int = 21) -> Window:
    if horizon <= 0 or any(not isinstance(value, date) for value in sessions):
        raise ValueError("INVALID_CALENDAR_INPUT")
    ordered = sorted(sessions)
    if len(set(ordered)) != len(ordered):
        raise ValueError("DUPLICATE_CALENDAR_SESSION")
    after = [day for day in ordered if day > anchor]
    if len(after) < horizon + 1:
        raise ValueError("INCOMPLETE_CALENDAR_WINDOW")
    return Window(after[0], tuple(after[1 : horizon + 1]))


def compound_window(window: Window, rows: list[dict[str, Any]]) -> ReturnResult:
    """Compound only complete, contiguous one-session total-return observations."""
    if len(rows) != len(window.sessions):
        return ReturnResult("MISSING_OR_EXTRA_DAILY_OBSERVATIONS")
    by_day: dict[date, dict[str, Any]] = {}
    for row in rows:
        day = row.get("dlycaldt")
        if not isinstance(day, date) or day in by_day:
            return ReturnResult("INVALID_OR_DUPLICATE_DAILY_DATE")
        by_day[day] = row
    if set(by_day) != set(window.sessions):
        return ReturnResult("MISSING_OR_EXTRA_DAILY_OBSERVATIONS")
    growth = Decimal(1)
    previous = window.baseline
    for index, day in enumerate(window.sessions):
        row = by_day[day]
        if row.get("dlyprevdt") != previous:
            return ReturnResult("NONCONTIGUOUS_RETURN_SPAN")
        if str(row.get("dlyretmissflg") or "").strip().upper() != "NA":
            return ReturnResult("MISSING_OR_UNRESOLVED_RETURN_FLAG")
        if str(row.get("dlyretdurflg") or "").strip().upper() not in ONE_SESSION_FLAGS:
            return ReturnResult("MULTIPERIOD_OR_UNRESOLVED_RETURN")
        if any(
            str(row.get(name) or "").strip().upper() != "TR"
            for name in ("dlyprcflg", "dlyprevprcflg")
        ):
            return ReturnResult("NONTRADE_OR_UNRESOLVED_PRICE_BASIS")
        try:
            value = Decimal(str(row.get("dlyret")))
        except (InvalidOperation, ValueError):
            return ReturnResult("INVALID_DAILY_RETURN")
        if not value.is_finite() or value < -1:
            return ReturnResult("INVALID_DAILY_RETURN")
        if value == -1 and index + 1 < len(window.sessions):
            return ReturnResult("TOTAL_LOSS_BEFORE_WINDOW_END_UNRESOLVED")
        growth *= Decimal(1) + value
        previous = day
    return ReturnResult("COMPLETE_DESCRIPTIVE_WINDOW", growth - Decimal(1))
