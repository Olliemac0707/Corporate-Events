# Corporate Event Alpha Research

## Abstract

This project asks whether companies that announce a new or larger share-buyback programme go on to outperform the wider stock market. A buyback is when a company buys back its own shares.

We use historical US securities filings to find announcements and record what each company said. The aim is to check when the information became public, match each event to the correct historical security, and then measure the stock's subsequent performance against the market. The first study focuses on buybacks; the wider project also has tools for other corporate events.

**The research is still in development. We do not yet have a result showing that buyback announcements predict outperformance.**

## Progress so far

- We searched SEC filing indexes from 2006 to 2024. The first buyback study focuses on 2006 to 2015.
- Earlier work found nine possible buyback announcements supported by filing text. They still need checks on timing, company identity, duplicates and factual accuracy before they can enter the original study.
- In a new small sample of 20 filings, 19 downloaded completely; one reached the file-size limit. The software picked out five files for closer review. One describes a new programme that allowed common shares to be bought on the open market; the others need further checks or describe something different. This is a lead, not an additional verified event.
- A separate five-case trial produced a private local report. It shows descriptive stock returns where available, using two possible date assumptions. It does not compare performance with the market.
- No regression, backtest or test of buyback alpha has been run for the original study.

Next, we need to check more announcements, establish when the news became public, and complete the remaining independent factual checks. After that, the original study can move to historical market data and its planned statistical analysis.

## Try the offline demo

The demo uses three made-up examples. It needs Python 3.12, but no SEC account, private filings, market data or internet connection:

~~~powershell
python tools/corporate_events/demo.py
~~~

The examples show how the software records a buyback, a dividend and a planned corporate separation. They are illustrations, not research findings.

## Set up and test

On Windows, clone the repository with line-ending conversion disabled, then create a Python environment:

~~~powershell
git -c core.autocrlf=false clone https://github.com/Olliemac0707/Corporate-Events.git
cd Corporate-Events
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check tools tests
.\.venv\Scripts\python.exe -m mypy tools/corporate_events tests
.\.venv\Scripts\python.exe -I -S -B tools/corporate_events/phase2.py validate
~~~

The tests use synthetic data. The latest local run passed 1,361 tests, Ruff and mypy; GitHub also runs these checks on Windows. Passing software tests does not establish investment performance.

## Data and privacy

Public files contain code, study rules, aggregate progress and synthetic examples. The SEC contact, downloaded filings, review records, private reports and licensed market data stay in the original local workspace and are not included in a fresh clone. The five-case trial therefore needs the original private files, authorised WRDS access and applicable data-use rights.

## Find your way around

- [Research history](RESEARCH_HISTORY.md): detailed checkpoints, evidence and limitations.
- [Execution plan](EXECUTION_PLAN.md): the staged research plan.
- [Study protocols](protocols/corporate-event-alpha-v1/): registered rules and aggregate checkpoints.
- [Project code](tools/corporate_events/) and [tests](tests/).
- [Five-case pilot design](protocols/corporate-event-alpha-v1/exploratory-repurchase-pilot-v1.json).

The original frozen study protocol and its history remain preserved.
