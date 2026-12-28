# Statistical methodology

## Target and measurement

For each eligible action, sum 21 matched open-to-open differences between stock and benchmark total returns and take the equal-action mean. The measurement window starts at the first eligible regular open strictly after the later of the supported public and classification bounds plus 900 seconds. The stock and benchmark need 22 matched openings. Splits, cash entitlements, terminal proceeds and missing openings require explicit rules. An equal-active-day calendar-time portfolio instead weights overlapping actions by the number of active actions each day, changing the estimand.

## Experiments and audit

- **10A · Development diagnostics.** Eight methods, nine layouts, 3,000 null draws per layout. Issuer-plus-calendar inference permits covariance across partially overlapping windows but puts zero cross-issuer weight beyond entry lag 28. Shared daily shocks in the persistent layout imply CAR covariance through lag 103. It rejected 165 of 2,999 valid draws (5.50%) in the combined layout and 422 of 3,000 (14.07%) with persistent shocks.
- **10B · Prospective synthetic evaluation.** Exposure-based covariance and holding-day HAC with an issuer correction were tested against the 10A comparator and a known-covariance oracle in eight new layouts with 20,000 paired draws apiece. Both revisions failed the locked screen. Persistent-market rejection was 8.135%, 16.215%, 17.040% and 0.960%, respectively. The oracle normal pivot is exact in the Gaussian layouts and approximate for Student-t innovations.
- **10C · Mathematical audit.** Independent pairwise covariance sums agreed with the oracle within 5.6 × 10⁻¹⁷. The 10A combined kernel omitted no nonzero covariance, yet estimating the mean removed 23.18% of true variance in expectation. Gaussian integration predicted 5.27% rejection. For score kernel K, covariance Σ and centering projection M, the expected sandwich numerator is tr(KMΣM), compared with the target 1′Σ1. In persistent 10B, oracle variance 2.262522 was close to empirical variance 2.272407. Tapering, finite calibration, centering and model specification explain the diagnosed failures. The audit found no material arithmetic or double-counting defect.

The equal-action estimand and existing familywise error policy carry forward. Simulated power and sensitivity are conditional on invented assumptions. Confirmatory inference remains withheld.

## Reproduce the synthetic figure

Run from the repository root with the development environment active.

~~~powershell
python -m tools.corporate_events.offline_research.plot_false_positive_rates
~~~

The chart uses [saved synthetic rejection counts](synthetic/session-10b-null-counts.csv). Rates use all draws, including invalid draws in the denominator. Intervals are pointwise 95% Wilson intervals. The locked pass screen used simultaneous bounds. Redrawing runs no simulations.

The [10B replay configuration](synthetic/session-10b-scenarios.json) preserves the evaluation settings and seeds. To replay the full synthetic experiments, use a new output filename. Timings and last-bit differences depend on the runtime.

~~~powershell
$env:OPENBLAS_NUM_THREADS = '1'
python -m tools.corporate_events.offline_research.synthetic_inference_study
python -m tools.corporate_events.offline_research.synthetic_inference_evaluation docs/synthetic/session-10b-replay-lock.json session-10b-synthetic-replay.json
~~~

[Academic references](REFERENCES.md) · [Research architecture](ARCHITECTURE.md)
