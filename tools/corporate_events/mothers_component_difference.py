"""Describe one known component difference using only cached SEC evidence."""

from __future__ import annotations

import json
import re
import sys
import tarfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sec_timing_diagnostics as base  # noqa: E402
import sec_two_archive_content_check as comparison  # noqa: E402
import sec_two_archive_ranges as core  # noqa: E402

sec = core.sec
ROOT, PRIVATE, PROTOCOL = core.ROOT, core.PRIVATE, core.PROTOCOL
OUTPUT = PRIVATE / "mothers-component-attribute-diagnostic-v2"
ACCESSION = "0001104659-08-048595"
REGISTERED = {
    "tools/corporate_events/mothers_component_difference.py",
    "tests/test_mothers_component_difference.py",
    "protocols/corporate-event-alpha-v1/mothers-component-difference-policy-v2.json",
}


def difference(source: bytes, archive: bytes) -> tuple[int, bytes, bytes]:
    """Return a single encompassing difference after removing line breaks."""
    left, right = source.replace(b"\n", b""), archive.replace(b"\n", b"")
    length = min(len(left), len(right))
    start = next((i for i in range(length) if left[i] != right[i]), length)
    tail = 0
    while tail < length - start and left[-1 - tail] == right[-1 - tail]:
        tail += 1
    return start, left[start : len(left) - tail], right[start : len(right) - tail]


class VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def visible_text(component: bytes) -> str:
    match = re.search(rb"(?is)<TEXT>(.*?)</TEXT>", component)
    if match is None:
        raise ValueError("MOTHERS_TEXT_COMPONENT_MISSING")
    parser = VisibleText()
    parser.feed(match[1].decode("latin-1"))
    parser.close()
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def run() -> dict[str, Any]:
    sec.preflight()
    registry = json.loads(
        (PROTOCOL / "mothers-component-difference-extension-v2.json").read_bytes()
    )
    if set(registry["files"]) != REGISTERED:
        raise ValueError("MOTHERS_DIAGNOSTIC_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("MOTHERS_DIAGNOSTIC_CODE_CHANGED")
    policy = json.loads((PROTOCOL / "mothers-component-difference-policy-v2.json").read_bytes())
    for name, digest in policy["private_inputs"].items():
        if core.sha_file(PRIVATE / name) != digest:
            raise ValueError("MOTHERS_DIAGNOSTIC_INPUT_CHANGED")
    for name, digest in policy["dependencies"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("MOTHERS_DIAGNOSTIC_DEPENDENCY_CHANGED")
    sec.EXTENSION_FILES = (*sec.EXTENSION_FILES, *REGISTERED, *policy["dependencies"])
    sec.install_firewall()
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("MOTHERS_DIAGNOSTIC_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    inspection = json.loads((PRIVATE / "two-archive-inspection-v1/summary.json").read_bytes())
    proofs = [p for p in inspection["proofs"] if any(
        m["accession"] == ACCESSION for m in p["matches"]
    )]
    if len(proofs) != 1 or not proofs[0]["gzip_eof_and_checksum_verified"]:
        raise ValueError("MOTHERS_ARCHIVE_PROOF_MISSING")
    proof = proofs[0]
    match = next(m for m in proof["matches"] if m["accession"] == ACCESSION)
    archive_path = (
        PRIVATE / "two-archive-inspection-v1/archives" / (proof["archive_sha256"] + ".gz")
    )
    if core.sha_file(archive_path) != proof["archive_sha256"]:
        raise ValueError("MOTHERS_ARCHIVE_CHANGED")
    source = sec.Cache(PRIVATE / "repurchase-acquisition-v1").read(match["original_source_sha256"])
    body = None
    with tarfile.open(archive_path, mode="r|gz") as tar:
        for member in tar:
            if member.name == match["member_name"]:
                if not member.isfile() or member.size > core.TARGET_CAP:
                    raise ValueError("MOTHERS_ARCHIVE_MEMBER_INVALID")
                stream = tar.extractfile(member)
                if stream is None:
                    raise ValueError("MOTHERS_ARCHIVE_MEMBER_MISSING")
                body = stream.read(core.TARGET_CAP + 1)
                break
    if body is None or sec.sha(body) != match["member_sha256"]:
        raise ValueError("MOTHERS_ARCHIVE_MEMBER_CHANGED")
    left, right = comparison.documents(source), comparison.documents(body)
    if len(left) != 3 or len(right) != 3 or left[1:] != right[1:]:
        raise ValueError("MOTHERS_UNEXPECTED_COMPONENT_DIFFERENCE")
    start, inserted, removed = difference(left[0], right[0])
    flat_source, flat_archive = left[0].replace(b"\n", b""), right[0].replace(b"\n", b"")
    if (
        inserted != b" -"
        or removed != b""
        or flat_source[:start] + flat_source[start + len(inserted) :] != flat_archive
        or b'font- -size:10.0pt;' not in flat_source[max(0, start - 10) : start + 30]
        or b'font-size:10.0pt;' not in flat_archive[max(0, start - 10) : start + 30]
        or visible_text(flat_source) != visible_text(flat_archive)
    ):
        raise ValueError("MOTHERS_DIFFERENCE_NOT_EXPECTED_ATTRIBUTE_TYPO")
    result = {
        "status": "OFFLINE_ATTRIBUTE_DIFFERENCE_CHARACTERIZED",
        "accession": ACCESSION,
        "source_sha256": match["original_source_sha256"],
        "archive_sha256": proof["archive_sha256"],
        "archive_member_sha256": match["member_sha256"],
        "complete_archive_checksum_previously_verified": True,
        "components_compared": 3,
        "components_matching_after_line_ending_normalization": 2,
        "first_component_raw_or_normalized_bytes_equal": False,
        "first_component_single_difference_after_linebreak_removal": (
            "Two extra bytes in a CSS style attribute in the cached source copy."
        ),
        "first_component_html_text_equal_after_linebreak_removal": True,
        "raw_discrepancy_preserved": True,
        "source_authority_or_public_time_certified": False,
        "independent_full_source_review_completed": False,
        "model_rows_eligible": 0,
        "new_HTTP_requests": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(
        OUTPUT / "receipt.json",
        {"summary_sha256": sec.file_sha(OUTPUT / "summary.json"), "registry": registry},
    )
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(run()), flush=True)
    except Exception as error:
        print(
            json.dumps({"status": "MOTHERS_DIAGNOSTIC_STOPPED", "reason": base.safe_reason(error)})
        )
        raise SystemExit(2) from None
