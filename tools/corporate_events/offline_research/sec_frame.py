"""Offline filing-frame prototype using the existing SEC index parser and census cache."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import sqlite3
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools/corporate_events"))
census = importlib.import_module("sec_census")
PRIVATE = REPO / "reports/corporate-event-alpha-v1/phase2-private"
SNAPSHOT = "sec-index-metadata-v1-cached-completion-20261108T181347Z"
AUTHORITY = "2e00caafed8eb2ff3c5fd4410f1a8c592b6ac622640c1d4f2989783cb4237894"
SEED = "corporate-event-alpha-v1|session08|filing-frame-demo-v1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS configuration (document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quarters (
    year INTEGER, quarter INTEGER, digest TEXT NOT NULL, PRIMARY KEY (year, quarter));
CREATE TABLE IF NOT EXISTS records (
    accession TEXT, filed TEXT, raw_form TEXT, form TEXT, role TEXT, cik TEXT, path TEXT,
    source_year INTEGER, source_quarter INTEGER,
    PRIMARY KEY (accession, filed, raw_form, form, role, cik, path, source_year, source_quarter)
) WITHOUT ROWID;
"""


def json_text(value: object) -> str:
    return json.dumps(value, sort_keys=True, indent=2) + "\n"


def write_fixed(path: Path, value: object) -> None:
    data = json_text(value).encode()
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Existing output differs: {path.name}")
        return
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_bytes(data)
    pending.replace(path)


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def binding(db: sqlite3.Connection, config: dict[str, Any]) -> None:
    db.executescript(SCHEMA)
    encoded = json_text(config)
    old = db.execute("SELECT document FROM configuration").fetchall()
    if old and old != [(encoded,)]:
        raise ValueError("Frame configuration or input hashes changed")
    if not old:
        with db:
            db.execute("INSERT INTO configuration VALUES (?)", (encoded,))


def rows_for(
    rows: Iterable[Any],
    aliases: dict[str, str],
    source_year: int,
    quarter: int,
) -> Iterable[tuple[str, str, str, str, str, str, str, int, int]]:
    for row in rows:
        if not "2006-01-01" <= row.filed <= "2015-12-31":
            continue
        form = aliases.get(row.form.upper(), "")
        for family, role in census.discovery_routes(form):
            if family == "SHARE_REPURCHASE":
                yield (
                    Path(row.filename).stem,
                    row.filed,
                    row.form,
                    form,
                    role,
                    row.cik,
                    row.filename,
                    source_year,
                    quarter,
                )


def ingest(
    db: sqlite3.Connection,
    year: int,
    quarter: int,
    digest: str,
    rows: Iterable[Any],
    aliases: dict[str, str],
) -> None:
    old = db.execute(
        "SELECT digest FROM quarters WHERE year=? AND quarter=?",
        (year, quarter),
    ).fetchone()
    if old:
        if old != (digest,):
            raise ValueError("Quarter receipt differs")
        return
    with db:
        db.executemany(
            "INSERT OR IGNORE INTO records VALUES (?,?,?,?,?,?,?,?,?)",
            rows_for(rows, aliases, year, quarter),
        )
        db.execute("INSERT INTO quarters VALUES (?,?,?)", (year, quarter, digest))


def rank(accession: str) -> str:
    return hashlib.sha256(f"{SEED}|{accession}".encode()).hexdigest()


def draw(db: sqlite3.Connection, quota: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One accession per unit. Conflicting identities stay visible in a separate stratum."""
    if quota < 1:
        raise ValueError("Positive quota required")
    db.row_factory = sqlite3.Row
    db.create_function("frame_rank", 1, rank, deterministic=True)
    db.execute("DROP TABLE IF EXISTS temp.ranked")
    db.execute("""
        CREATE TEMP TABLE ranked AS
        WITH units AS (
            SELECT accession, SUBSTR(MIN(filed),1,4) AS filing_year,
                   CASE WHEN COUNT(DISTINCT filed) = 1 AND COUNT(DISTINCT form) = 1
                             AND COUNT(DISTINCT cik) = 1 AND COUNT(DISTINCT path) = 1
                        THEN MIN(form) ELSE 'UNRESOLVED_ACCESSION_METADATA' END AS stratum,
                   MIN(filed) AS filed, MIN(path) AS filing_path,
                   MIN(role) AS source_role, COUNT(*) AS provenance_records
            FROM records GROUP BY accession
        )
        SELECT *, ROW_NUMBER() OVER (
            PARTITION BY filing_year,stratum ORDER BY frame_rank(accession),accession
        ) AS draw_rank, COUNT(*) OVER (PARTITION BY filing_year,stratum) AS population
        FROM units
    """)
    counts = [
        dict(row)
        for row in db.execute(
            """
            SELECT filing_year,stratum,COUNT(*) AS population,
                SUM(CASE WHEN draw_rank <= ? THEN 1 ELSE 0 END) AS selected
            FROM ranked GROUP BY filing_year,stratum ORDER BY filing_year,stratum
        """,
            (quota,),
        )
    ]
    selected = []
    for row in db.execute(
        """
        SELECT * FROM ranked WHERE draw_rank <= ? ORDER BY filing_year,stratum,draw_rank
    """,
        (quota,),
    ):
        item = dict(row)
        conflict = item["stratum"] == "UNRESOLVED_ACCESSION_METADATA"
        source_path = item.pop("filing_path")
        item["url"] = None if conflict else "https://www.sec.gov/Archives/" + source_path
        if conflict:
            item["filed"] = None
            item["source_role"] = "UNRESOLVED"
        item["selection_state"] = "UNRESOLVED" if conflict else "SELECTED_PENDING"
        item["probability"] = {
            "numerator": min(quota, item["population"]),
            "denominator": item["population"],
        }
        item["source_records"] = [
            dict(provenance)
            for provenance in db.execute(
                "SELECT filed,raw_form,form,role,cik,path,source_year,source_quarter "
                "FROM records WHERE accession=? "
                "ORDER BY source_year,source_quarter,filed,form,raw_form,cik,path",
                (item["accession"],),
            )
        ]
        selected.append(item)
    return selected, counts


def run(output: Path, quota: int) -> dict[str, Any]:
    if not 1 <= quota <= 100:
        raise ValueError("Demo quota must be between 1 and 100 per stratum")
    source = PRIVATE / "snapshots" / SNAPSHOT
    manifest = source / "authority-manifest.json"
    if digest_file(manifest) != AUTHORITY:
        raise ValueError("Census authority changed")
    authority = json.loads(manifest.read_bytes())
    sources = source / "source-objects.jsonl"
    if digest_file(sources) != authority["files"][sources.name]:
        raise ValueError("Census source registry changed")
    protocol = REPO / "protocols/corporate-event-alpha-v1/event-data-protocol.toml"
    protocol_hash = digest_file(protocol)
    if protocol_hash != "7ea4068670d4e05dff80399c1fa9a1863a593c4521d4e6c70d067e0e67a36932":
        raise ValueError("Frozen protocol changed")
    aliases = tomllib.loads(protocol.read_text(encoding="utf-8"))["source_registry"]["form_aliases"]
    config = {
        "authority_sha256": AUTHORITY,
        "source_registry_sha256": digest_file(sources),
        "snapshot": SNAPSHOT,
        "protocol_sha256": protocol_hash,
        "quota": quota,
        "seed": SEED,
        "frame_builder_sha256": digest_file(Path(__file__)),
    }
    refs = [json.loads(line) for line in sources.read_bytes().splitlines()]
    selected_refs = sorted(
        ((r["year"], r["quarter"], r) for r in refs if 2006 <= r["year"] <= 2015),
        key=lambda item: item[:2],
    )
    if [(y, q) for y, q, _ in selected_refs] != [
        (y, q) for y in range(2006, 2016) for q in range(1, 5)
    ]:
        raise ValueError("Incomplete development index authority")
    output.mkdir(exist_ok=True)
    cache = census.Cache(PRIVATE)
    with sqlite3.connect(output / "frame.sqlite3") as db:
        binding(db, config)
        for year, quarter, r in selected_refs:
            stamp = db.execute(
                "SELECT digest FROM quarters WHERE year=? AND quarter=?",
                (year, quarter),
            ).fetchone()
            if stamp:
                if stamp != (r["sha256"],):
                    raise ValueError("Quarter receipt differs")
                continue
            raw = cache.read(r["sha256"])
            content, encoding = census.index_payload(raw, r["url"])
            ingest(db, year, quarter, r["sha256"], census.parse_master(content, encoding), aliases)
        selected, counts = draw(db, quota)
    plan = {
        "status": "OFFLINE_PROTOTYPE_INACTIVE",
        "config": config,
        "input_quarters": 40,
        "population_unit": "Unique SEC accession from all six registered buyback filing forms",
        "design": "Fixed-seed hash permutation within filing-year and canonical-form strata",
        "probability_interpretation": "Nominal n/N under a uniform seed permutation model",
        "population_strata": counts,
        "selected": selected,
        "network_requests": 0,
    }
    write_fixed(output / "selection.json", plan)
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quota", type=int, default=5)
    args = parser.parse_args()
    target = PRIVATE / "december-reconciliation-v1/session-08"
    plan = run(target / "development-frame", args.quota)
    total = sum(r["population"] for r in plan["population_strata"])
    print(f"Offline filing identities {total:,}. Selected {len(plan['selected'])}.")


if __name__ == "__main__":
    main()
