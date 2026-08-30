#!/usr/bin/env python3
"""Build the directed citation graph for all 911 live 0506 Work_Canonical rows."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import full_provider_rerun as shared


PACKAGE_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network"
INPUT_MANIFEST = PACKAGE_ROOT / "input" / "canonical_work_manifest.jsonl"
BASE_SOURCE_ROOT = REPO_ROOT / "evidence" / "canonical-candidate-network" / "sources"
ADDED_SOURCE_ROOT = PACKAGE_ROOT / "sources" / "added-doi-provider-rerun"
PROVIDERS = ("semantic-scholar", "crossref", "openalex")


class GraphError(RuntimeError):
    """A required population or provider invariant failed."""


@dataclass(frozen=True)
class Lane:
    provider: str
    name: str
    root: Path
    key_kind: str
    status_file: str

    @property
    def provider_root(self) -> Path:
        return self.root / self.provider

    @property
    def normalized_root(self) -> Path:
        return self.provider_root / "normalized"


def lanes(provider: str) -> list[Lane]:
    result: list[Lane] = []
    if provider in {"semantic-scholar", "openalex"}:
        result.extend(
            [
                Lane(provider, "doi-base", BASE_SOURCE_ROOT / "doi-s2-openalex-rerun", "doi", "per-doi-status.jsonl"),
                Lane(provider, "doi-added", ADDED_SOURCE_ROOT, "doi", "per-doi-status.jsonl"),
                Lane(provider, "no-doi-provider-id", BASE_SOURCE_ROOT / "no-doi-provider-rerun", "candidate", "per-candidate-status.jsonl"),
            ]
        )
    else:
        result.extend(
            [
                Lane(provider, "doi-base", BASE_SOURCE_ROOT / "crossref-doi-rerun", "doi", "per-doi-status.jsonl"),
                Lane(provider, "doi-added", ADDED_SOURCE_ROOT, "doi", "per-doi-status.jsonl"),
            ]
        )
    return result


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise GraphError(f"non-object JSONL row at {path}:{line_number}")
        rows.append(value)
    return rows


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )


def repo_path(path: Path) -> str:
    return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()


def normalize_doi(value: Any) -> str | None:
    return shared.normalize_doi(value)


def normalize_provider_id(provider: str, value: Any) -> str | None:
    if provider == "semantic-scholar":
        if not isinstance(value, str):
            return None
        result = value.strip().lower()
        return result if len(result) == 40 and all(character in "0123456789abcdef" for character in result) else None
    if provider == "openalex":
        return shared.normalize_openalex_work_id(value)
    if provider == "crossref":
        return normalize_doi(value)
    raise GraphError(f"unknown provider: {provider}")


def load_population() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    rows = read_jsonl(INPUT_MANIFEST)
    delta = read_json(PACKAGE_ROOT / "input" / "population_delta.json")
    expected_delta = {
        "old_population": 842,
        "current_population": 911,
        "retained_work_count": 842,
        "added_work_count": 69,
        "removed_work_count": 0,
        "rekeyed_work_count": 0,
        "added_doi_count": 69,
    }
    observed_delta = {key: delta.get(key) for key in expected_delta}
    if observed_delta != expected_delta:
        raise GraphError(f"population delta contract mismatch: {observed_delta}")
    added_rows = read_jsonl(PACKAGE_ROOT / "input" / "added_work_manifest.jsonl")
    if {row["work_id"] for row in added_rows} != set(delta.get("added_work_ids", [])):
        raise GraphError("added-work manifest does not match population delta")
    if len(rows) != 911:
        raise GraphError(f"expected 911 works, got {len(rows)}")
    by_work: dict[str, dict[str, Any]] = {}
    by_candidate: dict[str, dict[str, Any]] = {}
    by_doi: dict[str, dict[str, Any]] = {}
    for expected_index, row in enumerate(rows, start=1):
        if row.get("work_index") != expected_index:
            raise GraphError(f"work ordering mismatch at index {expected_index}")
        work_id = str(row.get("work_id") or "")
        candidate_id = str(row.get("canonical_candidate_id") or "")
        if not work_id or work_id in by_work:
            raise GraphError(f"invalid or duplicate work_id: {work_id!r}")
        if not candidate_id or candidate_id in by_candidate:
            raise GraphError(f"invalid or duplicate canonical_candidate_id: {candidate_id!r}")
        by_work[work_id] = row
        by_candidate[candidate_id] = row
        doi = normalize_doi(row.get("canonical_doi"))
        if doi:
            if doi in by_doi:
                raise GraphError(f"duplicate DOI in current population: {doi}")
            by_doi[doi] = row
    if len(by_doi) != 873:
        raise GraphError(f"expected 873 DOI-addressable works, got {len(by_doi)}")
    base_manifest = read_jsonl(REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "canonical_candidate_manifest.jsonl")
    base_work_ids = {str(row["work_id"]) for row in base_manifest}
    if len(base_work_ids) != 842 or not base_work_ids.issubset(by_work):
        raise GraphError("current population does not retain the exact validated 842-work base")
    if set(by_work) - base_work_ids != {str(row["work_id"]) for row in added_rows}:
        raise GraphError("current population additions do not match the 69-work delta")
    return rows, by_work, by_candidate, by_doi


def require_terminal(lane: Lane) -> None:
    checkpoint = lane.provider_root / "checkpoint-state.json"
    if not checkpoint.is_file() or read_json(checkpoint).get("terminal") is not True:
        raise GraphError(f"provider lane is not terminal: {repo_path(lane.provider_root)}")
    for filename in (lane.status_file, "provider-records.jsonl", "reference-entries.jsonl"):
        if not (lane.normalized_root / filename).is_file():
            raise GraphError(f"provider lane missing {filename}: {repo_path(lane.normalized_root)}")


def source_work(row: dict[str, Any], lane: Lane, by_candidate: dict[str, dict[str, Any]], by_doi: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if lane.key_kind == "doi":
        value = normalize_doi(row.get("doi") or row.get("source_doi"))
        work = by_doi.get(value or "")
    else:
        value = row.get("canonical_candidate_id") or row.get("source_canonical_candidate_id")
        work = by_candidate.get(str(value)) if value else None
    if work is None:
        raise GraphError(f"{lane.provider}/{lane.name} row cannot map to current population")
    return work


def provider_id_values(provider: str, record: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for raw in [record.get("providerId"), *(record.get("providerIdAliases") or [])]:
        value = normalize_provider_id(provider, raw)
        if value and value not in values:
            values.append(value)
    return values


def target_identifier(provider: str, reference: Any) -> str | None:
    if provider == "semantic-scholar":
        return normalize_provider_id(provider, reference.get("paperId") if isinstance(reference, dict) else None)
    if provider == "openalex":
        return normalize_provider_id(provider, reference.get("id") if isinstance(reference, dict) else reference)
    if provider == "crossref":
        return normalize_provider_id(provider, reference.get("DOI") if isinstance(reference, dict) else None)
    raise GraphError(f"unknown provider: {provider}")


def build_provider(
    provider: str,
    population: list[dict[str, Any]],
    by_candidate: dict[str, dict[str, Any]],
    by_doi: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    status_by_work: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    reference_entries: list[dict[str, Any]] = []
    source_artifacts: list[str] = []
    for lane in lanes(provider):
        require_terminal(lane)
        source_artifacts.append(repo_path(lane.normalized_root))
        for status in read_jsonl(lane.normalized_root / lane.status_file):
            work = source_work(status, lane, by_candidate, by_doi)
            work_id = work["work_id"]
            if work_id in status_by_work:
                raise GraphError(f"duplicate {provider} status for {work_id}")
            status_by_work[work_id] = {
                **status,
                "work_id": work_id,
                "canonical_candidate_id": work["canonical_candidate_id"],
                "work_index": work["work_index"],
                "source_lane": lane.name,
                "source_artifact": repo_path(lane.normalized_root / lane.status_file),
            }
        for source_row_number, record in enumerate(read_jsonl(lane.normalized_root / "provider-records.jsonl"), start=1):
            work = source_work(record, lane, by_candidate, by_doi)
            records.append(
                {
                    **record,
                    "work_id": work["work_id"],
                    "canonical_candidate_id": work["canonical_candidate_id"],
                    "work_index": work["work_index"],
                    "source_lane": lane.name,
                    "source_artifact": repo_path(lane.normalized_root / "provider-records.jsonl"),
                    "source_row_number": source_row_number,
                }
            )
        for source_row_number, entry in enumerate(read_jsonl(lane.normalized_root / "reference-entries.jsonl"), start=1):
            work = source_work(entry, lane, by_candidate, by_doi)
            receipt_id = str(entry.get("raw_response_receipt_id") or "")
            entry_index = entry.get("entry_index")
            if not receipt_id or not isinstance(entry_index, int):
                raise GraphError(f"invalid {provider} reference entry")
            reference_entries.append(
                {
                    **entry,
                    "source_work_id": work["work_id"],
                    "source_candidate_id": work["canonical_candidate_id"],
                    "source_work_index": work["work_index"],
                    "source_lane": lane.name,
                    "source_artifact": repo_path(lane.normalized_root / "reference-entries.jsonl"),
                    "source_row_number": source_row_number,
                    "reference_event_id": f"{provider}:{lane.name}:{work['work_index']:04d}:{receipt_id}:{entry.get('page_offset', '')}:{entry_index}",
                }
            )
    if provider == "crossref":
        for work in population:
            if work.get("canonical_doi"):
                continue
            status_by_work[work["work_id"]] = {
                "work_id": work["work_id"],
                "canonical_candidate_id": work["canonical_candidate_id"],
                "work_index": work["work_index"],
                "source_lane": "no-doi-excluded",
                "source_artifact": None,
                "terminal_lookup_status": "unavailable_no_identifier",
                "lookup_reason": "crossref_doi_only_provider_scope",
                "reference_completeness_classification": "unavailable",
            }
    if set(status_by_work) != {row["work_id"] for row in population}:
        missing = sorted({row["work_id"] for row in population} - set(status_by_work))
        raise GraphError(f"{provider} status coverage incomplete: {missing[:5]}")

    claims: dict[str, set[str]] = defaultdict(set)
    for record in records:
        for value in provider_id_values(provider, record):
            claims[value].add(record["work_id"])
    if provider == "crossref":
        for work in population:
            doi = normalize_doi(work.get("canonical_doi"))
            if doi:
                claims[doi].add(work["work_id"])
    collisions = {identifier: sorted(work_ids) for identifier, work_ids in claims.items() if len(work_ids) > 1}
    identity_map = {identifier: next(iter(work_ids)) for identifier, work_ids in claims.items() if len(work_ids) == 1}

    seen_edges: set[tuple[str, str]] = set()
    edges: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    drops: list[dict[str, Any]] = []
    work_index = {row["work_id"]: int(row["work_index"]) for row in population}
    for entry in sorted(reference_entries, key=lambda row: (row["source_work_index"], row["reference_event_id"])):
        source = entry["source_work_id"]
        identifier = target_identifier(provider, entry.get("reference"))
        base = {
            "provider": provider,
            "source": source,
            "source_work_index": entry["source_work_index"],
            "source_lane": entry["source_lane"],
            "reference_event_id": entry["reference_event_id"],
            "raw_response_receipt_id": entry["raw_response_receipt_id"],
            "source_artifact": entry["source_artifact"],
            "source_row_number": entry["source_row_number"],
            "target_identifier": identifier,
        }
        if identifier is None:
            drops.append({**base, "drop_reason": "missing_or_unusable_target_identifier"})
            continue
        if identifier in collisions:
            drops.append({**base, "drop_reason": "target_identifier_identity_collision"})
            continue
        target = identity_map.get(identifier)
        if target is None:
            drops.append({**base, "drop_reason": "target_identifier_outside_current_population"})
            continue
        if target == source:
            drops.append({**base, "target": target, "drop_reason": "self_loop"})
            continue
        key = (source, target)
        if key in seen_edges:
            drops.append({**base, "target": target, "drop_reason": "duplicate_internal_target_within_provider"})
            continue
        seen_edges.add(key)
        edge = {
            "provider": provider,
            "source": source,
            "target": target,
            "source_work_index": work_index[source],
            "target_work_index": work_index[target],
        }
        edges.append(edge)
        evidence.append({**base, "target": target, "target_work_index": work_index[target]})
    edges.sort(key=lambda row: (row["source_work_index"], row["target_work_index"]))
    evidence.sort(key=lambda row: (row["source_work_index"], row["target_work_index"], row["reference_event_id"]))
    drops.sort(key=lambda row: (row["source_work_index"], row["reference_event_id"]))
    statuses = [status_by_work[row["work_id"]] for row in population]
    return {
        "provider": provider,
        "statuses": statuses,
        "records": records,
        "edges": edges,
        "evidence": evidence,
        "drops": drops,
        "identity_collisions": collisions,
        "source_artifacts": source_artifacts,
        "summary": {
            "lookup_status_counts": dict(sorted(Counter(str(row.get("terminal_lookup_status")) for row in statuses).items())),
            "reference_status_counts": dict(sorted(Counter(str(row.get("reference_completeness_classification")) for row in statuses).items())),
            "resolved_provider_record_count": len(records),
            "reference_entry_count": len(reference_entries),
            "internal_edge_count": len(edges),
            "identity_collision_count": len(collisions),
            "drop_reason_counts": dict(sorted(Counter(str(row["drop_reason"]) for row in drops).items())),
        },
    }


def write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build(output_dir: Path) -> dict[str, Any]:
    population, _, by_candidate, by_doi = load_population()
    bundles = {provider: build_provider(provider, population, by_candidate, by_doi) for provider in PROVIDERS}
    edge_events: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for provider in PROVIDERS:
        for event in bundles[provider]["evidence"]:
            edge_events[(event["source"], event["target"])].append(event)
    edges: list[dict[str, Any]] = []
    ledger: list[dict[str, Any]] = []
    for (source, target), events in edge_events.items():
        events.sort(key=lambda row: (row["provider"], row["reference_event_id"]))
        providers = sorted({event["provider"] for event in events})
        edges.append(
            {
                "source": source,
                "target": target,
                "source_work_index": events[0]["source_work_index"],
                "target_work_index": events[0]["target_work_index"],
                "providers": providers,
                "provider_count": len(providers),
                "provider_evidence_count": len(events),
                "overlap_removed_count": len(events) - 1,
            }
        )
        ledger.extend({**event, "union_source": source, "union_target": target} for event in events)
    edges.sort(key=lambda row: (row["source_work_index"], row["target_work_index"]))
    ledger.sort(key=lambda row: (row["source_work_index"], row["target_work_index"], row["provider"], row["reference_event_id"]))
    in_degree = Counter(edge["target"] for edge in edges)
    out_degree = Counter(edge["source"] for edge in edges)
    status_by_provider = {
        provider: {row["work_id"]: row for row in bundles[provider]["statuses"]}
        for provider in PROVIDERS
    }
    nodes = [
        {
            "id": work["work_id"],
            "work_id": work["work_id"],
            "work_index": work["work_index"],
            "canonical_candidate_id": work["canonical_candidate_id"],
            "candidate_ids": work.get("candidate_ids", []),
            "title": work.get("title"),
            "year": work.get("year"),
            "venue": work.get("venue"),
            "canonical_doi": work.get("canonical_doi"),
            "s2_paper_ids": work.get("s2_paper_ids", []),
            "openalex_ids": work.get("openalex_ids", []),
            "lanes": work.get("lanes", []),
            "fulltext_labels": work.get("fulltext_labels", []),
            "populations": work.get("populations", []),
            "source_flows": work.get("source_flows", []),
            "in_degree": in_degree[work["work_id"]],
            "out_degree": out_degree[work["work_id"]],
            "total_degree": in_degree[work["work_id"]] + out_degree[work["work_id"]],
            "isolated": in_degree[work["work_id"]] + out_degree[work["work_id"]] == 0,
            "provider_lookup_status": {
                provider: status_by_provider[provider][work["work_id"]].get("terminal_lookup_status")
                for provider in PROVIDERS
            },
            "provider_reference_status": {
                provider: status_by_provider[provider][work["work_id"]].get("reference_completeness_classification")
                for provider in PROVIDERS
            },
        }
        for work in population
    ]
    drops = [drop for provider in PROVIDERS for drop in bundles[provider]["drops"]]
    summary = {
        "schema_version": 1,
        "kind": "0506-live-work-canonical-directed-provider-union",
        "canonical_identifier": "work_id",
        "directed": True,
        "source_spreadsheet_id": "1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg",
        "source_sheet": "Work_Canonical",
        "node_count": len(nodes),
        "edge_count": len(edges),
        "isolated_node_count": sum(node["isolated"] for node in nodes),
        "provider_edge_evidence_count": len(ledger),
        "overlap_removed_count": sum(edge["overlap_removed_count"] for edge in edges),
        "provider_summaries": {provider: bundles[provider]["summary"] for provider in PROVIDERS},
        "drop_reason_counts": dict(sorted(Counter(str(row["drop_reason"]) for row in drops).items())),
        "source_artifacts": {provider: bundles[provider]["source_artifacts"] for provider in PROVIDERS},
    }
    graph = {"schema_version": 1, "directed": True, "nodes": nodes, "edges": edges, "summary": summary}
    write_json(output_dir / "graph.json", graph)
    write_jsonl(output_dir / "nodes.jsonl", nodes)
    write_jsonl(output_dir / "edges.jsonl", edges)
    write_jsonl(output_dir / "provider-edge-ledger.jsonl", ledger)
    write_jsonl(output_dir / "dropped-references.jsonl", drops)
    write_json(output_dir / "summary.json", summary)
    status_rows = [
        {
            "work_id": status["work_id"],
            "canonical_candidate_id": status["canonical_candidate_id"],
            "provider": provider,
            "source_lane": status.get("source_lane"),
            "terminal_lookup_status": status.get("terminal_lookup_status"),
            "lookup_reason": status.get("lookup_reason"),
            "reference_completeness_classification": status.get("reference_completeness_classification"),
            "reference_count_reported": status.get("reference_count_reported"),
            "source_artifact": status.get("source_artifact"),
        }
        for provider in PROVIDERS
        for status in bundles[provider]["statuses"]
    ]
    write_csv(
        output_dir / "provider_status.csv",
        [
            "work_id",
            "canonical_candidate_id",
            "provider",
            "source_lane",
            "terminal_lookup_status",
            "lookup_reason",
            "reference_completeness_classification",
            "reference_count_reported",
            "source_artifact",
        ],
        status_rows,
    )
    write_csv(
        output_dir / "nodes.csv",
        [
            "work_id",
            "canonical_candidate_id",
            "title",
            "year",
            "venue",
            "canonical_doi",
            "in_degree",
            "out_degree",
            "total_degree",
            "isolated",
        ],
        nodes,
    )
    write_csv(
        output_dir / "edges.csv",
        [
            "source",
            "target",
            "providers",
            "provider_count",
            "provider_evidence_count",
            "overlap_removed_count",
        ],
        ({**edge, "providers": "|".join(edge["providers"])} for edge in edges),
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        default=str(PACKAGE_ROOT / "normalized"),
        help="repository-contained output directory",
    )
    args = parser.parse_args()
    output_dir = Path(args.output_dir).expanduser().resolve()
    try:
        output_dir.relative_to(REPO_ROOT.resolve())
    except ValueError as exc:
        raise GraphError("output directory must remain inside the repository") from exc
    summary = build(output_dir)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
