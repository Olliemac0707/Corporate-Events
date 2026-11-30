"""Test the local pilot adapter without connecting to any external service."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "exploratory_wrds_test", ROOT / "tools/corporate_events/exploratory_wrds_local.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def candidate(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "gvkey": "000001",
        "lpermno": 12345.0,
        "lpermco": 7654.0,
        "permno": 12345,
        "permco": 7654,
        "linktype": "LC",
        "usincflg": "Y",
        "securitytype": "EQTY",
        "securitysubtype": "COM",
        "primaryexch": "Q",
        "issuertype": "CORP",
        "sharetype": "NS",
        "conditionaltype": "RW",
        "tradingstatusflg": "A",
    }
    row.update(changes)
    return row


def test_scenario_uses_baseline_and_exact_following_sessions(monkeypatch: Any) -> None:
    anchor = date(2020, 1, 1)
    days = [anchor + timedelta(days=i) for i in range(1, 23)]
    calls: list[tuple[str, tuple[Any, ...]]] = []

    def fake_query(connection: Any, sql: str, parameters: tuple[Any, ...], limit: int) -> Any:
        calls.append((sql, parameters))
        if sql == m.IDENTITY_SQL:
            return [candidate()]
        if sql == m.CALENDAR_SQL:
            return [{"caldt": anchor + timedelta(days=i), "tradingflg": "Y"} for i in range(1, 121)]
        assert sql == m.DAILY_SQL and parameters[1] == days[1:]
        return [
            {
                "dlycaldt": day,
                "dlyprevdt": days[index],
                "dlyret": Decimal("0.01"),
                "dlyretmissflg": "NA",
                "dlyretdurflg": "D1",
                "dlyprcflg": "TR",
                "dlyprevprcflg": "TR",
            }
            for index, day in enumerate(days[1:])
        ]

    monkeypatch.setattr(m, "query", fake_query)
    result = m.scenario(None, "1234", anchor)
    assert result["status"] == "COMPLETE_DESCRIPTIVE_WINDOW"
    assert result["baseline"] == days[0] and result["last_session"] == days[-1]
    assert result["cumulative"].quantize(Decimal("0.000001")) == Decimal("0.232392")
    assert [sql for sql, _ in calls] == [
        m.IDENTITY_SQL,
        m.CALENDAR_SQL,
        m.IDENTITY_SQL,
        m.DAILY_SQL,
    ]


def test_ambiguous_identity_never_queries_returns(monkeypatch: Any) -> None:
    calls: list[str] = []

    def fake_query(connection: Any, sql: str, parameters: tuple[Any, ...], limit: int) -> Any:
        calls.append(sql)
        return [candidate(), candidate(gvkey="000002")]

    monkeypatch.setattr(m, "query", fake_query)
    result = m.scenario(None, "1234", date(2020, 1, 1))
    assert result["status"] == "AMBIGUOUS_DATED_SECURITY"
    assert calls == [m.IDENTITY_SQL]


def test_changed_baseline_identity_never_queries_returns(monkeypatch: Any) -> None:
    anchor = date(2020, 1, 1)
    calls: list[str] = []

    def fake_query(connection: Any, sql: str, parameters: tuple[Any, ...], limit: int) -> Any:
        calls.append(sql)
        if sql == m.CALENDAR_SQL:
            return [{"caldt": anchor + timedelta(days=i), "tradingflg": "Y"} for i in range(1, 121)]
        if len(calls) == 1:
            return [candidate()]
        return [candidate(gvkey="000002")]

    monkeypatch.setattr(m, "query", fake_query)
    result = m.scenario(None, "1234", anchor)
    assert result["status"] == "BASELINE_IDENTITY_CHANGED_OR_UNRESOLVED"
    assert m.DAILY_SQL not in calls


def test_calendar_rejects_missing_duplicate_or_unknown_days() -> None:
    anchor = date(2020, 1, 1)
    rows = [
        {"caldt": anchor + timedelta(days=i), "tradingflg": "Y" if i % 7 < 5 else "N"}
        for i in range(1, 121)
    ]
    assert len(m.calendar_sessions(rows, anchor)) > 22
    with pytest.raises(ValueError, match="INCOMPLETE_CALENDAR_RANGE"):
        m.calendar_sessions(rows[:-1], anchor)
    with pytest.raises(ValueError, match="DUPLICATE_CALENDAR_DATE"):
        m.calendar_sessions(rows + [rows[0]], anchor)
    changed = [dict(row) for row in rows]
    changed[0]["tradingflg"] = "UNKNOWN"
    with pytest.raises(ValueError, match="DUPLICATE_CALENDAR_DATE"):
        m.calendar_sessions(changed, anchor)


def test_no_database_access_for_invalid_cik(monkeypatch: Any) -> None:
    monkeypatch.setattr(m, "query", lambda *a, **k: pytest.fail("unexpected query"))
    assert (
        m.dated_identity(None, "not-a-cik", date(2020, 1, 1)).status == "INVALID_ISSUER_IDENTIFIER"
    )


def test_report_escapes_text_and_shows_unresolved_reasons() -> None:
    rows = [
        {
            "company": "<Synthetic>",
            "stated_announcement_date": date(2020, 1, 1),
            "source_filed_date": date(2020, 1, 2),
            "declared_date_scenario": {"status": "MISSING", "cumulative": None},
            "filing_date_scenario": {
                "status": "COMPLETE_DESCRIPTIVE_WINDOW",
                "cumulative": Decimal("0.045"),
            },
        }
    ]
    result = m.report(rows)
    assert "&lt;Synthetic&gt;" in result and "<Synthetic>" not in result
    assert "A source or data check was unresolved" in result and "4.50%" in result
    assert "not market-adjusted" in result and "No regression" in result


def test_query_rejects_more_than_its_row_cap() -> None:
    class Column:
        name = "value"

    class Cursor:
        description = [Column()]

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def execute(self, sql: str, parameters: Any) -> None:
            pass

        def fetchmany(self, number: int) -> list[tuple[int]]:
            return [(1,), (2,), (3,)]

    class Connection:
        def cursor(self) -> Any:
            return Cursor()

    with pytest.raises(ValueError, match="ROW_LIMIT_EXCEEDED"):
        m.query(Connection(), "synthetic", (), 2)


def test_provider_queries_are_bounded_read_only_and_parameterized() -> None:
    expected = [
        (m.IDENTITY_SQL, 7, "LIMIT 101"),
        (m.CALENDAR_SQL, 2, "LIMIT 121"),
        (m.DAILY_SQL, 2, "LIMIT 22"),
    ]
    for sql, parameters, limit in expected:
        normalized = " ".join(sql.upper().split())
        assert normalized.startswith("SELECT ") and limit in normalized
        assert sql.count("%s") == parameters and ";" not in sql
        assert not any(word in normalized.split() for word in ("INSERT", "UPDATE", "DELETE"))


def test_lock_detects_any_change_before_live_access(tmp_path: Path, monkeypatch: Any) -> None:
    names = [
        "protocols/corporate-event-alpha-v1/exploratory-repurchase-pilot-v1.json",
        "tools/corporate_events/exploratory_pilot.py",
        "tools/corporate_events/exploratory_wrds_local.py",
        "reports/corporate-event-alpha-v1/phase2-private/exploratory-repurchase-pilot-v1/roster.json",
        "tools/Run-Exploratory-Pilot.cmd",
    ]
    files = [tmp_path / name for name in names]
    for item in files:
        item.parent.mkdir(parents=True, exist_ok=True)
    roster = {"cases": [{"accession": str(i)} for i in range(5)]}
    files[3].write_text(json.dumps(roster), encoding="utf-8")
    digest = hashlib.sha256(files[3].read_bytes()).hexdigest()
    files[0].write_text(json.dumps({"sample": {"private_roster_sha256": digest}}), encoding="utf-8")
    files[1].write_text("synthetic engine", encoding="utf-8")
    files[2].write_text("synthetic adapter", encoding="utf-8")
    files[4].write_text("synthetic launcher", encoding="utf-8")
    lock = {
        "files": {
            name: hashlib.sha256(item.read_bytes()).hexdigest()
            for name, item in zip(names, files, strict=True)
        }
    }
    lock_path = files[3].parent / "pilot-lock.json"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "PILOT", files[3].parent)
    monkeypatch.setattr(m, "LOCK", lock_path)
    assert len(m.verify_lock()["cases"]) == 5
    files[1].write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="LOCK_MISMATCH"):
        m.verify_lock()


def test_noninteractive_run_stops_before_private_access(monkeypatch: Any) -> None:
    class NonTTY:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(m.sys, "stdin", NonTTY())
    monkeypatch.setattr(m, "verify_lock", lambda: pytest.fail("unexpected lock read"))
    with pytest.raises(ValueError, match="LOCAL_INTERACTIVE_TERMINAL"):
        m.run_local()


def test_windows_trust_bundle_uses_only_server_auth_roots(tmp_path: Path, monkeypatch: Any) -> None:
    if m.os.name != "nt":
        assert m.trusted_roots(tmp_path) == "system"
        return
    roots = [
        (b"trusted", "x509_asn", frozenset({"1.3.6.1.5.5.7.3.1"})),
        (b"unrestricted", "x509_asn", True),
        (b"wrong-use", "x509_asn", {"1.2.3"}),
    ]
    monkeypatch.setattr(m.ssl, "enum_certificates", lambda name: roots)
    monkeypatch.setattr(m.ssl, "DER_cert_to_PEM_cert", lambda cert: cert.decode() + "\n")
    bundle = Path(m.trusted_roots(tmp_path))
    assert bundle.read_text().splitlines() == ["trusted", "unrestricted"]


def test_private_run_directory_can_hold_a_synthetic_report(
    tmp_path: Path, monkeypatch: Any
) -> None:
    pilot_dir = tmp_path / "pilot"
    pilot_dir.mkdir()
    monkeypatch.setattr(m, "PRIVATE", tmp_path)
    monkeypatch.setattr(m, "PILOT", pilot_dir)
    destination = m.private_run_directory()
    assert pilot_dir in destination.parents
    synthetic = destination / "results.html"
    synthetic.write_text("synthetic-only", encoding="utf-8")
    assert synthetic.read_text(encoding="utf-8") == "synthetic-only"


def test_local_run_keeps_credentials_and_synthetic_result_out_of_stdout(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    class Cursor:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def execute(self, sql: str) -> None:
            assert sql == "SHOW transaction_read_only"

        def fetchone(self) -> tuple[str]:
            return ("on",)

    class Info:
        ssl_in_use = True

    class Connection:
        info = Info()
        closed = False

        def set_session(self, **kwargs: Any) -> None:
            assert kwargs == {"readonly": True, "autocommit": False}

        def cursor(self) -> Any:
            return Cursor()

        def close(self) -> None:
            self.closed = True

    connection = Connection()
    supplied: dict[str, Any] = {}

    class Driver:
        def connect(self, **kwargs: Any) -> Any:
            supplied.update(kwargs)
            return connection

    row = {
        "company": "Synthetic company",
        "stated_announcement_date": date(2020, 1, 1),
        "source_filed_date": date(2020, 1, 2),
        "declared_date_scenario": {
            "status": "COMPLETE_DESCRIPTIVE_WINDOW",
            "cumulative": Decimal("0.1234"),
        },
        "filing_date_scenario": {"status": "MISSING", "cumulative": None},
    }
    secrets = iter(["synthetic-user", "synthetic-password"])
    monkeypatch.setattr(m, "interactive_terminal", lambda: True)
    monkeypatch.setattr(m, "verify_lock", lambda: {"cases": []})
    monkeypatch.setattr(m, "private_run_directory", lambda: tmp_path)
    monkeypatch.setattr(m, "trusted_roots", lambda path: "synthetic-roots")
    monkeypatch.setattr(m.importlib, "import_module", lambda name: Driver())
    monkeypatch.setattr(m.getpass, "getpass", lambda prompt: next(secrets))
    monkeypatch.setattr(m, "analyse", lambda conn, roster: [row])
    if hasattr(m.os, "startfile"):
        monkeypatch.setattr(m.os, "startfile", lambda path: None)
    m.run_local()
    out = capsys.readouterr().out
    assert "synthetic-user" not in out and "synthetic-password" not in out and "12.34%" not in out
    assert "12.34%" in (tmp_path / "results.html").read_text(encoding="utf-8")
    assert supplied["sslmode"] == "verify-full" and supplied["sslrootcert"] == "synthetic-roots"
    assert supplied["ssl_min_protocol_version"] == "TLSv1.2"
    assert supplied["host"] == m.HOST and connection.closed


def test_failure_does_not_echo_exception_text(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(m.sys, "argv", ["pilot", "--run-local"])

    def fail() -> None:
        raise ValueError("synthetic-secret-never-display")

    monkeypatch.setattr(m, "run_local", fail)
    with pytest.raises(SystemExit):
        m.main()
    out = capsys.readouterr().out
    assert "ValueError" in out and "synthetic-secret-never-display" not in out
