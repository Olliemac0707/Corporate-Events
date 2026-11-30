"""Run the locked pilot once, with fixed, non-sensitive failure categories.

The original connection arguments, research calculations and output are unchanged.
The diagnostic does not retry a sign-in or print database errors or observations.
"""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exploratory_wrds_local as pilot  # noqa: E402


@dataclass
class ConnectionState:
    attempted: bool = False
    established: bool = False


def safe_category(error: Exception, state: ConnectionState) -> str:
    """Return only fixed labels, never provider messages or account details."""
    if not state.attempted:
        if isinstance(error, ValueError) and str(error) in pilot.SAFE_ERRORS:
            return str(error)
        return "PILOT_SETUP_ERROR"
    if state.established:
        sqlstate_categories = {
            "42501": "DATABASE_PERMISSION_ERROR",
            "57014": "DATABASE_QUERY_TIMEOUT",
            "42703": "DATABASE_COLUMN_UNAVAILABLE",
            "42P01": "DATABASE_TABLE_UNAVAILABLE",
            "08006": "DATABASE_CONNECTION_LOST",
        }
        code = getattr(error, "pgcode", None)
        if isinstance(code, str) and code in sqlstate_categories:
            return sqlstate_categories[code]
        if isinstance(error, ValueError) and str(error) in pilot.SAFE_ERRORS:
            return str(error)
        return "DATABASE_OR_REPORT_ERROR"

    detail = str(error).casefold()
    if any(text in detail for text in ("certificate verify failed", "certificate has expired")):
        return "CERTIFICATE_VERIFICATION_ERROR"
    if any(
        text in detail
        for text in (
            "password authentication failed",
            "pam authentication failed",
            "authentication failed",
            "no password supplied",
            "account is locked",
            "account locked",
        )
    ):
        return "AUTHENTICATION_OR_MFA_ERROR"
    if "timeout" in detail or "timed out" in detail:
        return "CONNECTION_OR_MFA_TIMEOUT"
    if any(
        text in detail
        for text in (
            "could not translate host name",
            "connection refused",
            "network is unreachable",
            "no route to host",
            "could not connect to server",
        )
    ):
        return "NETWORK_CONNECTION_ERROR"
    return "CONNECTION_ERROR_UNCLASSIFIED"


def run_with_diagnostics(driver: Any) -> int:
    """Observe one connection attempt and leave the locked pilot in control."""
    state = ConnectionState()
    original_connect = driver.connect

    def observed_connect(*args: Any, **kwargs: Any) -> Any:
        state.attempted = True
        connection = original_connect(*args, **kwargs)
        state.established = True
        return connection

    driver.connect = observed_connect
    try:
        pilot.run_local()
        return 0
    except Exception as error:
        stage = (
            "AFTER_CONNECTION"
            if state.established
            else "CONNECTING"
            if state.attempted
            else "BEFORE_CONNECTION"
        )
        print("The pilot stopped. Stage:", stage)
        print("Diagnostic category:", safe_category(error, state))
        print("No automatic sign-in retry was made.")
        return 2
    finally:
        driver.connect = original_connect


def main() -> None:
    if not pilot.interactive_terminal():
        print("PILOT_REQUIRES_LOCAL_INTERACTIVE_TERMINAL")
        raise SystemExit(2)
    try:
        driver = importlib.import_module("psycopg2")
    except ImportError:
        print("PILOT_DATABASE_DRIVER_UNAVAILABLE")
        raise SystemExit(2) from None
    raise SystemExit(run_with_diagnostics(driver))


if __name__ == "__main__":
    main()
