"""Exercise the single-lead budget, framing and fail-closed transport."""

from __future__ import annotations

import importlib.util
import io
import ssl
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "lead_chunked_test", ROOT / "tools/corporate_events/sec_prior_lead_chunked.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def entry() -> dict[str, Any]:
    return {
        "url": m.TARGET,
        "accession": "0001104659-08-047772",
        "filed": "2008-07-25",
        "form": "8-K",
        "index_filer_cik": "896985",
    }


def submission() -> bytes:
    return (
        b"<SEC-DOCUMENT>example\n<SEC-HEADER>\nACCESSION NUMBER: 0001104659-08-047772\n"
        b"CONFORMED SUBMISSION TYPE: 8-K\nFILED AS OF DATE: 20080725\n"
        b"CENTRAL INDEX KEY: 896985\n</SEC-HEADER>\n<DOCUMENT>\n"
        b"<TYPE>8-K\n<TEXT>example</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>\n"
    )


def chunked(raw: bytes, terminate: bool = True) -> bytes:
    chunks = [raw[:35], raw[35:]]
    result = b"".join(f"{len(c):X}\r\n".encode() + c + b"\r\n" for c in chunks if c)
    return result + (b"0\r\n\r\n" if terminate else b"")


class WireSocket:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def makefile(self, *args: Any, **kwargs: Any) -> io.BytesIO:
        return io.BytesIO(self.data)


class Connection:
    def __init__(self, wire: bytes) -> None:
        self.response = m.http.client.HTTPResponse(WireSocket(wire))
        self.response.begin()
        self.calls: list[Any] = []
        self.closed = False

    def request(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))

    def getresponse(self) -> Any:
        return self.response

    def close(self) -> None:
        self.closed = True
        self.response.close()


def wire(body: bytes, headers: bytes = b"Transfer-Encoding: chunked\r\n") -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n" + headers + b"\r\n" + body


def test_accepts_chunked_or_bounded_length() -> None:
    assert (
        m.checked_headers(200, [("Content-Type", "text/plain"), ("Transfer-Encoding", "chunked")])
        is None
    )
    assert m.checked_headers(200, [("Content-Type", "text/plain"), ("Content-Length", "7")]) == 7


@pytest.mark.parametrize(
    "status,pairs",
    [
        (301, [("Content-Type", "text/plain"), ("Transfer-Encoding", "chunked")]),
        (403, [("Content-Type", "text/plain"), ("Transfer-Encoding", "chunked")]),
        (200, [("Content-Type", "text/plain")]),
        (200, [("Content-Type", "text/plain"), ("Content-Length", "8388609")]),
        (200, [("Content-Type", "text/plain"), ("Content-Length", "0")]),
        (200, [("Content-Type", "text/plain"), ("Transfer-Encoding", "gzip, chunked")]),
        (
            200,
            [
                ("Content-Type", "text/plain"),
                ("Transfer-Encoding", "chunked"),
                ("Content-Length", "3"),
            ],
        ),
        (
            200,
            [
                ("Content-Type", "text/plain"),
                ("Transfer-Encoding", "chunked"),
                ("Transfer-Encoding", "chunked"),
            ],
        ),
        (200, [("Content-Type", "text/html"), ("Transfer-Encoding", "chunked")]),
        (
            200,
            [
                ("Content-Type", "text/plain"),
                ("Transfer-Encoding", "chunked"),
                ("Content-Encoding", "gzip"),
            ],
        ),
    ],
)
def test_rejects_invalid_or_ambiguous_headers(status: int, pairs: list[tuple[str, str]]) -> None:
    with pytest.raises(ValueError):
        m.checked_headers(status, pairs)


def test_exact_single_target_and_cap(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(m, "CAP", 16)
    ledger = m.Ledger(tmp_path / "live", "binding")
    with pytest.raises(ValueError, match="ATTEMPT_FORBIDDEN"):
        ledger.reserve("https://www.sec.gov/not-the-target")
    ledger.reserve(m.TARGET)
    ledger.charge(16)
    with pytest.raises(ValueError, match="BYTE_CAP"):
        ledger.charge(1)
    with pytest.raises(ValueError, match="ATTEMPT_FORBIDDEN"):
        ledger.reserve(m.TARGET)


@pytest.mark.parametrize("framing", ["chunked", "length"])
def test_transport_validates_complete_source(tmp_path: Path, framing: str) -> None:
    raw = submission()
    if framing == "chunked":
        response_wire = wire(chunked(raw))
    else:
        response_wire = wire(raw, f"Content-Length: {len(raw)}\r\n".encode())
    conn = Connection(response_wire)
    ledger = m.Ledger(tmp_path / "live", "binding")
    ledger.reserve(m.TARGET)
    m.receive(
        entry(), "synthetic contact", ledger, ssl.create_default_context(), lambda *a, **k: conn
    )
    attempt = ledger.state["attempts"][0]
    assert attempt["outcome"] == "SOURCE_VALIDATED"
    assert attempt["bytes"] == len(raw)
    assert m.sec.Cache(ledger.root).read(attempt["sha256"]) == raw
    assert conn.closed and len(conn.calls) == 1 and m.sec.NETWORK_HOST.get() is None


def test_truncated_chunked_response_is_charged_and_preserved(tmp_path: Path) -> None:
    raw = submission()
    conn = Connection(wire(chunked(raw, terminate=False)))
    ledger = m.Ledger(tmp_path / "live", "binding")
    ledger.reserve(m.TARGET)
    with pytest.raises(ValueError, match="PARTIAL_RESPONSE"):
        m.receive(
            entry(), "synthetic contact", ledger, ssl.create_default_context(), lambda *a, **k: conn
        )
    fragment = (ledger.root / "response-01.part").read_bytes()
    assert fragment == raw and ledger.state["received_body_bytes"] == len(raw)
    assert conn.closed


def test_chunked_response_stops_at_cap_without_reading_more(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(m, "CAP", 16)
    conn = Connection(wire(chunked(submission())))
    ledger = m.Ledger(tmp_path / "live", "binding")
    ledger.reserve(m.TARGET)
    with pytest.raises(ValueError, match="BODY_CAP"):
        m.receive(
            entry(), "synthetic contact", ledger, ssl.create_default_context(), lambda *a, **k: conn
        )
    assert ledger.state["received_body_bytes"] == 16
    assert (ledger.root / "response-01.part").read_bytes() == submission()[:16]


def test_scheduler_snapshot_allows_only_one_new_target_attempt() -> None:
    original = {m.TARGET: 1, "another-source": 5}
    assert m.scheduler_difference(original, original.copy()) == 0
    assert m.scheduler_difference(original, {m.TARGET: 2, "another-source": 5}) == 1
    for changed in [
        {m.TARGET: 3, "another-source": 5},
        {m.TARGET: 1, "another-source": 6},
        {m.TARGET: 1, "another-source": 5, "new-source": 1},
    ]:
        with pytest.raises(ValueError):
            m.scheduler_difference(original, changed)


def test_replays_original_cached_sources_and_detects_tampering(tmp_path: Path) -> None:
    cache = m.sec.Cache(tmp_path / "old")
    entries = [
        {
            "url": m.prior.URLS[0],
            "accession": "0000902664-07-002360",
            "filed": "2007-07-26",
            "form": "8-K",
            "index_filer_cik": "350199",
        },
        {
            "url": m.prior.URLS[1],
            "accession": "0000902664-07-002366",
            "filed": "2007-07-26",
            "form": "8-K",
            "index_filer_cik": "350199",
        },
        entry(),
    ]
    attempts = []
    for item in entries[:2]:
        raw = (
            f"<SEC-DOCUMENT>synthetic\n<SEC-HEADER>\nACCESSION NUMBER: {item['accession']}\n"
            f"CONFORMED SUBMISSION TYPE: 8-K\nFILED AS OF DATE: {item['filed'].replace('-', '')}\n"
            f"CENTRAL INDEX KEY: {item['index_filer_cik']}\n</SEC-HEADER>\n<DOCUMENT>\n"
            "<TYPE>8-K\n<TEXT>synthetic</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>\n"
        ).encode()
        cached = cache.store(item["url"], raw, "text/plain")
        attempts.append(
            {
                "url": item["url"],
                "outcome": "SOURCE_VALIDATED",
                "sha256": cached["sha256"],
                "bytes": len(raw),
                "validation": m.prior.check_submission(raw, item),
            }
        )
    attempts.append({"outcome": "STOPPED"})
    assert m.replay_original_sources(attempts, entries, cache) == 2
    cache.object_path(attempts[0]["sha256"]).write_bytes(b"changed")
    with pytest.raises(Exception, match="IMMUTABLE_CACHE_HASH_MISMATCH"):
        m.replay_original_sources(attempts, entries, cache)


def test_ledger_write_failure_preserves_read_high_water(tmp_path: Path, monkeypatch: Any) -> None:
    ledger = m.Ledger(tmp_path / "live", "binding")
    ledger.reserve(m.TARGET)

    def fail_save() -> None:
        raise PermissionError("synthetic")

    monkeypatch.setattr(ledger, "save", fail_save)
    with pytest.raises(ValueError, match="LEDGER_CHARGE_FAILED"):
        m.persist_read(ledger, io.BytesIO(), b"abc")
    incident = m.json.loads((ledger.root / "uncommitted-body-read-incident.json").read_bytes())
    assert incident["bytes_read_but_not_written_in_this_block"] == 3
    assert incident["in_memory_body_bytes_at_failure"] == 3
    assert incident["original_state_and_pending_preserved"]


def test_unapproved_acquisition_stops_before_contact_or_network(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(m, "PRIVATE", tmp_path)
    monkeypatch.setattr(m, "preflight", lambda: ({}, "binding", 0))
    monkeypatch.setattr(
        m.sec, "private_contact", lambda *a: pytest.fail("approval must come first")
    )
    with pytest.raises(ValueError, match="EXPLICIT_APPROVAL"):
        m.run("acquire")
    assert not list(tmp_path.iterdir())
