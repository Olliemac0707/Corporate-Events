"""Hand-calculated fixtures and offline frame/cache behavior."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction as F
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

from tools.corporate_events.offline_research import acquisition_preview as preview
from tools.corporate_events.offline_research import sec_frame as frame
from tools.corporate_events.offline_research.synthetic_returns import (
    Action,
    Fixture,
    Measurement,
    Quote,
    Unresolved,
    measure,
    shared_intervals,
)

CONVENTION: Final = "SYNTHETIC_NOMINAL_CASH_AND_FIXED_FACE_CLAIMS"


def tape() -> Fixture:
    first = datetime(2000, 1, 3, 9, 30, tzinfo=UTC)
    calendar = tuple(first + timedelta(days=x) for x in range(26))
    return Fixture(calendar, {t: Quote(F(100)) for t in calendar}, {t: F(100) for t in calendar})


def run(fixture: Fixture, index: int = 1) -> Measurement:
    entry = fixture.calendar[index]
    ready = entry - timedelta(hours=1)
    return measure(fixture, ready, ready, entry, convention=CONVENTION)


def test_timing_gap_and_car_distinct_from_wealth() -> None:
    fixture = tape()
    t = fixture.calendar
    eq = {**fixture.equity, t[0]: Quote(F(80)), t[2]: Quote(F(110))}
    eq.update({date: Quote(F(99)) for date in t[3:]})
    result = run(replace(fixture, equity=eq))
    assert len(result.boundaries) == 22 and result.boundaries[-1] == t[22]
    assert result.stock_increments[:3] == (F(1, 10), F(-1, 10), F(0))
    assert result.car == 0 and result.compounded_difference == F(-1, 100)
    invalid_entry = t[1] - timedelta(minutes=15)
    with pytest.raises(Unresolved, match="ENTRY_NOT_FIRST"):
        measure(fixture, invalid_entry, invalid_entry, t[1], convention=CONVENTION)
    with pytest.raises(Unresolved, match="ENTRY_NOT_FIRST"):
        measure(fixture, t[1] - timedelta(hours=1), t[1], t[1], convention=CONVENTION)


def test_action_order_splits_settlement_and_terminal_cash() -> None:
    fixture = tape()
    t = fixture.calendar
    actions = (
        Action(t[2], "split", "SPLIT", F(2), sequence=1),
        Action(t[2], "ex", "CASH_ENTITLEMENT", F(1), sequence=2, claim_id="div"),
        Action(t[3], "pay", "SETTLE", None, claim_id="div"),
        Action(t[4], "reverse", "SPLIT", F(1, 4), sequence=1),
        Action(t[4], "bonus", "STOCK_DIVIDEND", F(1), sequence=2),
        Action(t[5], "close", "TERMINAL", F(73)),
    )
    eq = {**fixture.equity, t[2]: Quote(F(49)), t[3]: Quote(F(49)), t[4]: Quote(F(98))}
    for boundary in t[5:]:
        eq.pop(boundary)
    source = replace(fixture, equity=eq, actions=actions)
    result = run(source)
    assert result.stock_wealth[:5] == (F(1), F(1), F(1), F(1), F(3, 4))
    assert result.stock_wealth[-1] == F(3, 4) and result.car == F(-1, 4)
    other = (replace(actions[0], sequence=None), *actions[1:])
    with pytest.raises(Unresolved, match="ACTION_ORDER"):
        run(replace(source, actions=other))
    with pytest.raises(Unresolved, match="TERMINAL_PROCEEDS"):
        run(replace(source, actions=(*actions[:-1], replace(actions[-1], amount=None))))
    with pytest.raises(Unresolved, match="PRICE_BASIS"):
        run(replace(source, equity={**eq, t[2]: Quote(F(49), "ADJUSTED")}))


def test_refuse_unverified_observations_and_double_count() -> None:
    fixture = tape()
    t = fixture.calendar
    with pytest.raises(Unresolved, match="RIGHT_CENSORED"):
        run(replace(fixture, calendar=t[:22]))
    with pytest.raises(Unresolved, match="BENCHMARK_OPEN_ALIGNMENT"):
        run(replace(fixture, benchmark_wealth={x: F(100) for x in t if x != t[8]}))
    with pytest.raises(Unresolved, match="NO_VALID_TRADABLE_OPEN"):
        run(replace(fixture, equity={**fixture.equity, t[1]: Quote(F(100), suspended=True)}))
    with pytest.raises(Unresolved, match="NO_VALID_TRADABLE_OPEN"):
        run(replace(fixture, equity={**fixture.equity, t[7]: Quote(None)}))
    ex = Action(t[2], "div1", "CASH_ENTITLEMENT", F(1), claim_id="same")
    with pytest.raises(Unresolved, match="DUPLICATE_OR_UNIDENTIFIED_ENTITLEMENT"):
        run(replace(fixture, actions=(ex, replace(ex, at=t[3], action_id="dup"))))
    with pytest.raises(Unresolved, match="TOTAL_EXTINCTION"):
        run(replace(fixture, actions=(Action(t[2], "cash", "TERMINAL", F(0)),)))
    with pytest.raises(Unresolved, match="TERMINATED_BEFORE_ENTRY"):
        run(replace(fixture, actions=(Action(t[1], "cash", "TERMINAL", F(85)),)))
    late = Action(t[2] + timedelta(seconds=1), "ambiguous", "SPLIT", F(2))
    with pytest.raises(Unresolved, match="ACTION_BOUNDARY"):
        run(replace(fixture, actions=(late,)))


def test_overlapping_windows_measured_separately() -> None:
    fixture = tape()
    assert shared_intervals(run(fixture), run(fixture, 3)) == 19
    assert run(fixture, 3).car == 0


def entry(i: int, form: str, filed: str = "2010-01-02", cik: str = "10") -> Any:
    return SimpleNamespace(
        form=form,
        cik=cik,
        filed=filed,
        filename=f"edgar/data/{cik}/0000000010-10-{i:06}.txt",
    )


def test_frame_quarter_resume_dedup_routes_and_weights() -> None:
    aliases = {"8-K": "8-K", "8-K-A": "8-K/A", "10-Q": "10-Q", "4": "4"}
    with sqlite3.connect(":memory:") as db:
        frame.binding(db, {"version": 1})
        rows = [
            entry(1, "8-K"),
            entry(2, "8-K"),
            entry(3, "8-K-A"),
            entry(4, "10-Q"),
            entry(5, "8-K", "2016-01-02"),
            entry(6, "4"),
        ]
        frame.ingest(db, 2010, 1, "digest", rows, aliases)
        frame.ingest(db, 2010, 2, "next", [rows[0], entry(4, "10-Q", cik="11")], aliases)
        frame.ingest(db, 2010, 2, "next", [], aliases)
        with pytest.raises(ValueError, match="Quarter receipt"):
            frame.ingest(db, 2010, 2, "changed", [], aliases)
        selected, counts = frame.draw(db, 1)
        assert frame.draw(db, 1) == (selected, counts)
        assert sum(r["population"] for r in counts) == 4
        assert next(x for x in selected if x["stratum"] == "8-K")["probability"] == {
            "numerator": 1,
            "denominator": 2,
        }
        assert next(x for x in selected if x["stratum"] == "8-K/A")["source_role"] == (
            "AMENDMENT_CONTEXT"
        )
        conflict = next(x for x in selected if x["selection_state"] == "UNRESOLVED")
        assert conflict["url"] is None and len(conflict["source_records"]) == 2


def test_frame_quarter_transaction_rolls_back() -> None:
    with sqlite3.connect(":memory:") as db:
        frame.binding(db, {"version": 1})

        def fail() -> Any:
            yield entry(1, "8-K")
            raise RuntimeError("simulated interruption")

        with pytest.raises(RuntimeError, match="interruption"):
            frame.ingest(db, 2010, 1, "hash", fail(), {"8-K": "8-K"})
        assert db.execute("SELECT COUNT(*) FROM quarters").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM records").fetchone() == (0,)


def test_resume_cache_and_budget(tmp_path: Path) -> None:
    body = b"artificial complete submission"
    digest = hashlib.sha256(body).hexdigest()
    locator = f"objects/sha256/{digest[:2]}/{digest}"
    location = tmp_path / locator
    location.parent.mkdir(parents=True)
    location.write_bytes(body)
    state_path = tmp_path / "state.json"
    state_path.write_bytes(b"synthetic fixture receipt")
    receipt = (
        state_path,
        {
            "status": "COMPLETED_SOURCE_VALIDATION_ONLY",
            "attempts": [
                {
                    "outcome": "SOURCE_VALIDATED",
                    "url": "u1",
                    "locator": locator,
                    "sha256": digest,
                    "bytes": len(body),
                    "validation": {"accession": "a"},
                }
            ],
        },
    )
    items: list[dict[str, Any]] = [
        {"url": "u1", "accession": "a"},
        {"url": "u2", "accession": "b"},
        {"url": None, "accession": "c"},
        {"url": "u3", "accession": "d"},
    ]
    before = {"u1": 1, "u2": 3}
    rows = preview.resume_rows(items, [receipt], before)
    assert [row["status"] for row in rows] == [
        "VERIFIED_CACHE_REUSE",
        "PRIOR_FAILURE_OR_UNRECONCILED_ATTEMPT",
        "UNRESOLVED_ACCESSION_METADATA",
        "PENDING_NO_MATCH_FOUND_IN_CHECKED_RECEIPTS",
    ]
    assert rows[1]["scheduler_attempts_before"] == 3 and rows[1]["new_requests_authorized"] == 0
    location.write_bytes(b"bad")
    assert preview.resume_rows(items, [receipt], before)[0]["status"] == "UNRESOLVED_CACHE_VERSION"
