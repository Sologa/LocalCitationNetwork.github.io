"""No-network invariants for the canonical-candidate graph extension."""

from __future__ import annotations

import unittest

from tools import build_canonical_candidate_input as candidate_input
from tools import canonical_candidate_no_doi_capture as no_doi
from tools import integrate_canonical_candidate_graph as integration


class CanonicalCandidateInputTests(unittest.TestCase):
    def test_frozen_manifest_rebuilds_from_the_two_declared_sources(self) -> None:
        records, summary = candidate_input.build()
        self.assertEqual(len(records), 842)
        self.assertEqual(summary["counts"], {
            "canonical_candidates": 842,
            "doi_candidates": 804,
            "no_doi_candidates": 38,
            "s2_provider_id_candidates": 34,
            "openalex_provider_id_candidates": 8,
            "no_provider_identifier_candidates": 1,
        })
        self.assertEqual([record["canonical_candidate_index"] for record in records], list(range(1, 843)))
        self.assertEqual(len({record["canonical_candidate_id"] for record in records}), 842)

    def test_no_doi_provider_id_ledger_has_the_frozen_coverage(self) -> None:
        candidates = no_doi.load_candidates()
        self.assertEqual(len(candidates), 38)
        self.assertEqual(sum(bool(candidate["s2_paper_ids"]) for candidate in candidates), 34)
        self.assertEqual(sum(bool(candidate["openalex_ids"]) for candidate in candidates), 8)
        self.assertEqual(
            sum(not candidate["s2_paper_ids"] and not candidate["openalex_ids"] for candidate in candidates),
            1,
        )

    def test_s2_provider_id_batch_classification_is_order_independent(self) -> None:
        first = "a" * 40
        second = "b" * 40
        items = [
            {"identifier": first, "canonical_candidate_id": "candidate-a"},
            {"identifier": second, "canonical_candidate_id": "candidate-b"},
        ]
        classified = no_doi.classify_s2_batch_items(
            items,
            [{"paperId": second}, {"paperId": first}],
        )
        self.assertEqual(classified[first]["status"], "resolved")
        self.assertEqual(classified[first]["paper"]["paperId"], first)
        self.assertEqual(classified[second]["status"], "resolved")
        self.assertEqual(classified[second]["paper"]["paperId"], second)

    def test_directed_union_deduplicates_across_providers_but_retains_evidence(self) -> None:
        evidence = {
            "semantic-scholar": {
                "edge_evidence": [
                    {
                        "provider": "semantic-scholar",
                        "reference_event_id": "s2:1",
                        "source": "candidate-a",
                        "target": "candidate-b",
                        "source_candidate_index": 1,
                        "target_candidate_index": 2,
                    }
                ]
            },
            "crossref": {
                "edge_evidence": [
                    {
                        "provider": "crossref",
                        "reference_event_id": "crossref:1",
                        "source": "candidate-a",
                        "target": "candidate-b",
                        "source_candidate_index": 1,
                        "target_candidate_index": 2,
                    }
                ]
            },
            "openalex": {
                "edge_evidence": [
                    {
                        "provider": "openalex",
                        "reference_event_id": "oa:1",
                        "source": "candidate-b",
                        "target": "candidate-a",
                        "source_candidate_index": 2,
                        "target_candidate_index": 1,
                    }
                ]
            },
        }
        edges, ledger, overlaps = integration.union_edges(evidence)
        self.assertEqual(len(edges), 2)
        self.assertEqual(edges[0]["source"], "candidate-a")
        self.assertEqual(edges[0]["providers"], ["crossref", "semantic-scholar"])
        self.assertEqual(edges[0]["overlap_removed_count"], 1)
        self.assertEqual(len(ledger), 3)
        self.assertEqual(overlaps[0]["reference_event_ids"], ["crossref:1", "s2:1"])

    def test_provider_edge_derivation_keeps_external_and_duplicate_drop_reasons(self) -> None:
        candidates = {
            "candidate-a": {"canonical_candidate_index": 1},
            "candidate-b": {"canonical_candidate_index": 2},
        }
        entries = [
            {
                "reference_event_id": "s2:1",
                "source_canonical_candidate_id": "candidate-a",
                "canonical_source_candidate_index": 1,
                "source_scope": "doi",
                "raw_response_receipt_id": "receipt-1",
                "source_root": "sources/test",
                "source_reference_artifact": "source.jsonl",
                "source_reference_row_number": 1,
                "page_offset": 0,
                "entry_index": 0,
                "reference": {"paperId": "b" * 40},
            },
            {
                "reference_event_id": "s2:2",
                "source_canonical_candidate_id": "candidate-a",
                "canonical_source_candidate_index": 1,
                "source_scope": "doi",
                "raw_response_receipt_id": "receipt-1",
                "source_root": "sources/test",
                "source_reference_artifact": "source.jsonl",
                "source_reference_row_number": 2,
                "page_offset": 0,
                "entry_index": 1,
                "reference": {"paperId": "b" * 40},
            },
            {
                "reference_event_id": "s2:3",
                "source_canonical_candidate_id": "candidate-a",
                "canonical_source_candidate_index": 1,
                "source_scope": "doi",
                "raw_response_receipt_id": "receipt-1",
                "source_root": "sources/test",
                "source_reference_artifact": "source.jsonl",
                "source_reference_row_number": 3,
                "page_offset": 0,
                "entry_index": 2,
                "reference": {"paperId": "c" * 40},
            },
        ]
        edges, _, drops, usable = integration.derive_provider_edges(
            "semantic-scholar",
            entries,
            {"b" * 40: "candidate-b"},
            [],
            candidates,
        )
        self.assertEqual(edges, [{"provider": "semantic-scholar", "source": "candidate-a", "target": "candidate-b", "source_candidate_index": 1, "target_candidate_index": 2}])
        self.assertEqual(len(usable), 3)
        self.assertEqual(
            [row["drop_reason"] for row in drops],
            ["duplicate_internal_target_within_provider", "target_identifier_outside_canonical_pool"],
        )


if __name__ == "__main__":
    unittest.main()
