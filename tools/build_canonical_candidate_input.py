#!/usr/bin/env python3
"""Freeze the 842-node canonical-candidate input for provider graph work.

The original DOI-only input remains immutable at
``data/induced-citation-network/input/doi_set.txt``.  This builder creates a
separate canonical-candidate ledger that retains all 842 source rows and only
uses the Sheet-snapshotted provider IDs for the 38 rows without a DOI.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[1]
DOI_ROWS_PATH = REPO_ROOT / "data" / "induced-citation-network" / "input" / "doi_rows.csv"
NO_DOI_SEEDS_PATH = REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "no_doi_seed_manifest.jsonl"
NO_DOI_RECEIPT_PATH = REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "no_doi_seed_source_receipt.json"
OUTPUT_DIRECTORY = REPO_ROOT / "data" / "canonical-candidate-network" / "input"
OUTPUT_PATH = OUTPUT_DIRECTORY / "canonical_candidate_manifest.jsonl"
SUMMARY_PATH = OUTPUT_DIRECTORY / "canonical_candidate_manifest.summary.json"
CHECKSUM_PATH = OUTPUT_DIRECTORY / "canonical_candidate_manifest.sha256"

EXPECTED_SOURCE_ROWS = 842
EXPECTED_DOI_ROWS = 804
EXPECTED_NO_DOI_ROWS = 38
S2_ID_LENGTH = 40


class InputError(RuntimeError):
    """An immutable-source invariant failed."""


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    if pretty:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    return text.encode("utf-8")


def write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise InputError(f"invalid JSONL in {path} line {line_number}") from exc
        if not isinstance(value, dict):
            raise InputError(f"non-object JSONL record in {path} line {line_number}")
        records.append(value)
    return records


def normalized_doi(value: str) -> str | None:
    value = value.strip().lower()
    return value or None


def require_string(record: dict[str, Any], key: str, context: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"missing {key} for {context}")
    return value.strip()


def require_s2_ids(value: Any, context: str) -> list[str]:
    if not isinstance(value, list):
        raise InputError(f"s2_paper_ids must be an array for {context}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or len(item) != S2_ID_LENGTH or any(char not in "0123456789abcdefABCDEF" for char in item):
            raise InputError(f"invalid S2 identifier for {context}")
        output.append(item.lower())
    if len(set(output)) != len(output):
        raise InputError(f"duplicate S2 identifier for {context}")
    return output


def require_openalex_ids(value: Any, context: str) -> list[str]:
    if not isinstance(value, list):
        raise InputError(f"openalex_ids must be an array for {context}")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str) or len(item) < 2 or item[:1].upper() != "W" or not item[1:].isdigit():
            raise InputError(f"invalid OpenAlex identifier for {context}")
        output.append(item.upper())
    if len(set(output)) != len(output):
        raise InputError(f"duplicate OpenAlex identifier for {context}")
    return output


def provider_seed(kind: str, doi: str | None, provider_ids: list[str]) -> dict[str, Any]:
    if doi is not None:
        if provider_ids:
            raise InputError(f"DOI row unexpectedly supplied {kind} provider identifiers")
        if kind == "semantic-scholar":
            return {"lookup_mode": "doi", "identifiers": ["DOI:" + doi]}
        return {"lookup_mode": "doi", "identifiers": [doi]}
    return {
        "lookup_mode": "provider_id" if provider_ids else "no_identifier",
        "identifiers": provider_ids,
    }


def build() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with DOI_ROWS_PATH.open(newline="", encoding="utf-8") as handle:
        doi_rows = list(csv.DictReader(handle))
    if len(doi_rows) != EXPECTED_SOURCE_ROWS:
        raise InputError(f"expected {EXPECTED_SOURCE_ROWS} DOI source rows, got {len(doi_rows)}")
    no_doi_records = read_jsonl(NO_DOI_SEEDS_PATH)
    if len(no_doi_records) != EXPECTED_NO_DOI_ROWS:
        raise InputError(f"expected {EXPECTED_NO_DOI_ROWS} no-DOI seed rows, got {len(no_doi_records)}")

    no_doi_by_candidate: dict[str, dict[str, Any]] = {}
    s2_claims: dict[str, str] = {}
    openalex_claims: dict[str, str] = {}
    for record in no_doi_records:
        candidate_id = require_string(record, "canonical_candidate_id", "no-DOI seed")
        if candidate_id in no_doi_by_candidate:
            raise InputError(f"duplicate no-DOI canonical_candidate_id: {candidate_id}")
        source_row = record.get("source_row_number")
        if not isinstance(source_row, int):
            raise InputError(f"invalid source_row_number for {candidate_id}")
        s2_ids = require_s2_ids(record.get("s2_paper_ids"), candidate_id)
        openalex_ids = require_openalex_ids(record.get("openalex_ids"), candidate_id)
        for identifier in s2_ids:
            if identifier in s2_claims:
                raise InputError(f"S2 identifier collision between {s2_claims[identifier]} and {candidate_id}")
            s2_claims[identifier] = candidate_id
        for identifier in openalex_ids:
            if identifier in openalex_claims:
                raise InputError(f"OpenAlex identifier collision between {openalex_claims[identifier]} and {candidate_id}")
            openalex_claims[identifier] = candidate_id
        no_doi_by_candidate[candidate_id] = {
            "source_row_number": source_row,
            "work_id": require_string(record, "work_id", candidate_id),
            "s2_paper_ids": s2_ids,
            "openalex_ids": openalex_ids,
        }

    records: list[dict[str, Any]] = []
    source_candidates: set[str] = set()
    observed_no_doi: set[str] = set()
    doi_count = 0
    for expected_index, row in enumerate(doi_rows, start=1):
        input_order = require_string(row, "input_order", f"source position {expected_index}")
        if input_order != str(expected_index):
            raise InputError(f"input order mismatch at source position {expected_index}: {input_order}")
        candidate_id = require_string(row, "canonical_candidate_id", f"input order {input_order}")
        if candidate_id in source_candidates:
            raise InputError(f"duplicate canonical_candidate_id in DOI source: {candidate_id}")
        source_candidates.add(candidate_id)
        doi = normalized_doi(row.get("canonical_doi_normalized", ""))
        source_row_number = int(require_string(row, "source_row_number", candidate_id))
        work_id = require_string(row, "work_id", candidate_id)
        if doi is not None:
            doi_count += 1
            s2_ids: list[str] = []
            openalex_ids: list[str] = []
        else:
            seed = no_doi_by_candidate.get(candidate_id)
            if seed is None:
                raise InputError(f"missing Sheet provider-ID seed for no-DOI candidate {candidate_id}")
            if seed["source_row_number"] != source_row_number or seed["work_id"] != work_id:
                raise InputError(f"Sheet no-DOI seed provenance mismatch for {candidate_id}")
            observed_no_doi.add(candidate_id)
            s2_ids = seed["s2_paper_ids"]
            openalex_ids = seed["openalex_ids"]
        records.append(
            {
                "canonical_candidate_index": expected_index,
                "source_row_number": source_row_number,
                "work_id": work_id,
                "canonical_candidate_key": require_string(row, "canonical_candidate_key", candidate_id),
                "canonical_candidate_id": candidate_id,
                "canonical_doi": doi,
                "s2_paper_ids": s2_ids,
                "openalex_ids": openalex_ids,
                "semantic_scholar_seed": provider_seed("semantic-scholar", doi, s2_ids),
                "openalex_seed": provider_seed("openalex", doi, openalex_ids),
            }
        )

    if doi_count != EXPECTED_DOI_ROWS:
        raise InputError(f"expected {EXPECTED_DOI_ROWS} DOI rows, got {doi_count}")
    if observed_no_doi != set(no_doi_by_candidate):
        raise InputError("unmatched no-DOI Sheet seed candidates")
    if len(records) != EXPECTED_SOURCE_ROWS:
        raise InputError("canonical candidate output count mismatch")

    s2_provider_id_candidates = sum(1 for record in records if record["semantic_scholar_seed"]["lookup_mode"] == "provider_id")
    openalex_provider_id_candidates = sum(1 for record in records if record["openalex_seed"]["lookup_mode"] == "provider_id")
    summary = {
        "schema_version": 1,
        "kind": "canonical-candidate-input",
        "counts": {
            "canonical_candidates": len(records),
            "doi_candidates": doi_count,
            "no_doi_candidates": len(records) - doi_count,
            "s2_provider_id_candidates": s2_provider_id_candidates,
            "openalex_provider_id_candidates": openalex_provider_id_candidates,
            "no_provider_identifier_candidates": sum(
                1
                for record in records
                if record["semantic_scholar_seed"]["lookup_mode"] == "no_identifier"
                and record["openalex_seed"]["lookup_mode"] == "no_identifier"
            ),
        },
        "canonical_identifier": "canonical_candidate_id",
        "ordering": "ascending Work_Canonical source_row_number; no silent deduplication",
        "sources": {
            "doi_rows_csv": {
                "path": DOI_ROWS_PATH.relative_to(REPO_ROOT).as_posix(),
                "sha256": sha256_bytes(DOI_ROWS_PATH.read_bytes()),
            },
            "no_doi_seed_manifest": {
                "path": NO_DOI_SEEDS_PATH.relative_to(REPO_ROOT).as_posix(),
                "sha256": sha256_bytes(NO_DOI_SEEDS_PATH.read_bytes()),
            },
            "no_doi_seed_source_receipt": {
                "path": NO_DOI_RECEIPT_PATH.relative_to(REPO_ROOT).as_posix(),
                "sha256": sha256_bytes(NO_DOI_RECEIPT_PATH.read_bytes()),
            },
        },
    }
    return records, summary


def write(records: Iterable[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    payload = b"".join(canonical_json_bytes(record) for record in records)
    manifest_sha256 = sha256_bytes(payload)
    summary = dict(summary)
    summary["canonical_candidate_manifest"] = {
        "path": OUTPUT_PATH.relative_to(REPO_ROOT).as_posix(),
        "record_count": len(payload.splitlines()),
        "sha256": manifest_sha256,
        "byte_count": len(payload),
    }
    write_atomic(OUTPUT_PATH, payload)
    write_atomic(SUMMARY_PATH, canonical_json_bytes(summary, pretty=True))
    write_atomic(CHECKSUM_PATH, f"{manifest_sha256}  canonical_candidate_manifest.jsonl\n".encode("utf-8"))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the frozen canonical-candidate artifacts")
    parser.add_argument("--verify", action="store_true", help="verify existing output against current immutable inputs")
    args = parser.parse_args()
    if not args.write and not args.verify:
        parser.error("choose --write and/or --verify")
    try:
        records, summary = build()
        expected_payload = b"".join(canonical_json_bytes(record) for record in records)
        if args.write:
            summary = write(records, summary)
        if args.verify:
            if not OUTPUT_PATH.is_file() or OUTPUT_PATH.read_bytes() != expected_payload:
                raise InputError("canonical_candidate_manifest.jsonl does not match immutable source inputs")
            if not SUMMARY_PATH.is_file() or not CHECKSUM_PATH.is_file():
                raise InputError("canonical candidate summary/checksum artifact is missing")
            observed = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
            if observed.get("canonical_candidate_manifest", {}).get("sha256") != sha256_bytes(expected_payload):
                raise InputError("canonical candidate summary hash mismatch")
        print(json.dumps({"canonical_candidates": len(records), **summary["counts"]}, sort_keys=True))
    except InputError as exc:
        print(f"canonical_candidate_input_error={exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
