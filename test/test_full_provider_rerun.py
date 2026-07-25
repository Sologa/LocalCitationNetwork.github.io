"""No-network tests for the durable provider-rerun normalizer."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools import full_provider_rerun as rerun


class FullProviderRerunTests(unittest.TestCase):
    def test_doi_normalization_preserves_legacy_sici(self) -> None:
        value = " DOI:10.1002/(SICI)1097-4571(1998)49:13<1206::AID-ASI7>3.3.CO;2-6 "
        self.assertEqual(
            rerun.normalize_doi(value),
            "10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6",
        )

    def test_s2_closed_graph_reconciles_every_drop_reason(self) -> None:
        dois = ["10.1000/a", "10.1000/b"]
        rows = [
            {
                "input_index": 1,
                "doi": "10.1000/a",
                "terminal_lookup_status": "resolved",
                "reference_count_reported": 5,
                "lookup_reason": None,
            },
            {
                "input_index": 2,
                "doi": "10.1000/b",
                "terminal_lookup_status": "resolved",
                "reference_count_reported": 0,
                "lookup_reason": None,
            },
        ]
        records = [
            {
                "doi": "10.1000/a",
                "provider": "Semantic Scholar",
                "providerId": "paper-a",
                "referenceFieldPresent": True,
            },
            {
                "doi": "10.1000/b",
                "provider": "Semantic Scholar",
                "providerId": "paper-b",
                "referenceFieldPresent": True,
            },
        ]
        entries = [
            {"source_input_index": 1, "source_doi": "10.1000/a", "entry_index": 0, "reference": {"paperId": "paper-b"}},
            {"source_input_index": 1, "source_doi": "10.1000/a", "entry_index": 1, "reference": {"paperId": "outside"}},
            {"source_input_index": 1, "source_doi": "10.1000/a", "entry_index": 2, "reference": {"paperId": None}},
            {"source_input_index": 1, "source_doi": "10.1000/a", "entry_index": 3, "reference": {"paperId": "paper-b"}},
            {"source_input_index": 1, "source_doi": "10.1000/a", "entry_index": 4, "reference": {"paperId": "paper-a"}},
        ]
        result = rerun.derive_graph_and_ledgers(
            {"provider": "semantic-scholar", "rows": rows, "records": records, "reference_entries": entries},
            dois,
        )
        self.assertEqual(result["edges"], [{"provider": "semantic-scholar", "source": "doi:10.1000/a", "target": "doi:10.1000/b", "source_input_index": 1, "target_input_index": 2}])
        self.assertEqual(rerun.count_values(result["drops"], "drop_reason"), {
            "duplicate_internal_target": 1,
            "missing_or_unusable_target_identifier": 1,
            "self_loop": 1,
            "target_identifier_outside_resolved_closed_pool": 1,
        })
        self.assertEqual(result["rows"][0]["reference_completeness_classification"], "partial")
        self.assertEqual(result["rows"][1]["reference_completeness_classification"], "empty")

    def test_reference_status_keeps_missing_distinct_from_empty(self) -> None:
        self.assertEqual(
            rerun.reference_status(
                lookup_status="resolved",
                field_present=False,
                provider_reported=0,
                entries_returned=None,
                null_or_unusable=0,
                transport_complete=True,
            )[0],
            "missing",
        )
        self.assertEqual(
            rerun.reference_status(
                lookup_status="resolved",
                field_present=True,
                provider_reported=0,
                entries_returned=0,
                null_or_unusable=0,
                transport_complete=True,
            )[0],
            "empty",
        )

    def test_429_is_persistently_requeued_not_terminally_exhausted(self) -> None:
        action, delay = rerun.outcome_for_status(429, 999)
        self.assertEqual(action, "requeued_429")
        self.assertIsNone(delay)

    def test_s2_batch_reconciliation_is_not_order_dependent(self) -> None:
        dois = ["10.1000/a", "10.1000/b"]
        reversed_batch = [
            {"paperId": "paper-b", "externalIds": {"DOI": "10.1000/b"}},
            {"paperId": "paper-a", "externalIds": {"DOI": "10.1000/a"}},
        ]
        mapped = rerun.map_s2_batch_records(reversed_batch, [1, 2], dois)
        self.assertEqual(mapped[1][0], "resolved")
        self.assertEqual(mapped[1][1]["paperId"], "paper-a")
        self.assertEqual(mapped[2][0], "resolved")
        self.assertEqual(mapped[2][1]["paperId"], "paper-b")

    def test_s2_null_reference_page_is_unavailable_not_transport_failure(self) -> None:
        dois = ["10.1000/a"]
        derived = {
            "provider": "semantic-scholar",
            "rows": [
                {
                    "input_index": 1,
                    "doi": "10.1000/a",
                    "terminal_lookup_status": "resolved",
                    "reference_count_reported": 4,
                    "lookup_reason": None,
                    "reference_transport_complete": True,
                    "reference_data_state": "provider_returned_null_data",
                }
            ],
            "records": [
                {
                    "doi": "10.1000/a",
                    "provider": "Semantic Scholar",
                    "providerId": "paper-a",
                    "referenceFieldPresent": False,
                }
            ],
            "reference_entries": [],
        }
        result = rerun.derive_graph_and_ledgers(derived, dois)
        row = result["rows"][0]
        self.assertTrue(row["reference_transport_complete"])
        self.assertEqual(row["reference_completeness_classification"], "unavailable")
        self.assertEqual(row["reference_completeness_reason"], "s2_endpoint_returned_null_data")

    def test_crossref_redirect_target_is_same_host_and_works_only(self) -> None:
        url, descriptor = rerun.crossref_redirect_url("https://api.crossref.org/works/10.1000%2Fexample?x=1")
        self.assertEqual(url, "https://api.crossref.org/works/10.1000%2Fexample")
        self.assertEqual(descriptor, {"host": "api.crossref.org", "path": "/works/10.1000%2Fexample"})
        self.assertEqual(rerun.crossref_redirect_url("https://example.invalid/works/10.1000/x"), (None, None))
        self.assertEqual(rerun.crossref_redirect_url("https://api.crossref.org/prefixes/10.1000"), (None, None))

    def test_crossref_same_host_redirect_proves_alias_without_expanding_nodes(self) -> None:
        input_doi = "10.1000/legacy"
        canonical_doi = "10.1000/canonical"
        attempts = [
            {
                "retry_action": "requeued_redirect",
                "redirect_target": {"host": "api.crossref.org", "path": "/works/10.1000/canonical"},
            }
        ]
        success = {
            "path": "/works/10.1000/canonical",
            "sanitized_request": {"route_variant": "same_host_allowlisted_redirect"},
        }
        self.assertTrue(rerun.crossref_verified_redirect_alias(attempts, success, input_doi, canonical_doi))
        derived = {
            "provider": "crossref",
            "rows": [{"input_index": 1, "doi": input_doi, "terminal_lookup_status": "resolved", "reference_count_reported": 0, "lookup_reason": "crossref_verified_same_host_redirect_alias", "reference_transport_complete": True}],
            "records": [{"doi": input_doi, "provider": "Crossref", "providerId": canonical_doi, "providerIdAliases": [input_doi], "referenceFieldPresent": True, "providerMetadata": {"redirectAlias": {"proof": "same_host_allowlisted_redirect"}}}],
            "reference_entries": [],
        }
        result = rerun.derive_graph_and_ledgers(derived, [input_doi])
        self.assertEqual(result["nodes"][0]["id"], "doi:" + input_doi)
        self.assertEqual(result["identity_aliases"][0]["provider_id"], canonical_doi)

    def test_crossref_reference_to_verified_legacy_alias_is_internal(self) -> None:
        source_doi = "10.1000/source"
        legacy_doi = "10.1000/legacy"
        canonical_doi = "10.1000/canonical"
        derived = {
            "provider": "crossref",
            "rows": [
                {"input_index": 1, "doi": source_doi, "terminal_lookup_status": "resolved", "reference_count_reported": 1, "lookup_reason": None, "reference_transport_complete": True},
                {"input_index": 2, "doi": legacy_doi, "terminal_lookup_status": "resolved", "reference_count_reported": 0, "lookup_reason": "crossref_verified_same_host_redirect_alias", "reference_transport_complete": True},
            ],
            "records": [
                {"doi": source_doi, "provider": "Crossref", "providerId": source_doi, "providerIdAliases": [], "referenceFieldPresent": True},
                {"doi": legacy_doi, "provider": "Crossref", "providerId": canonical_doi, "providerIdAliases": [legacy_doi], "referenceFieldPresent": True, "providerMetadata": {"redirectAlias": {"proof": "same_host_allowlisted_redirect"}}},
            ],
            "reference_entries": [{"source_input_index": 1, "source_doi": source_doi, "entry_index": 0, "reference": {"DOI": legacy_doi}}],
        }
        result = rerun.derive_graph_and_ledgers(derived, [source_doi, legacy_doi])
        self.assertEqual(result["edges"], [{"provider": "crossref", "source": "doi:" + source_doi, "target": "doi:" + legacy_doi, "source_input_index": 1, "target_input_index": 2}])

    def test_crossref_reference_to_in_pool_not_found_target_is_internal(self) -> None:
        source_doi = "10.1000/source"
        target_doi = "10.1000/not-found"
        derived = {
            "provider": "crossref",
            "rows": [
                {"input_index": 1, "doi": source_doi, "terminal_lookup_status": "resolved", "reference_count_reported": 1, "lookup_reason": None, "reference_transport_complete": True},
                {"input_index": 2, "doi": target_doi, "terminal_lookup_status": "not_found", "reference_count_reported": None, "lookup_reason": "crossref_http_404", "reference_transport_complete": False},
            ],
            "records": [
                {"doi": source_doi, "provider": "Crossref", "providerId": source_doi, "providerIdAliases": [], "referenceFieldPresent": True},
            ],
            "reference_entries": [{"source_input_index": 1, "source_doi": source_doi, "entry_index": 0, "reference": {"DOI": target_doi}}],
        }
        result = rerun.derive_graph_and_ledgers(derived, [source_doi, target_doi])
        self.assertEqual(result["edges"], [{"provider": "crossref", "source": "doi:" + source_doi, "target": "doi:" + target_doi, "source_input_index": 1, "target_input_index": 2}])

    def test_s2_null_data_with_pagination_token_is_not_treated_as_complete(self) -> None:
        self.assertTrue(rerun.is_s2_null_data_page({"data": None, "next": 100}))

    def test_project_status_translation_is_explicit_and_fail_closed(self) -> None:
        self.assertEqual(rerun.project_lookup_status("authorization_blocked"), "blocked_authorization")
        self.assertEqual(rerun.project_lookup_status("terminal_failure"), "retry_exhausted")
        self.assertEqual(rerun.project_lookup_status("invalid_input"), "retry_exhausted")

    def test_guard_is_reset_between_provider_lanes(self) -> None:
        with TemporaryDirectory() as temporary:
            temporary_root = Path(temporary)
            rerun.install_guard("s2", temporary_root / "s2-events.jsonl", interval_seconds=1.2)
            import api_guard  # loaded by the runner's approved runtime path

            self.assertEqual(api_guard._active_runtime.events.path, temporary_root / "s2-events.jsonl")
            rerun.uninstall_guard()
            self.assertIsNone(api_guard._active_runtime)
            rerun.install_guard("crossref", temporary_root / "crossref-events.jsonl")
            self.assertEqual(api_guard._active_runtime.events.path, temporary_root / "crossref-events.jsonl")
            rerun.uninstall_guard()

    def test_node_replay_uses_project_induction_semantics(self) -> None:
        dois = ["10.1000/a", "10.1000/b"]
        rows = [
            {"input_index": 1, "doi": "10.1000/a", "terminal_lookup_status": "resolved", "reference_count_reported": 1, "lookup_reason": None},
            {"input_index": 2, "doi": "10.1000/b", "terminal_lookup_status": "resolved", "reference_count_reported": 0, "lookup_reason": None},
        ]
        records = [
            {
                "doi": "10.1000/a", "provider": "Semantic Scholar", "providerId": "paper-a", "providerIdAliases": [],
                "title": "A", "authors": [], "year": 2024, "referenceCounts": {"providerReported": 1},
                "referenceFieldPresent": True, "referenceIdentityKind": "provider-id",
                "outboundReferences": [{"paperId": "paper-b"}], "providerMetadata": {},
            },
            {
                "doi": "10.1000/b", "provider": "Semantic Scholar", "providerId": "paper-b", "providerIdAliases": [],
                "title": "B", "authors": [], "year": 2024, "referenceCounts": {"providerReported": 0},
                "referenceFieldPresent": True, "referenceIdentityKind": "provider-id",
                "outboundReferences": [], "providerMetadata": {},
            },
        ]
        derived = {"provider": "semantic-scholar", "rows": rows, "records": records, "reference_entries": []}
        result = rerun.derive_graph_and_ledgers(derived, dois)
        with TemporaryDirectory() as temporary:
            hashes = rerun.write_derived("semantic-scholar", derived, result, Path(temporary), dois)
            self.assertIn("induced-graph-js.json", hashes)
            graph = rerun.read_json(Path(temporary) / "induced-graph-js.json")
            self.assertEqual(graph["edges"], [{"source": "doi:10.1000/a", "target": "doi:10.1000/b"}])

    def test_openalex_list_parser_detects_truncation_and_preserves_duplicate_candidates(self) -> None:
        payload = {
            "meta": {"count": 3},
            "results": [
                {"id": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/a"},
                {"id": "https://openalex.org/W2", "doi": "10.1000/a"},
            ],
        }
        parsed = rerun.openalex_parse_list_payload(payload, [1, 2], ["10.1000/a", "10.1000/b"])
        self.assertTrue(parsed["truncated"])
        self.assertEqual(parsed["candidate_ids_by_input_index"], {1: ["W1", "W2"]})
        self.assertEqual(parsed["missing_positions"], [2])

    def test_openalex_target_only_alias_remains_an_internal_closed_set_edge(self) -> None:
        dois = ["10.1000/a", "10.1000/b"]
        derived = {
            "provider": "openalex",
            "rows": [
                {
                    "input_index": 1,
                    "doi": "10.1000/a",
                    "terminal_lookup_status": "resolved",
                    "lookup_reason": None,
                    "reference_count_reported": 1,
                    "reference_transport_complete": True,
                },
                {
                    "input_index": 2,
                    "doi": "10.1000/b",
                    "terminal_lookup_status": "resolved",
                    "lookup_reason": "openalex_exact_doi_identity_selected",
                    "reference_count_reported": 0,
                    "reference_transport_complete": True,
                },
            ],
            "records": [
                {
                    "doi": "10.1000/a",
                    "provider": "OpenAlex",
                    "providerId": "W1",
                    "providerIdAliases": [],
                    "referenceFieldPresent": True,
                },
                {
                    "doi": "10.1000/b",
                    "provider": "OpenAlex",
                    "providerId": "W2",
                    "providerIdAliases": ["W200"],
                    "referenceFieldPresent": True,
                },
            ],
            "reference_entries": [
                {
                    "source_input_index": 1,
                    "source_doi": "10.1000/a",
                    "entry_index": 0,
                    "reference": "https://openalex.org/W200",
                }
            ],
        }
        result = rerun.derive_graph_and_ledgers(derived, dois)
        self.assertEqual(
            result["edges"],
            [{"provider": "openalex", "source": "doi:10.1000/a", "target": "doi:10.1000/b", "source_input_index": 1, "target_input_index": 2}],
        )

    def test_openalex_project_replay_normalizes_work_url_references(self) -> None:
        dois = ["10.1000/a", "10.1000/b"]
        derived = {
            "provider": "openalex",
            "rows": [
                {"input_index": 1, "doi": dois[0], "terminal_lookup_status": "resolved", "lookup_reason": None, "reference_count_reported": 1, "reference_transport_complete": True},
                {"input_index": 2, "doi": dois[1], "terminal_lookup_status": "resolved", "lookup_reason": None, "reference_count_reported": 0, "reference_transport_complete": True},
            ],
            "records": [
                {"doi": dois[0], "provider": "OpenAlex", "providerId": "W1", "providerIdAliases": [], "referenceFieldPresent": True, "outboundReferences": ["https://openalex.org/W2"]},
                {"doi": dois[1], "provider": "OpenAlex", "providerId": "W2", "providerIdAliases": [], "referenceFieldPresent": True, "outboundReferences": []},
            ],
            "reference_entries": [{"source_input_index": 1, "source_doi": dois[0], "entry_index": 0, "reference": "https://openalex.org/W2"}],
        }
        result = rerun.derive_graph_and_ledgers(derived, dois)
        with TemporaryDirectory() as temporary:
            rerun.write_derived("openalex", derived, result, Path(temporary), dois)
            graph = rerun.read_json(Path(temporary) / "induced-graph-js.json")
            self.assertEqual(graph["edges"], [{"source": "doi:10.1000/a", "target": "doi:10.1000/b"}])

    def test_openalex_overlap_incident_is_recoverably_relocated_with_original_receipts(self) -> None:
        with TemporaryDirectory() as temporary:
            original_root = rerun.EVIDENCE_ROOT
            rerun.EVIDENCE_ROOT = Path(temporary) / "evidence"
            try:
                source = rerun.EVIDENCE_ROOT / "openalex"
                request = rerun.gzip_write(source / "raw" / "requests" / "openalex-work-batch-0001" / "attempt-0001.json.gz", b'{"dois":["10.1000/a"]}')
                response = rerun.gzip_write(source / "raw" / "responses" / "openalex-work-batch-0001" / "attempt-0001.body.gz", b'{"meta":{"count":1},"results":[]}')
                request_descriptor = rerun.request_file_dict(request)
                response_descriptor = rerun.response_file_dict(response)
                receipts = [
                    {
                        "receipt_id": "openalex-work-batch-0001:attempt-0001",
                        "logical_request_id": "openalex-work-batch-0001",
                        "raw_request_payload": request_descriptor,
                        "response_body": None,
                    },
                    {
                        "receipt_id": "openalex-work-batch-0001:attempt-0001",
                        "logical_request_id": "openalex-work-batch-0001",
                        "raw_request_payload": request_descriptor,
                        "response_body": response_descriptor,
                    },
                ]
                rerun.write_jsonl(source / "request-attempt-receipts.jsonl", receipts)
                rerun.write_json(source / "checkpoint-state.json", {"provider": "openalex"})
                rerun.archive_openalex_overlap_incident()
                incident = rerun.EVIDENCE_ROOT / rerun.OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT
                self.assertFalse(source.exists())
                self.assertTrue((incident / "request-attempt-receipts.jsonl").is_file())
                manifest = rerun.read_json(incident / "incident-manifest.json")
                self.assertEqual(manifest["receipt_count"], 2)
                self.assertEqual(manifest["duplicate_receipt_ids"], {"openalex-work-batch-0001:attempt-0001": 2})
                self.assertTrue((incident / "raw" / "responses" / "openalex-work-batch-0001" / "attempt-0001.body.gz").is_file())
            finally:
                rerun.EVIDENCE_ROOT = original_root


if __name__ == "__main__":
    unittest.main()
