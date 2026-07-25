#!/usr/bin/env python3
"""Durably capture S2/OpenAlex evidence for the 38 canonical no-DOI works.

The 804 DOI candidates are recaptured by ``full_provider_rerun.py`` in a
separate source root.  This companion runner uses only the provider IDs frozen
from ``Work_Canonical`` for the remaining 38 candidates.  It retains every
HTTP attempt/body and can rebuild its normalized output without a network call.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import full_provider_rerun as shared


INPUT_PATH = REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "no_doi_seed_manifest.jsonl"
INPUT_SUMMARY_PATH = REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "canonical_candidate_manifest.summary.json"
OUTPUT_ROOT = REPO_ROOT / "evidence" / "canonical-candidate-network" / "sources" / "no-doi-provider-rerun"
EXPECTED_INPUT_COUNT = 38
EXPECTED_INPUT_SHA256 = "a4dc52ecb70fbf26c70865ac2b96e9914534d6cc7f3dfb6b212774e36e95083d"
PROVIDERS = ("semantic-scholar", "openalex")
S2_FIELDS = list(shared.S2_METADATA_FIELDS)
S2_REFERENCE_FIELDS = list(shared.S2_REFERENCE_FIELDS)
OPENALEX_FIELDS = list(shared.OPENALEX_FIELDS)


class CaptureError(RuntimeError):
    """A fail-closed source-capture or offline-replay problem."""


def canonical_json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    if pretty:
        return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def write_json(path: Path, value: Any) -> None:
    shared.write_atomic_bytes(path, canonical_json_bytes(value, pretty=True))


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    shared.write_atomic_bytes(path, b"".join(canonical_json_bytes(row) for row in rows))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return shared.read_jsonl(path)


def read_json(path: Path) -> Any:
    return shared.read_json(path)


def normalize_s2_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value):
        return None
    return value


def normalize_openalex_id(value: Any) -> str | None:
    return shared.normalize_openalex_work_id(value)


def configure_shared_runtime() -> None:
    """Use the shared guarded receipt primitives at this isolated source root."""
    shared.configure_evidence_root(OUTPUT_ROOT)
    shared.INPUT_PATH = INPUT_PATH
    shared.EXPECTED_INPUT_SHA256 = EXPECTED_INPUT_SHA256
    shared.EXPECTED_INPUT_COUNT = EXPECTED_INPUT_COUNT


def load_candidates() -> list[dict[str, Any]]:
    raw = INPUT_PATH.read_bytes()
    if sha256_bytes(raw) != EXPECTED_INPUT_SHA256:
        raise CaptureError("no_doi_seed_manifest_sha256_mismatch")
    records = read_jsonl(INPUT_PATH)
    if len(records) != EXPECTED_INPUT_COUNT:
        raise CaptureError(f"expected {EXPECTED_INPUT_COUNT} no-DOI candidates, got {len(records)}")
    candidate_ids: set[str] = set()
    s2_claims: dict[str, str] = {}
    openalex_claims: dict[str, str] = {}
    output: list[dict[str, Any]] = []
    for source_index, record in enumerate(records, start=1):
        candidate_id = record.get("canonical_candidate_id")
        work_id = record.get("work_id")
        source_row = record.get("source_row_number")
        if not isinstance(candidate_id, str) or not candidate_id or not isinstance(work_id, str) or not work_id or not isinstance(source_row, int):
            raise CaptureError(f"invalid candidate source record at manifest index {source_index}")
        if candidate_id in candidate_ids:
            raise CaptureError(f"duplicate canonical_candidate_id {candidate_id}")
        candidate_ids.add(candidate_id)
        if record.get("canonical_doi") is not None:
            raise CaptureError(f"no-DOI source record has canonical DOI: {candidate_id}")
        raw_s2_ids = record.get("s2_paper_ids")
        raw_openalex_ids = record.get("openalex_ids")
        if not isinstance(raw_s2_ids, list) or not isinstance(raw_openalex_ids, list):
            raise CaptureError(f"provider identifiers must be arrays: {candidate_id}")
        s2_ids = [normalize_s2_id(value) for value in raw_s2_ids]
        oa_ids = [normalize_openalex_id(value) for value in raw_openalex_ids]
        if any(value is None for value in s2_ids) or any(value is None for value in oa_ids):
            raise CaptureError(f"invalid provider identifier for {candidate_id}")
        normalized_s2 = [value for value in s2_ids if value is not None]
        normalized_oa = [value for value in oa_ids if value is not None]
        if len(set(normalized_s2)) != len(normalized_s2) or len(set(normalized_oa)) != len(normalized_oa):
            raise CaptureError(f"duplicate provider identifier within {candidate_id}")
        for identifier in normalized_s2:
            claimed = s2_claims.get(identifier)
            if claimed is not None:
                raise CaptureError(f"S2 identifier collision: {identifier} claimed by {claimed} and {candidate_id}")
            s2_claims[identifier] = candidate_id
        for identifier in normalized_oa:
            claimed = openalex_claims.get(identifier)
            if claimed is not None:
                raise CaptureError(f"OpenAlex identifier collision: {identifier} claimed by {claimed} and {candidate_id}")
            openalex_claims[identifier] = candidate_id
        output.append(
            {
                "no_doi_index": source_index,
                "canonical_candidate_id": candidate_id,
                "source_row_number": source_row,
                "work_id": work_id,
                "s2_paper_ids": normalized_s2,
                "openalex_ids": normalized_oa,
            }
        )
    if sum(bool(candidate["s2_paper_ids"]) for candidate in output) != 34:
        raise CaptureError("unexpected S2 provider-ID coverage")
    if sum(bool(candidate["openalex_ids"]) for candidate in output) != 8:
        raise CaptureError("unexpected OpenAlex provider-ID coverage")
    if sum(not candidate["s2_paper_ids"] and not candidate["openalex_ids"] for candidate in output) != 1:
        raise CaptureError("unexpected no-provider-identifier coverage")
    return output


def candidate_by_id(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {candidate["canonical_candidate_id"]: candidate for candidate in candidates}


def provider_store(provider: str, candidates: list[dict[str, Any]]) -> tuple[shared.ProviderStore, dict[str, Any]]:
    store = shared.ProviderStore(provider, [candidate["canonical_candidate_id"] for candidate in candidates])
    details = {
        "scope_mode": "canonical-candidate-no-doi-provider-id",
        "canonical_identifier": "canonical_candidate_id",
        "input_path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
        "input_sha256": EXPECTED_INPUT_SHA256,
        "input_count": EXPECTED_INPUT_COUNT,
        "raw_request_payloads_retained": True,
        "raw_response_bodies_retained": True,
        "private_tmp_is_not_a_canonical_locator": True,
    }
    state = store.initialize(details)
    return store, state


def task_attempts(receipts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    return shared.latest_receipt_by_logical(receipts)


def response_body(receipt: dict[str, Any]) -> Any:
    return shared.parse_json_body(receipt)


def s2_metadata_items(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "no_doi_index": candidate["no_doi_index"],
            "canonical_candidate_id": candidate["canonical_candidate_id"],
            "identifier": identifier,
        }
        for candidate in candidates
        for identifier in candidate["s2_paper_ids"]
    ]


def s2_metadata_tasks(state: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    metadata = state.setdefault("metadata", {})
    output: list[dict[str, Any]] = []
    items = s2_metadata_items(candidates)
    for chunk_number, start in enumerate(range(0, len(items), 500), start=1):
        chunk = items[start:start + 500]
        logical_id = f"s2-no-doi-metadata-batch-{chunk_number:04d}"
        task = metadata.get(logical_id)
        if not isinstance(task, dict):
            task = {
                "logical_id": logical_id,
                "kind": "batch_provider_id_metadata",
                "items": chunk,
                "status": "pending",
                "retry_number": 0,
                "next_eligible_at": None,
            }
            metadata[logical_id] = task
        if task.get("kind") != "batch_provider_id_metadata" or task.get("items") != chunk:
            raise CaptureError("S2 metadata task resume contract mismatch")
        output.append(task)
    return output


def classify_s2_batch_items(items: list[dict[str, Any]], payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, list) or len(payload) != len(items):
        return {
            item["identifier"]: {"status": "terminal_failure", "reason": "s2_batch_response_cardinality_or_shape"}
            for item in items
        }
    expected_ids = {item["identifier"] for item in items}
    matched: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        paper_id = normalize_s2_id(raw.get("paperId"))
        if paper_id in expected_ids:
            matched[paper_id].append(raw)
    output: dict[str, dict[str, Any]] = {}
    for position, item in enumerate(items):
        identifier = item["identifier"]
        candidates = matched.get(identifier, [])
        if len(candidates) == 1:
            output[identifier] = {"status": "resolved", "paper": candidates[0], "reason": None}
            continue
        if len(candidates) > 1:
            output[identifier] = {"status": "identity_collision", "reason": "duplicate_returned_s2_paper_id"}
            continue
        positional = payload[position]
        if positional is None:
            output[identifier] = {"status": "not_found", "reason": "s2_batch_null"}
        elif isinstance(positional, dict):
            output[identifier] = {"status": "terminal_failure", "reason": "returned_s2_paper_id_mismatch"}
        else:
            output[identifier] = {"status": "terminal_failure", "reason": "s2_batch_record_not_object"}
    return output


def s2_metadata_resolution(state: dict[str, Any], candidates: list[dict[str, Any]], receipts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped = task_attempts(receipts)
    by_identifier: dict[str, dict[str, Any]] = {}
    attempts_by_candidate: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for task in state.get("metadata", {}).values():
        if not isinstance(task, dict) or task.get("kind") != "batch_provider_id_metadata":
            continue
        items = task.get("items")
        if not isinstance(items, list):
            continue
        logical_id = task.get("logical_id")
        attempts = grouped.get(logical_id, []) if isinstance(logical_id, str) else []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("canonical_candidate_id"), str):
                attempts_by_candidate[item["canonical_candidate_id"]].extend(attempts)
        success = shared.last_success(attempts)
        if success is None:
            status = "authorization_blocked" if any(attempt.get("retry_action") == "terminal_authorization_blocked" for attempt in attempts) else "terminal_failure"
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("identifier"), str):
                    by_identifier[item["identifier"]] = {"status": status, "reason": "s2_metadata_no_success", "receipt": None}
            continue
        try:
            classified = classify_s2_batch_items(items, response_body(success))
        except (shared.RunError, CaptureError):
            classified = {
                item["identifier"]: {"status": "terminal_failure", "reason": "s2_metadata_raw_body_invalid"}
                for item in items
                if isinstance(item, dict) and isinstance(item.get("identifier"), str)
            }
        for identifier, value in classified.items():
            by_identifier[identifier] = {**value, "receipt": success.get("receipt_id")}

    results: dict[str, dict[str, Any]] = {}
    paper_claims: dict[str, list[str]] = defaultdict(list)
    for candidate in candidates:
        candidate_id = candidate["canonical_candidate_id"]
        ids = candidate["s2_paper_ids"]
        attempts = sorted(attempts_by_candidate.get(candidate_id, []), key=lambda item: (str(item.get("started_at")), str(item.get("receipt_id"))))
        common = {
            "canonical_candidate_id": candidate_id,
            "metadata_attempt_receipt_ids": [attempt.get("receipt_id") for attempt in attempts],
            "had_requeue": any(str(attempt.get("retry_action", "")).startswith("requeued_") for attempt in attempts),
        }
        if not ids:
            results[candidate_id] = {**common, "status": "unavailable_no_identifier", "reason": "no_s2_paper_id_in_sheet", "paper": None}
            continue
        values = [by_identifier.get(identifier, {"status": "terminal_failure", "reason": "missing_s2_metadata_result", "receipt": None}) for identifier in ids]
        statuses = [value["status"] for value in values]
        if any(status in {"terminal_failure", "authorization_blocked", "identity_collision"} for status in statuses):
            bad = next(value for value in values if value["status"] in {"terminal_failure", "authorization_blocked", "identity_collision"})
            results[candidate_id] = {**common, "status": bad["status"], "reason": bad.get("reason"), "paper": None}
            continue
        papers = [value["paper"] for value in values if value["status"] == "resolved" and isinstance(value.get("paper"), dict)]
        if not papers:
            results[candidate_id] = {**common, "status": "not_found", "reason": "s2_all_provider_ids_not_found", "paper": None}
            continue
        paper_ids = {normalize_s2_id(paper.get("paperId")) for paper in papers}
        if None in paper_ids or len(paper_ids) != 1:
            results[candidate_id] = {**common, "status": "identity_collision", "reason": "multiple_s2_provider_id_results", "paper": None}
            continue
        paper_id = next(iter(paper_ids))
        assert isinstance(paper_id, str)
        paper_claims[paper_id].append(candidate_id)
        resolved_receipt = next(
            (
                value.get("receipt")
                for value in values
                if value["status"] == "resolved" and isinstance(value.get("receipt"), str)
            ),
            None,
        )
        results[candidate_id] = {
            **common,
            "status": "resolved",
            "reason": None,
            "paper": papers[0],
            "metadata_final_receipt_id": resolved_receipt,
        }
    for paper_id, claimed_candidates in paper_claims.items():
        if len(claimed_candidates) > 1:
            for candidate_id in claimed_candidates:
                results[candidate_id] = {
                    **results[candidate_id],
                    "status": "identity_collision",
                    "reason": f"s2_provider_id_claimed_by_multiple_candidates:{paper_id}",
                    "paper": None,
                }
    return results


async def run_s2(candidates: list[dict[str, Any]]) -> None:
    shared.append_sys_path(shared.S2_SCRIPTS)
    from s2_env import load_s2_api_key  # type: ignore

    api_key = load_s2_api_key(shared.ENV_PATH, environ={})
    store, state = provider_store("semantic-scholar", candidates)
    state["provider_details"].update(
        {
            "api": "Semantic Scholar Graph API",
            "credential_loader": "S2_KEY then SEMANTIC_SCHOLAR_API_KEY from approved .env",
            "api_key_loaded": bool(api_key),
            "api_key_persisted": False,
            "guard": "api_guard",
            "guard_interval_seconds": 1.2,
            "guard_concurrency": 1,
            "metadata_field_names": S2_FIELDS,
            "reference_field_names": S2_REFERENCE_FIELDS,
        }
    )
    shared.install_guard("s2", store.guard_events_path, interval_seconds=1.2)
    import httpx  # imported after guard installation

    try:
        tasks = s2_metadata_tasks(state, candidates)
        store.save_state(state)
        headers = {
            "x-api-key": api_key,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            "User-Agent": "LocalCitationNetwork-canonical-candidate-rerun/1.0",
        }
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            for task in tasks:
                if task.get("status") in {"complete", "terminal_failure", "authorization_blocked"}:
                    continue
                items = task["items"]
                while True:
                    shared.sleep_until(task.get("next_eligible_at"))
                    identifiers = [item["identifier"] for item in items]
                    request_payload = {
                        "canonical_candidate_ids": [item["canonical_candidate_id"] for item in items],
                        "no_doi_indexes": [item["no_doi_index"] for item in items],
                        "provider_identifiers": identifiers,
                        "field_names": S2_FIELDS,
                        "request_body_kind": "json_ids",
                    }
                    result = await shared.send_s2_attempt(
                        store=store,
                        client=client,
                        logical_id=task["logical_id"],
                        logical_kind="batch_provider_id_metadata",
                        method="POST",
                        path="/graph/v1/paper/batch",
                        params={"fields": ",".join(S2_FIELDS)},
                        body=canonical_json_bytes({"ids": identifiers}).rstrip(b"\n"),
                        headers=headers,
                        request_payload=request_payload,
                        retry_number=int(task.get("retry_number", 0)),
                    )
                    action = result.receipt["retry_action"]
                    if action.startswith("requeued_"):
                        task["retry_number"] = int(task.get("retry_number", 0)) + 1
                        task["next_eligible_at"] = result.receipt["next_eligible_at"]
                        task["last_receipt_id"] = result.receipt["receipt_id"]
                        store.save_state(state)
                        continue
                    task["final_receipt_id"] = result.receipt["receipt_id"]
                    task["next_eligible_at"] = None
                    if action != "terminal_success":
                        task["status"] = "authorization_blocked" if action == "terminal_authorization_blocked" else "terminal_failure"
                        task["failure_reason"] = action
                    else:
                        try:
                            payload = json.loads((result.body or b"").decode("utf-8"))
                            task["status"] = "complete" if isinstance(payload, list) and len(payload) == len(items) else "terminal_failure"
                            if task["status"] != "complete":
                                task["failure_reason"] = "s2_batch_response_cardinality_or_json"
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            task["status"] = "terminal_failure"
                            task["failure_reason"] = "s2_batch_response_cardinality_or_json"
                    store.save_state(state)
                    break

            resolutions = s2_metadata_resolution(state, candidates, read_jsonl(store.receipts_path))
            state["metadata_resolution"] = {
                candidate_id: {key: value for key, value in result.items() if key != "paper"}
                for candidate_id, result in resolutions.items()
            }
            store.save_state(state)
            references = state.setdefault("references", {})
            for candidate in candidates:
                candidate_id = candidate["canonical_candidate_id"]
                resolution = resolutions[candidate_id]
                if resolution["status"] != "resolved":
                    continue
                paper = resolution.get("paper")
                paper_id = normalize_s2_id(paper.get("paperId")) if isinstance(paper, dict) else None
                if paper_id is None:
                    raise CaptureError(f"resolved S2 record lacks valid paperId: {candidate_id}")
                ref_state = references.get(candidate_id)
                if not isinstance(ref_state, dict):
                    ref_state = {
                        "canonical_candidate_id": candidate_id,
                        "no_doi_index": candidate["no_doi_index"],
                        "s2_paper_id": paper_id,
                        "next_offset": 0,
                        "seen_offsets": [],
                        "pages": [],
                        "status": "pending",
                        "retry_number": 0,
                        "next_eligible_at": None,
                    }
                    references[candidate_id] = ref_state
                    store.save_state(state)
                while ref_state.get("status") not in {"complete", "terminal_failure", "authorization_blocked"}:
                    shared.sleep_until(ref_state.get("next_eligible_at"))
                    offset = int(ref_state.get("next_offset", 0))
                    logical_id = f"s2-no-doi-references-{candidate['no_doi_index']:04d}-offset-{offset:06d}"
                    request_payload = {
                        "canonical_candidate_id": candidate_id,
                        "no_doi_index": candidate["no_doi_index"],
                        "s2_paper_id": paper_id,
                        "page_offset": offset,
                        "page_limit": 100,
                        "field_names": S2_REFERENCE_FIELDS,
                    }
                    result = await shared.send_s2_attempt(
                        store=store,
                        client=client,
                        logical_id=logical_id,
                        logical_kind="outbound_references_page",
                        method="GET",
                        path=f"/graph/v1/paper/{quote(paper_id, safe='')}/references",
                        params={"fields": ",".join(S2_REFERENCE_FIELDS), "limit": 100, "offset": offset},
                        body=None,
                        headers={key: value for key, value in headers.items() if key != "Content-Type"},
                        request_payload=request_payload,
                        retry_number=int(ref_state.get("retry_number", 0)),
                    )
                    action = result.receipt["retry_action"]
                    if action.startswith("requeued_"):
                        ref_state["retry_number"] = int(ref_state.get("retry_number", 0)) + 1
                        ref_state["next_eligible_at"] = result.receipt["next_eligible_at"]
                        ref_state["last_receipt_id"] = result.receipt["receipt_id"]
                        store.save_state(state)
                        continue
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                    ref_state["next_eligible_at"] = None
                    if action != "terminal_success":
                        ref_state["status"] = "authorization_blocked" if action == "terminal_authorization_blocked" else "terminal_failure"
                        ref_state["failure_reason"] = action
                        store.save_state(state)
                        break
                    try:
                        payload = json.loads((result.body or b"").decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        payload = None
                    data = payload.get("data") if isinstance(payload, dict) else None
                    if isinstance(payload, dict) and data is None and payload.get("next") is None:
                        ref_state["pages"].append({"offset": offset, "receipt_id": result.receipt["receipt_id"], "entry_count": None, "next": None, "data_state": "provider_returned_null_data"})
                        ref_state["seen_offsets"].append(offset)
                        ref_state["status"] = "complete"
                        ref_state["reference_data_state"] = "provider_returned_null_data"
                        store.save_state(state)
                        break
                    if not isinstance(data, list):
                        ref_state["status"] = "terminal_failure"
                        ref_state["failure_reason"] = "s2_references_response_not_data_list"
                        store.save_state(state)
                        break
                    raw_next = payload.get("next") if isinstance(payload, dict) else None
                    try:
                        next_offset = int(raw_next) if raw_next is not None else None
                    except (TypeError, ValueError):
                        next_offset = -1
                    ref_state["pages"].append({"offset": offset, "receipt_id": result.receipt["receipt_id"], "entry_count": len(data), "next": next_offset})
                    ref_state["seen_offsets"].append(offset)
                    ref_state["retry_number"] = 0
                    if next_offset is None:
                        ref_state["status"] = "complete"
                    elif next_offset < 0 or next_offset <= offset or next_offset in ref_state["seen_offsets"]:
                        ref_state["status"] = "terminal_failure"
                        ref_state["failure_reason"] = "s2_pagination_inconsistency_or_loop"
                    else:
                        ref_state["next_offset"] = next_offset
                    store.save_state(state)
        state["terminal"] = True
        store.save_state(state)
    finally:
        shared.uninstall_guard()


def openalex_tasks(state: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    metadata = state.setdefault("metadata", {})
    output: list[dict[str, Any]] = []
    for candidate in candidates:
        for identifier_index, openalex_id in enumerate(candidate["openalex_ids"], start=1):
            logical_id = f"openalex-no-doi-work-{candidate['no_doi_index']:04d}-id-{identifier_index:02d}"
            task = metadata.get(logical_id)
            contract = {
                "logical_id": logical_id,
                "kind": "exact_provider_id_work",
                "canonical_candidate_id": candidate["canonical_candidate_id"],
                "no_doi_index": candidate["no_doi_index"],
                "openalex_id": openalex_id,
            }
            if not isinstance(task, dict):
                task = {**contract, "status": "pending", "retry_number": 0, "next_eligible_at": None}
                metadata[logical_id] = task
            if any(task.get(key) != value for key, value in contract.items()):
                raise CaptureError("OpenAlex task resume contract mismatch")
            output.append(task)
    return output


def openalex_metadata_resolution(state: dict[str, Any], candidates: list[dict[str, Any]], receipts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped = task_attempts(receipts)
    results_by_candidate: dict[str, list[dict[str, Any]]] = defaultdict(list)
    attempts_by_candidate: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for task in state.get("metadata", {}).values():
        if not isinstance(task, dict) or task.get("kind") != "exact_provider_id_work":
            continue
        candidate_id = task.get("canonical_candidate_id")
        logical_id = task.get("logical_id")
        requested_id = task.get("openalex_id")
        if not isinstance(candidate_id, str) or not isinstance(logical_id, str) or not isinstance(requested_id, str):
            continue
        attempts = grouped.get(logical_id, [])
        attempts_by_candidate[candidate_id].extend(attempts)
        success = shared.last_success(attempts)
        if success is None:
            statuses = [attempt.get("http_status") for attempt in attempts]
            if 404 in statuses:
                results_by_candidate[candidate_id].append({"status": "not_found", "reason": "openalex_http_404", "receipt": attempts[-1].get("receipt_id") if attempts else None})
            elif any(attempt.get("retry_action") == "terminal_authorization_blocked" for attempt in attempts):
                results_by_candidate[candidate_id].append({"status": "authorization_blocked", "reason": "openalex_auth_or_access_block", "receipt": None})
            else:
                results_by_candidate[candidate_id].append({"status": "terminal_failure", "reason": "openalex_metadata_no_success", "receipt": None})
            continue
        try:
            raw = response_body(success)
            returned_id = normalize_openalex_id(raw.get("id")) if isinstance(raw, dict) else None
        except shared.RunError:
            raw = None
            returned_id = None
        if returned_id != requested_id:
            results_by_candidate[candidate_id].append({"status": "identity_collision", "reason": "openalex_returned_work_id_mismatch", "receipt": success.get("receipt_id")})
        else:
            results_by_candidate[candidate_id].append({"status": "resolved", "reason": None, "receipt": success.get("receipt_id"), "work": raw})

    output: dict[str, dict[str, Any]] = {}
    work_claims: dict[str, list[str]] = defaultdict(list)
    for candidate in candidates:
        candidate_id = candidate["canonical_candidate_id"]
        attempts = sorted(attempts_by_candidate.get(candidate_id, []), key=lambda item: (str(item.get("started_at")), str(item.get("receipt_id"))))
        common = {
            "canonical_candidate_id": candidate_id,
            "metadata_attempt_receipt_ids": [attempt.get("receipt_id") for attempt in attempts],
            "had_requeue": any(str(attempt.get("retry_action", "")).startswith("requeued_") for attempt in attempts),
        }
        if not candidate["openalex_ids"]:
            output[candidate_id] = {**common, "status": "unavailable_no_identifier", "reason": "no_openalex_id_in_sheet", "work": None}
            continue
        values = results_by_candidate.get(candidate_id, [])
        if not values:
            output[candidate_id] = {**common, "status": "terminal_failure", "reason": "missing_openalex_metadata_result", "work": None}
            continue
        bad = next((value for value in values if value["status"] in {"terminal_failure", "authorization_blocked", "identity_collision"}), None)
        if bad is not None:
            output[candidate_id] = {**common, "status": bad["status"], "reason": bad["reason"], "work": None}
            continue
        works = [value["work"] for value in values if value["status"] == "resolved" and isinstance(value.get("work"), dict)]
        if not works:
            output[candidate_id] = {**common, "status": "not_found", "reason": "openalex_all_provider_ids_not_found", "work": None}
            continue
        work_ids = {normalize_openalex_id(work.get("id")) for work in works}
        if None in work_ids or len(work_ids) != 1:
            output[candidate_id] = {**common, "status": "identity_collision", "reason": "multiple_openalex_provider_id_results", "work": None}
            continue
        work_id = next(iter(work_ids))
        assert isinstance(work_id, str)
        work_claims[work_id].append(candidate_id)
        resolved_receipt = next(
            (
                value.get("receipt")
                for value in values
                if value["status"] == "resolved" and isinstance(value.get("receipt"), str)
            ),
            None,
        )
        output[candidate_id] = {
            **common,
            "status": "resolved",
            "reason": None,
            "work": works[0],
            "metadata_final_receipt_id": resolved_receipt,
        }
    for work_id, claimed_candidates in work_claims.items():
        if len(claimed_candidates) > 1:
            for candidate_id in claimed_candidates:
                output[candidate_id] = {
                    **output[candidate_id],
                    "status": "identity_collision",
                    "reason": f"openalex_work_claimed_by_multiple_candidates:{work_id}",
                    "work": None,
                }
    return output


def openalex_exact_path(work_id: str) -> str:
    return "/works/" + quote(work_id, safe="")


def run_openalex(candidates: list[dict[str, Any]]) -> None:
    shared.append_sys_path(shared.OPENALEX_SCRIPTS)
    from openalex_env import load_openalex_api_key  # type: ignore

    api_key = load_openalex_api_key(shared.ENV_PATH, environ={})
    store, state = provider_store("openalex", candidates)
    state["provider_details"].update(
        {
            "api": "OpenAlex REST /works/{work_id}",
            "credential_loader": "OA_KEY then OPENALEX_API_KEY from approved .env",
            "api_key_loaded": bool(api_key),
            "api_key_persisted": False,
            "authentication": "in-memory credential only; never persisted",
            "guard": "api_guard",
            "guard_interval_seconds": 1.0,
            "guard_concurrency": 1,
            "field_names": OPENALEX_FIELDS,
        }
    )
    shared.install_guard("openalex", store.guard_events_path, interval_seconds=1.0)
    import requests  # imported after guard installation

    try:
        tasks = openalex_tasks(state, candidates)
        store.save_state(state)
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Authorization": "Bearer " + api_key,
            "User-Agent": "LocalCitationNetwork-canonical-candidate-rerun/1.0",
        }
        for task in tasks:
            if task.get("status") in {"complete", "not_found", "terminal_failure", "authorization_blocked", "identity_collision"}:
                continue
            while True:
                shared.sleep_until(task.get("next_eligible_at"))
                work_id = task["openalex_id"]
                path = openalex_exact_path(work_id)
                request_payload = {
                    "canonical_candidate_id": task["canonical_candidate_id"],
                    "no_doi_index": task["no_doi_index"],
                    "provider_identifier": work_id,
                    "field_names": OPENALEX_FIELDS,
                    "query_parameter_names": ["select"],
                    "route_variant": "exact_openalex_work_id",
                }
                result = shared.send_openalex_attempt(
                    store=store,
                    requests=requests,
                    logical_id=task["logical_id"],
                    logical_kind="exact_provider_id_work",
                    path=path,
                    params={"select": ",".join(OPENALEX_FIELDS)},
                    headers=headers,
                    request_payload=request_payload,
                    retry_number=int(task.get("retry_number", 0)),
                )
                action = result.receipt["retry_action"]
                if action.startswith("requeued_"):
                    task["retry_number"] = int(task.get("retry_number", 0)) + 1
                    task["next_eligible_at"] = result.receipt["next_eligible_at"]
                    task["last_receipt_id"] = result.receipt["receipt_id"]
                    store.save_state(state)
                    continue
                task["final_receipt_id"] = result.receipt["receipt_id"]
                task["next_eligible_at"] = None
                if action == "terminal_success":
                    try:
                        payload = json.loads((result.body or b"").decode("utf-8"))
                        task["status"] = "complete" if normalize_openalex_id(payload.get("id") if isinstance(payload, dict) else None) == work_id else "identity_collision"
                        if task["status"] != "complete":
                            task["failure_reason"] = "openalex_returned_work_id_mismatch"
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        task["status"] = "terminal_failure"
                        task["failure_reason"] = "openalex_response_invalid_json"
                elif result.status == 404:
                    task["status"] = "not_found"
                    task["failure_reason"] = "openalex_http_404"
                elif action == "terminal_authorization_blocked":
                    task["status"] = "authorization_blocked"
                    task["failure_reason"] = action
                else:
                    task["status"] = "terminal_failure"
                    task["failure_reason"] = action
                store.save_state(state)
                break
        state["terminal"] = True
        store.save_state(state)
    finally:
        shared.uninstall_guard()


def reference_status(provider: str, resolution: dict[str, Any], references: list[Any], reported: int | None, field_present: bool, transport_complete: bool, data_state: str) -> tuple[str, str]:
    if resolution["status"] != "resolved":
        return "unavailable", "lookup_not_resolved"
    if not transport_complete:
        return "unavailable", "reference_transport_not_complete"
    if data_state == "provider_returned_null_data":
        return "unavailable", "provider_returned_null_reference_data"
    if not field_present:
        return "missing", "provider_response_missing_reference_field"
    if reported == 0 and not references:
        return "empty", "provider_reported_zero_references"
    if reported is not None and reported == len(references):
        return "available", "reference_count_reconciles"
    return "partial", "reference_count_mismatch_or_unknown"


def s2_derived(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    provider_root = OUTPUT_ROOT / "semantic-scholar"
    state = read_json(provider_root / "checkpoint-state.json")
    receipts = read_jsonl(provider_root / "request-attempt-receipts.jsonl")
    resolution = s2_metadata_resolution(state, candidates, receipts)
    refs_state = state.get("references") if isinstance(state.get("references"), dict) else {}
    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = candidate["canonical_candidate_id"]
        meta = resolution[candidate_id]
        common = {
            "no_doi_index": candidate["no_doi_index"],
            "canonical_candidate_id": candidate_id,
            "source_row_number": candidate["source_row_number"],
            "work_id": candidate["work_id"],
            "s2_input_identifiers": candidate["s2_paper_ids"],
            "metadata_attempt_receipt_ids": meta["metadata_attempt_receipt_ids"],
            "had_requeue": meta["had_requeue"],
        }
        if meta["status"] != "resolved":
            rows.append({
                **common,
                "terminal_lookup_status": meta["status"],
                "lookup_reason": meta["reason"],
                "s2_paper_id": None,
                "reference_count_reported": None,
                "reference_pages_attempted": 0,
                "reference_pages_completed": 0,
                "reference_response_locators": [],
                "reference_transport_complete": False,
                "reference_data_state": "lookup_not_resolved",
                "reference_completeness_classification": "unavailable",
                "reference_completeness_reason": "lookup_not_resolved",
            })
            continue
        paper = meta["paper"]
        assert isinstance(paper, dict)
        paper_id = normalize_s2_id(paper.get("paperId"))
        if paper_id is None:
            raise CaptureError(f"S2 derived record missing paper ID for {candidate_id}")
        ref = refs_state.get(candidate_id)
        pages = ref.get("pages", []) if isinstance(ref, dict) and isinstance(ref.get("pages"), list) else []
        referenced: list[dict[str, Any]] = []
        locators: list[dict[str, Any]] = []
        for page in pages:
            if not isinstance(page, dict) or not isinstance(page.get("receipt_id"), str):
                continue
            receipt = next((item for item in receipts if item.get("receipt_id") == page["receipt_id"]), None)
            if not isinstance(receipt, dict):
                continue
            try:
                payload = response_body(receipt)
            except shared.RunError:
                continue
            page_data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(page_data, list):
                for raw in page_data:
                    normalized = shared.normalize_s2_reference_entry(raw)
                    if normalized is not None:
                        referenced.append(normalized)
                        entries.append({
                            "source_no_doi_index": candidate["no_doi_index"],
                            "source_canonical_candidate_id": candidate_id,
                            "entry_index": len(referenced) - 1,
                            "page_offset": page.get("offset"),
                            "raw_response_receipt_id": receipt.get("receipt_id"),
                            "reference": normalized,
                        })
            locators.append({
                "receipt_id": receipt.get("receipt_id"),
                "response_artifact": receipt.get("response_body", {}).get("artifact_path"),
                "offset": page.get("offset"),
                "entry_count": page.get("entry_count"),
                "next": page.get("next"),
                "data_state": page.get("data_state", "list"),
            })
        reported = paper.get("referenceCount") if isinstance(paper.get("referenceCount"), int) else None
        transport_complete = isinstance(ref, dict) and ref.get("status") == "complete"
        data_state = str(ref.get("reference_data_state")) if isinstance(ref, dict) and ref.get("reference_data_state") else "list"
        classification, reason = reference_status("semantic-scholar", meta, referenced, reported, True, transport_complete, data_state)
        rows.append({
            **common,
            "terminal_lookup_status": "resolved",
            "lookup_reason": None,
            "s2_paper_id": paper_id,
            "reference_count_reported": reported,
            "reference_pages_attempted": len(pages),
            "reference_pages_completed": len(pages) if transport_complete else 0,
            "reference_response_locators": locators,
            "reference_transport_complete": transport_complete,
            "reference_data_state": data_state,
            "reference_completeness_classification": classification,
            "reference_completeness_reason": reason,
        })
        records.append({
            "canonical_candidate_id": candidate_id,
            "provider": "Semantic Scholar",
            "providerId": paper_id,
            "providerIdAliases": [identifier for identifier in candidate["s2_paper_ids"] if identifier != paper_id],
            "title": paper.get("title"),
            "year": paper.get("year"),
            "authors": paper.get("authors") if isinstance(paper.get("authors"), list) else [],
            "externalIds": paper.get("externalIds") if isinstance(paper.get("externalIds"), dict) else {},
            "referenceCounts": {"providerReported": reported},
            "outboundReferences": referenced,
        })
    return {"provider": "semantic-scholar", "rows": rows, "records": records, "reference_entries": entries, "receipts": receipts}


def openalex_derived(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    provider_root = OUTPUT_ROOT / "openalex"
    state = read_json(provider_root / "checkpoint-state.json")
    receipts = read_jsonl(provider_root / "request-attempt-receipts.jsonl")
    resolution = openalex_metadata_resolution(state, candidates, receipts)
    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = candidate["canonical_candidate_id"]
        meta = resolution[candidate_id]
        common = {
            "no_doi_index": candidate["no_doi_index"],
            "canonical_candidate_id": candidate_id,
            "source_row_number": candidate["source_row_number"],
            "work_id": candidate["work_id"],
            "openalex_input_identifiers": candidate["openalex_ids"],
            "metadata_attempt_receipt_ids": meta["metadata_attempt_receipt_ids"],
            "had_requeue": meta["had_requeue"],
        }
        if meta["status"] != "resolved":
            rows.append({
                **common,
                "terminal_lookup_status": meta["status"],
                "lookup_reason": meta["reason"],
                "openalex_id": None,
                "reference_count_reported": None,
                "reference_response_locator": None,
                "reference_transport_complete": False,
                "reference_data_state": "lookup_not_resolved",
                "reference_completeness_classification": "unavailable",
                "reference_completeness_reason": "lookup_not_resolved",
            })
            continue
        work = meta["work"]
        assert isinstance(work, dict)
        work_id = normalize_openalex_id(work.get("id"))
        if work_id is None:
            raise CaptureError(f"OpenAlex derived record missing Work ID for {candidate_id}")
        field_present = isinstance(work.get("referenced_works"), list)
        referenced = work.get("referenced_works") if field_present else []
        reported = work.get("referenced_works_count") if isinstance(work.get("referenced_works_count"), int) else None
        receipt_id = meta.get("metadata_final_receipt_id")
        if not isinstance(receipt_id, str):
            receipt_id = next((value for value in reversed(meta["metadata_attempt_receipt_ids"]) if isinstance(value, str)), None)
        receipt = next((item for item in receipts if item.get("receipt_id") == receipt_id), None)
        locator = {
            "receipt_id": receipt_id,
            "response_artifact": receipt.get("response_body", {}).get("artifact_path") if isinstance(receipt, dict) else None,
            "reference_field_present": field_present,
            "reference_entry_count": len(referenced),
        }
        classification, reason = reference_status("openalex", meta, referenced, reported, field_present, True, "list" if field_present else "missing")
        rows.append({
            **common,
            "terminal_lookup_status": "resolved",
            "lookup_reason": None,
            "openalex_id": work_id,
            "reference_count_reported": reported,
            "reference_response_locator": locator,
            "reference_transport_complete": True,
            "reference_data_state": "list" if field_present else "missing",
            "reference_completeness_classification": classification,
            "reference_completeness_reason": reason,
        })
        for entry_index, reference in enumerate(referenced):
            entries.append({
                "source_no_doi_index": candidate["no_doi_index"],
                "source_canonical_candidate_id": candidate_id,
                "entry_index": entry_index,
                "raw_response_receipt_id": receipt_id,
                "reference": reference,
            })
        records.append({
            "canonical_candidate_id": candidate_id,
            "provider": "OpenAlex",
            "providerId": work_id,
            "providerIdAliases": [identifier for identifier in candidate["openalex_ids"] if identifier != work_id],
            "title": work.get("title"),
            "year": work.get("publication_year"),
            "authors": work.get("authorships") if isinstance(work.get("authorships"), list) else [],
            "externalIds": {"doi": shared.normalize_doi(work.get("doi"))},
            "referenceCounts": {"providerReported": reported},
            "outboundReferences": referenced,
        })
    return {"provider": "openalex", "rows": rows, "records": records, "reference_entries": entries, "receipts": receipts}


def status_counts(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(str(row.get("terminal_lookup_status")) for row in rows).items()))


def reference_counts(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(str(row.get("reference_completeness_classification")) for row in rows).items()))


def category_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    categories: dict[str, list[dict[str, Any]]] = {}
    for status in sorted({str(row.get("terminal_lookup_status")) for row in rows}):
        categories["lookup-" + status] = [
            {"no_doi_index": row["no_doi_index"], "canonical_candidate_id": row["canonical_candidate_id"]}
            for row in rows
            if row.get("terminal_lookup_status") == status
        ]
    for status in sorted({str(row.get("reference_completeness_classification")) for row in rows}):
        categories["references-" + status] = [
            {"no_doi_index": row["no_doi_index"], "canonical_candidate_id": row["canonical_candidate_id"]}
            for row in rows
            if row.get("reference_completeness_classification") == status
        ]
    return categories


def derived_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): sha256_bytes(path.read_bytes())
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".tmp")
    }


def write_derivation(provider: str, derivation: dict[str, Any], directory: Path) -> dict[str, str]:
    rows = derivation["rows"]
    directory.mkdir(parents=True, exist_ok=True)
    write_jsonl(directory / "per-candidate-status.jsonl", rows)
    csv_fields = sorted({key for row in rows for key in row})
    shared.write_csv(directory / "per-candidate-status.csv", rows, csv_fields)
    write_jsonl(directory / "provider-records.jsonl", derivation["records"])
    write_jsonl(directory / "reference-entries.jsonl", derivation["reference_entries"])
    identity_rows = [
        {
            "no_doi_index": row["no_doi_index"],
            "canonical_candidate_id": row["canonical_candidate_id"],
            "terminal_lookup_status": row["terminal_lookup_status"],
            "lookup_reason": row["lookup_reason"],
            "provider_identifier": row.get("s2_paper_id") or row.get("openalex_id"),
            "metadata_attempt_receipt_ids": row["metadata_attempt_receipt_ids"],
        }
        for row in rows
    ]
    write_jsonl(directory / "identity-resolution-ledger.jsonl", identity_rows)
    summary = {
        "provider": provider,
        "canonical_no_doi_candidates": len(rows),
        "lookup_status_counts": status_counts(rows),
        "reference_status_counts": reference_counts(rows),
        "reference_entry_count": len(derivation["reference_entries"]),
        "provider_record_count": len(derivation["records"]),
    }
    write_json(directory / "summary.json", summary)
    for name, members in category_rows(rows).items():
        write_json(directory / "categories" / f"{name}.json", members)
    return derived_hashes(directory)


def provider_manifest(provider: str, derivation: dict[str, Any], replay: dict[str, Any]) -> dict[str, Any]:
    receipts = derivation["receipts"]
    body_receipts = [receipt for receipt in receipts if isinstance(receipt.get("response_body"), dict)]
    return {
        "schema_version": 1,
        "provider": provider,
        "scope_mode": "canonical-candidate-no-doi-provider-id",
        "canonical_identifier": "canonical_candidate_id",
        "input": {
            "path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
            "count": EXPECTED_INPUT_COUNT,
            "sha256": EXPECTED_INPUT_SHA256,
            "source_order_preserved": True,
        },
        "transport": {
            "attempt_receipt_count": len(receipts),
            "http_status_counts": dict(sorted(Counter(str(receipt.get("http_status")) for receipt in receipts).items())),
            "raw_response_file_count": len(body_receipts),
            "raw_response_uncompressed_byte_count": sum(int(receipt["response_body"].get("uncompressed_body_byte_count") or 0) for receipt in body_receipts),
            "guard_events_path": f"{provider}/guard-events.jsonl",
            "outer_retry_policy": "all 429 responses are persisted then requeued until a non-429 terminal outcome; non-429 transient retries are bounded",
        },
        "results": {
            "lookup_status_counts": status_counts(derivation["rows"]),
            "reference_status_counts": reference_counts(derivation["rows"]),
            "provider_record_count": len(derivation["records"]),
            "reference_entry_count": len(derivation["reference_entries"]),
        },
        "offline_replay": replay,
        "artifact_contract": {
            "raw_response_bodies_retained": True,
            "raw_request_payloads_retained": True,
            "private_tmp_is_not_a_canonical_locator": True,
        },
    }


def replay_and_finalize(candidates: list[dict[str, Any]], providers: list[str]) -> None:
    results: list[dict[str, Any]] = []
    for provider in providers:
        checkpoint = OUTPUT_ROOT / provider / "checkpoint-state.json"
        if not checkpoint.is_file() or read_json(checkpoint).get("terminal") is not True:
            raise CaptureError(f"cannot replay before terminal checkpoint: {provider}")
        first = s2_derived(candidates) if provider == "semantic-scholar" else openalex_derived(candidates)
        normalized_dir = OUTPUT_ROOT / provider / "normalized"
        normalized_hashes = write_derivation(provider, first, normalized_dir)
        second = s2_derived(candidates) if provider == "semantic-scholar" else openalex_derived(candidates)
        replay_dir = OUTPUT_ROOT / provider / "replay"
        replay_hashes = write_derivation(provider, second, replay_dir)
        paths = sorted(set(normalized_hashes) | set(replay_hashes))
        comparison = {
            "provider": provider,
            "network_calls": 0,
            "byte_for_byte_match": all(normalized_hashes.get(path) == replay_hashes.get(path) for path in paths),
            "files": [
                {"path": path, "normalized_sha256": normalized_hashes.get(path), "replay_sha256": replay_hashes.get(path), "match": normalized_hashes.get(path) == replay_hashes.get(path)}
                for path in paths
            ],
        }
        write_json(OUTPUT_ROOT / provider / "replay-comparison.json", comparison)
        write_json(OUTPUT_ROOT / provider / "run-manifest.json", provider_manifest(provider, first, comparison))
        results.append({"provider": provider, "derivation": first, "comparison": comparison})
    gates = []
    for result in results:
        rows = result["derivation"]["rows"]
        bad_statuses = {"terminal_failure", "authorization_blocked", "identity_collision", "retry_exhausted"}
        gate = {
            "provider": result["provider"],
            "exactly_38_final_rows": len(rows) == EXPECTED_INPUT_COUNT,
            "no_terminal_provider_failure": not any(row.get("terminal_lookup_status") in bad_statuses for row in rows),
            "offline_replay_byte_for_byte": result["comparison"]["byte_for_byte_match"] is True,
        }
        gates.append({"provider": result["provider"], "checks": gate, "passed": all(gate.values())})
    INPUT_SUMMARY_PATH.read_bytes()  # fail closed if the full 842-node input summary is absent
    manifest = {
        "schema_version": 1,
        "kind": "canonical-candidate-no-doi-provider-source-rerun",
        "scope_mode": "provider-id-only-for-no-doi-candidates",
        "canonical_identifier": "canonical_candidate_id",
        "input": {
            "path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
            "count": EXPECTED_INPUT_COUNT,
            "sha256": EXPECTED_INPUT_SHA256,
        },
        "full_candidate_input_summary": INPUT_SUMMARY_PATH.relative_to(REPO_ROOT).as_posix(),
        "provider_lanes": providers,
        "provider_run_manifests": [f"{provider}/run-manifest.json" for provider in providers],
        "replay_comparisons": [f"{provider}/replay-comparison.json" for provider in providers],
        "integration_contract": "These 38 no-DOI provider-ID records are joined with the separately recaptured 804 DOI source records only by canonical_candidate_id.",
    }
    write_json(OUTPUT_ROOT / "manifest.json", manifest)
    acceptance = {
        "schema_version": 1,
        "passed": all(gate["passed"] for gate in gates),
        "provider_gates": gates,
        "meaning": "unavailable_no_identifier is an explicit source-input limitation; provider authorization, terminal failure, retry exhaustion, and identity collision cannot pass",
    }
    write_json(OUTPUT_ROOT / "acceptance.json", acceptance)
    scan = shared.secret_scan(scan_root=OUTPUT_ROOT, excluded_paths={"secret-scan.json"})
    acceptance["secret_scan_zero_hits"] = scan["hit_count"] == 0
    acceptance["passed"] = acceptance["passed"] and acceptance["secret_scan_zero_hits"]
    write_json(OUTPUT_ROOT / "acceptance.json", acceptance)
    write_json(OUTPUT_ROOT / "run-summary.json", {
        "schema_version": 1,
        "status": "ready_for_integration" if acceptance["passed"] else "source_capture_failed_acceptance",
        "input_count": EXPECTED_INPUT_COUNT,
        "input_sha256": EXPECTED_INPUT_SHA256,
        "providers": [
            {
                "provider": result["provider"],
                "lookup_status_counts": status_counts(result["derivation"]["rows"]),
                "reference_entry_count": len(result["derivation"]["reference_entries"]),
                "offline_replay_byte_for_byte_match": result["comparison"]["byte_for_byte_match"],
            }
            for result in results
        ],
        "secret_scan": scan,
        "acceptance": acceptance,
    })
    final_scan = shared.secret_scan(scan_root=OUTPUT_ROOT, excluded_paths={"secret-scan.json"})
    if final_scan["hit_count"] != scan["hit_count"]:
        raise CaptureError("secret scan changed during sealing")
    write_json(OUTPUT_ROOT / "secret-scan.json", final_scan)
    shared.generate_integrity_files()
    if not acceptance["passed"]:
        raise CaptureError("no-DOI provider source capture did not pass acceptance")


def preflight(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    shared.append_sys_path(shared.S2_SCRIPTS)
    shared.append_sys_path(shared.OPENALEX_SCRIPTS)
    from s2_env import load_s2_api_key  # type: ignore
    from openalex_env import load_openalex_api_key  # type: ignore

    return {
        "input_count": len(candidates),
        "input_sha256_matches": sha256_bytes(INPUT_PATH.read_bytes()) == EXPECTED_INPUT_SHA256,
        "s2_key_loaded": bool(load_s2_api_key(shared.ENV_PATH, environ={})),
        "openalex_key_loaded": bool(load_openalex_api_key(shared.ENV_PATH, environ={})),
        "s2_provider_id_candidates": sum(bool(candidate["s2_paper_ids"]) for candidate in candidates),
        "openalex_provider_id_candidates": sum(bool(candidate["openalex_ids"]) for candidate in candidates),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=(*PROVIDERS, "all"), default="all")
    parser.add_argument("--run", action="store_true", help="perform guarded live provider requests")
    parser.add_argument("--replay", action="store_true", help="rebuild normalized outputs from raw provider bodies only")
    parser.add_argument("--preflight", action="store_true", help="verify frozen input and credentials without a network call")
    args = parser.parse_args()
    if not any((args.run, args.replay, args.preflight)):
        parser.error("choose at least one of --run, --replay, or --preflight")
    configure_shared_runtime()
    try:
        candidates = load_candidates()
        selected = list(PROVIDERS) if args.provider == "all" else [args.provider]
        if args.preflight:
            print(json.dumps(preflight(candidates), sort_keys=True))
        if args.run:
            for provider in selected:
                if provider == "semantic-scholar":
                    asyncio.run(run_s2(candidates))
                else:
                    run_openalex(candidates)
                print(f"provider={provider} live_run=terminal_checkpoint")
        if args.replay:
            replay_and_finalize(candidates, selected)
            print("offline_replay=complete")
    except (CaptureError, shared.RunError) as exc:
        print(f"canonical_candidate_no_doi_capture_error={exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
