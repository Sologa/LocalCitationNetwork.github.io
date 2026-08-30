#!/usr/bin/env python3
"""Verify the 0506 current-population graph package and write a bounded receipt."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network"
NORMALIZED = PACKAGE_ROOT / "normalized"
REPLAY = PACKAGE_ROOT / "replay"
VERIFICATION = PACKAGE_ROOT / "verification"
CORE_FILES = (
    "graph.json",
    "nodes.jsonl",
    "edges.jsonl",
    "provider-edge-ledger.jsonl",
    "dropped-references.jsonl",
    "provider_status.csv",
    "nodes.csv",
    "edges.csv",
    "summary.json",
)


class VerificationError(RuntimeError):
    """The delivered graph package does not satisfy its declared contract."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    manifest = read_jsonl(PACKAGE_ROOT / "input" / "canonical_work_manifest.jsonl")
    graph = read_json(NORMALIZED / "graph.json")
    summary = graph["summary"]
    node_ids = {node["id"] for node in graph["nodes"]}
    manifest_ids = {row["work_id"] for row in manifest}
    checks = {
        "manifest_rows_911": len(manifest) == 911,
        "manifest_work_ids_unique": len(manifest_ids) == 911,
        "graph_nodes_911": len(graph["nodes"]) == 911 and summary["node_count"] == 911,
        "graph_node_set_matches_manifest": node_ids == manifest_ids,
        "graph_edges_closed": all(edge["source"] in node_ids and edge["target"] in node_ids for edge in graph["edges"]),
        "graph_has_no_self_loops": all(edge["source"] != edge["target"] for edge in graph["edges"]),
        "graph_edges_unique": len({(edge["source"], edge["target"]) for edge in graph["edges"]}) == len(graph["edges"]),
        "summary_edge_count_matches": summary["edge_count"] == len(graph["edges"]),
        "source_sheet_matches": summary["source_spreadsheet_id"] == "1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg",
    }
    with (NORMALIZED / "provider_status.csv").open(encoding="utf-8", newline="") as handle:
        status_rows = list(csv.DictReader(handle))
    checks["provider_status_rows_2733"] = len(status_rows) == 2733
    checks["provider_status_keys_unique"] = len({(row["work_id"], row["provider"]) for row in status_rows}) == 2733
    secret_scan = read_json(PACKAGE_ROOT / "sources" / "added-doi-provider-rerun" / "secret-scan.json")
    checks["added_capture_secret_scan_zero_hits"] = secret_scan.get("hit_count") == 0
    normalized_hashes = {name: sha256(NORMALIZED / name) for name in CORE_FILES}
    replay_hashes = {name: sha256(REPLAY / name) for name in CORE_FILES}
    checks["offline_replay_byte_identical"] = normalized_hashes == replay_hashes
    viewer_index = PACKAGE_ROOT / "viewer" / "index.html"
    viewer_readme = PACKAGE_ROOT / "viewer" / "README.md"
    checks["viewer_files_present"] = viewer_index.is_file() and viewer_readme.is_file()
    if viewer_index.is_file():
        viewer_text = viewer_index.read_text(encoding="utf-8")
        checks["viewer_uses_local_vis_network"] = "../../../lib/vis-network.min.js" in viewer_text
        checks["viewer_has_no_external_script"] = "<script src=\"http" not in viewer_text
    failed = sorted(name for name, passed in checks.items() if not passed)
    report = {
        "schema_version": 1,
        "status": "PASS" if not failed else "FAIL",
        "checks": checks,
        "failed_checks": failed,
        "input": {
            "spreadsheet_id": "1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg",
            "sheet": "Work_Canonical",
            "population": 911,
            "snapshot_sha256": sha256(PACKAGE_ROOT / "input" / "work_canonical_snapshot.jsonl"),
            "manifest_sha256": sha256(PACKAGE_ROOT / "input" / "canonical_work_manifest.jsonl"),
        },
        "output": {
            "node_count": summary["node_count"],
            "edge_count": summary["edge_count"],
            "isolated_node_count": summary["isolated_node_count"],
            "provider_edge_evidence_count": summary["provider_edge_evidence_count"],
            "normalized_hashes": normalized_hashes,
            "replay_hashes": replay_hashes,
            "secret_scan_hit_count": secret_scan.get("hit_count"),
        },
    }
    VERIFICATION.mkdir(parents=True, exist_ok=True)
    (VERIFICATION / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown = f"""# 0506 Current Citation Graph — Run Verification

- Status: **{report['status']}**
- Source: 0506 - Merged Canonical / Work_Canonical
- Spreadsheet ID: 1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg
- Population: **{summary['node_count']} works**
- Directed edges: **{summary['edge_count']}**
- Isolated nodes retained: **{summary['isolated_node_count']}**
- Provider edge evidence rows: **{summary['provider_edge_evidence_count']}**
- Offline replay byte-identical: **{checks['offline_replay_byte_identical']}**
- GSheet mutation: **none**

## Commands

~~~
python3 tools/0506-current-citation-network/build_input.py
python3 tools/0506-current-citation-network/capture_added_dois.py --provider all --run
python3 tools/0506-current-citation-network/capture_added_dois.py --provider all --replay
python3 tools/0506-current-citation-network/build_graph.py
python3 tools/0506-current-citation-network/build_graph.py --output-dir evidence/0506-current-citation-network/replay
python3 tools/0506-current-citation-network/build_viewer.py
python3 tools/0506-current-citation-network/verify_package.py
~~~

## Deliverables

- normalized/graph.json
- normalized/nodes.jsonl and nodes.csv
- normalized/edges.jsonl and edges.csv
- normalized/provider-edge-ledger.jsonl
- normalized/provider_status.csv
- normalized/summary.json
- viewer/index.html
- verification/report.json
"""
    (PACKAGE_ROOT / "RUN_VERIFICATION.md").write_text(markdown, encoding="utf-8")
    print(json.dumps({"status": report["status"], "failed_checks": failed, **report["output"]}, sort_keys=True))
    if failed:
        raise VerificationError("package verification failed: " + ", ".join(failed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
