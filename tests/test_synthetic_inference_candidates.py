"""Hand fixtures for the revised synthetic-only inference evaluation."""

import numpy as np
import pytest

from tools.corporate_events.offline_research.synthetic_inference import Design
from tools.corporate_events.offline_research.synthetic_inference_candidates import (
    ExposureModel,
    bartlett_sum,
    build_exposure,
    holding_day_variance,
    lag_products,
)
from tools.corporate_events.offline_research.synthetic_inference_evaluation import (
    Scenario,
    ma_quadratic,
    oracle_variance,
    summarize,
)


def scenario(
    firms: int = 2, *, market: float = 0.0, sector: float = 0.0, issuer: float = 0.0,
    memory: int = 1, cross: float = 0.0,
) -> Scenario:
    return Scenario(
        "hand", 2, firms, 42, 0, False, False, market, sector, issuer, memory, 0, cross, 1, 7, 9
    )


def test_oracle_overlapping_and_repeated_exposure() -> None:
    separate = Design(np.array([0, 1]), np.array([0, 1]), np.array([0, 1]), 42)
    repeated = Design(np.array([0, 0]), np.array([0, 1]), np.array([0, 0]), 42)
    # 20 shared daily innovations produce covariance 20/21.
    assert oracle_variance(scenario(market=1), build_exposure(separate)) == pytest.approx(
        1 / 2 + 41 / 42
    )
    assert oracle_variance(scenario(1, issuer=0.5), build_exposure(repeated)) == pytest.approx(
        41 / 42 + 1 / 4
    )


def test_oracle_persistence_and_exposed_cross_factor_covariance() -> None:
    # Two adjacent, nonoverlapping windows share one MA(2) innovation.
    d = Design(np.array([0, 1]), np.array([0, 21]), np.array([0, 1]), 42)
    assert oracle_variance(scenario(market=1, memory=2), build_exposure(d)) == pytest.approx(
        1 / 2 + 83 / 84
    )
    d = Design(np.array([0, 1]), np.array([0, 0]), np.array([0, 1]), 42)
    # Individual CAR variance 4 and cross-issuer covariance 2.25.
    assert oracle_variance(
        scenario(market=1, sector=1, cross=0.5), build_exposure(d)
    ) == pytest.approx(3.125)


def test_factor_kernel_and_independent_innovation_oracle() -> None:
    path = np.array([1.0, 2.0, 3.0])
    # Lag products (14, 8, 3). Bartlett lag 1 and MA(2) both yield 14 + 8.
    assert lag_products(path, 2) == pytest.approx([14, 8, 3])
    assert bartlett_sum(path, 1) == pytest.approx(22)
    assert ma_quadratic(path, 2) == pytest.approx(22)


def test_holding_day_subtracts_overlap_and_exposure_reports_boundary() -> None:
    d = Design(np.array([0, 1]), np.array([0, 0]), np.array([0, 1]), 42)
    x = build_exposure(d)
    raw = np.zeros((1, 2, 42))
    raw[0, 0, 0] = 1
    raw[0, 1, 0] = -1
    # Shared day aggregate zero. The two own-day squares are removed.
    assert holding_day_variance(x, raw, np.array([0.0]), 1)[0] == pytest.approx(
        (4 - 2 * 42 / 41) / 4
    )
    residual = np.array([[[-1.0, 1.0], [-1.0, 1.0]]])
    a, boundary = ExposureModel.from_exposure(x, 0).variance(
        residual, np.zeros((1, 2)), np.zeros((1, 2, 2))
    )
    # No issuer component is fitted. Independent daily sample variance is two per issuer.
    assert bool(boundary[0])
    assert a[0] == pytest.approx(2 * 21 * 2 / 4)


def test_failed_draws_remain_in_size_and_coverage_denominators() -> None:
    result = summarize(np.array([4.0, 0.0, 0.0]), np.array([1.0, -1.0, 1.0]), 1, [0.5], 2)
    assert result["invalid"] == 1
    assert result["type1_all_draws"] == pytest.approx(1 / 3)
    assert result["type1_valid_draws"] == pytest.approx(1 / 2)
    assert result["coverage_all_draws"] == pytest.approx(1 / 3)

