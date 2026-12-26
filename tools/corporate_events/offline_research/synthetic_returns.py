"""Unregistered synthetic examples. No data adapters, files or operational imports."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Literal

HORIZON = 21
BUFFER = timedelta(seconds=900)


class Unresolved(ValueError):
    """The scenario does not determine the requested wealth calculation."""


@dataclass(frozen=True)
class Quote:
    price: Fraction | None
    basis: Literal["RAW_OPEN", "ADJUSTED"] = "RAW_OPEN"
    suspended: bool = False


@dataclass(frozen=True)
class Action:
    at: datetime
    action_id: str
    kind: Literal["SPLIT", "STOCK_DIVIDEND", "CASH_ENTITLEMENT", "SETTLE", "TERMINAL"]
    amount: Fraction | None
    sequence: int | None = None
    claim_id: str | None = None


@dataclass(frozen=True)
class Fixture:
    calendar: tuple[datetime, ...]
    equity: Mapping[datetime, Quote]
    benchmark_wealth: Mapping[datetime, Fraction]
    actions: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Measurement:
    boundaries: tuple[datetime, ...]
    stock_wealth: tuple[Fraction, ...]
    market_wealth: tuple[Fraction, ...]
    stock_increments: tuple[Fraction, ...]
    market_increments: tuple[Fraction, ...]
    car: Fraction
    compounded_difference: Fraction


def require_aware(time: datetime) -> None:
    if time.utcoffset() is None:
        raise Unresolved("TIME_ZONE_UNRESOLVED")


def boundaries_for(
    calendar: tuple[datetime, ...],
    public_bound: datetime,
    classification_bound: datetime,
    entry: datetime,
) -> tuple[datetime, ...]:
    for instant in (*calendar, public_bound, classification_bound, entry):
        require_aware(instant)
    if any(a >= b for a, b in zip(calendar[:-1], calendar[1:], strict=True)):
        raise Unresolved("CALENDAR_NOT_STRICTLY_ORDERED")
    threshold = max(public_bound, classification_bound) + BUFFER
    index = next((i for i, opening in enumerate(calendar) if opening > threshold), None)
    if index is None or calendar[index] != entry:
        raise Unresolved("ENTRY_NOT_FIRST_ELIGIBLE_OPEN")
    result = calendar[index : index + HORIZON + 1]
    if len(result) != HORIZON + 1:
        raise Unresolved("RIGHT_CENSORED_HORIZON")
    return result


def valid_open(calendar: Fixture, time: datetime) -> Fraction:
    quote = calendar.equity.get(time)
    if quote is None or quote.suspended or quote.price is None or quote.price <= 0:
        raise Unresolved("NO_VALID_TRADABLE_OPEN")
    if quote.basis != "RAW_OPEN":
        raise Unresolved("PRICE_BASIS_UNRESOLVED")
    return quote.price


def order_actions(
    actions: Sequence[Action],
    boundaries: tuple[datetime, ...],
) -> dict[datetime, list[Action]]:
    groups: dict[datetime, list[Action]] = defaultdict(list)
    ids: set[str] = set()
    valid = set(boundaries[1:])
    for action in actions:
        require_aware(action.at)
        if action.kind == "TERMINAL" and action.at <= boundaries[0]:
            raise Unresolved("TERMINATED_BEFORE_ENTRY")
        if action.at <= boundaries[0] or action.at > boundaries[-1]:
            continue
        if action.at not in valid:
            raise Unresolved("ACTION_BOUNDARY_UNRESOLVED")
        if not action.action_id or action.action_id in ids:
            raise Unresolved("DUPLICATE_ACTION")
        ids.add(action.action_id)
        groups[action.at].append(action)
    for group in groups.values():
        if len(group) > 1:
            keys = [action.sequence for action in group]
            if None in keys or len(set(keys)) != len(keys):
                raise Unresolved("ACTION_ORDER_UNRESOLVED")
            group.sort(key=lambda action: action.sequence or 0)
    return groups


@dataclass
class Position:
    shares: Fraction
    cash: Fraction
    outstanding: dict[str, Fraction]
    recognized: set[str]

    def apply(self, action: Action) -> None:
        amount = action.amount
        if action.kind == "SETTLE":
            if action.claim_id is None or action.claim_id not in self.outstanding:
                raise Unresolved("SETTLEMENT_WITHOUT_ENTITLEMENT")
            value = self.outstanding[action.claim_id]
            if amount is not None and amount != value:
                raise Unresolved("CLAIM_SETTLEMENT_MISMATCH")
            self.cash += self.outstanding.pop(action.claim_id)
            return
        if self.shares <= 0:
            raise Unresolved("ACTION_WITHOUT_OPEN_POSITION")
        if action.kind == "TERMINAL" and amount is None:
            raise Unresolved("TERMINAL_PROCEEDS_UNRESOLVED")
        if amount is None or amount < 0:
            raise Unresolved("ACTION_TERMS_UNRESOLVED")
        if action.kind == "SPLIT":
            if amount == 0:
                raise Unresolved("INVALID_SPLIT_RATIO")
            self.shares *= amount
        elif action.kind == "STOCK_DIVIDEND":
            self.shares *= 1 + amount
        elif action.kind == "CASH_ENTITLEMENT":
            if not action.claim_id or action.claim_id in self.recognized:
                raise Unresolved("DUPLICATE_OR_UNIDENTIFIED_ENTITLEMENT")
            self.recognized.add(action.claim_id)
            self.outstanding[action.claim_id] = amount * self.shares
        elif action.kind == "TERMINAL":
            self.cash += amount * self.shares
            self.shares = Fraction(0)
        else:
            raise Unresolved("UNSUPPORTED_ACTION")


def measure(
    fixture: Fixture,
    public_bound: datetime,
    classification_bound: datetime,
    entry: datetime,
    *,
    convention: Literal["SYNTHETIC_NOMINAL_CASH_AND_FIXED_FACE_CLAIMS"],
) -> Measurement:
    if convention != "SYNTHETIC_NOMINAL_CASH_AND_FIXED_FACE_CLAIMS":
        raise Unresolved("ACCOUNTING_CONVENTION_REQUIRED")
    bounds = boundaries_for(fixture.calendar, public_bound, classification_bound, entry)
    if any(t not in fixture.benchmark_wealth or fixture.benchmark_wealth[t] <= 0 for t in bounds):
        raise Unresolved("BENCHMARK_OPEN_ALIGNMENT_UNRESOLVED")
    market = tuple(fixture.benchmark_wealth[t] / fixture.benchmark_wealth[entry] for t in bounds)
    actions = order_actions(fixture.actions, bounds)
    position = Position(1 / valid_open(fixture, entry), Fraction(0), {}, set())
    wealth = [Fraction(1)]
    for boundary in bounds[1:]:
        for action in actions.get(boundary, []):
            position.apply(action)
        marked = position.shares * valid_open(fixture, boundary) if position.shares else Fraction(0)
        value = position.cash + marked + sum(position.outstanding.values(), Fraction(0))
        if value <= 0:
            raise Unresolved("TOTAL_EXTINCTION_CONVENTION_UNAPPROVED")
        wealth.append(value)
    stock_delta = tuple(b / a - 1 for a, b in zip(wealth[:-1], wealth[1:], strict=True))
    market_delta = tuple(b / a - 1 for a, b in zip(market[:-1], market[1:], strict=True))
    car = sum((a - b for a, b in zip(stock_delta, market_delta, strict=True)), Fraction(0))
    return Measurement(
        bounds,
        tuple(wealth),
        market,
        stock_delta,
        market_delta,
        car,
        wealth[-1] - market[-1],
    )


def shared_intervals(first: Measurement, second: Measurement) -> int:
    """Report overlap of identical opening intervals. No independent-window inference."""
    one = set(zip(first.boundaries[:-1], first.boundaries[1:], strict=True))
    two = set(zip(second.boundaries[:-1], second.boundaries[1:], strict=True))
    return len(one & two)
