"""Hand checks for the isolated synthetic inference prototype."""

import numpy as np
import pytest

from tools.corporate_events.offline_research.synthetic_inference import (
    Design,
    block_bootstrap_p,
    calendar_portfolio,
    holm,
    known_variance_power,
    mean_variances,
    portfolio_mean_variance,
    score_kernels,
    taper,
)
from tools.corporate_events.offline_research.synthetic_returns import HORIZON


def test_cluster_intersection_is_removed_once() -> None:
    design = Design(np.array([0, 0, 1, 1]), np.array([0, 1, 0, 1]), np.zeros(4, dtype=int), 42)
    values = np.array([[1.0, 3.0, 5.0, 7.0]])
    got = mean_variances(values, score_kernels(design))
    # Firm sums -4,+4; date sums -2,+2; four distinct firm/date cells.
    assert got["iid"][0] == pytest.approx(20 / 12)
    assert got["firm"][0] == pytest.approx(32 / 16)
    assert got["same_day"][0] == pytest.approx(8 / 16)
    assert got["two_way_day"][0] == pytest.approx((32 + 8 - 20) / 16)
    assert got["two_way_calendar"][0] == 0.0


def test_shared_sessions_use_grid_lags() -> None:
    weights = taper(420)
    assert weights[20] == 1
    assert weights[21] == pytest.approx(8 / 9)
    assert weights[-1] == pytest.approx(1 / 9)
    fixture = Design(np.arange(2), np.array([0, 21]), np.zeros(2, dtype=int), 420)
    assert score_kernels(fixture).calendar[0, 1] == pytest.approx(8 / 9)


def test_calendar_portfolio_weights_positions_by_active_day() -> None:
    d = Design(np.arange(2), np.array([0, 1]), np.zeros(2, dtype=int), 42)
    daily = np.repeat(np.array([[[1.0], [3.0]]]), HORIZON, axis=2)
    series, active = calendar_portfolio(daily, d)
    assert np.all(series[0, 1:21] == 2)
    assert series[0, 0] == 1 and series[0, 21] == 3
    assert not active[22]
    estimate, variance = portfolio_mean_variance(series, active)
    assert estimate[0] == pytest.approx((1 + 20 * 2 + 3) / 22)
    assert variance[0] > 0


def test_bootstrap_counts_and_holm_family() -> None:
    d = Design(np.arange(2), np.array([0, 21]), np.zeros(2, dtype=int), 42)
    outcomes = np.array([[0.0, 0.0], [1.0, 1.0]])
    p = block_bootstrap_p(outcomes, d, 21, 399, np.random.default_rng(91))
    assert list(p) == [1.0, 1 / 400]
    assert holm((0.003, None, 0.006)) == (True, False, False)
    assert holm((0.004, 0.001, 0.009)) == (True, True, True)
    assert known_variance_power(0.0, 1.0, 0.01) == pytest.approx(0.01)

