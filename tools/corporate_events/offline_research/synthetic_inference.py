"""In-memory inference tools for synthetic event-study fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import numpy.typing as npt

from .synthetic_returns import HORIZON

Floats = npt.NDArray[np.float64]
Ints = npt.NDArray[np.int64]
Bools = npt.NDArray[np.bool_]
FAMILY_ALPHA = 0.01


@dataclass(frozen=True)
class Design:
    """Fixed hypothetical design on an uninterrupted synthetic session grid."""

    firm: Ints
    entry: Ints
    sector: Ints
    sessions: int

    def __post_init__(self) -> None:
        if not self.entry.size or self.firm.shape != self.entry.shape:
            raise ValueError("Expected at least one action and one firm per action")
        if self.entry.ndim != 1 or self.sector.shape != self.entry.shape:
            raise ValueError("Expected one-dimensional aligned action labels")
        if (
            np.any(self.firm < 0)
            or np.any(self.sector < 0)
            or np.any(self.entry < 0)
            or np.any(self.entry + HORIZON > self.sessions)
        ):
            raise ValueError("Firm, sector and complete window must belong to the design")


@dataclass(frozen=True)
class ScoreKernels:
    firm: Floats
    same_day: Floats
    two_way_day: Floats
    calendar: Floats
    two_way_calendar: Floats


def taper(sessions: int, horizon: int = HORIZON) -> Floats:
    """Session 5's rectangular overlap and finite linear taper."""
    q = int(np.ceil(sessions ** (1 / 3)))
    lag = np.arange(horizon + q, dtype=np.float64)
    return np.minimum(1.0, (horizon + q - lag) / (q + 1))


def score_kernels(design: Design) -> ScoreKernels:
    firm = np.equal.outer(design.firm, design.firm).astype(np.float64)
    lag = np.abs(np.subtract.outer(design.entry, design.entry))
    same_day = (lag == 0).astype(np.float64)
    w = taper(design.sessions)
    calendar = np.where(lag < w.size, w[np.minimum(lag, w.size - 1)], 0.0)
    return ScoreKernels(
        firm, same_day, firm + same_day - firm * same_day,
        calendar, firm + calendar - firm * calendar,
    )


def mean_variances(outcome: Floats, kernels: ScoreKernels) -> dict[str, Floats]:
    """One row per synthetic draw. Keep nonpositive robust variance estimates visible."""
    if outcome.ndim != 2 or outcome.shape[1] < 2 or not np.isfinite(outcome).all():
        raise ValueError("Require finite complete draws with at least two actions")
    n = outcome.shape[1]
    score = outcome - outcome.mean(axis=1, keepdims=True)
    variance = {"iid": np.sum(score**2, axis=1) / (n * (n - 1))}
    for name in ("firm", "same_day", "two_way_day", "calendar", "two_way_calendar"):
        kernel = getattr(kernels, name)
        variance[name] = np.sum((score @ kernel) * score, axis=1) / n**2
    return variance


def calendar_portfolio(daily: Floats, design: Design) -> tuple[Floats, Bools]:
    """Average active action positions per day. Each active date has equal weight."""
    if daily.ndim != 3 or daily.shape[1:] != (design.entry.size, HORIZON):
        raise ValueError("Expected draws by action by holding interval")
    days = design.entry[:, None] + np.arange(HORIZON)
    active = np.bincount(days.ravel(), minlength=design.sessions)
    series = np.zeros((daily.shape[0], design.sessions))
    for lag in range(HORIZON):
        np.add.at(series.T, design.entry + lag, daily[:, :, lag].T)
    np.divide(series, active, out=series, where=active > 0)
    return series, active > 0


def portfolio_mean_variance(series: Floats, active: Bools) -> tuple[Floats, Floats]:
    """Per-active-date mean and Bartlett HAC over the complete calendar."""
    n = int(active.sum())
    if n < 2:
        raise ValueError("Require at least two active dates")
    estimate = series[:, active].mean(axis=1)
    scores = np.where(active, series - estimate[:, None], 0.0)
    lag_max = min(HORIZON - 1 + int(np.ceil(active.size ** (1 / 3))), active.size - 1)
    variance = np.sum(scores**2, axis=1)
    for lag in range(1, lag_max + 1):
        variance += 2 * (1 - lag / (lag_max + 1)) * np.sum(
            scores[:, lag:] * scores[:, :-lag], axis=1
        )
    return estimate, variance / n**2


def block_bootstrap_p(
    outcomes: Floats, design: Design, block: int, replicates: int, rng: np.random.Generator
) -> Floats:
    """Nonoverlapping equal-length calendar blocks, resampled with action counts."""
    if block < HORIZON or design.sessions % block or replicates < 1:
        raise ValueError("Use complete equal-length blocks covering at least one window")
    groups = design.sessions // block
    if groups < 2:
        raise ValueError("Require at least two calendar blocks")
    membership = (design.entry[:, None] // block == np.arange(groups)).astype(np.float64)
    counts = membership.sum(axis=0)
    means = outcomes.mean(axis=1)
    centered = (outcomes - means[:, None]) @ membership
    probabilities = np.repeat(1 / groups, groups)
    p_values = np.full(len(outcomes), np.nan)
    for j, observed in enumerate(means):
        weights = rng.multinomial(groups, probabilities, size=replicates)
        sizes = weights @ counts
        if not np.all(sizes):
            continue
        null = (weights @ centered[j]) / sizes
        p_values[j] = (1 + np.count_nonzero(np.abs(null) >= abs(observed))) / (replicates + 1)
    return p_values


def holm(p_values: tuple[float | None, ...], alpha: float = FAMILY_ALPHA) -> tuple[bool, ...]:
    """Keep unevaluable hypotheses in the original family as non-rejectable."""
    if not 0 < alpha < 1 or any(p is not None and not 0 <= p <= 1 for p in p_values):
        raise ValueError("Invalid probability")
    adjusted = [1.0 if p is None else p for p in p_values]
    result = [False] * len(adjusted)
    for rank, index in enumerate(sorted(range(len(adjusted)), key=adjusted.__getitem__)):
        if adjusted[index] > alpha / (len(adjusted) - rank):
            break
        result[index] = True
    return tuple(result)


def known_variance_power(effect: float, variance: float, alpha: float) -> float:
    """Idealized two-sided Gaussian planning power with known covariance."""
    if variance <= 0 or not 0 < alpha < 1:
        raise ValueError("Require positive variance and alpha strictly between zero and one")
    normal = NormalDist()
    critical = normal.inv_cdf(1 - alpha / 2)
    shift = abs(effect) / np.sqrt(variance)
    return normal.cdf(-critical - shift) + normal.cdf(shift - critical)

