#!/usr/bin/env python3
"""Independently read back the canonical-candidate provider evidence offline.

This is intentionally a verifier, not a normalizer or API client.  It reads
the frozen 842-candidate manifest, the completed source receipts/raw bodies,
and the final normalized/replay trees, then records a bounded PASS/findings
report with exact artifact locators.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import full_provider_rerun as shared
from tools import integrate_canonical_candidate_graph as integration


class AuditError(RuntimeError):
    """A network-free evidence audit could not be completed."""


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AuditError(f"invalid JSON: {path}") from exc


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        return integration.read_jsonl(path)
    except integration.IntegrationError as exc:
        raise AuditError(str(exc)) from exc


def check_root_checksums(paths: integration.Paths) -> dict[str, Any]:
    checksum_path = paths.network_root / "root-checksums.sha256"
    if not checksum_path.is_file():
        return {"passed": False, "reason": "missing root-checksums.sha256", "locator": "root-checksums.sha256"}
    failures: list[dict[str, str]] = []
    expected_paths: set[str] = set()
    for line_number, line in enumerate(checksum_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        try:
            expected_hash, relative = line.split("  ", 1)
        except ValueError:
            failures.append({"line": str(line_number), "reason": "invalid checksum manifest line"})
            continue
        path = paths.network_root / relative
        expected_paths.add(relative)
        if not path.is_file():
            failures.append({"path": relative, "reason": "missing artifact"})
        elif integration.sha256_bytes(path.read_bytes()) != expected_hash:
            failures.append({"path": relative, "reason": "sha256 mismatch"})
    return {
        "passed": not failures,
        "checked_path_count": len(expected_paths),
        "failures": failures,
        "locator": "root-checksums.sha256",
    }


def check_inventory(paths: integration.Paths) -> dict[str, Any]:
    inventory_path = paths.network_root / "root-file-inventory.jsonl"
    if not inventory_path.is_file():
        return {"passed": False, "reason": "missing root-file-inventory.jsonl", "locator": "root-file-inventory.jsonl"}
    rows = read_jsonl(inventory_path)
    recorded = {row.get("path"): row for row in rows if isinstance(row.get("path"), str)}
    collection_self_referential = {
        inventory_path.resolve(),
        (paths.network_root / "root-checksums.sha256").resolve(),
    }
    actual = {
        path.relative_to(paths.network_root).as_posix(): path
        for path in paths.network_root.rglob("*")
        if path.is_file() and path.resolve() not in collection_self_referential and not path.name.endswith(".tmp")
    }
    failures: list[dict[str, str]] = []
    for relative, path in actual.items():
        row = recorded.get(relative)
        if row is None:
            failures.append({"path": relative, "reason": "missing inventory row"})
            continue
        data = path.read_bytes()
        if row.get("sha256") != integration.sha256_bytes(data) or row.get("byte_count") != len(data):
            failures.append({"path": relative, "reason": "inventory hash or byte count mismatch"})
    for relative in set(recorded) - set(actual):
        failures.append({"path": str(relative), "reason": "stale inventory row"})
    return {
        "passed": not failures,
        "actual_file_count": len(actual),
        "inventory_row_count": len(rows),
        "failures": failures,
        "locator": "root-file-inventory.jsonl",
    }


def check_graph_contract(paths: integration.Paths) -> dict[str, Any]:
    candidates, by_id, _ = integration.load_candidates(paths)
    normalized = paths.final_root / "normalized"
    nodes = read_jsonl(normalized / "nodes.jsonl")
    edges = read_jsonl(normalized / "edges.jsonl")
    expected_ids = [candidate["canonical_candidate_id"] for candidate in candidates]
    actual_ids = [node.get("id") for node in nodes]
    pairs = [(edge.get("source"), edge.get("target")) for edge in edges]
    provider_checks: dict[str, Any] = {}
    for provider in integration.PROVIDERS:
        provider_root = normalized / "providers" / provider
        rows = read_jsonl(provider_root / "per-candidate-status.jsonl")
        status_ids = [row.get("canonical_candidate_id") for row in rows]
        categories = integration.verify_category_partition(provider_root, rows)
        provider_checks[provider] = {
            "row_count": len(rows),
            "order_matches_input": status_ids == expected_ids,
            "categories_reconcile": categories["matches"],
            "lookup_status_counts": dict(sorted(Counter(str(row.get("terminal_lookup_status")) for row in rows).items())),
        }
    checks = {
        "ordered_842_nodes": len(nodes) == 842 and actual_ids == expected_ids,
        "closed_edge_endpoints": all(source in by_id and target in by_id for source, target in pairs),
        "directed_no_self_loop": all(source != target for source, target in pairs),
        "deduplicated_edge_pairs": len(pairs) == len(set(pairs)),
        "provider_status_tables": all(
            item["row_count"] == 842 and item["order_matches_input"] and item["categories_reconcile"]
            for item in provider_checks.values()
        ),
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "provider_checks": provider_checks,
        "locators": ["full-provider-rerun/normalized/nodes.jsonl", "full-provider-rerun/normalized/edges.jsonl"],
    }


def check_source_receipts(paths: integration.Paths) -> dict[str, Any]:
    checks = [
        integration.verify_receipts_for_lane(lane)
        for provider in integration.PROVIDERS
        for lane in integration.source_lanes(paths, provider)
    ]
    return {
        "passed": all(check["passed"] for check in checks),
        "lanes": checks,
        "locator": "sources/*/*/request-attempt-receipts.jsonl",
    }


def audit(paths: integration.Paths) -> dict[str, Any]:
    normalized = paths.final_root / "normalized"
    replay_comparison_path = paths.final_root / "replay-comparison.json"
    if not normalized.is_dir() or not replay_comparison_path.is_file():
        raise AuditError("normalized output or replay-comparison.json is missing")
    graph = check_graph_contract(paths)
    receipts = check_source_receipts(paths)
    inventory = check_inventory(paths)
    checksums = check_root_checksums(paths)
    replay = read_json(replay_comparison_path)
    scan = shared.secret_scan(
        scan_root=paths.network_root,
        excluded_paths={"full-provider-rerun/secret-scan.json"},
    )
    checks = {
        "graph_contract": graph["passed"],
        "source_receipts_and_raw_bodies": receipts["passed"],
        "offline_replay_byte_for_byte": replay.get("byte_for_byte_match") is True,
        "root_inventory": inventory["passed"],
        "root_checksums": checksums["passed"],
        "secret_scan_zero_hits": scan.get("hit_count") == 0,
    }
    findings = [
        {"severity": "error", "check": name, "locator": "see embedded check", "message": "failed"}
        for name, passed in checks.items()
        if not passed
    ]
    return {
        "schema_version": 1,
        "kind": "independent-network-free-canonical-candidate-audit",
        "network_calls": 0,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "findings": findings,
        "graph": graph,
        "source_receipts": receipts,
        "inventory": inventory,
        "checksums": checksums,
        "replay": replay,
        "secret_scan": scan,
    }


def write_human_report(paths: integration.Paths, result: dict[str, Any]) -> None:
    verdict = result["verdict"]
    lines = [
        "# Independent offline audit",
        "",
        f"Verdict: **{verdict}**",
        "",
        "此稽核不呼叫任何 provider API。它重新讀取 frozen input、source receipts/raw gzip、normalized graph、replay hash、root inventory/checksum 與 secret scan。",
        "",
        "## Exact locators",
        "",
        "- `data/canonical-candidate-network/input/canonical_candidate_manifest.jsonl`",
        "- `evidence/canonical-candidate-network/full-provider-rerun/normalized/nodes.jsonl`",
        "- `evidence/canonical-candidate-network/full-provider-rerun/normalized/edges.jsonl`",
        "- `evidence/canonical-candidate-network/full-provider-rerun/replay-comparison.json`",
        "- `evidence/canonical-candidate-network/root-file-inventory.jsonl`",
        "- `evidence/canonical-candidate-network/root-checksums.sha256`",
        "",
        "## Findings",
        "",
    ]
    if result["findings"]:
        lines.extend(f"- {item['check']}: {item['message']} ({item['locator']})" for item in result["findings"])
    else:
        lines.append("- 無 error finding。842 ordered nodes、directed deduplicated edges、三個 842-row status table、source receipt/raw gzip、offline replay、inventory/checksum 與 secret scan 全部通過。")
    integration.write_bytes(paths.final_root / "audit" / "independent-readback.md", ("\n".join(lines) + "\n").encode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="evidence/canonical-candidate-network", help="network evidence collection root")
    parser.add_argument("--write", action="store_true", help="write independent audit artifacts and refresh collection checksums")
    args = parser.parse_args()
    try:
        root = Path(args.root).resolve()
        root.relative_to(REPO_ROOT.resolve())
        paths = integration.default_paths(root)
        result = audit(paths)
        if args.write:
            integration.write_json(paths.final_root / "audit" / "independent-readback.json", result)
            write_human_report(paths, result)
            integration.generate_collection_integrity(paths)
        print(json.dumps({"verdict": result["verdict"], "network_calls": 0, "finding_count": len(result["findings"])}, sort_keys=True))
        return 0 if result["verdict"] == "PASS" else 2
    except (AuditError, integration.IntegrationError, shared.RunError) as exc:
        print(f"canonical_candidate_audit_error={exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
