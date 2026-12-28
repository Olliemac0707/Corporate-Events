"""Two synthetic inference candidates on a fixed holding-day exposure grid."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .synthetic_inference import Bools, Design, Floats
from .synthetic_returns import HORIZON


@dataclass(frozen=True)
class Exposure:
    """Active action counts by issuer, sector and synthetic holding session."""

    by_issuer: Floats
    by_sector: Floats
    total: Floats
    entries_by_issuer: Floats
    n: int


def build_exposure(design: Design) -> Exposure:
    dates = design.entry[:, None] + np.arange(HORIZON)
    issuer = np.zeros((int(design.firm.max()) + 1, design.sessions))
    sector = np.zeros((int(design.sector.max()) + 1, design.sessions))
    np.add.at(issuer, (design.firm[:, None], dates), 1)
    np.add.at(sector, (design.sector[:, None], dates), 1)
    return Exposure(
        issuer, sector, issuer.sum(axis=0), issuer.sum(axis=1) / HORIZON, design.entry.size
    )


def lag_products(paths: Floats, lag: int) -> Floats:
    """Return sums of path products by lag, retaining all leading dimensions."""
    if not 0 <= lag < paths.shape[-1]:
        raise ValueError("Lag must fit the observation grid")
    length = paths.shape[-1]
    padded = 1 << (2 * length - 1).bit_length()
    spectrum = np.fft.rfft(paths, n=padded, axis=-1)
    return np.fft.irfft(np.abs(spectrum)**2, n=padded, axis=-1)[..., :lag + 1]


def bartlett_sum(paths: Floats, lag: int) -> Floats:
    """Exact Bartlett quadratic form via zero-padded rolling scores."""
    if not 0 <= lag < paths.shape[-1]:
        raise ValueError("Lag must fit the observation grid")
    zeros = [(0, 0)] * (paths.ndim - 1) + [(lag + 1, lag)]
    prefix = np.cumsum(np.pad(paths, zeros), axis=-1)
    totals = prefix[..., lag + 1:] - prefix[..., :-lag - 1]
    return np.sum(totals**2, axis=-1) / (lag + 1)


@dataclass(frozen=True)
class ExposureModel:
    """Precompute lag weights from observed exposures, not DGP covariance parameters."""

    exposure: Exposure
    lag: int
    calendar_weights: Floats
    sector_weights: Floats

    @classmethod
    def from_exposure(cls, x: Exposure, lag: int) -> ExposureModel:
        weights = np.ones(lag + 1)
        weights[1:] = 2 * (1 - np.arange(1, lag + 1) / (lag + 1))
        return cls(
            x, lag, lag_products(x.total, lag) * weights,
            lag_products(x.by_sector, lag) * weights,
        )

    def variance(
        self, residual_panel: Floats, observed_market: Floats, observed_sector: Floats
    ) -> tuple[Floats, Bools]:
        """Feasible factor covariance from a separate observed calibration panel."""
        nobs = residual_panel.shape[-1]
        firms = self.exposure.entries_by_issuer > 0
        if np.count_nonzero(firms) < 2 or nobs < 2:
            raise ValueError("At least two eligible issuers and two calibration days are required")
        if min(observed_market.shape[-1], observed_sector.shape[-1]) <= self.lag:
            raise ValueError("Factor calibration grid does not support the registered lag")
        if residual_panel.shape[1] != len(firms):
            raise ValueError("Calibration issuer panel is not aligned to the action layout")
        v_idio = residual_panel.var(axis=-1, ddof=1)
        issuer_means = residual_panel[:, firms, :].mean(axis=-1)
        between = issuer_means.var(axis=1, ddof=1) - v_idio[:, firms].mean(axis=1) / nobs
        # The variance-component fit has a predeclared, reported nonnegative boundary.
        issuer_var = np.maximum(between, 0.0) * HORIZON**2
        issuer = issuer_var * np.sum(self.exposure.entries_by_issuer**2)
        idio = v_idio @ np.sum(self.exposure.by_issuer**2, axis=1)
        market_scores = observed_market - observed_market.mean(axis=-1, keepdims=True)
        sector_scores = observed_sector - observed_sector.mean(axis=-1, keepdims=True)
        market_cov = lag_products(market_scores, self.lag) / observed_market.shape[-1]
        sector_cov = lag_products(sector_scores, self.lag) / observed_sector.shape[-1]
        day = market_cov @ self.calendar_weights
        sector = np.sum(sector_cov * self.sector_weights, axis=(1, 2))
        return (issuer + idio + day + sector) / self.exposure.n**2, between <= 0


def holding_day_variance(x: Exposure, daily: Floats, mean_car: Floats, lag: int) -> Floats:
    """Action-weighted day scores and issuer correction without double counting."""
    g = int(np.count_nonzero(x.entries_by_issuer))
    if g < 2:
        return np.full(mean_car.size, np.nan)
    scores = x.by_issuer * (daily - mean_car[:, None, None] / HORIZON)
    issuer = np.sum(scores.sum(axis=-1)**2, axis=1)
    between = bartlett_sum(scores.sum(axis=1), lag) - bartlett_sum(scores, lag).sum(axis=1)
    t = x.total.size
    return (g / (g - 1) * issuer + t / (t - 1) * between) / x.n**2


def taper_kernel(design: Design) -> Floats:
    """The unchanged Session 10A firm-plus-calendar comparison kernel."""
    from .synthetic_inference import score_kernels

    return score_kernels(design).two_way_calendar

