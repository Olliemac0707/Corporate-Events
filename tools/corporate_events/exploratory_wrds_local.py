"""Run the bounded descriptive pilot in the account owner's local terminal.

Licensed observations and derived results are never written to standard output.
Importing this module does not connect to a database.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import hashlib
import html
import importlib
import json
import os
import ssl
import subprocess
import sys
import warnings
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exploratory_pilot as pilot  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / "reports/corporate-event-alpha-v1/phase2-private"
PILOT = PRIVATE / "exploratory-repurchase-pilot-v1"
LOCK = PILOT / "pilot-lock.json"
HOST = "wrds-pgdata.wharton.upenn.edu"
SAFE_ERRORS = frozenset(
    {
        "PILOT_CREDENTIAL_INPUT_EMPTY",
        "PILOT_LOCK_MISMATCH",
        "PILOT_LOCK_SCOPE_INVALID",
        "PILOT_PRIVATE_PATH_INVALID",
        "PILOT_QUERY_ROW_LIMIT_EXCEEDED",
        "PILOT_READ_ONLY_REQUIRED",
        "PILOT_REQUIRES_LOCAL_INTERACTIVE_TERMINAL",
        "PILOT_ROSTER_MISMATCH",
        "PILOT_SYSTEM_TRUST_STORE_EMPTY",
        "PILOT_SYSTEM_TRUST_STORE_UNAVAILABLE",
        "PILOT_TLS_REQUIRED",
        "PILOT_USER_SID_INVALID",
    }
)
IDENTITY_SQL = """
SELECT c.gvkey,l.lpermno,l.lpermco,l.linktype,
       h.permno,h.permco,h.usincflg,h.securitytype,h.securitysubtype,
       h.primaryexch,h.issuertype,h.sharetype,h.conditionaltype,h.tradingstatusflg
FROM crsp_a_ccm.comphist c
LEFT JOIN crsp_a_ccm.ccmxpf_lnkhist l ON l.gvkey=c.gvkey
 AND l.linktype IN ('LC','LU','LS')
 AND (l.linkdt IS NULL OR l.linkdt<=%s)
 AND (l.linkenddt IS NULL OR l.linkenddt>=%s)
LEFT JOIN crsp_a_stock.stksecurityinfohist h ON h.permno=l.lpermno
 AND h.secinfostartdt<=%s AND (h.secinfoenddt IS NULL OR h.secinfoenddt>=%s)
WHERE trim(c.hcik) ~ '^[0-9]{1,10}$' AND lpad(trim(c.hcik),10,'0')=%s
 AND c.hchgdt<=%s AND (c.hchgenddt IS NULL OR c.hchgenddt>=%s)
LIMIT 101
"""
CALENDAR_SQL = """
SELECT caldt,tradingflg FROM crsp_a_stock.metaexchangecalendar
WHERE caldt>%s AND caldt<=%s ORDER BY caldt LIMIT 121
"""
DAILY_SQL = """
SELECT dlycaldt,dlyprevdt,dlyret,dlyretmissflg,dlyretdurflg,dlyprcflg,dlyprevprcflg
FROM crsp_a_stock.stkdlysecuritydata
WHERE permno=%s AND dlycaldt=ANY(%s)
ORDER BY dlycaldt LIMIT 22
"""


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_lock() -> dict[str, Any]:
    lock = json.loads(LOCK.read_bytes())
    expected = {
        "protocols/corporate-event-alpha-v1/exploratory-repurchase-pilot-v1.json",
        "tools/corporate_events/exploratory_pilot.py",
        "tools/corporate_events/exploratory_wrds_local.py",
        "reports/corporate-event-alpha-v1/phase2-private/exploratory-repurchase-pilot-v1/roster.json",
        "tools/Run-Exploratory-Pilot.cmd",
    }
    if set(lock["files"]) != expected:
        raise ValueError("PILOT_LOCK_SCOPE_INVALID")
    for name, digest in lock["files"].items():
        path = (ROOT / name).resolve()
        if ROOT.resolve() not in path.parents or file_sha(path) != digest:
            raise ValueError("PILOT_LOCK_MISMATCH")
    roster: dict[str, Any] = json.loads((PILOT / "roster.json").read_bytes())
    plan = json.loads(
        (
            ROOT / "protocols/corporate-event-alpha-v1/exploratory-repurchase-pilot-v1.json"
        ).read_bytes()
    )
    if (
        len(roster["cases"]) != 5
        or len({row["accession"] for row in roster["cases"]}) != 5
        or plan["sample"]["private_roster_sha256"] != file_sha(PILOT / "roster.json")
    ):
        raise ValueError("PILOT_ROSTER_MISMATCH")
    return roster


def query(
    connection: Any, sql: str, parameters: tuple[Any, ...], limit: int
) -> list[dict[str, Any]]:
    with connection.cursor() as cursor:
        cursor.execute(sql, parameters)
        names = [column.name for column in cursor.description]
        records = cursor.fetchmany(limit + 1)
    if len(records) > limit:
        raise ValueError("PILOT_QUERY_ROW_LIMIT_EXCEEDED")
    return [dict(zip(names, row, strict=True)) for row in records]


def dated_identity(connection: Any, cik: str, day: date) -> pilot.IdentityResult:
    if not cik.isdigit() or not 1 <= len(cik) <= 10 or int(cik) <= 0:
        return pilot.IdentityResult("INVALID_ISSUER_IDENTIFIER")
    rows = query(connection, IDENTITY_SQL, (day, day, day, day, cik.zfill(10), day, day), 100)
    return pilot.resolve_identity(rows)


def calendar_sessions(rows: list[dict[str, Any]], anchor: date) -> list[date]:
    """Require one explicit calendar flag for each day in the bounded range."""
    expected = {anchor + timedelta(days=offset) for offset in range(1, 121)}
    seen: dict[date, str] = {}
    for row in rows:
        day = row.get("caldt")
        flag = str(row.get("tradingflg") or "").strip().upper()
        if not isinstance(day, date) or day in seen or flag not in {"Y", "N"}:
            raise ValueError("INVALID_OR_DUPLICATE_CALENDAR_DATE")
        seen[day] = flag
    if set(seen) != expected:
        raise ValueError("INCOMPLETE_CALENDAR_RANGE")
    return sorted(day for day, flag in seen.items() if flag == "Y")


def scenario(connection: Any, cik: str, anchor: date) -> dict[str, Any]:
    anchor_id = dated_identity(connection, cik, anchor)
    if anchor_id.status != "RESOLVED_FOR_PILOT_ONLY":
        return {"status": anchor_id.status, "cumulative": None}
    days = query(connection, CALENDAR_SQL, (anchor, anchor + timedelta(days=120)), 120)
    try:
        window = pilot.session_window(calendar_sessions(days, anchor), anchor)
    except (KeyError, TypeError, ValueError):
        return {"status": "INCOMPLETE_OR_INVALID_CALENDAR", "cumulative": None}
    baseline_id = dated_identity(connection, cik, window.baseline)
    if baseline_id != anchor_id:
        return {"status": "BASELINE_IDENTITY_CHANGED_OR_UNRESOLVED", "cumulative": None}
    rows = query(connection, DAILY_SQL, (anchor_id.permno, list(window.sessions)), 21)
    outcome = pilot.compound_window(window, rows)
    return {
        "status": outcome.status,
        "baseline": window.baseline,
        "last_session": window.sessions[-1],
        "cumulative": outcome.cumulative,
    }


def analyse(connection: Any, roster: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for item in roster["cases"]:
        declared = date.fromisoformat(item["stated_announcement_date"])
        filed = date.fromisoformat(item["source_filed_date"])
        results.append(
            {
                "company": item["company"],
                "action_kind": item["action_kind"],
                "stated_announcement_date": declared,
                "source_filed_date": filed,
                "declared_date_scenario": scenario(connection, item["issuer_cik"], declared),
                "filing_date_scenario": scenario(connection, item["issuer_cik"], filed),
            }
        )
    return results


def show_outcome(result: dict[str, Any]) -> str:
    value = result.get("cumulative")
    if result["status"] != "COMPLETE_DESCRIPTIVE_WINDOW" or not isinstance(value, Decimal):
        reasons = {
            "NO_DATED_CANDIDATE": "No dated company match was found",
            "INVALID_ISSUER_IDENTIFIER": "The company identifier was invalid",
            "INCOMPLETE_DATED_CANDIDATE": "A possible security match had incomplete details",
            "NO_ELIGIBLE_DATED_SECURITY": "No matching security met the pilot's eligibility rules",
            "AMBIGUOUS_DATED_SECURITY": "More than one company or security could match",
            "BASELINE_IDENTITY_CHANGED_OR_UNRESOLVED": "Security match changed or was unclear",
            "INCOMPLETE_OR_INVALID_CALENDAR": "The required trading sessions were unavailable",
            "MISSING_OR_EXTRA_DAILY_OBSERVATIONS": "The 21-session return window was incomplete",
            "INVALID_OR_DUPLICATE_DAILY_DATE": "Daily observations had invalid or duplicate dates",
            "NONCONTIGUOUS_RETURN_SPAN": "A daily return covered an unexpected date span",
            "MISSING_OR_UNRESOLVED_RETURN_FLAG": "A return was flagged missing or unresolved",
            "MULTIPERIOD_OR_UNRESOLVED_RETURN": "A return covered multiple sessions or was unclear",
            "NONTRADE_OR_UNRESOLVED_PRICE_BASIS": "A price was not a verified closing trade",
            "INVALID_DAILY_RETURN": "A daily return was invalid or unavailable",
            "TOTAL_LOSS_BEFORE_WINDOW_END_UNRESOLVED": "A total loss occurred before the end",
        }
        reason = reasons.get(str(result["status"]), "A source or data check was unresolved")
        return "Not available: " + html.escape(reason)
    return html.escape(f"{value * 100:.2f}%")


def report(results: list[dict[str, Any]]) -> str:
    rows = []
    for item in results:
        rows.append(
            "<tr><td>"
            + html.escape(str(item["company"]))
            + "</td><td>"
            + html.escape(str(item["stated_announcement_date"]))
            + "</td><td>"
            + show_outcome(item["declared_date_scenario"])
            + "</td><td>"
            + html.escape(str(item["source_filed_date"]))
            + "</td><td>"
            + show_outcome(item["filing_date_scenario"])
            + "</td></tr>"
        )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Private exploratory pilot</title><style>"
        "body{font:16px/1.6 system-ui;max-width:1100px;margin:40px auto;padding:0 24px}"
        "table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px;"
        "border-bottom:1px solid #ddd}h1,h2{line-height:1.2}</style><h1>"
        "Private exploratory pilot</h1><p>Five development cases, not a representative sample. "
        "Both dates are proxies; first-public timing and independent factual QA remain unresolved. "
        "Information used for classification may not have been available on the assumed date.</p>"
        "<p>Each value compounds 21 provider daily total returns after the close of the first "
        "session strictly after the corresponding scenario date. Values are not market-adjusted, "
        "not a trading simulation and do not establish alpha. Missing or ambiguous data remain "
        "unresolved. Security matches and the provider's exchange calendar remain provisional.</p>"
        "<table><thead><tr><th>Company</th><th>Stated announcement date</th>"
        "<th>Provisional scenario</th><th>SEC filing date</th><th>Filing-date scenario</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
        "<p>No regression, significance test, portfolio or backtest is produced. "
        "These five cases cannot support reliable general conclusions. This report is private "
        "and subject to the applicable institutional and data-provider terms. Data source: "
        "CRSP via WRDS; follow the applicable attribution and publication requirements before "
        "sharing.</p></html>"
    )


def private_run_directory() -> Path:
    run = PILOT / ("local-run-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
    resolved = run.resolve()
    if PRIVATE.resolve() not in resolved.parents:
        raise ValueError("PILOT_PRIVATE_PATH_INVALID")
    resolved.mkdir(parents=False, exist_ok=False)
    if os.name == "nt":
        system = Path(os.environ["SYSTEMROOT"]) / "System32"
        result = subprocess.run(
            [str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
            check=True,
            capture_output=True,
            text=True,
        )
        values = next(csv.reader(result.stdout.splitlines()))
        sid = values[-1]
        if not sid.startswith("S-1-") or not all(c.isdigit() or c == "-" for c in sid[2:]):
            raise ValueError("PILOT_USER_SID_INVALID")
        subprocess.run(
            [
                str(system / "icacls.exe"),
                str(resolved),
                "/inheritance:r",
                "/grant:r",
                f"*{sid}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        resolved.chmod(0o700)
    return resolved


def trusted_roots(destination: Path) -> str:
    """Use Windows' trusted server roots when libpq lacks a default CA bundle."""
    if os.name != "nt":
        return "system"
    enumerate_roots = getattr(ssl, "enum_certificates", None)
    if enumerate_roots is None:
        raise ValueError("PILOT_SYSTEM_TRUST_STORE_UNAVAILABLE")
    roots = []
    for certificate, encoding, trust in enumerate_roots("ROOT"):
        if encoding == "x509_asn" and (
            trust is True or isinstance(trust, (set, frozenset)) and "1.3.6.1.5.5.7.3.1" in trust
        ):
            roots.append(ssl.DER_cert_to_PEM_cert(certificate))
    if not roots:
        raise ValueError("PILOT_SYSTEM_TRUST_STORE_EMPTY")
    bundle = destination / "trusted-roots.pem"
    with bundle.open("x", encoding="ascii", newline="\n") as stream:
        stream.write("".join(roots))
    return str(bundle)


def interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def run_local() -> None:
    if not interactive_terminal():
        raise ValueError("PILOT_REQUIRES_LOCAL_INTERACTIVE_TERMINAL")
    roster = verify_lock()
    destination = private_run_directory()
    trust = trusted_roots(destination)
    psycopg2 = importlib.import_module("psycopg2")
    warnings.simplefilter("error", getpass.GetPassWarning)
    username = getpass.getpass("WRDS username (hidden): ")
    password = getpass.getpass("WRDS password (hidden): ")
    if not username.strip() or not password:
        raise ValueError("PILOT_CREDENTIAL_INPUT_EMPTY")
    connection = None
    try:
        print("If prompted, approve the WRDS Duo request on your device.")
        connection = psycopg2.connect(
            host=HOST,
            port=9737,
            dbname="wrds",
            user=username,
            password=password,
            sslmode="verify-full",
            sslrootcert=trust,
            ssl_min_protocol_version="TLSv1.2",
            gssencmode="disable",
            connect_timeout=90,
            options="-c default_transaction_read_only=on -c statement_timeout=45000",
        )
        del username, password
        connection.set_session(readonly=True, autocommit=False)
        if not connection.info.ssl_in_use:
            raise ValueError("PILOT_TLS_REQUIRED")
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_read_only")
            if cursor.fetchone()[0] != "on":
                raise ValueError("PILOT_READ_ONLY_REQUIRED")
        results = analyse(connection, roster)
        path = destination / "results.html"
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(report(results))
        print("Private report saved at:", path)
        launcher = getattr(os, "startfile", None)
        if launcher is not None:
            try:
                launcher(str(path))
            except OSError:
                print("Open the saved report path to view it.")
    finally:
        if connection is not None:
            connection.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-local", action="store_true")
    args = parser.parse_args()
    if not args.run_local:
        print("No connection made. Use --run-local from your own terminal to run the pilot.")
        return
    try:
        run_local()
    except Exception as error:
        detail = str(error)
        category = (
            detail
            if isinstance(error, ValueError) and detail in SAFE_ERRORS
            else type(error).__name__
        )
        print("The pilot stopped without publishing data. Error category:", category)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
