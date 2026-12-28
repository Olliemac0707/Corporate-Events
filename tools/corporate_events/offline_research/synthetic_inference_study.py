"""Deterministic synthetic-only Monte Carlo and hypothetical planning grids."""

from __future__ import annotations

import json
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np

from .synthetic_inference import (
    FAMILY_ALPHA,
    Bools,
    Design,
    Floats,
    block_bootstrap_p,
    calendar_portfolio,
    holm,
    known_variance_power,
    mean_variances,
    portfolio_mean_variance,
    score_kernels,
)
from .synthetic_returns import HORIZON

SEED = 20261228
DRAWS = 3000
BOOTSTRAP_DRAWS = 399
SESSIONS = 420
BLOCK = 42
NORMAL = NormalDist()
CRITICAL = NORMAL.inv_cdf(1 - FAMILY_ALPHA / 2)


@dataclass(frozen=True)
class Scenario:
    name: str
    repeat: bool = False
    uneven: bool = False
    bunch: bool = False
    hetero: bool = False
    firm: float = 0.0
    market: float = 0.0
    sector: float = 0.0
    day: float = 0.0
    persistence: int = 1


SCENARIOS = (
    Scenario("independent_even_with_calendar_overlap"),
    Scenario("repeated_issuers", repeat=True, firm=0.75),
    Scenario("overlapping_common_market", market=0.65),
    Scenario("sector_shocks", sector=0.8),
    Scenario("announcement_date_bunching", bunch=True, day=0.8),
    Scenario("unequal_issuer_frequency", repeat=True, uneven=True, firm=0.75),
    Scenario("heteroskedastic_independent", hetero=True),
    Scenario("combined", True, True, True, True, 0.65, 0.45, 0.5, 0.4),
    Scenario("persistent_common_stress", True, True, True, True, 0.65, 0.45, 0.5, 0.4, 84),
)


def fixed_design(s: Scenario, rng: np.random.Generator) -> Design:
    n = 144
    if s.repeat:
        n_firms = 48
        firm = np.tile(np.arange(n_firms, dtype=np.int64), 3)
        if s.uneven:
            firm[n_firms:] = rng.choice(n_firms, n - n_firms, p=1 / np.arange(1, 49) / sum(
                1 / k for k in range(1, 49)
            ))
    else:
        firm = np.arange(n, dtype=np.int64)
    if s.bunch:
        anchors = rng.choice(SESSIONS - HORIZON + 1, 18, replace=False)
        entry = rng.choice(anchors, n)
    else:
        entry = rng.integers(0, SESSIONS - HORIZON + 1, n)
    return Design(firm, entry, firm % 6, SESSIONS)


def daily_draws(s: Scenario, d: Design, n: int, rng: np.random.Generator) -> Floats:
    days = d.entry[:, None] + np.arange(HORIZON)
    scales = np.where(d.firm % 3 == 0, 2.5, 0.65) if s.hetero else np.ones(d.entry.size)
    daily = rng.normal(size=(n, d.entry.size, HORIZON)) * scales[None, :, None]
    daily /= np.sqrt(HORIZON)
    if s.firm:
        firm = rng.normal(size=(n, int(d.firm.max()) + 1))
        daily += s.firm * firm[:, d.firm, None] / HORIZON
    if s.day:
        entry = rng.normal(size=(n, d.sessions))
        daily += s.day * entry[:, d.entry, None] / HORIZON
    if s.market:
        if s.persistence > 1:
            innovations = rng.normal(size=(n, d.sessions + s.persistence - 1))
            prefix = np.pad(np.cumsum(innovations, axis=1), ((0, 0), (1, 0)))
            market = (prefix[:, s.persistence:] - prefix[:, :-s.persistence]) / s.persistence**0.5
        else:
            market = rng.normal(size=(n, d.sessions))
        daily += s.market * market[:, days] / np.sqrt(HORIZON)
    if s.sector:
        sector = rng.normal(size=(n, 6, d.sessions))
        daily += s.sector * sector[:, d.sector[:, None], days] / np.sqrt(HORIZON)
    return daily


def report_rejections(reject: Bools, valid: Bools) -> dict[str, int | float | None]:
    trials = int(valid.sum())
    count = int(np.count_nonzero(reject & valid))
    if not trials:
        return {"reject": count, "valid": trials, "rate": None, "wilson_upper": None}
    rate = count / trials
    comparisons = len(SCENARIOS) * 8
    z = NORMAL.inv_cdf(1 - 0.05 / comparisons)
    d = 1 + z**2 / trials
    upper = (rate + z**2 / (2 * trials) + z * (
        rate * (1 - rate) / trials + z**2 / (4 * trials**2)
    )**0.5) / d
    return {
        "reject": count, "valid": trials, "rate": rate, "wilson_upper": upper,
        "unconditional_reject_rate": count / len(valid), "invalid": len(valid) - trials,
    }


def nominal(estimate: Floats, var: Floats) -> dict[str, int | float | None]:
    valid = np.isfinite(var) & (var > 0)
    se = np.sqrt(var, where=valid, out=np.full_like(var, np.nan))
    return report_rejections(np.abs(estimate) > CRITICAL * se, valid)


def null_experiment() -> list[dict[str, object]]:
    rows = []
    for index, s in enumerate(SCENARIOS):
        seed = SEED + 100 * index
        d = fixed_design(s, np.random.default_rng(seed))
        daily = daily_draws(s, d, DRAWS, np.random.default_rng(seed + 1))
        event = daily.sum(axis=2)
        estimate = event.mean(axis=1)
        metrics = {
            name: nominal(estimate, v)
            for name, v in mean_variances(event, score_kernels(d)).items()
        }
        series, active = calendar_portfolio(daily, d)
        metrics["calendar_portfolio"] = nominal(*portfolio_mean_variance(series, active))
        p = block_bootstrap_p(event, d, BLOCK, BOOTSTRAP_DRAWS, np.random.default_rng(seed + 2))
        metrics["calendar_block_bootstrap"] = report_rejections(p <= FAMILY_ALPHA, np.isfinite(p))
        issuer_counts = np.bincount(d.firm)
        date_counts = np.bincount(d.entry)
        rows.append({
            "scenario": s.name, "seed": seed, "n": int(d.entry.size),
            "firms": int(np.count_nonzero(issuer_counts)),
            "entry_days": int(np.count_nonzero(date_counts)),
            "largest_firm_share": float(issuer_counts.max() / d.entry.size),
            "effective_firms": float(d.entry.size**2 / (issuer_counts**2).sum()),
            "effective_blocks": float(d.entry.size**2 / (np.bincount(d.entry // BLOCK)**2).sum()),
            "methods": metrics,
        })
    return rows


def power_grid() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    designs = ((40, None), (144, None), (300, None), (80, 0), (80, 2), (130, 6), (220, 12))
    for total, rare in designs:
        for design in ("iid", "repeated_distributed", "repeated_concentrated"):
            n0 = total - (rare or 0)
            if rare == 0:
                rows.append({
                    "n": total, "increase": rare, "design": design, "status": "unidentified",
                })
                continue
            index = np.arange(total)
            group = index // 3 if design != "iid" else index
            if rare and design == "repeated_concentrated":
                group[n0:] = n0 + 1
            elif rare and design == "repeated_distributed":
                group[n0:] = n0 + np.arange(rare)
            calendar = index // 8
            if rare and design == "repeated_concentrated":
                calendar[n0:] = total + 1
            covariance = np.eye(total)
            if design != "iid":
                covariance = (
                    0.55 * covariance + 0.30 * np.equal.outer(group, group)
                    + 0.15 * np.equal.outer(calendar, calendar)
                )
            if rare:
                volatility = np.where(index >= n0, 1.4, 1.0)
                covariance = covariance * np.multiply.outer(volatility, volatility)
            w = np.full(total, -1 / n0 if rare else 1 / total)
            if rare:
                w[n0:] = 1 / rare
            var = float(w @ covariance @ w)
            rows.append({
                "n": total, "increase": rare, "design": design,
                "increase_issuers": int(np.unique(group[n0:]).size) if rare else None,
                "known_sd": var**0.5,
                "power": {
                    str(effect): {
                        "one_percent": known_variance_power(effect, var, FAMILY_ALPHA),
                        "holm_first_step_reference": known_variance_power(
                            effect, var, FAMILY_ALPHA / 3
                        ),
                    }
                    for effect in (0.10, 0.25, 0.50, 0.75)
                },
            })
    return rows


def holm_experiment() -> list[dict[str, object]]:
    """Correlated standard-normal test statistics with valid marginal null p-values."""
    rng = np.random.default_rng(SEED + 9001)
    rows: list[dict[str, object]] = []
    for correlation in (0.0, 0.6):
        noise = (np.sqrt(correlation) * rng.normal(size=(10000, 1))
                 + np.sqrt(1 - correlation) * rng.normal(size=(10000, 3)))
        for shift in (0.0, 2.5, 4.0):
            marginal = any_rejected = first_rejected = false_reject = 0
            for x, y, z in noise + [shift, 0, 0]:
                values = tuple(2 * NORMAL.cdf(-abs(float(v))) for v in (x, y, z))
                a, b, c = holm(values)
                marginal += values[0] <= FAMILY_ALPHA
                any_rejected += a or b or c
                first_rejected += a
                false_reject += (a and shift == 0) or b or c
            rows.append({
                "correlation": correlation, "first_noncentrality": shift, "draws": 10000,
                "unadjusted_first": marginal / 10000, "holm_first": first_rejected / 10000,
                "holm_any": any_rejected / 10000, "holm_any_true_null": false_reject / 10000,
            })
    return rows


def selection_experiment() -> list[dict[str, object]]:
    """Paired outcomes on invented strata. No thresholds are inferred from a real frame."""
    rng = np.random.default_rng(SEED + 9002)
    n, draws = 180, 3000
    high = np.arange(n) % 3 == 0
    early = np.where(high, 0.65, 0.15)
    later = np.where(high, 0.12, 0.04)
    noise = rng.normal(size=(draws, n, HORIZON + 1)) / HORIZON**0.5
    stamp = noise[:, :, :HORIZON].sum(axis=2) + early + later
    day = noise[:, :, 1:].sum(axis=2) + later
    flags = rng.random(size=(6, draws, n))
    all_rows = np.ones((draws, n), dtype=np.bool_)
    precision = flags[0] < np.where(high, 0.75, 0.35)
    evidence = flags[1] < 0.7
    archive = flags[2] < np.where(high, 0.8, 0.45)
    classify = flags[3] < np.where(high, 0.64, 0.88)
    identity = flags[4] < np.where(high, 0.85, 0.56)
    mixed = np.where(precision, stamp, day)
    rows = []
    for name, mask, values in (
        ("oracle_same_clock", all_rows, stamp),
        ("missing_publication_random", evidence, stamp),
        ("nonrandom_archive", archive, stamp),
        ("all_day_only_one_session_later", all_rows, day),
        ("timestamp_qualified_stratum", precision, stamp),
        ("day_qualified_stratum_at_oracle_clock", ~precision, stamp),
        ("day_qualified_stratum_at_delayed_clock", ~precision, day),
        ("mixed_precision_clock", all_rows, mixed),
        ("classifications_unresolved", classify, stamp),
        ("identity_attrition", identity, stamp),
        ("combined_gates_and_clock", evidence & archive & classify & identity, mixed),
    ):
        sizes = mask.sum(axis=1)
        estimates = np.sum(np.where(mask, values, 0), axis=1) / sizes
        paired = estimates - stamp.mean(axis=1)
        marginal_sd = np.sqrt(
            np.sum(np.where(mask, (values - estimates[:, None])**2, 0), axis=1) / (sizes - 1)
        )
        rows.append({
            "setting": name, "mean_n": float(sizes.mean()), "mean_effect": float(estimates.mean()),
            "mean_paired_shift_from_oracle": float(paired.mean()),
            "sd_across_replications": float(estimates.std(ddof=1)),
            "mean_iid_se": float((marginal_sd / np.sqrt(sizes)).mean()),
        })
    return rows


def main() -> None:
    print(json.dumps({
        "classification": "SYNTHETIC FEASIBILITY ONLY",
        "configuration": {
            "seed": SEED, "null_replicates_each": DRAWS, "bootstrap_draws": BOOTSTRAP_DRAWS,
            "sessions": SESSIONS, "block_length": BLOCK, "holding_intervals": HORIZON,
            "nominal_family_alpha": FAMILY_ALPHA, "numpy": np.__version__,
        },
        "null_size": null_experiment(), "power": power_grid(),
        "holm": holm_experiment(), "selection": selection_experiment(),
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

