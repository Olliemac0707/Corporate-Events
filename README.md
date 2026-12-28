# Corporate Event Alpha

An independent quantitative finance project on whether US share-repurchase authorizations predict **subsequent market-adjusted equity returns**. The Python workflow separates filing discovery, action classification, public timing, historical security identity and inference.

**Current status:** Zero events have cleared the original study's eligibility gates. Two earlier development-only pilots generated private descriptive diagnostics. The project has no validated alpha estimate or backtest.

## Research and engineering

| Workstream | Progress and boundary |
| --- | --- |
| SEC census | Replayed 76 quarterly EDGAR master indexes, 2006–2024. The census contains 19,689,306 unique source rows, including 11,427,348 in registered form categories. Four saved development frames span 294 distinct accessions. The fixed five-family QA frame has 718 document slices and still requires independent validation. |
| Buyback discovery | A title-enriched 2006–2015 batch selected 98 filings. Of 97 complete submissions, contextual review retained 41 source-supported filing records. Repeated or retrospective disclosures can refer to the same authorization. The batch cannot estimate population prevalence or out-of-sample accuracy. |
| Publication evidence | Four proposed actions have supported candidate upper bounds, including one formally accepted candidate bound. Nine subsequently recovered wire releases yielded zero new certified bounds. The dated version containing the decisive text and independent action review remain key constraints. |
| Historical identity | Dated identifier and security-class checks yielded 36 provisional matches among the 41 records. Four shortlisted actions have a conditional entry-day identity match. Full event eligibility remains open. |
| Synthetic economics | An offline prototype accounts for splits, cash entitlements and supported terminal cash proceeds across 21 matched stock and benchmark open-to-open increments. Missing marks or unknown terms leave a window unresolved. |

## Statistical findings on synthetic data

The target is the **equal-action mean 21-session cumulative abnormal return (CAR)**. At a nominal 1% test size, issuer-plus-calendar inference rejected 5.50% of valid synthetic null draws under combined dependence and 14.07% under persistent shocks. Two revised estimators also failed the prespecified screen. In a fresh persistent-shock layout their false-positive rates were 8.135% and 16.215%, compared with 0.960% for the known-covariance benchmark. A mathematical audit verified that benchmark and traced substantial variance loss to centering and time weighting. Confirmatory inference remains withheld.

![Synthetic false-positive rates with pointwise 95% intervals at a nominal 1% test size](docs/synthetic/synthetic-false-positive-rates.svg)

[Statistical methodology and figure reproduction](docs/STATISTICAL_METHODOLOGY.md) · [Architecture](docs/ARCHITECTURE.md) · [Academic references](docs/REFERENCES.md) · [Dated research history](RESEARCH_HISTORY.md) · [Frozen study protocol](protocols/corporate-event-alpha-v1/)

A separate provisional study asks about the SEC disclosure itself. It would require a historical public-by day tied to the qualifying filing text and use the next regular session's close to allow time to verify the disclosure and meet an auction cutoff. The original announcement study retains its first eligible open and its own information clock. The proposed five-target offline pilot is inactive.

## Reproduce the public checks

Use Python 3.12. These commands run in Windows PowerShell.

~~~powershell
git -c core.autocrlf=false clone https://github.com/Olliemac0707/Corporate-Events.git
cd Corporate-Events
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-dev.txt
& $py tools/corporate_events/demo.py
& $py -m pytest -q
& $py -m ruff check tools tests
& $py -m mypy --exclude 'offline_research|test_synthetic_inference' tools/corporate_events tests
& $py -m mypy --explicit-package-bases tools/corporate_events/offline_research tests/test_synthetic_inference.py tests/test_synthetic_inference_candidates.py
& $py -I -S -B tools/corporate_events/phase2.py validate
& $py -m tools.corporate_events.offline_research.plot_false_positive_rates
~~~

The demo uses invented buyback, dividend and separation examples. After installation, these commands need no network, credentials, filing caches or market data. Historical counts describe completed private runs. The public clone reproduces the software checks, synthetic examples and figure.
