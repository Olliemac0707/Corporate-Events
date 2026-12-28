"""Execute a hash-bound, fresh synthetic-only oracle evaluation."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path
from statistics import NormalDist
from time import perf_counter
from typing import Any

import numpy as np

from .synthetic_inference import FAMILY_ALPHA, Design, Floats
from .synthetic_inference_candidates import (
    Exposure,
    ExposureModel,
    build_exposure,
    holding_day_variance,
    taper_kernel,
)
from .synthetic_returns import HORIZON

METHOD_NAMES = ("exposure", "holding_day", "session10a", "oracle")
NORMAL = NormalDist()


@dataclass(frozen=True)
class Scenario:
    name: str
    actions: int
    firms: int
    sessions: int
    bunch: int
    concentrated: bool
    heteroskedastic: bool
    market: float
    sector: float
    issuer: float
    memory: int
    tail_df: int
    cross: float
    market_drift: float
    layout_seed: int
    evaluation_seed: int

    def layout(self) -> Design:
        rng = np.random.default_rng(self.layout_seed)
        firms = np.arange(self.firms, dtype=np.int64)
        extra = self.actions - self.firms
        ranks = np.arange(1, self.firms + 1, dtype=np.float64)
        weights = ranks**(-1.3) if self.concentrated else np.ones(self.firms)
        groups = np.concatenate((firms, rng.choice(firms, extra, p=weights / weights.sum())))
        if self.bunch:
            dates = rng.choice(self.sessions - HORIZON + 1, self.bunch, replace=False)
            entry = rng.choice(dates, self.actions)
        else:
            entry = rng.choice(
                self.sessions - HORIZON + 1,
                self.actions, replace=self.actions > self.sessions - HORIZON + 1,
            )
        return Design(groups, entry, groups % 5, self.sessions)

    def idio_sd(self) -> Floats:
        firms = np.arange(self.firms)
        scale = np.where(firms % 4 == 0, 1.7, 0.65) if self.heteroskedastic else np.ones(self.firms)
        return scale / math.sqrt(HORIZON)


def ma_quadratic(exposure: Floats, memory: int) -> float:
    """Oracle quadratic under a unit-variance moving average of iid innovations."""
    independent_innovation_weights = (
        np.convolve(row, np.ones(memory)) / math.sqrt(memory)
        for row in exposure.reshape(-1, exposure.shape[-1])
    )
    return math.fsum(float(w @ w) for w in independent_innovation_weights)


def oracle_variance(s: Scenario, x: Exposure) -> float:
    """Known DGP covariance, conditional on event layout and the total action denominator."""
    issuer = s.issuer**2 * np.sum(x.entries_by_issuer**2)
    idio = np.sum(x.by_issuer**2 * s.idio_sd()[:, None]**2)
    effective_market = s.market * s.market_drift * x.total + s.cross * s.sector * x.total
    market = ma_quadratic(effective_market, s.memory) / HORIZON
    sector = (
        (1 - s.cross**2) * s.sector**2 * ma_quadratic(x.by_sector, s.memory) / HORIZON
    )
    return float((issuer + idio + market + sector) / x.n**2)


def random_unit(rng: np.random.Generator, shape: tuple[int, ...], df: int) -> Floats:
    if df:
        return rng.standard_t(df, size=shape) * math.sqrt((df - 2) / df)
    return rng.standard_normal(shape)


def moving_unit(
    rng: np.random.Generator, shape: tuple[int, ...], memory: int, df: int
) -> Floats:
    draws = random_unit(rng, (*shape[:-1], shape[-1] + memory - 1), df)
    if memory == 1:
        return draws
    widths = [(0, 0)] * (draws.ndim - 1) + [(1, 0)]
    prefix = np.pad(np.cumsum(draws, axis=-1), widths)
    return (prefix[..., memory:] - prefix[..., :-memory]) / math.sqrt(memory)


def observed_factors(
    s: Scenario, rng: np.random.Generator, n: int, length: int, *, drift: float
) -> tuple[Floats, Floats]:
    market = moving_unit(rng, (n, length), s.memory, s.tail_df)
    sector = moving_unit(rng, (n, 5, length), s.memory, s.tail_df)
    sector *= math.sqrt(1 - s.cross**2)
    sector += s.cross * market[:, None, :]
    return market * (s.market * drift / math.sqrt(HORIZON)), sector * (
        s.sector / math.sqrt(HORIZON)
    )


@dataclass(frozen=True)
class Comparator:
    """Estimate the two new methods plus the fixed baseline on common draws."""

    scenario: Scenario
    design: Design
    exposure: Exposure
    model: ExposureModel
    kernel: Floats
    holding_lag: int

    def estimate(
        self, daily: Floats, residual: Floats, market: Floats, sector: Floats,
        seconds: dict[str, float] | None = None,
    ) -> tuple[Floats, tuple[Floats, Floats, Floats], int]:
        tick = perf_counter()
        ends = self.design.entry + HORIZON
        cumulative = np.pad(np.cumsum(daily, axis=-1), ((0, 0), (0, 0), (1, 0)))
        event = (
            cumulative[:, self.design.firm, ends]
            - cumulative[:, self.design.firm, self.design.entry]
        )
        estimate = event.mean(axis=1)
        if seconds is not None:
            seconds["shared_event_mean"] += perf_counter() - tick
        tick = perf_counter()
        a, boundary = self.model.variance(residual, market, sector)
        if seconds is not None:
            seconds["exposure"] += perf_counter() - tick
        tick = perf_counter()
        b = holding_day_variance(self.exposure, daily, estimate, self.holding_lag)
        if seconds is not None:
            seconds["holding_day"] += perf_counter() - tick
        tick = perf_counter()
        u = event - estimate[:, None]
        old = np.sum((u @ self.kernel) * u, axis=1) / self.exposure.n**2
        if seconds is not None:
            seconds["session10a"] += perf_counter() - tick
        return estimate, (a, b, old), int(np.count_nonzero(boundary))

    def draw(
        self, n: int, calibration_t: int, idio_t: int, rng: np.random.Generator,
        seconds: dict[str, float],
    ) -> tuple[Floats, tuple[Floats, Floats, Floats], int]:
        tick = perf_counter()
        s = self.scenario
        issuer = random_unit(rng, (n, s.firms), s.tail_df) * (s.issuer / HORIZON)
        sigma = s.idio_sd()[None, :, None]
        residual = random_unit(rng, (n, s.firms, idio_t), s.tail_df) * sigma + issuer[:, :, None]
        market, sector = observed_factors(s, rng, n, calibration_t, drift=1)
        actual_market, actual_sector = observed_factors(s, rng, n, s.sessions, drift=s.market_drift)
        daily = random_unit(rng, (n, s.firms, s.sessions), s.tail_df) * sigma
        daily += issuer[:, :, None] + actual_market[:, None, :] + actual_sector[
            :, np.arange(s.firms) % 5, :
        ]
        seconds["shared_generation"] += perf_counter() - tick
        return self.estimate(daily, residual, market, sector, seconds)


def wilson(k: int, n: int, z: float) -> tuple[float, float]:
    """Wilson score interval or one-sided limit according to the supplied critical value."""
    if not n:
        return 0.0, 1.0
    p = k / n
    d = 1 + z**2 / n
    m = (p + z**2 / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / d
    return (max(0.0, m - h), min(1.0, m + h))


def summarize(
    estimates: Floats, variance: Floats, oracle: float, effects: list[float], z_gate: float
) -> dict[str, Any]:
    n = len(estimates)
    finite = np.isfinite(variance)
    valid = finite & (variance > 0)
    observed = int(valid.sum())
    se = np.sqrt(variance, where=valid, out=np.full_like(variance, np.nan))
    null_t = estimates / se
    critical = NORMAL.inv_cdf(1 - FAMILY_ALPHA / 2)
    rejections = int(np.count_nonzero(np.abs(null_t) > critical))
    rate = rejections / n
    conditional = rejections / observed if observed else None
    ci = wilson(rejections, n, NORMAL.inv_cdf(0.975))
    limits = wilson(rejections, n, z_gate)
    kept = variance[valid]
    stats = null_t[valid]
    empirical = float(estimates.var(ddof=1))
    power = {}
    for effect in effects:
        count = int(np.count_nonzero(np.abs((estimates + effect) / se) > critical))
        power[str(effect)] = {
            "reject": count, "all_draws_rate": count / n,
            "valid_draws_rate": count / observed if observed else None,
            "wilson_95": wilson(count, n, NORMAL.inv_cdf(0.975)),
        }
    return {
        "n": n, "valid": observed, "invalid": n - observed,
        "nonfinite": int((~finite).sum()), "nonpositive": int((finite & (variance <= 0)).sum()),
        "reject": rejections, "type1_all_draws": rate, "type1_valid_draws": conditional,
        "mcse_all_draws": math.sqrt(rate * (1 - rate) / n),
        "mcse_valid_draws": (
            math.sqrt(conditional * (1 - conditional) / observed)
            if conditional is not None else None
        ),
        "type1_wilson_95": ci,
        "type1_valid_wilson_95": wilson(rejections, observed, NORMAL.inv_cdf(0.975)),
        "gate_bounds": limits, "coverage_all_draws": (observed - rejections) / n,
        "coverage_valid_draws": (observed - rejections) / observed if observed else None,
        "estimated_variance_valid_mean": float(kept.mean()) if observed else None,
        "estimated_variance_finite_mean": float(variance[finite].mean()) if finite.any() else None,
        "variance_ratio_valid": float(kept.mean() / oracle) if observed else None,
        "variance_bias_valid": float(kept.mean() - oracle) if observed else None,
        "estimated_se_valid_mean": float(se[valid].mean()) if observed else None,
        "se_bias_valid": float(se[valid].mean() - math.sqrt(oracle)) if observed else None,
        "empirical_estimate_variance": empirical, "empirical_to_oracle": empirical / oracle,
        "null_stat_sd": float(stats.std(ddof=1)) if observed > 1 else None,
        "null_stat_quantiles": (
            np.quantile(stats, [0.005, 0.5, 0.995]).tolist() if observed else None
        ),
        "power": power,
    }


def read_verified_manifest(path: Path) -> dict[str, Any]:
    base = path.resolve().parent
    registry = json.loads(path.read_bytes())
    for name, expected in registry["sha256"].items():
        item = (base / name).resolve()
        if hashlib.sha256(item.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Frozen input digest mismatch: {name}")
    plan: dict[str, Any] = json.loads((base / registry["scenario_manifest"]).read_bytes())
    return plan


def evaluate_scenario(s: Scenario, plan: dict[str, Any], z_gate: float) -> dict[str, Any]:
    counts = plan["replicates"]
    gate = plan["gates"]
    effects = plan["effects"]
    tick = perf_counter()
    d = s.layout()
    x = build_exposure(d)
    lag = min(math.ceil(3 * math.sqrt(s.sessions)), s.sessions - 1)
    compare = Comparator(s, d, x, ExposureModel.from_exposure(x, plan["exposure_lag"]),
                         taper_kernel(d), lag)
    oracle = oracle_variance(s, x)
    rng = np.random.default_rng(s.evaluation_seed)
    estimate = np.empty(counts)
    all_var = np.empty((3, counts))
    boundaries = 0
    seconds = dict.fromkeys((*METHOD_NAMES[:-1], "shared_generation", "shared_event_mean"), 0.0)
    for lo in range(0, counts, plan["batch"]):
        hi = min(lo + plan["batch"], counts)
        mu, variances, hits = compare.draw(
            hi - lo, plan["factor_days"], plan["issuer_days"], rng, seconds
        )
        estimate[lo:hi] = mu
        all_var[:, lo:hi] = variances
        boundaries += hits
    methods = {}
    rejected = {}
    for label, variance in zip(
        METHOD_NAMES, (*all_var, np.full(counts, oracle)), strict=True
    ):
        info = summarize(estimate, variance, oracle, effects, z_gate)
        flags = []
        if info["gate_bounds"][1] > gate["size_ceiling"]:
            flags.append("SIZE_NOT_ESTABLISHED")
        if info["invalid"] / counts > gate["invalid_ceiling"]:
            flags.append("INVALID_RATE")
        ratio = info["variance_ratio_valid"]
        if ratio is None or not gate["variance_ratio_min"] <= ratio <= gate["variance_ratio_max"]:
            flags.append("VARIANCE_CALIBRATION")
        if info["gate_bounds"][1] < gate["conservative_floor"]:
            flags.append("CONSERVATIVE")
        info["flags"] = flags
        methods[label] = info
        valid = np.isfinite(variance) & (variance > 0)
        se = np.sqrt(variance, where=valid, out=np.full_like(variance, np.nan))
        rejected[label] = np.abs(estimate) > NORMAL.inv_cdf(1 - FAMILY_ALPHA / 2) * se
    paired = {}
    for label in METHOD_NAMES[:-1]:
        diff = rejected[label].astype(np.int64) - rejected["oracle"].astype(np.int64)
        paired[label] = {"difference_vs_oracle": float(diff.mean()),
                         "mcse": float(diff.std(ddof=1) / math.sqrt(counts))}
    return {
        "name": s.name, "true_variance": oracle, "methods": methods, "paired_null": paired,
        "wall_seconds": perf_counter() - tick, "component_seconds": seconds,
        "issuer_boundary_count": boundaries,
        "holding_lag": lag, "effective_issuers": float(x.n**2 / np.sum(x.entries_by_issuer**2)),
        "max_issuer_share": float(x.entries_by_issuer.max() / x.n),
        "active_sessions": int(np.count_nonzero(x.total)),
        "maximum_simultaneous_actions": int(x.total.max()),
        "overlapping_cross_issuer_pairs": int(np.count_nonzero(
            np.triu((np.abs(np.subtract.outer(d.entry, d.entry)) < HORIZON)
                   & np.not_equal.outer(d.firm, d.firm), k=1)
        )),
    }


def evaluate(manifest: Path) -> dict[str, Any]:
    plan = read_verified_manifest(manifest)
    scenarios = [Scenario(**row) for row in plan["scenarios"]]
    z_gate = NORMAL.inv_cdf(1 - 0.05 / (2 * len(scenarios) * len(METHOD_NAMES)))
    with ProcessPoolExecutor(max_workers=plan["workers"]) as pool:
        all_rows = list(pool.map(evaluate_scenario, scenarios, repeat(plan), repeat(z_gate)))
    return {
        "scope": "SYNTHETIC_ONLY",
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "configuration": plan, "results": all_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    result = evaluate(args.manifest)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    main()

