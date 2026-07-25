#!/usr/bin/env python3
"""Network-free integrity/readback audit for full-provider-rerun evidence."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote


REPO_ROOT = Path(__file__).resolve().parents[1]
INPUT_PATH = REPO_ROOT / "data" / "induced-citation-network" / "input" / "doi_set.txt"
EXPECTED_SHA256 = "d5f79be44575a7f32bf25b0f58dededbcfd489388e7e3ed69fd3096e99d70954"
EXPECTED_COUNT = 804
PROVIDERS = ("semantic-scholar", "crossref", "openalex")
SELF_REFERENTIAL_INTEGRITY_FILES = {"file-inventory.jsonl", "root-checksums.sha256"}


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not text.strip():
            continue
        value = json.loads(text)
        if not isinstance(value, dict):
            raise ValueError(f"non-object JSONL row {number} in {path}")
        rows.append(value)
    return rows


def canonical_input_dois() -> tuple[bytes, list[str]]:
    raw = INPUT_PATH.read_bytes()
    # The frozen DOI-only input is intentionally simple: preserve every
    # nonblank source row in order, while matching the runner's case-insensitive
    # DOI identity comparison.
    return raw, [line.strip().lower() for line in raw.decode("utf-8").splitlines() if line.strip()]


def directory_hashes(path: Path) -> dict[str, str]:
    return {
        item.relative_to(path).as_posix(): digest(item.read_bytes())
        for item in sorted(path.rglob("*"))
        if item.is_file() and not item.name.endswith(".tmp")
    }


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def add(checks: list[dict[str, Any]], name: str, passed: bool, detail: str) -> None:
    checks.append({"name": name, "passed": passed, "detail": detail})


def verify_file(info: dict[str, Any] | None, root: Path, checks: list[dict[str, Any]], label: str) -> str | None:
    if not isinstance(info, dict):
        add(checks, label, False, "missing artifact descriptor")
        return None
    value = info.get("artifact_path")
    if not isinstance(value, str):
        add(checks, label, False, "missing artifact path")
        return None
    path = root / value
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        add(checks, label, False, f"artifact path escapes root: {value}")
        return value
    if not path.is_file():
        add(checks, label, False, f"missing {value}")
        return value
    stored = path.read_bytes()
    stored_ok = digest(stored) == info.get("stored_file_sha256") and len(stored) == info.get("stored_file_byte_count")
    try:
        body = gzip.decompress(stored)
        body_ok = digest(body) == info.get("uncompressed_body_sha256") and len(body) == info.get("uncompressed_body_byte_count")
    except OSError:
        body_ok = False
    add(checks, label, stored_ok and body_ok, value)
    return value


def audit_receipts(root: Path, provider: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    provider_root = root / provider
    receipt_path = provider_root / "request-attempt-receipts.jsonl"
    receipts = read_jsonl(receipt_path)
    response_paths: set[str] = set()
    request_paths: set[str] = set()
    request_body_paths: set[str] = set()
    no_secret = True
    canonical_paths_ok = True
    expected_host = {
        "semantic-scholar": "api.semanticscholar.org",
        "crossref": "api.crossref.org",
        "openalex": "api.openalex.org",
    }[provider]
    for receipt in receipts:
        response = receipt.get("response_body")
        if receipt.get("http_status") is not None:
            add(
                checks,
                f"{provider}:http-response-body:{receipt.get('receipt_id')}",
                isinstance(response, dict),
                "every HTTP response, including empty/429/error bodies, has a raw artifact descriptor",
            )
        if response is not None:
            response_path = verify_file(response, root, checks, f"{provider}:response:{receipt.get('receipt_id')}")
            if response_path:
                response_paths.add(response_path)
        request_path = verify_file(receipt.get("raw_request_payload"), root, checks, f"{provider}:request:{receipt.get('receipt_id')}")
        if request_path:
            request_paths.add(request_path)
        request_body = receipt.get("raw_request_body")
        if request_body is not None:
            request_body_path = verify_file(request_body, root, checks, f"{provider}:request-body:{receipt.get('receipt_id')}")
            if request_body_path:
                request_body_paths.add(request_body_path)
        logical_id = receipt.get("logical_request_id")
        attempt = receipt.get("attempt")
        if isinstance(logical_id, str) and isinstance(attempt, int):
            expected_request = f"{provider}/raw/requests/{logical_id}/attempt-{attempt:04d}.json.gz"
            canonical_paths_ok = canonical_paths_ok and request_path == expected_request
            if response is not None:
                expected_response = f"{provider}/raw/responses/{logical_id}/attempt-{attempt:04d}.body.gz"
                canonical_paths_ok = canonical_paths_ok and response_path == expected_response
            if request_body is not None:
                expected_body = f"{provider}/raw/request-bodies/{logical_id}/attempt-{attempt:04d}.body.gz"
                canonical_paths_ok = canonical_paths_ok and request_body_path == expected_body
            request = receipt.get("sanitized_request") if isinstance(receipt.get("sanitized_request"), dict) else {}
            route_variant = request.get("route_variant")
            if provider == "crossref" and route_variant == "same_host_allowlisted_redirect":
                canonical_paths_ok = canonical_paths_ok and receipt.get("host") == "api.crossref.org" and str(receipt.get("path", "")).startswith("/works/")
            elif provider == "crossref":
                encoded = request.get("encoded_doi_path_segment")
                canonical_paths_ok = canonical_paths_ok and receipt.get("path") == f"/works/{encoded}"
            elif provider == "openalex":
                kind = receipt.get("logical_request_kind")
                if kind in {"batch_works", "split_work_batch"}:
                    positions = request.get("input_positions")
                    requested_dois = request.get("dois")
                    request_length = request.get("final_request_url_length")
                    canonical_paths_ok = canonical_paths_ok and (
                        receipt.get("path") == "/works"
                        and request.get("route_variant") == "batch_doi_or_filter"
                        and isinstance(positions, list)
                        and isinstance(requested_dois, list)
                        and 1 <= len(positions) <= 100
                        and len(positions) == len(requested_dois)
                        and isinstance(request_length, int)
                        and request_length <= 7500
                        and request.get("field_names")
                        == [
                            "id",
                            "doi",
                            "title",
                            "publication_year",
                            "authorships",
                            "primary_location",
                            "type",
                            "publication_date",
                            "referenced_works",
                            "referenced_works_count",
                        ]
                    )
                elif kind == "exact_doi_identity":
                    doi = request.get("doi")
                    expected_path = "/works/" + quote("https://doi.org/" + doi, safe="") if isinstance(doi, str) else None
                    canonical_paths_ok = canonical_paths_ok and (
                        receipt.get("path") == expected_path
                        and request.get("route_variant") == "exact_doi_identity"
                        and request.get("encoded_doi_path_segment") == str(expected_path).rsplit("/", 1)[-1]
                    )
                else:
                    canonical_paths_ok = False
                if response is not None:
                    canonical_paths_ok = canonical_paths_ok and response.get("capture_mode") == "requests response.content with Accept-Encoding: identity"
        else:
            canonical_paths_ok = False
        redirect = receipt.get("redirect_target")
        if redirect is not None:
            redirect_ok = isinstance(redirect, dict) and redirect.get("host") == "api.crossref.org" and str(redirect.get("path", "")).startswith("/works/")
            add(checks, f"{provider}:redirect-target:{receipt.get('receipt_id')}", redirect_ok, "same-host /works redirect only")
        receipt_text = json.dumps(receipt, ensure_ascii=False).lower()
        no_secret = no_secret and all(marker not in receipt_text for marker in ("x-api-key", "authorization", "crossref-plus-api-token"))
        if receipt.get("host") != expected_host:
            add(checks, f"{provider}:receipt-host:{receipt.get('receipt_id')}", False, str(receipt.get("host")))
    add(checks, f"{provider}:receipt-secret-redaction", no_secret, "no auth-header literal in receipts")
    add(checks, f"{provider}:receipt-canonical-artifact-paths", canonical_paths_ok, "logical request and attempt determine every raw path")
    all_raw_responses = {rel(root, path) for path in (provider_root / "raw" / "responses").rglob("*.gz")} if (provider_root / "raw" / "responses").exists() else set()
    all_raw_requests = {rel(root, path) for path in (provider_root / "raw" / "requests").rglob("*.gz")} if (provider_root / "raw" / "requests").exists() else set()
    all_raw_request_bodies = {rel(root, path) for path in (provider_root / "raw" / "request-bodies").rglob("*.gz")} if (provider_root / "raw" / "request-bodies").exists() else set()
    add(checks, f"{provider}:all-response-raw-reachable", all_raw_responses == response_paths, f"raw={len(all_raw_responses)} receipts={len(response_paths)}")
    add(checks, f"{provider}:all-request-raw-reachable", all_raw_requests == request_paths, f"raw={len(all_raw_requests)} receipts={len(request_paths)}")
    add(checks, f"{provider}:all-request-body-raw-reachable", all_raw_request_bodies == request_body_paths, f"raw={len(all_raw_request_bodies)} receipts={len(request_body_paths)}")
    add(checks, f"{provider}:no-response-artifact-aliasing", len(response_paths) == sum(1 for receipt in receipts if receipt.get("response_body") is not None), f"unique={len(response_paths)}")
    add(checks, f"{provider}:no-request-artifact-aliasing", len(request_paths) == len(receipts), f"unique={len(request_paths)}")
    add(checks, f"{provider}:no-request-body-artifact-aliasing", len(request_body_paths) == sum(1 for receipt in receipts if receipt.get("raw_request_body") is not None), f"unique={len(request_body_paths)}")
    guard_path = provider_root / "guard-events.jsonl"
    guard_rows = read_jsonl(guard_path)
    sent_or_error = [row for row in guard_rows if row.get("action") in {"sent", "error"}]
    # api_guard has no internal retries in this harness, so each captured
    # transport attempt must produce exactly one sent/error telemetry event.
    add(checks, f"{provider}:guard-attempt-count", len(sent_or_error) == len(receipts), f"guard={len(sent_or_error)} receipts={len(receipts)}")
    if len(sent_or_error) == len(receipts):
        telemetry_statuses = [row.get("status") for row in sent_or_error]
        receipt_statuses = [row.get("http_status") for row in receipts]
        add(checks, f"{provider}:guard-status-order", telemetry_statuses == receipt_statuses, "guard sent/error status sequence")
    return {
        "receipt_count": len(receipts),
        "response_count": len(response_paths),
        "response_uncompressed_bytes": sum(
            int((receipt.get("response_body") or {}).get("uncompressed_body_byte_count") or 0) for receipt in receipts
        ),
        "status_counts": dict(sorted(Counter(str(row.get("http_status")) for row in receipts).items())),
    }


def audit_openalex_overlap_incident(root: Path, checks: list[dict[str, Any]]) -> None:
    """Verify retained non-canonical attempts from the controller overlap incident.

    This incident is intentionally separate from the clean final OpenAlex lane.
    Its raw receipts retain their original ``openalex/`` artifact locators, so
    the incident manifest supplies an explicit relocation rule for offline
    verification without mutating historical receipt bytes.
    """
    incident_relative = ".capture-incidents/openalex-concurrent-process-overlap"
    incident_root = root / incident_relative
    manifest_path = incident_root / "incident-manifest.json"
    if not manifest_path.is_file():
        return
    manifest = read_json(manifest_path)
    receipt_file = manifest.get("receipt_file") if isinstance(manifest, dict) else {}
    receipt_path = incident_root / "request-attempt-receipts.jsonl"
    retained_files = manifest.get("retained_files") if isinstance(manifest, dict) else []
    expected_retained = {
        item.get("relocated_path"): item
        for item in retained_files
        if isinstance(item, dict) and isinstance(item.get("relocated_path"), str)
    }
    actual_retained = {
        f"{incident_relative}/{path.relative_to(incident_root).as_posix()}": path
        for path in incident_root.rglob("*")
        if path.is_file() and path.name != "incident-manifest.json" and not path.name.endswith(".tmp")
    }
    retained_integrity = set(expected_retained) == set(actual_retained)
    if retained_integrity:
        retained_integrity = all(
            digest(path.read_bytes()) == item.get("sha256") and len(path.read_bytes()) == item.get("byte_count")
            for located_path, path in actual_retained.items()
            for item in [expected_retained[located_path]]
        )
    add(
        checks,
        "openalex-incident:retained-file-hashes",
        retained_integrity,
        f"manifest={len(expected_retained)} actual={len(actual_retained)}",
    )
    receipt_file_ok = (
        receipt_path.is_file()
        and isinstance(receipt_file, dict)
        and digest(receipt_path.read_bytes()) == receipt_file.get("sha256")
        and len(receipt_path.read_bytes()) == receipt_file.get("byte_count")
    )
    add(checks, "openalex-incident:original-receipt-file-retained", receipt_file_ok, "original receipt bytes are unchanged after relocation")
    if not receipt_file_ok:
        return
    receipts = read_jsonl(receipt_path)
    descriptor_relocations = manifest.get("descriptor_relocations") if isinstance(manifest, dict) else []
    relocation_by_original = {
        item.get("original_artifact_path"): item
        for item in descriptor_relocations
        if isinstance(item, dict) and isinstance(item.get("original_artifact_path"), str)
    }
    referenced_requests: set[str] = set()
    referenced_responses: set[str] = set()
    descriptors_ok = True
    for receipt in receipts:
        for descriptor_name, expected_set in (("raw_request_payload", referenced_requests), ("response_body", referenced_responses)):
            descriptor = receipt.get(descriptor_name)
            if descriptor is None:
                continue
            original_path = descriptor.get("artifact_path") if isinstance(descriptor, dict) else None
            relocation = relocation_by_original.get(original_path)
            if not isinstance(descriptor, dict) or not isinstance(relocation, dict) or relocation.get("descriptor") != descriptor:
                descriptors_ok = False
                continue
            relocated_path = relocation.get("relocated_artifact_path")
            if not isinstance(relocated_path, str):
                descriptors_ok = False
                continue
            effective_descriptor = {**descriptor, "artifact_path": relocated_path}
            verify_file(effective_descriptor, root, checks, f"openalex-incident:{descriptor_name}:{receipt.get('receipt_id')}")
            expected_set.add(relocated_path)
    add(checks, "openalex-incident:descriptor-relocation-map", descriptors_ok, f"receipts={len(receipts)}")
    raw_requests = {
        f"{incident_relative}/{path.relative_to(incident_root).as_posix()}"
        for path in (incident_root / "raw" / "requests").rglob("*.gz")
    }
    raw_responses = {
        f"{incident_relative}/{path.relative_to(incident_root).as_posix()}"
        for path in (incident_root / "raw" / "responses").rglob("*.gz")
    }
    add(checks, "openalex-incident:all-request-raw-reachable", raw_requests == referenced_requests, f"raw={len(raw_requests)} receipts={len(referenced_requests)}")
    add(checks, "openalex-incident:all-response-raw-reachable", raw_responses == referenced_responses, f"raw={len(raw_responses)} receipts={len(referenced_responses)}")
    duplicate_ids = {
        receipt_id: count
        for receipt_id, count in Counter(str(receipt.get("receipt_id")) for receipt in receipts).items()
        if count > 1
    }
    add(
        checks,
        "openalex-incident:duplicate-receipts-explicit",
        duplicate_ids == manifest.get("duplicate_receipt_ids"),
        f"duplicates={len(duplicate_ids)}",
    )
    add(
        checks,
        "openalex-incident:excluded-from-canonical-graph",
        manifest.get("canonical_final_provider_root") == "openalex/"
        and manifest.get("provider") == "openalex"
        and isinstance(manifest.get("resolution"), str),
        "the final normalized graph is reconstructed only from the fresh canonical openalex/ lane",
    )


def membership(path: Path) -> list[tuple[int, str]]:
    value = read_json(path)
    if not isinstance(value, list):
        raise ValueError(f"category is not a list: {path}")
    return [(int(item["input_index"]), str(item["doi"])) for item in value if isinstance(item, dict) and "input_index" in item and "doi" in item]


def project_lookup_status(runner_status: str) -> str:
    return {
        "resolved": "resolved",
        "not_found": "not_found",
        "identity_collision": "identity_collision",
        "authorization_blocked": "blocked_authorization",
        "retry_exhausted": "retry_exhausted",
        "terminal_failure": "retry_exhausted",
        "invalid_input": "retry_exhausted",
    }.get(runner_status, "retry_exhausted")


def audit_derived(root: Path, provider: str, input_dois: list[str], checks: list[dict[str, Any]]) -> dict[str, Any]:
    normalized = root / provider / "normalized"
    rows = read_jsonl(normalized / "per-doi-status.jsonl")
    expected_members = [(index, doi) for index, doi in enumerate(input_dois, start=1)]
    actual_members = [(row.get("input_index"), row.get("doi")) for row in rows]
    add(checks, f"{provider}:exactly-one-final-row", actual_members == expected_members, f"rows={len(rows)}")
    lookup_statuses = {"resolved", "not_found", "retry_exhausted", "identity_collision", "authorization_blocked", "terminal_failure", "invalid_input"}
    reference_statuses = {"available", "empty", "partial", "missing", "unavailable"}
    add(checks, f"{provider}:lookup-statuses-known", all(row.get("terminal_lookup_status") in lookup_statuses for row in rows), "known terminal statuses")
    add(checks, f"{provider}:reference-statuses-known", all(row.get("reference_completeness_classification") in reference_statuses for row in rows), "known reference statuses")
    add(
        checks,
        f"{provider}:reference-transport-explicit",
        all(isinstance(row.get("reference_transport_complete"), bool) for row in rows),
        "every final DOI row records transport completion separately from reference completeness",
    )
    category_root = normalized / "categories"
    lookup_category_members: list[tuple[int, str]] = []
    for status in lookup_statuses:
        expected = [(int(row["input_index"]), str(row["doi"])) for row in rows if row.get("terminal_lookup_status") == status]
        actual = membership(category_root / f"lookup-{status}.json")
        add(checks, f"{provider}:category:lookup-{status}", expected == actual, f"expected={len(expected)} actual={len(actual)}")
        lookup_category_members.extend(actual)
    add(
        checks,
        f"{provider}:lookup-category-union-disjoint",
        len(lookup_category_members) == EXPECTED_COUNT
        and len(set(lookup_category_members)) == EXPECTED_COUNT
        and set(lookup_category_members) == set(expected_members),
        f"members={len(lookup_category_members)} unique={len(set(lookup_category_members))}",
    )
    reference_category_members: list[tuple[int, str]] = []
    for status in reference_statuses:
        expected = [(int(row["input_index"]), str(row["doi"])) for row in rows if row.get("reference_completeness_classification") == status]
        actual = membership(category_root / f"references-{status}.json")
        add(checks, f"{provider}:category:references-{status}", expected == actual, f"expected={len(expected)} actual={len(actual)}")
        reference_category_members.extend(actual)
    add(
        checks,
        f"{provider}:reference-category-union-disjoint",
        len(reference_category_members) == EXPECTED_COUNT
        and len(set(reference_category_members)) == EXPECTED_COUNT
        and set(reference_category_members) == set(expected_members),
        f"members={len(reference_category_members)} unique={len(set(reference_category_members))}",
    )
    expected_requeued = [(int(row["input_index"]), str(row["doi"])) for row in rows if row.get("had_requeue")]
    add(
        checks,
        f"{provider}:category:had-requeue",
        membership(category_root / "had-requeue.json") == expected_requeued,
        f"expected={len(expected_requeued)}",
    )
    expected_with_reference = [
        (int(row["input_index"]), str(row["doi"]))
        for row in rows
        if row.get("reference_completeness_classification") in {"available", "empty", "partial"}
    ]
    add(
        checks,
        f"{provider}:category:records-with-reference-field",
        membership(category_root / "records-with-reference-field.json") == expected_with_reference,
        f"expected={len(expected_with_reference)}",
    )
    expected_without_reference = [
        (int(row["input_index"]), str(row["doi"]))
        for row in rows
        if row.get("reference_completeness_classification") == "missing"
    ]
    add(
        checks,
        f"{provider}:category:records-without-reference-field",
        membership(category_root / "records-without-reference-field.json") == expected_without_reference,
        f"expected={len(expected_without_reference)}",
    )
    nodes = read_jsonl(normalized / "nodes.jsonl")
    edges = read_jsonl(normalized / "edges.jsonl")
    identity_ledger = read_jsonl(normalized / "identity-resolution-ledger.jsonl")
    add(
        checks,
        f"{provider}:identity-ledger-input-parity",
        [(row.get("input_index"), row.get("doi")) for row in identity_ledger] == expected_members,
        f"identity_rows={len(identity_ledger)}",
    )
    identity_aliases = read_jsonl(normalized / "identity-aliases.jsonl")
    add(
        checks,
        f"{provider}:identity-aliases-closed",
        all(
            alias.get("input_index") in range(1, EXPECTED_COUNT + 1)
            and alias.get("doi") == input_dois[int(alias.get("input_index")) - 1]
            and isinstance(alias.get("provider_id_aliases"), list)
            for alias in identity_aliases
        ),
        f"aliases={len(identity_aliases)}",
    )
    expected_ids = ["doi:" + doi for doi in input_dois]
    node_ids = [node.get("id") for node in nodes]
    add(checks, f"{provider}:closed-node-order", node_ids == expected_ids, f"nodes={len(nodes)}")
    node_set = set(node_ids)
    node_input_orders = {
        node.get("id"): node.get("input_order")
        for node in nodes
        if isinstance(node.get("id"), str)
    }
    edges_closed = all(edge.get("source") in node_set and edge.get("target") in node_set and edge.get("source") != edge.get("target") for edge in edges)
    add(checks, f"{provider}:closed-edges", edges_closed, f"edges={len(edges)}")
    expected_edges = []
    for node in nodes:
        source = node.get("id")
        input_index = node.get("input_order")
        for target in node.get("references") if isinstance(node.get("references"), list) else []:
            if isinstance(source, str) and isinstance(target, str) and isinstance(input_index, int) and target in node_set:
                target_index = node_input_orders.get(target)
                expected_edges.append(
                    {
                        "provider": provider,
                        "source": source,
                        "target": target,
                        "source_input_index": input_index,
                        "target_input_index": target_index,
                    }
                )
    expected_edges.sort(key=lambda item: (item["source_input_index"], item["target_input_index"]))
    add(checks, f"{provider}:node-reference-edge-parity", edges == expected_edges, f"edges={len(edges)}")
    project_graph = read_json(normalized / "induced-graph-js.json")
    project_nodes = project_graph.get("nodes") if isinstance(project_graph, dict) else None
    graph_statuses = [node.get("lookupStatus") for node in project_nodes] if isinstance(project_nodes, list) else []
    expected_project_statuses = [project_lookup_status(str(row.get("terminal_lookup_status"))) for row in rows]
    add(checks, f"{provider}:project-graph-status-parity", graph_statuses == expected_project_statuses, f"nodes={len(graph_statuses)}")
    project_edges = project_graph.get("edges") if isinstance(project_graph, dict) else None
    expected_project_edges = [{"source": edge["source"], "target": edge["target"]} for edge in edges]
    add(
        checks,
        f"{provider}:project-graph-edge-parity",
        isinstance(project_edges, list) and project_edges == expected_project_edges,
        f"normalized={len(expected_project_edges)} project={len(project_edges) if isinstance(project_edges, list) else 'invalid'}",
    )
    drop_rows = read_jsonl(normalized / "dropped-references.jsonl")
    reference_entries = read_jsonl(normalized / "reference-entries.jsonl")
    usable_identifiers = read_jsonl(normalized / "usable-target-identifiers.jsonl")
    ledger_key = lambda row: (
        row.get("source_input_index"),
        row.get("raw_response_receipt_id"),
        row.get("page_offset"),
        row.get("entry_index"),
    )
    expected_reference_keys = Counter(ledger_key(row) for row in reference_entries)
    # A usable identifier is always retained, even when its final disposition
    # is external, duplicate, or self-loop.  Those latter drops are therefore
    # an additional classification of the same source entry, not a second
    # source entry.  Only an unusable identifier substitutes for a usable row.
    missing_identifier_drops = [
        row for row in drop_rows if row.get("drop_reason") == "missing_or_unusable_target_identifier"
    ]
    accounted_reference_keys = Counter(ledger_key(row) for row in [*usable_identifiers, *missing_identifier_drops])
    add(
        checks,
        f"{provider}:reference-entry-ledger-accounting",
        expected_reference_keys == accounted_reference_keys,
        f"entries={len(reference_entries)} usable={len(usable_identifiers)} unusable_drops={len(missing_identifier_drops)}",
    )
    usable_keys = {ledger_key(row) for row in usable_identifiers}
    supplemental_drops_have_usable_target = all(
        row.get("drop_reason") == "missing_or_unusable_target_identifier" or ledger_key(row) in usable_keys
        for row in drop_rows
    )
    add(
        checks,
        f"{provider}:supplemental-drops-have-usable-target",
        supplemental_drops_have_usable_target,
        "external, duplicate, and self-loop drops are attached to a retained usable identifier",
    )
    drop_counts = Counter(row.get("drop_reason") for row in drop_rows)
    expected_drops = Counter()
    for node in nodes:
        counts = node.get("reference_counts") or {}
        expected_drops["target_identifier_outside_resolved_closed_pool"] += int(counts.get("externalDropped") or 0)
        expected_drops["missing_or_unusable_target_identifier"] += int(counts.get("nullOrUnusableDropped") or 0)
        expected_drops["duplicate_internal_target"] += int(counts.get("duplicateDropped") or 0)
        expected_drops["self_loop"] += int(counts.get("selfLoopDropped") or 0)
    add(checks, f"{provider}:drop-ledger-reconciles", drop_counts == expected_drops, f"drops={len(drop_rows)}")
    if provider == "crossref":
        add(
            checks,
            "crossref:category:references-with-doi",
            read_json(category_root / "references-with-doi.json") == usable_identifiers,
            f"expected={len(usable_identifiers)}",
        )
        expected_without_doi = [
            row for row in drop_rows if row.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
        add(
            checks,
            "crossref:category:references-without-doi-or-unstructured",
            read_json(category_root / "references-without-doi-or-unstructured.json") == expected_without_doi,
            f"expected={len(expected_without_doi)}",
        )
    if provider == "openalex":
        add(
            checks,
            "openalex:category:references-with-work-id",
            read_json(category_root / "references-with-work-id.json") == usable_identifiers,
            f"expected={len(usable_identifiers)}",
        )
        expected_without_work_id = [
            row for row in drop_rows if row.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
        add(
            checks,
            "openalex:category:references-without-work-id",
            read_json(category_root / "references-without-work-id.json") == expected_without_work_id,
            f"expected={len(expected_without_work_id)}",
        )
        openalex_identity_ok = all(
            row.get("terminal_lookup_status") != "resolved"
            or (isinstance(row.get("openalex_id"), str) and row["openalex_id"].startswith("W"))
            for row in rows
        )
        add(
            checks,
            "openalex:resolved-work-identities",
            openalex_identity_ok,
            "each resolved DOI retains a normalized OpenAlex Work identifier",
        )
    comparison = read_json(root / provider / "replay-comparison.json")
    normalized_hashes = directory_hashes(normalized)
    replay_hashes = directory_hashes(root / provider / "replay")
    add(
        checks,
        f"{provider}:offline-replay",
        comparison.get("network_calls") == 0
        and comparison.get("byte_for_byte_match") is True
        and normalized_hashes == replay_hashes,
        "recorded and independently rehashed replay output matches normalized output",
    )
    summary = read_json(normalized / "summary.json")
    add(
        checks,
        f"{provider}:normalized-summary-reconciles",
        summary.get("input_rows") == EXPECTED_COUNT
        and summary.get("nodes") == len(nodes)
        and summary.get("internal_edges") == len(edges)
        and summary.get("lookup_status_counts") == dict(sorted(Counter(row.get("terminal_lookup_status") for row in rows).items()))
        and summary.get("reference_status_counts") == dict(sorted(Counter(row.get("reference_completeness_classification") for row in rows).items())),
        "normalized summary equals per-DOI rows and graph files",
    )
    provider_manifest = read_json(root / provider / "run-manifest.json")
    manifest_transport = provider_manifest.get("transport") if isinstance(provider_manifest, dict) else {}
    provider_receipts = read_jsonl(root / provider / "request-attempt-receipts.jsonl")
    manifest_status_counts = dict(sorted(Counter(str(receipt.get("http_status")) for receipt in provider_receipts).items()))
    manifest_raw_bytes = sum(
        int((receipt.get("response_body") or {}).get("uncompressed_body_byte_count") or 0)
        for receipt in provider_receipts
    )
    add(
        checks,
        f"{provider}:run-manifest-transport-reconciles",
        manifest_transport.get("attempt_receipt_count") == len(provider_receipts)
        and manifest_transport.get("http_status_counts") == manifest_status_counts
        and manifest_transport.get("raw_response_file_count") == sum(1 for receipt in provider_receipts if isinstance(receipt.get("response_body"), dict))
        and manifest_transport.get("raw_response_uncompressed_byte_count") == manifest_raw_bytes,
        "provider manifest transport totals equal receipts",
    )
    if provider == "semantic-scholar":
        reference_receipts = [
            receipt
            for receipt in provider_receipts
            if receipt.get("logical_request_kind") == "outbound_references_page"
        ]
        attempts_by_input: dict[int, list[dict[str, Any]]] = {}
        for receipt in reference_receipts:
            request = receipt.get("sanitized_request")
            if isinstance(request, dict) and isinstance(request.get("input_index"), int):
                attempts_by_input.setdefault(request["input_index"], []).append(receipt)
        pagination_ok = True
        for row in rows:
            input_index = int(row["input_index"])
            attempts = attempts_by_input.get(input_index, [])
            logicals = {receipt.get("logical_request_id") for receipt in attempts if isinstance(receipt.get("logical_request_id"), str)}
            completed = 0
            for logical in logicals:
                matching = [receipt for receipt in attempts if receipt.get("logical_request_id") == logical]
                if any(isinstance(receipt.get("http_status"), int) and 200 <= receipt["http_status"] < 300 for receipt in matching):
                    completed += 1
            if row.get("reference_pages_attempted") != len(attempts) or row.get("reference_pages_completed") != completed:
                pagination_ok = False
            if row.get("terminal_lookup_status") == "resolved" and row.get("reference_transport_complete") is True and completed == 0:
                pagination_ok = False
        add(checks, "semantic-scholar:pagination-attempts-and-pages-reconcile", pagination_ok, f"reference_attempts={len(reference_receipts)}")
    return {
        "final_rows": len(rows),
        "nodes": len(nodes),
        "edges": len(edges),
        "lookup_status_counts": dict(sorted(Counter(row.get("terminal_lookup_status") for row in rows).items())),
        "reference_status_counts": dict(sorted(Counter(row.get("reference_completeness_classification") for row in rows).items())),
    }


def audit_inventory(root: Path, checks: list[dict[str, Any]]) -> None:
    inventory_path = root / "file-inventory.jsonl"
    checksum_path = root / "root-checksums.sha256"
    inventory = read_jsonl(inventory_path)
    inventory_by_path = {row.get("path"): row for row in inventory}
    actual_paths = {
        rel(root, path)
        for path in root.rglob("*")
        if path.is_file() and rel(root, path) not in SELF_REFERENTIAL_INTEGRITY_FILES and not path.name.endswith(".tmp")
    }
    add(checks, "inventory:covers-content-artifacts", set(inventory_by_path) == actual_paths, f"inventory={len(inventory_by_path)} actual={len(actual_paths)}")
    metadata_ok = True
    for path_text, row in inventory_by_path.items():
        path = root / str(path_text)
        if not path.is_file() or digest(path.read_bytes()) != row.get("sha256") or len(path.read_bytes()) != row.get("byte_count"):
            metadata_ok = False
            break
    add(checks, "inventory:hashes-and-byte-counts", metadata_ok, f"rows={len(inventory)}")
    checksum_entries: dict[str, str] = {}
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        digest_text, path_text = line.split("  ", 1)
        checksum_entries[path_text] = digest_text
    checksum_expected = actual_paths | {"file-inventory.jsonl"}
    add(checks, "checksums:coverage", set(checksum_entries) == checksum_expected, f"checksums={len(checksum_entries)} expected={len(checksum_expected)}")
    checksum_ok = all((root / path_text).is_file() and digest((root / path_text).read_bytes()) == value for path_text, value in checksum_entries.items())
    add(checks, "checksums:valid", checksum_ok, f"entries={len(checksum_entries)}")


def independently_recomputed_provider_gate(root: Path, provider: str) -> tuple[bool, dict[str, Any]]:
    rows = read_jsonl(root / provider / "normalized" / "per-doi-status.jsonl")
    comparison = read_json(root / provider / "replay-comparison.json")
    lookup_counts = Counter(str(row.get("terminal_lookup_status")) for row in rows)
    lookup_failures = sum(
        lookup_counts.get(status, 0)
        for status in ("retry_exhausted", "identity_collision", "authorization_blocked", "terminal_failure", "invalid_input")
    )
    reference_transport_failures = sum(
        1
        for row in rows
        if row.get("terminal_lookup_status") == "resolved" and row.get("reference_transport_complete") is not True
    )
    replay_equal = directory_hashes(root / provider / "normalized") == directory_hashes(root / provider / "replay")
    passed = (
        len(rows) == EXPECTED_COUNT
        and lookup_failures == 0
        and lookup_counts.get("retry_exhausted", 0) == 0
        and comparison.get("network_calls") == 0
        and comparison.get("byte_for_byte_match") is True
        and replay_equal
        and (provider not in {"semantic-scholar", "openalex"} or reference_transport_failures == 0)
    )
    return passed, {
        "lookup_status_counts": dict(sorted(lookup_counts.items())),
        "lookup_failure_count": lookup_failures,
        "reference_transport_failure_count": reference_transport_failures,
        "replay_hashes_match": replay_equal,
    }


def audit(root: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    source_bytes, source_dois = canonical_input_dois()
    input_manifest = read_json(root / "input" / "input-manifest.json")
    ordered = input_manifest.get("ordered_dois") if isinstance(input_manifest, dict) else None
    manifest_dois = [item.get("doi") for item in ordered] if isinstance(ordered, list) and all(isinstance(item, dict) for item in ordered) else []
    ordered_rows = read_jsonl(root / "input" / "ordered-dois.jsonl")
    input_ok = (
        len(source_dois) == EXPECTED_COUNT
        and digest(source_bytes) == EXPECTED_SHA256
        and input_manifest.get("sha256") == EXPECTED_SHA256
        and manifest_dois == source_dois
        and [(row.get("input_index"), row.get("doi")) for row in ordered_rows]
        == [(index, doi) for index, doi in enumerate(source_dois, start=1)]
    )
    add(checks, "input:canonical-source-order-and-hash", input_ok, f"count={len(source_dois)}")
    receipt_summary = {provider: audit_receipts(root, provider, checks) for provider in PROVIDERS}
    derived_summary = {provider: audit_derived(root, provider, source_dois, checks) for provider in PROVIDERS}
    audit_openalex_overlap_incident(root, checks)
    acceptance = read_json(root / "acceptance.json")
    secret = read_json(root / "secret-scan.json")
    independently_recomputed = {
        provider: independently_recomputed_provider_gate(root, provider)
        for provider in PROVIDERS
    }
    claimed_gates = {
        gate.get("provider"): gate
        for gate in acceptance.get("provider_gates", [])
        if isinstance(gate, dict) and isinstance(gate.get("provider"), str)
    }
    recomputed_gate_parity = (
        set(claimed_gates) == set(PROVIDERS)
        and all(
            claimed_gates[provider].get("passed") is independently_recomputed[provider][0]
            for provider in PROVIDERS
        )
    )
    add(
        checks,
        "acceptance:provider-gate-parity",
        recomputed_gate_parity,
        "each recorded provider gate matches a fresh normalization/replay recomputation",
    )
    expected_acceptance = all(value[0] for value in independently_recomputed.values()) and secret.get("hit_count") == 0
    add(
        checks,
        "acceptance:independently-recomputed",
        acceptance.get("final_package") is True
        and acceptance.get("secret_scan_zero_hits") is (secret.get("hit_count") == 0)
        and acceptance.get("passed") is expected_acceptance,
        "root acceptance equals independent row/replay/transport and secret-scan recomputation",
    )
    root_manifest = read_json(root / "manifest.json")
    expected_capture_incidents = [".capture-incidents/openalex-concurrent-process-overlap/incident-manifest.json"] if (root / ".capture-incidents" / "openalex-concurrent-process-overlap" / "incident-manifest.json").is_file() else []
    add(
        checks,
        "manifest:canonical-scope-and-crossref-mailto",
        root_manifest.get("canonical_input", {}).get("count") == EXPECTED_COUNT
        and root_manifest.get("canonical_input", {}).get("sha256") == EXPECTED_SHA256
        and root_manifest.get("crossref", {}).get("effective_mailto") == "syasyunjyo@gmail.com"
        and root_manifest.get("provider_lanes") == list(PROVIDERS)
        and root_manifest.get("capture_incidents") == expected_capture_incidents
        and root_manifest.get("openalex_called") is True,
        "root manifest preserves the fixed pool, requested mailto, and all three provider lanes",
    )
    rebaseline_locator = root_manifest.get("normalization_rebaseline")
    rebaseline_path = root / rebaseline_locator if isinstance(rebaseline_locator, str) else None
    rebaseline = read_json(rebaseline_path) if rebaseline_path and rebaseline_path.is_file() else {}
    openalex_rebaseline_locator = "audit/openalex-project-graph-rebaseline.json"
    openalex_rebaseline_path = root / openalex_rebaseline_locator
    openalex_rebaseline = read_json(openalex_rebaseline_path) if openalex_rebaseline_path.is_file() else {}
    expected_rebaseline_locators = [
        locator
        for locator in ("audit/normalization-rebaseline.json", openalex_rebaseline_locator)
        if (root / locator).is_file()
    ]
    add(
        checks,
        "rebaseline:network-free-record",
        isinstance(rebaseline_locator, str)
        and rebaseline.get("mode") == "network-free normalized-output rebaseline"
        and rebaseline.get("live_api_calls") == 0
        and {item.get("provider") for item in rebaseline.get("providers", []) if isinstance(item, dict)} == {"semantic-scholar", "crossref"},
        "documented normalized-output replacement is raw-body-only and is limited to the two pre-OpenAlex lanes",
    )
    add(
        checks,
        "rebaseline:locator-list",
        root_manifest.get("normalization_rebaselines") == expected_rebaseline_locators,
        "manifest lists every recorded network-free normalized-output rebaseline",
    )
    add(
        checks,
        "rebaseline:openalex-project-graph-record",
        openalex_rebaseline_path.is_file()
        and openalex_rebaseline.get("mode") == "network-free normalized-output rebaseline"
        and openalex_rebaseline.get("live_api_calls") == 0
        and {item.get("provider") for item in openalex_rebaseline.get("providers", []) if isinstance(item, dict)} == {"openalex"},
        "OpenAlex Work URL to Work ID adapter correction is separately documented as raw-body-only",
    )
    independent_note = root / "audit" / "independent-readback.md"
    add(
        checks,
        "audit:independent-readback-recorded",
        independent_note.is_file()
        and "Verdict: PASS" in independent_note.read_text(encoding="utf-8")
        and f"Package manifest SHA256: `{digest((root / 'manifest.json').read_bytes())}`" in independent_note.read_text(encoding="utf-8"),
        "durable no-live independent reviewer verdict bound to this package manifest",
    )
    add(checks, "secret-scan:zero-hits", secret.get("hit_count") == 0, f"hits={secret.get('hit_count')}")
    add(
        checks,
        "secret-scan:scope",
        secret.get("scan_root") == "evidence/induced-citation-network"
        and secret.get("excluded_paths") == ["full-provider-rerun/secret-scan.json"],
        "the scan covers the canonical package and hidden archived evidence; only its self-result is excluded",
    )
    audit_inventory(root, checks)
    failures = [check for check in checks if not check["passed"]]
    return {
        "schema_version": 1,
        "mode": "network-free independent readback",
        "live_api_calls": 0,
        "verdict": "PASS" if not failures else "FAIL",
        "checks_total": len(checks),
        "checks_passed": len(checks) - len(failures),
        "checks_failed": len(failures),
        "findings": failures,
        "provider_receipts": receipt_summary,
        "provider_derived": derived_summary,
        "independently_recomputed_provider_gates": {
            provider: {"passed": passed, **detail}
            for provider, (passed, detail) in independently_recomputed.items()
        },
        "acceptance": acceptance,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="evidence/induced-citation-network/full-provider-rerun")
    parser.add_argument("--write-report", action="store_true")
    args = parser.parse_args()
    root = (REPO_ROOT / args.root).resolve() if not Path(args.root).is_absolute() else Path(args.root)
    try:
        report = audit(root)
    except Exception as exc:
        report = {
            "schema_version": 1,
            "mode": "network-free independent readback",
            "live_api_calls": 0,
            "verdict": "FAIL",
            "checks_total": 0,
            "checks_passed": 0,
            "checks_failed": 1,
            "findings": [{"name": "audit-runtime", "passed": False, "detail": type(exc).__name__}],
        }
    if args.write_report:
        payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        # Keep the requested validation report at a stable top-level locator
        # and retain the same immutable-style readback under audit/ for a human
        # browsing the package.  The controller reseals checksums afterwards.
        (root / "validation-report.json").write_text(payload, encoding="utf-8")
        destination = root / "audit" / "automated-readback.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(payload, encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("verdict", "checks_total", "checks_passed", "checks_failed", "live_api_calls")}, sort_keys=True))
    return 0 if report["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
