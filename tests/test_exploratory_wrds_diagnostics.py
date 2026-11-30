"""Exercise diagnostics using synthetic failures and no database connections."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "exploratory_wrds_diagnostics_test",
    ROOT / "tools/corporate_events/exploratory_wrds_diagnostics.py",
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("password authentication failed for secret-user", "AUTHENTICATION_OR_MFA_ERROR"),
        ("PAM authentication failed; secret-password", "AUTHENTICATION_OR_MFA_ERROR"),
        ("timeout expired: secret-password", "CONNECTION_OR_MFA_TIMEOUT"),
        ("SSL certificate verify failed: secret-user", "CERTIFICATE_VERIFICATION_ERROR"),
        ("connection refused for secret-user", "NETWORK_CONNECTION_ERROR"),
        ("unrecognized failure containing secret-password", "CONNECTION_ERROR_UNCLASSIFIED"),
    ],
)
def test_connection_errors_are_mapped_to_fixed_categories(message: str, expected: str) -> None:
    state = m.ConnectionState(attempted=True)
    assert m.safe_category(RuntimeError(message), state) == expected


def test_success_forwards_one_connection_unchanged_and_restores_driver(
    monkeypatch: Any,
) -> None:
    arguments: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    connection = object()

    def connect(*args: Any, **kwargs: Any) -> object:
        arguments.append((args, kwargs))
        return connection

    driver = SimpleNamespace(connect=connect)

    def fake_pilot() -> None:
        assert driver.connect("synthetic-host", password="secret-password") is connection

    monkeypatch.setattr(m.pilot, "run_local", fake_pilot)
    assert m.run_with_diagnostics(driver) == 0
    assert arguments == [(("synthetic-host",), {"password": "secret-password"})]
    assert driver.connect is connect


def test_wrapper_runs_original_pilot_with_a_synthetic_driver(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    calls: list[dict[str, Any]] = []
    opened: list[str] = []

    class Cursor:
        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def execute(self, statement: str) -> None:
            assert statement == "SHOW transaction_read_only"

        def fetchone(self) -> tuple[str]:
            return ("on",)

    class Connection:
        info = SimpleNamespace(ssl_in_use=True)
        closed = False

        def set_session(self, **kwargs: Any) -> None:
            assert kwargs == {"readonly": True, "autocommit": False}

        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            self.closed = True

    connection = Connection()

    def connect(**kwargs: Any) -> Connection:
        calls.append(kwargs)
        return connection

    driver = SimpleNamespace(connect=connect)
    secrets = iter(["synthetic-user", "synthetic-password"])
    monkeypatch.setattr(m.pilot, "interactive_terminal", lambda: True)
    monkeypatch.setattr(m.pilot, "verify_lock", lambda: {"cases": []})
    monkeypatch.setattr(m.pilot, "private_run_directory", lambda: tmp_path)
    monkeypatch.setattr(m.pilot, "trusted_roots", lambda path: "synthetic-roots")
    monkeypatch.setattr(m.pilot.importlib, "import_module", lambda name: driver)
    monkeypatch.setattr(m.pilot.getpass, "getpass", lambda prompt: next(secrets))
    monkeypatch.setattr(m.pilot, "analyse", lambda conn, roster: [])
    monkeypatch.setattr(m.pilot.os, "startfile", lambda path: opened.append(path), raising=False)

    assert m.run_with_diagnostics(driver) == 0
    assert len(calls) == 1 and calls[0]["sslmode"] == "verify-full"
    assert calls[0]["user"] == "synthetic-user" and connection.closed
    assert driver.connect is connect and (tmp_path / "results.html").is_file()
    assert opened == [str(tmp_path / "results.html")]
    output = capsys.readouterr().out
    assert "synthetic-user" not in output and "synthetic-password" not in output


def test_failed_connection_does_not_retry_or_print_error_details(
    monkeypatch: Any, capsys: Any
) -> None:
    calls: list[int] = []

    def connect(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise RuntimeError("password authentication failed for secret-user secret-password")

    driver = SimpleNamespace(connect=connect)
    monkeypatch.setattr(m.pilot, "run_local", lambda: driver.connect())
    assert m.run_with_diagnostics(driver) == 2
    output = capsys.readouterr().out
    assert "CONNECTING" in output and "AUTHENTICATION_OR_MFA_ERROR" in output
    assert "secret-user" not in output and "secret-password" not in output
    assert len(calls) == 1 and driver.connect is connect


def test_error_after_connection_prints_only_fixed_database_category(
    monkeypatch: Any, capsys: Any
) -> None:
    class DatabaseError(Exception):
        pgcode = "42501"

    driver = SimpleNamespace(connect=lambda: object())
    original = driver.connect

    def fake_pilot() -> None:
        driver.connect()
        raise DatabaseError("secret-query-and-observation")

    monkeypatch.setattr(m.pilot, "run_local", fake_pilot)
    assert m.run_with_diagnostics(driver) == 2
    output = capsys.readouterr().out
    assert "AFTER_CONNECTION" in output and "DATABASE_PERMISSION_ERROR" in output
    assert "secret-query-and-observation" not in output
    assert driver.connect is original


def test_setup_failure_does_not_call_database(monkeypatch: Any, capsys: Any) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("must not connect")

    def fake_pilot() -> None:
        raise ValueError("PILOT_LOCK_MISMATCH")

    driver = SimpleNamespace(connect=forbidden)
    monkeypatch.setattr(m.pilot, "run_local", fake_pilot)
    assert m.run_with_diagnostics(driver) == 2
    output = capsys.readouterr().out
    assert "BEFORE_CONNECTION" in output and "PILOT_LOCK_MISMATCH" in output
    assert driver.connect is forbidden


def test_noninteractive_invocation_never_loads_driver(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(m.pilot, "interactive_terminal", lambda: False)

    def forbidden(name: str) -> None:
        raise AssertionError("must not import database driver")

    monkeypatch.setattr(m.importlib, "import_module", forbidden)
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2
    assert "PILOT_REQUIRES_LOCAL_INTERACTIVE_TERMINAL" in capsys.readouterr().out
