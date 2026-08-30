#!/usr/bin/env python3
"""Contract tests for the live 0506 citation graph package."""

from __future__ import annotations

import json
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network"


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class CurrentInputTests(unittest.TestCase):
    def test_population_delta_is_additive_and_exact(self) -> None:
        delta = json.loads((PACKAGE_ROOT / "input" / "population_delta.json").read_text(encoding="utf-8"))
        self.assertEqual(delta["old_population"], 842)
        self.assertEqual(delta["current_population"], 911)
        self.assertEqual(delta["retained_work_count"], 842)
        self.assertEqual(delta["added_work_count"], 69)
        self.assertEqual(delta["removed_work_count"], 0)
        self.assertEqual(delta["rekeyed_work_count"], 0)

    def test_manifest_has_unique_work_candidate_and_doi_identities(self) -> None:
        rows = read_jsonl(PACKAGE_ROOT / "input" / "canonical_work_manifest.jsonl")
        self.assertEqual(len(rows), 911)
        self.assertEqual(len({row["work_id"] for row in rows}), 911)
        self.assertEqual(len({row["canonical_candidate_id"] for row in rows}), 911)
        dois = [row["canonical_doi"] for row in rows if row["canonical_doi"]]
        self.assertEqual(len(dois), 873)
        self.assertEqual(len(set(dois)), 873)


class CurrentGraphTests(unittest.TestCase):
    def test_graph_covers_every_live_work_and_keeps_edges_closed(self) -> None:
        graph_path = PACKAGE_ROOT / "normalized" / "graph.json"
        self.assertTrue(graph_path.exists(), "graph build must produce normalized/graph.json")
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        node_ids = {node["id"] for node in graph["nodes"]}
        self.assertEqual(len(node_ids), 911)
        self.assertEqual(graph["summary"]["node_count"], 911)
        self.assertTrue(all(edge["source"] in node_ids and edge["target"] in node_ids for edge in graph["edges"]))
        self.assertTrue(all(edge["source"] != edge["target"] for edge in graph["edges"]))
        self.assertEqual(
            len({(edge["source"], edge["target"]) for edge in graph["edges"]}),
            len(graph["edges"]),
        )

    def test_provider_status_has_exact_three_lane_coverage(self) -> None:
        status_path = PACKAGE_ROOT / "normalized" / "provider_status.csv"
        self.assertTrue(status_path.exists(), "graph build must produce normalized/provider_status.csv")
        import csv

        with status_path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 911 * 3)
        self.assertEqual(len({(row["work_id"], row["provider"]) for row in rows}), 911 * 3)


if __name__ == "__main__":
    unittest.main()
