#!/usr/bin/env python3
"""Assemble the closed 842-candidate directed union graph.

The authoritative node key is ``canonical_candidate_id`` from the frozen
``Work_Canonical`` snapshot.  The 804 DOI candidates are freshly captured in
the S2/OpenAlex DOI source lane; the 38 no-DOI candidates are freshly captured
only through their frozen S2/OpenAlex provider IDs.  Crossref remains an
explicit DOI-only lane and is copied losslessly from the already verified
Crossref capture.  This program never queries a provider.

It deliberately keeps provider lanes separate while making one clearly marked
post-provider directed union: an edge is unique on ``(source, target)`` and
retains every provider evidence record in ``provider-edge-ledger.jsonl``.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import full_provider_rerun as shared


EXPECTED_CANDIDATE_COUNT = 842
EXPECTED_DOI_COUNT = 804
EXPECTED_NO_DOI_COUNT = 38
PROVIDERS = ("semantic-scholar", "crossref", "openalex")
LOOKUP_STATUSES = (
    "resolved",
    "not_found",
    "unavailable_no_identifier",
    "retry_exhausted",
    "identity_collision",
    "authorization_blocked",
    "terminal_failure",
    "invalid_input",
)
REFERENCE_STATUSES = ("available", "empty", "partial", "missing", "unavailable")


class IntegrationError(RuntimeError):
    """An auditable source or graph invariant failed."""


@dataclass(frozen=True)
class Paths:
    network_root: Path
    input_manifest: Path
    doi_s2_openalex_root: Path
    no_doi_root: Path
    crossref_root: Path
    legacy_crossref_root: Path
    final_root: Path


def default_paths(network_root: Path | None = None) -> Paths:
    root = (network_root or (REPO_ROOT / "evidence" / "canonical-candidate-network")).resolve()
    return Paths(
        network_root=root,
        input_manifest=REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "canonical_candidate_manifest.jsonl",
        doi_s2_openalex_root=root / "sources" / "doi-s2-openalex-rerun",
        no_doi_root=root / "sources" / "no-doi-provider-rerun",
        crossref_root=root / "sources" / "crossref-doi-rerun",
        legacy_crossref_root=REPO_ROOT
        / "evidence"
        / "induced-citation-network"
        / ".archived-pre-canonical-candidate-rerun"
        / "full-provider-rerun"
        / "crossref",
        final_root=root / "full-provider-rerun",
    )


def canonical_json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    if pretty:
        return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def write_json(path: Path, value: Any) -> None:
    write_bytes(path, canonical_json_bytes(value, pretty=True))


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    write_bytes(path, b"".join(canonical_json_bytes(row) for row in rows))


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntegrationError(f"invalid JSON artifact: {path}") from exc


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise IntegrationError(f"missing JSONL artifact: {path}")
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IntegrationError(f"invalid JSONL at {path}:{line_number}") from exc
        if not isinstance(value, dict):
            raise IntegrationError(f"non-object JSONL row at {path}:{line_number}")
        rows.append(value)
    return rows


def repo_relative(path: Path) -> str:
    return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()


def source_relative(paths: Paths, path: Path) -> str:
    return path.resolve().relative_to(paths.network_root.resolve()).as_posix()


def normalized_doi(value: Any) -> str | None:
    return shared.normalize_doi(value)


def normalized_provider_id(provider: str, value: Any) -> str | None:
    if provider == "semantic-scholar":
        if not isinstance(value, str):
            return None
        result = value.strip().lower()
        if len(result) != 40 or any(character not in "0123456789abcdef" for character in result):
            return None
        return result
    if provider == "openalex":
        return shared.normalize_openalex_work_id(value)
    if provider == "crossref":
        return normalized_doi(value)
    raise IntegrationError(f"unknown provider: {provider}")


def load_candidates(paths: Paths) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    rows = read_jsonl(paths.input_manifest)
    if len(rows) != EXPECTED_CANDIDATE_COUNT:
        raise IntegrationError(f"expected {EXPECTED_CANDIDATE_COUNT} canonical candidates, got {len(rows)}")
    by_id: dict[str, dict[str, Any]] = {}
    by_doi: dict[str, dict[str, Any]] = {}
    doi_count = 0
    for expected_index, row in enumerate(rows, start=1):
        if row.get("canonical_candidate_index") != expected_index:
            raise IntegrationError(f"canonical candidate ordering mismatch at index {expected_index}")
        candidate_id = row.get("canonical_candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id:
            raise IntegrationError(f"missing canonical_candidate_id at index {expected_index}")
        if candidate_id in by_id:
            raise IntegrationError(f"duplicate canonical_candidate_id: {candidate_id}")
        doi = normalized_doi(row.get("canonical_doi"))
        if doi is not None:
            doi_count += 1
            if doi in by_doi:
                raise IntegrationError(f"duplicate canonical DOI: {doi}")
            if row.get("canonical_doi") != doi:
                raise IntegrationError(f"canonical DOI normalization mismatch for {candidate_id}")
            by_doi[doi] = row
        elif row.get("canonical_doi") is not None:
            raise IntegrationError(f"invalid canonical DOI for {candidate_id}")
        by_id[candidate_id] = row
    if doi_count != EXPECTED_DOI_COUNT or len(rows) - doi_count != EXPECTED_NO_DOI_COUNT:
        raise IntegrationError("canonical candidate DOI/no-DOI count mismatch")
    return rows, by_id, by_doi


def file_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): sha256_bytes(path.read_bytes())
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".tmp")
    }


def prepare_crossref_source(paths: Paths) -> dict[str, Any]:
    """Copy the audited DOI-only Crossref lane byte-for-byte once.

    Its receipts use paths relative to a source root (``crossref/raw/...``),
    so the copied lane lives under ``sources/crossref-doi-rerun/crossref``.
    No receipt is rewritten and no raw body is transformed.
    """
    source = paths.legacy_crossref_root
    destination = paths.crossref_root / "crossref"
    if not source.is_dir():
        raise IntegrationError(f"legacy verified Crossref source is missing: {source}")
    source_hashes = file_hashes(source)
    if not source_hashes:
        raise IntegrationError("legacy Crossref source has no files")
    if destination.exists():
        observed = file_hashes(destination)
        if observed != source_hashes:
            raise IntegrationError("existing Crossref source copy does not byte-match the declared legacy source")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination, copy_function=shutil.copy2)
        observed = file_hashes(destination)
        if observed != source_hashes:
            raise IntegrationError("Crossref source copy checksum mismatch")
    receipt = {
        "schema_version": 1,
        "kind": "lossless-crossref-doi-source-copy",
        "source_path": repo_relative(source),
        "destination_path": source_relative(paths, destination),
        "provider": "crossref",
        "scope": "DOI-only; no Crossref request is made for canonical candidates without a DOI",
        "copy_method": "shutil.copytree(copy2); raw files and receipts are not rewritten",
        "file_count": len(source_hashes),
        "source_file_hashes": source_hashes,
    }
    write_json(paths.crossref_root / "source-origin.json", receipt)
    return receipt


@dataclass(frozen=True)
class SourceLane:
    provider: str
    scope: str
    root: Path
    status_file: str

    @property
    def normalized_root(self) -> Path:
        return self.root / self.provider / "normalized"


def source_lanes(paths: Paths, provider: str) -> list[SourceLane]:
    if provider == "crossref":
        return [SourceLane(provider, "doi", paths.crossref_root, "per-doi-status.jsonl")]
    return [
        SourceLane(provider, "doi", paths.doi_s2_openalex_root, "per-doi-status.jsonl"),
        SourceLane(provider, "no_doi_provider_id", paths.no_doi_root, "per-candidate-status.jsonl"),
    ]


def require_terminal_source(lane: SourceLane) -> None:
    checkpoint = lane.root / lane.provider / "checkpoint-state.json"
    if not checkpoint.is_file() or read_json(checkpoint).get("terminal") is not True:
        raise IntegrationError(f"source lane is not terminal: {lane.root}/{lane.provider}")
    if not (lane.normalized_root / lane.status_file).is_file():
        raise IntegrationError(f"source lane lacks normalized status output: {lane.root}/{lane.provider}")


def candidate_from_source_row(
    row: dict[str, Any],
    lane: SourceLane,
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if lane.scope == "doi":
        doi = normalized_doi(row.get("doi"))
        candidate = by_doi.get(doi or "")
        if candidate is None:
            raise IntegrationError(f"{lane.provider} source DOI is outside canonical input: {row.get('doi')!r}")
        return candidate
    candidate_id = row.get("canonical_candidate_id")
    candidate = by_id.get(candidate_id) if isinstance(candidate_id, str) else None
    if candidate is None or candidate.get("canonical_doi") is not None:
        raise IntegrationError(f"{lane.provider} no-DOI source cannot map candidate: {candidate_id!r}")
    return candidate


def annotate_source_row(paths: Paths, row: dict[str, Any], lane: SourceLane, candidate: dict[str, Any]) -> dict[str, Any]:
    output = dict(row)
    output.update(
        {
            "canonical_candidate_index": candidate["canonical_candidate_index"],
            "canonical_candidate_id": candidate["canonical_candidate_id"],
            "canonical_doi": candidate.get("canonical_doi"),
            "source_scope": lane.scope,
            "source_root": source_relative(paths, lane.root),
            "source_status_artifact": source_relative(paths, lane.normalized_root / lane.status_file),
        }
    )
    return output


def load_final_status_rows(
    paths: Paths,
    provider: str,
    candidates: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lane in source_lanes(paths, provider):
        require_terminal_source(lane)
        source_rows = read_jsonl(lane.normalized_root / lane.status_file)
        expected = EXPECTED_DOI_COUNT if lane.scope == "doi" else EXPECTED_NO_DOI_COUNT
        if len(source_rows) != expected:
            raise IntegrationError(f"{provider}/{lane.scope} has {len(source_rows)} status rows; expected {expected}")
        for row in source_rows:
            candidate = candidate_from_source_row(row, lane, by_id, by_doi)
            candidate_id = candidate["canonical_candidate_id"]
            if candidate_id in seen:
                raise IntegrationError(f"duplicate {provider} terminal status for {candidate_id}")
            seen.add(candidate_id)
            output.append(annotate_source_row(paths, row, lane, candidate))
    if provider == "crossref":
        for candidate in candidates:
            if candidate.get("canonical_doi") is not None:
                continue
            candidate_id = candidate["canonical_candidate_id"]
            if candidate_id in seen:
                raise IntegrationError(f"unexpected Crossref no-DOI status for {candidate_id}")
            seen.add(candidate_id)
            output.append(
                {
                    "canonical_candidate_index": candidate["canonical_candidate_index"],
                    "canonical_candidate_id": candidate_id,
                    "canonical_doi": None,
                    "source_scope": "crossref_doi_only_scope_excluded",
                    "source_root": None,
                    "source_status_artifact": None,
                    "terminal_lookup_status": "unavailable_no_identifier",
                    "lookup_reason": "crossref_doi_only_provider_scope",
                    "reference_count_reported": None,
                    "reference_transport_complete": False,
                    "reference_data_state": "provider_scope_excluded",
                    "reference_completeness_classification": "unavailable",
                    "reference_completeness_reason": "crossref_doi_only_provider_scope",
                    "metadata_attempt_receipt_ids": [],
                    "had_requeue": False,
                }
            )
    if seen != set(by_id):
        missing = sorted(set(by_id) - seen)
        raise IntegrationError(f"{provider} final status table does not cover all candidates; missing={missing[:3]}")
    output.sort(key=lambda item: int(item["canonical_candidate_index"]))
    return output


def candidate_from_source_record(
    record: dict[str, Any],
    lane: SourceLane,
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if lane.scope == "doi":
        doi = normalized_doi(record.get("doi"))
        candidate = by_doi.get(doi or "")
    else:
        candidate_id = record.get("canonical_candidate_id")
        candidate = by_id.get(candidate_id) if isinstance(candidate_id, str) else None
    if candidate is None:
        raise IntegrationError(f"{lane.provider} provider record cannot map to canonical candidate")
    return candidate


def load_provider_records(
    paths: Paths,
    provider: str,
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lane in source_lanes(paths, provider):
        path = lane.normalized_root / "provider-records.jsonl"
        for source_row_number, record in enumerate(read_jsonl(path), start=1):
            candidate = candidate_from_source_record(record, lane, by_id, by_doi)
            candidate_id = candidate["canonical_candidate_id"]
            if candidate_id in seen:
                raise IntegrationError(f"multiple {provider} provider records for {candidate_id}")
            if normalized_provider_id(provider, record.get("providerId")) is None:
                raise IntegrationError(f"unusable {provider} provider ID for {candidate_id}")
            seen.add(candidate_id)
            output.append(
                {
                    **record,
                    "canonical_candidate_index": candidate["canonical_candidate_index"],
                    "canonical_candidate_id": candidate_id,
                    "canonical_doi": candidate.get("canonical_doi"),
                    "source_scope": lane.scope,
                    "source_root": source_relative(paths, lane.root),
                    "source_record_artifact": source_relative(paths, path),
                    "source_record_row_number": source_row_number,
                }
            )
    output.sort(key=lambda item: int(item["canonical_candidate_index"]))
    return output


def candidate_from_source_entry(
    entry: dict[str, Any],
    lane: SourceLane,
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if lane.scope == "doi":
        doi = normalized_doi(entry.get("source_doi"))
        candidate = by_doi.get(doi or "")
    else:
        candidate_id = entry.get("source_canonical_candidate_id")
        candidate = by_id.get(candidate_id) if isinstance(candidate_id, str) else None
    if candidate is None:
        raise IntegrationError(f"{lane.provider} reference entry cannot map source candidate")
    return candidate


def load_reference_entries(
    paths: Paths,
    provider: str,
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for lane in source_lanes(paths, provider):
        path = lane.normalized_root / "reference-entries.jsonl"
        for source_row_number, entry in enumerate(read_jsonl(path), start=1):
            candidate = candidate_from_source_entry(entry, lane, by_id, by_doi)
            receipt_id = entry.get("raw_response_receipt_id")
            if not isinstance(receipt_id, str) or not receipt_id:
                raise IntegrationError(f"{provider} reference entry is missing raw receipt ID")
            entry_index = entry.get("entry_index")
            if not isinstance(entry_index, int) or entry_index < 0:
                raise IntegrationError(f"{provider} reference entry has an invalid entry index")
            output.append(
                {
                    **entry,
                    "canonical_source_candidate_index": candidate["canonical_candidate_index"],
                    "source_canonical_candidate_id": candidate["canonical_candidate_id"],
                    "source_canonical_doi": candidate.get("canonical_doi"),
                    "source_scope": lane.scope,
                    "source_root": source_relative(paths, lane.root),
                    "source_reference_artifact": source_relative(paths, path),
                    "source_reference_row_number": source_row_number,
                    "reference_event_id": f"{provider}:{lane.scope}:{candidate['canonical_candidate_index']:04d}:{receipt_id}:{entry.get('page_offset', '')}:{entry_index}",
                }
            )
    output.sort(key=lambda item: (int(item["canonical_source_candidate_index"]), str(item["reference_event_id"])))
    return output


def source_identifier_values(provider: str, record: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for raw in [record.get("providerId"), *(record.get("providerIdAliases") or [])]:
        value = normalized_provider_id(provider, raw)
        if value is not None and value not in values:
            values.append(value)
    return values


def build_identity_maps(
    provider: str,
    candidates: list[dict[str, Any]],
    records: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    claims: dict[str, set[str]] = defaultdict(set)
    aliases: list[dict[str, Any]] = []
    for record in records:
        candidate_id = record["canonical_candidate_id"]
        provider_id = normalized_provider_id(provider, record.get("providerId"))
        if provider_id is None:
            raise IntegrationError(f"invalid resolved {provider} provider ID")
        for value in source_identifier_values(provider, record):
            claims[value].add(candidate_id)
        raw_aliases = record.get("providerIdAliases")
        if isinstance(raw_aliases, list) and raw_aliases:
            aliases.append(
                {
                    "provider": provider,
                    "canonical_candidate_id": candidate_id,
                    "canonical_candidate_index": record["canonical_candidate_index"],
                    "provider_id": provider_id,
                    "provider_id_aliases": [value for value in source_identifier_values(provider, record) if value != provider_id],
                    "source_record_artifact": record["source_record_artifact"],
                    "source_record_row_number": record["source_record_row_number"],
                }
            )
    if provider == "crossref":
        for candidate in candidates:
            doi = candidate.get("canonical_doi")
            if isinstance(doi, str):
                claims[doi].add(candidate["canonical_candidate_id"])
    collisions = [
        {
            "provider": provider,
            "provider_identifier": identifier,
            "canonical_candidate_ids": sorted(candidate_ids),
            "reason": "provider_identifier_claimed_by_multiple_candidates",
        }
        for identifier, candidate_ids in sorted(claims.items())
        if len(candidate_ids) > 1
    ]
    identity_map = {
        identifier: next(iter(candidate_ids))
        for identifier, candidate_ids in claims.items()
        if len(candidate_ids) == 1
    }
    claim_rows = [
        {
            "provider": provider,
            "provider_identifier": identifier,
            "canonical_candidate_ids": sorted(candidate_ids),
            "resolved_without_collision": len(candidate_ids) == 1,
        }
        for identifier, candidate_ids in sorted(claims.items())
    ]
    return identity_map, collisions, aliases, claim_rows


def extract_reference_target(provider: str, reference: Any) -> str | None:
    if provider == "semantic-scholar":
        return normalized_provider_id(provider, reference.get("paperId") if isinstance(reference, dict) else None)
    if provider == "openalex":
        return normalized_provider_id(provider, reference.get("id") if isinstance(reference, dict) else reference)
    if provider == "crossref":
        return normalized_provider_id(provider, reference.get("DOI") if isinstance(reference, dict) else None)
    raise IntegrationError(f"unknown provider: {provider}")


def derive_provider_edges(
    provider: str,
    entries: list[dict[str, Any]],
    identity_map: dict[str, str],
    identity_collisions: list[dict[str, Any]],
    candidate_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    collision_ids = {row["provider_identifier"] for row in identity_collisions}
    seen_edges: set[tuple[str, str]] = set()
    edges: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    usable: list[dict[str, Any]] = []
    for entry in entries:
        source = entry["source_canonical_candidate_id"]
        target_identifier = extract_reference_target(provider, entry.get("reference"))
        base = {
            "provider": provider,
            "reference_event_id": entry["reference_event_id"],
            "source": source,
            "source_candidate_index": entry["canonical_source_candidate_index"],
            "source_scope": entry["source_scope"],
            "raw_response_receipt_id": entry["raw_response_receipt_id"],
            "source_root": entry["source_root"],
            "source_reference_artifact": entry["source_reference_artifact"],
            "source_reference_row_number": entry["source_reference_row_number"],
            "page_offset": entry.get("page_offset"),
            "entry_index": entry.get("entry_index"),
            "target_identifier_kind": {
                "semantic-scholar": "s2_paper_id",
                "openalex": "openalex_work_id",
                "crossref": "doi",
            }[provider],
            "target_identifier": target_identifier,
        }
        if target_identifier is None:
            dropped.append({**base, "drop_reason": "missing_or_unusable_target_identifier"})
            continue
        usable.append(base)
        if target_identifier in collision_ids:
            dropped.append({**base, "drop_reason": "target_identifier_identity_collision"})
            continue
        target = identity_map.get(target_identifier)
        if target is None:
            dropped.append({**base, "drop_reason": "target_identifier_outside_canonical_pool"})
            continue
        if target == source:
            dropped.append({**base, "target": target, "drop_reason": "self_loop"})
            continue
        edge_key = (source, target)
        if edge_key in seen_edges:
            dropped.append({**base, "target": target, "drop_reason": "duplicate_internal_target_within_provider"})
            continue
        seen_edges.add(edge_key)
        target_candidate = candidate_by_id[target]
        edge = {
            "provider": provider,
            "source": source,
            "target": target,
            "source_candidate_index": entry["canonical_source_candidate_index"],
            "target_candidate_index": target_candidate["canonical_candidate_index"],
        }
        edges.append(edge)
        evidence.append({**base, "target": target, "target_candidate_index": target_candidate["canonical_candidate_index"]})
    edges.sort(key=lambda item: (item["source_candidate_index"], item["target_candidate_index"]))
    evidence.sort(key=lambda item: (item["source_candidate_index"], item["target_candidate_index"], item["reference_event_id"]))
    dropped.sort(key=lambda item: (item["source_candidate_index"], str(item["reference_event_id"])))
    return edges, evidence, dropped, usable


def provider_categories(
    provider: str,
    rows: list[dict[str, Any]],
    usable: list[dict[str, Any]],
    drops: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    compact = lambda row: {
        "canonical_candidate_index": row["canonical_candidate_index"],
        "canonical_candidate_id": row["canonical_candidate_id"],
        "reason": row.get("lookup_reason") or row.get("reference_completeness_reason"),
    }
    categories: dict[str, list[dict[str, Any]]] = {}
    for status in LOOKUP_STATUSES:
        categories[f"lookup-{status}"] = [compact(row) for row in rows if row.get("terminal_lookup_status") == status]
    for status in REFERENCE_STATUSES:
        categories[f"references-{status}"] = [compact(row) for row in rows if row.get("reference_completeness_classification") == status]
    categories["had-requeue"] = [compact(row) for row in rows if row.get("had_requeue")]
    categories["records-with-reference-field"] = [
        compact(row)
        for row in rows
        if row.get("reference_completeness_classification") in {"available", "empty", "partial"}
    ]
    categories["records-without-reference-field"] = [
        compact(row) for row in rows if row.get("reference_completeness_classification") == "missing"
    ]
    if provider == "crossref":
        categories["references-with-doi"] = list(usable)
        categories["references-without-doi-or-unstructured"] = [
            item for item in drops if item.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
    elif provider == "openalex":
        categories["references-with-work-id"] = list(usable)
        categories["references-without-work-id"] = [
            item for item in drops if item.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
    else:
        categories["references-with-paper-id"] = list(usable)
        categories["references-without-paper-id"] = [
            item for item in drops if item.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
    return categories


def build_provider_bundle(
    paths: Paths,
    provider: str,
    candidates: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    rows = load_final_status_rows(paths, provider, candidates, by_id, by_doi)
    records = load_provider_records(paths, provider, by_id, by_doi)
    entries = load_reference_entries(paths, provider, by_id, by_doi)
    status_by_id = {row["canonical_candidate_id"]: row for row in rows}
    for record in records:
        if status_by_id[record["canonical_candidate_id"]].get("terminal_lookup_status") != "resolved":
            raise IntegrationError(f"{provider} record exists for a non-resolved candidate")
    identity_map, identity_collisions, aliases, claims = build_identity_maps(provider, candidates, records)
    edges, evidence, drops, usable = derive_provider_edges(provider, entries, identity_map, identity_collisions, by_id)
    ledger = [
        {
            "provider": provider,
            "canonical_candidate_index": candidate["canonical_candidate_index"],
            "canonical_candidate_id": candidate["canonical_candidate_id"],
            "canonical_doi": candidate.get("canonical_doi"),
            "terminal_lookup_status": status_by_id[candidate["canonical_candidate_id"]].get("terminal_lookup_status"),
            "lookup_reason": status_by_id[candidate["canonical_candidate_id"]].get("lookup_reason"),
            "provider_id": next(
                (record.get("providerId") for record in records if record["canonical_candidate_id"] == candidate["canonical_candidate_id"]),
                None,
            ),
            "provider_id_aliases": next(
                (record.get("providerIdAliases", []) for record in records if record["canonical_candidate_id"] == candidate["canonical_candidate_id"]),
                [],
            ),
        }
        for candidate in candidates
    ]
    summary = {
        "provider": provider,
        "canonical_candidate_rows": len(rows),
        "resolved_provider_record_count": len(records),
        "reference_entry_count": len(entries),
        "internal_edge_count": len(edges),
        "lookup_status_counts": dict(sorted(Counter(str(row.get("terminal_lookup_status")) for row in rows).items())),
        "reference_status_counts": dict(sorted(Counter(str(row.get("reference_completeness_classification")) for row in rows).items())),
        "drop_reason_counts": dict(sorted(Counter(str(row.get("drop_reason")) for row in drops).items())),
        "identity_collision_count": len(identity_collisions),
        "source_scopes": sorted({str(row.get("source_scope")) for row in rows}),
    }
    return {
        "provider": provider,
        "rows": rows,
        "records": records,
        "reference_entries": entries,
        "identity_map": identity_map,
        "identity_collisions": identity_collisions,
        "identity_aliases": aliases,
        "identity_claims": claims,
        "identity_resolution_ledger": ledger,
        "edges": edges,
        "edge_evidence": evidence,
        "drops": drops,
        "usable": usable,
        "categories": provider_categories(provider, rows, usable, drops),
        "summary": summary,
    }


def union_edges(provider_bundles: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    by_edge: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for provider in PROVIDERS:
        for event in provider_bundles[provider]["edge_evidence"]:
            by_edge[(event["source"], event["target"])].append(event)
    edges: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    all_evidence: list[dict[str, Any]] = []
    for (source, target), events in by_edge.items():
        events.sort(key=lambda item: (item["provider"], item["reference_event_id"]))
        providers = sorted({event["provider"] for event in events})
        edge = {
            "source": source,
            "target": target,
            "source_candidate_index": events[0]["source_candidate_index"],
            "target_candidate_index": events[0]["target_candidate_index"],
            "providers": providers,
            "provider_count": len(providers),
            "provider_evidence_count": len(events),
            "overlap_removed_count": len(events) - 1,
        }
        edges.append(edge)
        for event in events:
            all_evidence.append({**event, "union_edge_source": source, "union_edge_target": target})
        if len(events) > 1:
            overlaps.append(
                {
                    "source": source,
                    "target": target,
                    "source_candidate_index": edge["source_candidate_index"],
                    "target_candidate_index": edge["target_candidate_index"],
                    "providers": providers,
                    "provider_evidence_count": len(events),
                    "overlap_removed_count": len(events) - 1,
                    "reference_event_ids": [event["reference_event_id"] for event in events],
                }
            )
    edges.sort(key=lambda item: (item["source_candidate_index"], item["target_candidate_index"]))
    all_evidence.sort(key=lambda item: (item["source_candidate_index"], item["target_candidate_index"], item["provider"], item["reference_event_id"]))
    overlaps.sort(key=lambda item: (item["source_candidate_index"], item["target_candidate_index"]))
    return edges, all_evidence, overlaps


def build_bundle(paths: Paths) -> dict[str, Any]:
    candidates, by_id, by_doi = load_candidates(paths)
    provider_bundles = {
        provider: build_provider_bundle(paths, provider, candidates, by_id, by_doi)
        for provider in PROVIDERS
    }
    edges, evidence, overlaps = union_edges(provider_bundles)
    nodes = []
    for candidate in candidates:
        candidate_id = candidate["canonical_candidate_id"]
        nodes.append(
            {
                "id": candidate_id,
                "canonical_candidate_id": candidate_id,
                "canonical_candidate_index": candidate["canonical_candidate_index"],
                "canonical_doi": candidate.get("canonical_doi"),
                "work_id": candidate.get("work_id"),
                "source_row_number": candidate.get("source_row_number"),
                "is_no_doi_candidate": candidate.get("canonical_doi") is None,
                "provider_lookup_status": {
                    provider: provider_bundles[provider]["rows"][candidate["canonical_candidate_index"] - 1]["terminal_lookup_status"]
                    for provider in PROVIDERS
                },
            }
        )
    drops = [drop for provider in PROVIDERS for drop in provider_bundles[provider]["drops"]]
    identity_collisions = [
        collision for provider in PROVIDERS for collision in provider_bundles[provider]["identity_collisions"]
    ]
    identity_aliases = [alias for provider in PROVIDERS for alias in provider_bundles[provider]["identity_aliases"]]
    summary = {
        "schema_version": 1,
        "kind": "canonical-candidate-directed-provider-union",
        "canonical_identifier": "canonical_candidate_id",
        "directed": True,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "provider_edge_evidence_count": len(evidence),
        "overlap_edge_count": len(overlaps),
        "overlap_removed_count": sum(int(item["overlap_removed_count"]) for item in edges),
        "provider_summaries": {provider: provider_bundles[provider]["summary"] for provider in PROVIDERS},
        "identity_collision_count": len(identity_collisions),
        "drop_reason_counts": dict(sorted(Counter(str(row.get("drop_reason")) for row in drops).items())),
    }
    return {
        "candidates": candidates,
        "providers": provider_bundles,
        "nodes": nodes,
        "edges": edges,
        "edge_evidence": evidence,
        "edge_overlaps": overlaps,
        "drops": drops,
        "external_drops": [row for row in drops if row.get("drop_reason") == "target_identifier_outside_canonical_pool"],
        "null_drops": [row for row in drops if row.get("drop_reason") == "missing_or_unusable_target_identifier"],
        "duplicate_drops": [row for row in drops if row.get("drop_reason") == "duplicate_internal_target_within_provider"],
        "identity_collisions": identity_collisions,
        "identity_aliases": identity_aliases,
        "summary": summary,
    }


def status_csv_fields() -> list[str]:
    return [
        "canonical_candidate_index",
        "canonical_candidate_id",
        "canonical_doi",
        "source_scope",
        "terminal_lookup_status",
        "lookup_reason",
        "s2_paper_id",
        "openalex_id",
        "crossref_doi",
        "reference_count_reported",
        "reference_pages_attempted",
        "reference_pages_completed",
        "reference_transport_complete",
        "reference_data_state",
        "reference_completeness_classification",
        "reference_completeness_reason",
        "had_requeue",
        "source_root",
        "source_status_artifact",
    ]


def write_bundle(directory: Path, bundle: dict[str, Any]) -> dict[str, str]:
    """Write one deterministic normalized or replay tree and return hashes."""
    write_jsonl(directory / "nodes.jsonl", bundle["nodes"])
    write_jsonl(directory / "edges.jsonl", bundle["edges"])
    write_jsonl(directory / "provider-edge-ledger.jsonl", bundle["edge_evidence"])
    write_jsonl(directory / "edge-overlap-ledger.jsonl", bundle["edge_overlaps"])
    write_jsonl(directory / "dropped-references.jsonl", bundle["drops"])
    write_jsonl(directory / "external-references-dropped.jsonl", bundle["external_drops"])
    write_jsonl(directory / "null-or-unusable-references-dropped.jsonl", bundle["null_drops"])
    write_jsonl(directory / "duplicate-references-dropped.jsonl", bundle["duplicate_drops"])
    write_jsonl(directory / "identity-aliases.jsonl", bundle["identity_aliases"])
    write_json(directory / "identity-collisions.json", bundle["identity_collisions"])
    write_jsonl(
        directory / "canonical-candidate-membership.jsonl",
        [
            {
                "canonical_candidate_index": candidate["canonical_candidate_index"],
                "canonical_candidate_id": candidate["canonical_candidate_id"],
                "canonical_doi": candidate.get("canonical_doi"),
            }
            for candidate in bundle["candidates"]
        ],
    )
    write_json(
        directory / "graph.json",
        {
            "schema_version": 1,
            "directed": True,
            "node_identifier": "canonical_candidate_id",
            "nodes": bundle["nodes"],
            "edges": bundle["edges"],
        },
    )
    write_json(directory / "summary.json", bundle["summary"])
    for provider in PROVIDERS:
        provider_bundle = bundle["providers"][provider]
        provider_root = directory / "providers" / provider
        write_jsonl(provider_root / "per-candidate-status.jsonl", provider_bundle["rows"])
        shared.write_csv(provider_root / "per-candidate-status.csv", provider_bundle["rows"], status_csv_fields())
        write_jsonl(provider_root / "provider-records.jsonl", provider_bundle["records"])
        write_jsonl(provider_root / "reference-entries.jsonl", provider_bundle["reference_entries"])
        write_jsonl(provider_root / "identity-resolution-ledger.jsonl", provider_bundle["identity_resolution_ledger"])
        write_jsonl(provider_root / "identity-aliases.jsonl", provider_bundle["identity_aliases"])
        write_jsonl(provider_root / "identity-claims.jsonl", provider_bundle["identity_claims"])
        write_json(provider_root / "identity-collisions.json", provider_bundle["identity_collisions"])
        write_jsonl(provider_root / "edges.jsonl", provider_bundle["edges"])
        write_jsonl(provider_root / "provider-edge-evidence.jsonl", provider_bundle["edge_evidence"])
        write_jsonl(provider_root / "dropped-references.jsonl", provider_bundle["drops"])
        write_jsonl(provider_root / "usable-target-identifiers.jsonl", provider_bundle["usable"])
        write_json(provider_root / "summary.json", provider_bundle["summary"])
        for name, members in provider_bundle["categories"].items():
            write_json(provider_root / "categories" / f"{name}.json", members)
    return file_hashes(directory)


def comparison(normalized: dict[str, str], replay: dict[str, str]) -> dict[str, Any]:
    paths = sorted(set(normalized) | set(replay))
    rows = [
        {
            "path": path,
            "normalized_sha256": normalized.get(path),
            "replay_sha256": replay.get(path),
            "match": normalized.get(path) == replay.get(path),
        }
        for path in paths
    ]
    return {"network_calls": 0, "byte_for_byte_match": all(row["match"] for row in rows), "files": rows}


def source_roots_manifest(paths: Paths) -> dict[str, Any]:
    source_origin = paths.crossref_root / "source-origin.json"
    if not source_origin.is_file():
        raise IntegrationError("Crossref source-origin receipt is missing")
    incidents = [
        source_relative(paths, path)
        for path in sorted((paths.doi_s2_openalex_root / ".capture-incidents").glob("*/incident-manifest.json"))
    ] if (paths.doi_s2_openalex_root / ".capture-incidents").is_dir() else []
    return {
        "semantic_scholar": {
            "doi_source_root": source_relative(paths, paths.doi_s2_openalex_root),
            "no_doi_provider_id_source_root": source_relative(paths, paths.no_doi_root),
        },
        "openalex": {
            "doi_source_root": source_relative(paths, paths.doi_s2_openalex_root),
            "no_doi_provider_id_source_root": source_relative(paths, paths.no_doi_root),
        },
        "crossref": {
            "doi_source_root": source_relative(paths, paths.crossref_root),
            "source_origin_receipt": source_relative(paths, source_origin),
            "no_doi_policy": "not queried; represented as unavailable_no_identifier in final status table",
        },
        "capture_incidents": incidents,
    }


def utc_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def write_package_metadata(paths: Paths, bundle: dict[str, Any], replay_comparison: dict[str, Any] | None) -> None:
    final_root = paths.final_root
    run_info = {
        "schema_version": 1,
        "kind": "canonical-candidate-full-provider-integration",
        "created_or_updated_at": utc_now(),
        "canonical_identifier": "canonical_candidate_id",
        "canonical_candidate_input": {
            "path": repo_relative(paths.input_manifest),
            "sha256": sha256_bytes(paths.input_manifest.read_bytes()),
            "count": EXPECTED_CANDIDATE_COUNT,
            "doi_count": EXPECTED_DOI_COUNT,
            "no_doi_count": EXPECTED_NO_DOI_COUNT,
        },
        "provider_policy": {
            "semantic-scholar": "fresh DOI capture plus fresh no-DOI exact S2 paper ID capture",
            "openalex": "fresh DOI capture plus fresh no-DOI exact OpenAlex Work ID capture",
            "crossref": "verified DOI-only source lane; no no-DOI lookup is attempted",
        },
        "edge_policy": "directed outbound provider references are unioned by (source canonical_candidate_id, target canonical_candidate_id); overlap is deduplicated while provider evidence stays in provider-edge-ledger.jsonl",
        "source_roots": source_roots_manifest(paths),
        "private_tmp_is_not_a_canonical_locator": True,
    }
    write_json(final_root / "run-info.json", run_info)
    write_json(
        final_root / "manifest.json",
        {
            "schema_version": 1,
            "kind": "canonical-candidate-directed-provider-union",
            "canonical_identifier": "canonical_candidate_id",
            "scope_mode": "closed canonical-candidate universe",
            "directed": True,
            "canonical_input": run_info["canonical_candidate_input"],
            "provider_lanes": list(PROVIDERS),
            "source_roots": run_info["source_roots"],
            "normalized": "normalized/",
            "offline_replay": "replay/",
            "replay_comparison": "replay-comparison.json",
            "acceptance": "acceptance.json",
            "validation_report": "validation-report.json",
            "audit": "audit/automated-readback.json",
            "root_collection_manifest": "../manifest.json",
            "summary": bundle["summary"],
            "offline_replay_byte_for_byte": replay_comparison.get("byte_for_byte_match") if replay_comparison else None,
        },
    )


def write_audit_guide(paths: Paths) -> None:
    text = """# Canonical candidate directed graph 稽核指南

這個 package 的 node key 是 Google Sheet `Work_Canonical` 的 `canonical_candidate_id`。固定 universe 有 842 個 candidate：804 個有 DOI、38 個無 DOI；順序與 membership 在 `data/canonical-candidate-network/input/canonical_candidate_manifest.jsonl`，以及 `normalized/canonical-candidate-membership.jsonl`。

## 請分開閱讀四個層次

1. **Request completion**：所有 live HTTP raw request、raw response、attempt receipt、guard telemetry 都在上層 `../sources/`。`sources/doi-s2-openalex-rerun/` 是新跑的 DOI S2/OpenAlex；`sources/no-doi-provider-rerun/` 是新跑的無 DOI provider-ID lane；`sources/crossref-doi-rerun/` 是 lossless Crossref DOI-only source copy。每一個 receipt 的 `artifact_path` 都相對於其 source root；若有非 canonical capture incident，會明列在 `manifest.json` 的 `source_roots.capture_incidents`，不會混進 final graph。
2. **Identifier resolution**：`normalized/providers/<provider>/per-candidate-status.jsonl` 各有 842 列。S2/OpenAlex 的無 DOI candidate 使用 Sheet snapshot 的 `s2_paper_ids` / `openalex_ids`；唯一兩種 ID 都缺失的 candidate 仍是 node，但會是明確的 `unavailable_no_identifier`。Crossref 僅處理 DOI，所以其 38 個無 DOI 列清楚標作 `crossref_doi_only_provider_scope`。
3. **Reference completeness**：provider status 的 `reference_transport_complete` 和 `reference_completeness_classification` 分開表示 transport 與 provider metadata completeness。S2 的 relation endpoint pagination、OpenAlex `referenced_works`、以及 Crossref `reference[].DOI` 各保留自己的 evidence；沒有把 cited-by count 當 directed edge。
4. **Directed union result**：`normalized/nodes.jsonl` 只有 842 個 `canonical_candidate_id` nodes；`normalized/edges.jsonl` 是去重後的 directed edge。`provider-edge-ledger.jsonl` 保存每個 provider evidence；`edge-overlap-ledger.jsonl` 只記錄合併時被去重的重疊證據。外部、null/unusable、self-loop、provider-internal duplicate 全在相應 dropped ledger，沒有靜默捨棄。

## 離線驗證

在 repository root 執行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/integrate_canonical_candidate_graph.py --replay --verify
PYTHONDONTWRITEBYTECODE=1 python3 tools/audit_canonical_candidate_graph.py --root evidence/canonical-candidate-network
```

第一個命令不會呼叫 network；它用已保存的 source normalized/raw evidence 重建 `replay/`，並以 `replay-comparison.json` 比對 `normalized/` 的 byte hash。第二個命令驗證 source receipt gzip checksum、完整 membership、category reconciliation、directed closed graph、root inventory 與 secret scan。
"""
    write_bytes(paths.final_root / "AUDIT_GUIDE_zh-TW.md", text.encode("utf-8"))


def descriptor_integrity(source_root: Path, descriptor: Any) -> tuple[bool, str | None]:
    if not isinstance(descriptor, dict):
        return True, None
    relative = descriptor.get("artifact_path")
    if not isinstance(relative, str) or not relative:
        return False, "missing_artifact_path"
    path = source_root / relative
    if not path.is_file():
        return False, "missing_artifact"
    stored = path.read_bytes()
    if descriptor.get("stored_file_byte_count") != len(stored) or descriptor.get("stored_file_sha256") != sha256_bytes(stored):
        return False, "stored_checksum_mismatch"
    try:
        body = gzip.decompress(stored)
    except OSError:
        return False, "invalid_gzip"
    if descriptor.get("uncompressed_body_byte_count") != len(body) or descriptor.get("uncompressed_body_sha256") != sha256_bytes(body):
        return False, "uncompressed_checksum_mismatch"
    return True, None


def verify_receipts_for_lane(lane: SourceLane) -> dict[str, Any]:
    receipts_path = lane.root / lane.provider / "request-attempt-receipts.jsonl"
    receipts = read_jsonl(receipts_path)
    referenced_responses: set[str] = set()
    failures: list[dict[str, Any]] = []
    descriptor_count = 0
    for receipt in receipts:
        for key in ("raw_request_payload", "raw_request_body", "response_body"):
            descriptor = receipt.get(key)
            if descriptor is None:
                continue
            descriptor_count += 1
            ok, reason = descriptor_integrity(lane.root, descriptor)
            if not ok:
                failures.append({"receipt_id": receipt.get("receipt_id"), "descriptor": key, "reason": reason})
            if key == "response_body" and isinstance(descriptor, dict) and isinstance(descriptor.get("artifact_path"), str):
                referenced_responses.add(descriptor["artifact_path"])
    raw_response_root = lane.root / lane.provider / "raw" / "responses"
    actual_responses = {
        path.relative_to(lane.root).as_posix()
        for path in raw_response_root.rglob("*.gz")
    } if raw_response_root.is_dir() else set()
    return {
        "provider": lane.provider,
        "scope": lane.scope,
        "source_root": str(lane.root),
        "receipt_count": len(receipts),
        "descriptor_count": descriptor_count,
        "raw_response_receipt_reference_count": len(referenced_responses),
        "raw_response_file_count": len(actual_responses),
        "unreachable_raw_response_paths": sorted(actual_responses - referenced_responses),
        "missing_raw_response_paths": sorted(referenced_responses - actual_responses),
        "descriptor_failures": failures,
        "passed": not failures and actual_responses == referenced_responses,
    }


def verify_category_partition(provider_root: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    expected = {row["canonical_candidate_id"] for row in rows}
    statuses: set[str] = set()
    category_root = provider_root / "categories"
    for status in LOOKUP_STATUSES:
        members = read_json(category_root / f"lookup-{status}.json")
        if not isinstance(members, list):
            raise IntegrationError(f"invalid category file {provider_root}/categories/lookup-{status}.json")
        for member in members:
            if isinstance(member, dict) and isinstance(member.get("canonical_candidate_id"), str):
                statuses.add(member["canonical_candidate_id"])
    return {"expected": len(expected), "lookup_category_union": len(statuses), "matches": statuses == expected}


def verify_final_output(paths: Paths) -> dict[str, Any]:
    normalized = paths.final_root / "normalized"
    replay = paths.final_root / "replay"
    nodes = read_jsonl(normalized / "nodes.jsonl")
    edges = read_jsonl(normalized / "edges.jsonl")
    candidates, by_id, _ = load_candidates(paths)
    expected_ids = [candidate["canonical_candidate_id"] for candidate in candidates]
    node_ids = [node.get("id") for node in nodes]
    edge_pairs = [(edge.get("source"), edge.get("target")) for edge in edges]
    provider_rows: dict[str, list[dict[str, Any]]] = {}
    category_checks: dict[str, Any] = {}
    for provider in PROVIDERS:
        provider_root = normalized / "providers" / provider
        rows = read_jsonl(provider_root / "per-candidate-status.jsonl")
        provider_rows[provider] = rows
        category_checks[provider] = verify_category_partition(provider_root, rows)
    comparison_path = paths.final_root / "replay-comparison.json"
    replay_comparison = read_json(comparison_path) if comparison_path.is_file() else {}
    receipt_checks = [
        verify_receipts_for_lane(lane)
        for provider in PROVIDERS
        for lane in source_lanes(paths, provider)
    ]
    bad_statuses = {"retry_exhausted", "identity_collision", "authorization_blocked", "terminal_failure", "invalid_input"}
    source_status_ok = {
        provider: not any(
            row.get("terminal_lookup_status") in bad_statuses
            for row in rows
            if row.get("source_scope") != "crossref_doi_only_scope_excluded"
        )
        for provider, rows in provider_rows.items()
    }
    checks = {
        "exactly_842_ordered_nodes": len(nodes) == EXPECTED_CANDIDATE_COUNT and node_ids == expected_ids,
        "all_edge_endpoints_are_canonical_candidates": all(source in by_id and target in by_id for source, target in edge_pairs),
        "no_self_loops": all(source != target for source, target in edge_pairs),
        "deduplicated_edge_pairs": len(edge_pairs) == len(set(edge_pairs)),
        "each_provider_has_842_final_rows": all(len(rows) == EXPECTED_CANDIDATE_COUNT for rows in provider_rows.values()),
        "lookup_categories_reconcile": all(value["matches"] for value in category_checks.values()),
        "source_terminal_statuses_have_no_disallowed_failure": all(source_status_ok.values()),
        "identity_collisions_empty": not read_json(normalized / "identity-collisions.json"),
        "offline_replay_byte_for_byte": replay_comparison.get("byte_for_byte_match") is True,
        "all_source_raw_responses_reachable_and_verified": all(check["passed"] for check in receipt_checks),
        "replay_tree_exists": replay.is_dir(),
    }
    return {
        "schema_version": 1,
        "kind": "canonical-candidate-offline-readback",
        "network_calls": 0,
        "checks": checks,
        "passed": all(checks.values()),
        "node_count": len(nodes),
        "edge_count": len(edges),
        "provider_status_counts": {
            provider: dict(sorted(Counter(str(row.get("terminal_lookup_status")) for row in rows).items()))
            for provider, rows in provider_rows.items()
        },
        "category_checks": category_checks,
        "receipt_checks": receipt_checks,
    }


def generate_collection_integrity(paths: Paths) -> None:
    inventory_path = paths.network_root / "root-file-inventory.jsonl"
    checksum_path = paths.network_root / "root-checksums.sha256"
    excluded = {inventory_path.resolve(), checksum_path.resolve()}
    rows: list[dict[str, Any]] = []
    lines = ["# SHA256 path; this manifest excludes itself and root-file-inventory.jsonl to avoid recursive self-hashes.\n"]
    for path in sorted(paths.network_root.rglob("*")):
        if not path.is_file() or path.resolve() in excluded or path.name.endswith(".tmp"):
            continue
        data = path.read_bytes()
        relative = path.relative_to(paths.network_root).as_posix()
        role = "source" if relative.startswith("sources/") else "final_integration"
        rows.append(
            {
                "path": relative,
                "role": role,
                "byte_count": len(data),
                "sha256": sha256_bytes(data),
                "record_count": sum(1 for line in data.splitlines() if line.strip()) if path.suffix == ".jsonl" else None,
            }
        )
        lines.append(f"{sha256_bytes(data)}  {relative}\n")
    write_jsonl(inventory_path, rows)
    lines.append(f"{sha256_bytes(inventory_path.read_bytes())}  root-file-inventory.jsonl\n")
    write_bytes(checksum_path, "".join(lines).encode("utf-8"))


def write_collection_manifest(paths: Paths, audit: dict[str, Any], scan: dict[str, Any]) -> None:
    write_json(
        paths.network_root / "manifest.json",
        {
            "schema_version": 1,
            "kind": "canonical-candidate-provider-evidence-collection",
            "canonical_identifier": "canonical_candidate_id",
            "canonical_input": {
                "path": repo_relative(paths.input_manifest),
                "sha256": sha256_bytes(paths.input_manifest.read_bytes()),
                "count": EXPECTED_CANDIDATE_COUNT,
            },
            "sources": source_roots_manifest(paths),
            "final_directed_graph": "full-provider-rerun/normalized/graph.json",
            "final_package": "full-provider-rerun/manifest.json",
            "root_inventory": "root-file-inventory.jsonl",
            "root_checksums": "root-checksums.sha256",
            "audit": "full-provider-rerun/audit/automated-readback.json",
            "independent_audit": "full-provider-rerun/audit/independent-readback.json"
            if (paths.final_root / "audit" / "independent-readback.json").is_file()
            else None,
            "secret_scan": "full-provider-rerun/secret-scan.json",
            "acceptance_passed": audit.get("passed") is True and scan.get("hit_count") == 0,
        },
    )


def assemble(paths: Paths) -> dict[str, Any]:
    prepare_crossref_source(paths)
    bundle = build_bundle(paths)
    normalized_hashes = write_bundle(paths.final_root / "normalized", bundle)
    write_audit_guide(paths)
    write_package_metadata(paths, bundle, replay_comparison=None)
    write_json(
        paths.final_root / "assembly-summary.json",
        {
            "schema_version": 1,
            "network_calls": 0,
            "normalized_file_count": len(normalized_hashes),
            "normalized_file_hashes": normalized_hashes,
            "summary": bundle["summary"],
        },
    )
    return {"bundle": bundle, "normalized_hashes": normalized_hashes}


def replay(paths: Paths) -> dict[str, Any]:
    normalized = paths.final_root / "normalized"
    if not normalized.is_dir():
        raise IntegrationError("cannot replay before --assemble writes normalized output")
    bundle = build_bundle(paths)
    normalized_hashes = file_hashes(normalized)
    replay_hashes = write_bundle(paths.final_root / "replay", bundle)
    result = comparison(normalized_hashes, replay_hashes)
    write_json(paths.final_root / "replay-comparison.json", result)
    write_package_metadata(paths, bundle, replay_comparison=result)
    if result["byte_for_byte_match"] is not True:
        raise IntegrationError("offline replay does not byte-match normalized output")
    return {"bundle": bundle, "comparison": result}


def verify(paths: Paths) -> dict[str, Any]:
    if not (paths.final_root / "normalized").is_dir() or not (paths.final_root / "replay").is_dir():
        raise IntegrationError("cannot verify before normalized and replay output exist")
    audit = verify_final_output(paths)
    write_json(paths.final_root / "audit" / "automated-readback.json", audit)
    scan = shared.secret_scan(
        scan_root=paths.network_root,
        excluded_paths={"full-provider-rerun/secret-scan.json"},
    )
    write_json(paths.final_root / "secret-scan.json", scan)
    acceptance = {
        "schema_version": 1,
        "passed": audit["passed"] is True and scan["hit_count"] == 0,
        "audit_passed": audit["passed"],
        "secret_scan_zero_hits": scan["hit_count"] == 0,
        "meaning": "S2/OpenAlex include DOI and provider-ID no-DOI source captures; Crossref is explicitly DOI-only; the final graph is a directed deduplicated provider union keyed by canonical_candidate_id.",
    }
    write_json(paths.final_root / "acceptance.json", acceptance)
    write_json(
        paths.final_root / "validation-report.json",
        {
            "schema_version": 1,
            "network_calls": 0,
            "audit": audit,
            "secret_scan": scan,
            "acceptance": acceptance,
        },
    )
    write_collection_manifest(paths, audit, scan)
    generate_collection_integrity(paths)
    if not acceptance["passed"]:
        raise IntegrationError("canonical-candidate integration failed acceptance")
    return {"audit": audit, "scan": scan, "acceptance": acceptance}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network-root", help="stable repository-contained evidence collection root")
    parser.add_argument("--prepare-crossref-source", action="store_true", help="losslessly copy the verified Crossref DOI source")
    parser.add_argument("--assemble", action="store_true", help="build normalized 842-node provider-union output without network calls")
    parser.add_argument("--replay", action="store_true", help="rebuild the graph from source evidence and compare normalized hashes")
    parser.add_argument("--verify", action="store_true", help="perform network-free source receipt, graph, category, and secret checks")
    args = parser.parse_args()
    if not any((args.prepare_crossref_source, args.assemble, args.replay, args.verify)):
        parser.error("choose at least one action")
    network_root = Path(args.network_root).resolve() if args.network_root else None
    try:
        paths = default_paths(network_root)
        paths.network_root.resolve().relative_to(REPO_ROOT.resolve())
        if args.prepare_crossref_source:
            receipt = prepare_crossref_source(paths)
            print(json.dumps({"crossref_source_file_count": receipt["file_count"]}, sort_keys=True))
        if args.assemble:
            result = assemble(paths)
            print(json.dumps({"normalized_file_count": len(result["normalized_hashes"]), **result["bundle"]["summary"]}, sort_keys=True))
        if args.replay:
            result = replay(paths)
            print(json.dumps({"offline_replay_byte_for_byte": result["comparison"]["byte_for_byte_match"]}, sort_keys=True))
        if args.verify:
            result = verify(paths)
            print(json.dumps({"acceptance_passed": result["acceptance"]["passed"], "secret_scan_hits": result["scan"]["hit_count"]}, sort_keys=True))
    except (IntegrationError, shared.RunError) as exc:
        print(f"canonical_candidate_integration_error={exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
