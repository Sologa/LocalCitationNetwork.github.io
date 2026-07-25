#!/usr/bin/env python3
"""Durable, guarded capture and offline replay for the 804-DOI provider rerun.

This program deliberately uses the official HTTP endpoints through the shared
``api_guard`` transport patches.  The installed Python environment does not
ship the optional Semantic Scholar or habanero wrappers; using guarded httpx
lets this harness retain exact response content while keeping one process and
one guard-managed request lane per provider.

No credentials, authorization headers, or full provider JSON are printed.
All provider bodies are written below the stable evidence root as gzip files.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / "evidence" / "induced-citation-network" / "full-provider-rerun"
# The normal final package stays at DEFAULT_EVIDENCE_ROOT.  A controller may
# select a second, repository-contained root for a separately auditable source
# capture without mutating this default or the canonical 804-DOI input.
EVIDENCE_ROOT = DEFAULT_EVIDENCE_ROOT
INPUT_PATH = REPO_ROOT / "data" / "induced-citation-network" / "input" / "doi_set.txt"
ENV_PATH = Path("/Users/xjp/Desktop/Paper_DB/API/.env")
RUNTIME_SCRIPTS = Path("/Users/xjp/.codex/skills/scholarly-api-runtime/scripts")
S2_SCRIPTS = Path("/Users/xjp/.codex/skills/semantic-scholar-api-wrapper/scripts")
CROSSREF_SCRIPTS = Path("/Users/xjp/.codex/skills/crossref-api-wrapper/scripts")
OPENALEX_SCRIPTS = Path("/Users/xjp/.codex/skills/openalex-api-wrapper/scripts")

EXPECTED_INPUT_SHA256 = "d5f79be44575a7f32bf25b0f58dededbcfd489388e7e3ed69fd3096e99d70954"
EXPECTED_INPUT_COUNT = 804
CROSSREF_EFFECTIVE_MAILTO = "syasyunjyo@gmail.com"
PROVIDER_LANES = ("semantic-scholar", "crossref", "openalex")
PROVIDER_SELECTIONS = {
    "all": list(PROVIDER_LANES),
    "s2-openalex": ["semantic-scholar", "openalex"],
}
OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT = ".capture-incidents/openalex-concurrent-process-overlap"

S2_METADATA_FIELDS = [
    "paperId",
    "externalIds",
    "title",
    "year",
    "authors",
    "referenceCount",
    "references.paperId",
]
S2_REFERENCE_FIELDS = ["paperId", "externalIds"]
CROSSREF_FIELDS = [
    "DOI",
    "title",
    "author",
    "issued",
    "container-title",
    "reference",
    "reference-count",
    "type",
]
OPENALEX_FIELDS = [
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
OPENALEX_BATCH_LIMIT = 100
OPENALEX_MAX_URL_LENGTH = 7500
ALLOWLISTED_RESPONSE_HEADERS = {
    "retry-after",
    "x-rate-limit-limit",
    "x-rate-limit-interval",
    "x-concurrency-limit",
    "x-api-pool",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-credits-used",
    "x-ratelimit-reset",
    "content-type",
    "content-length",
}
TRANSIENT_STATUSES = {408, 425, 500, 502, 503, 504}
AUTH_BLOCK_STATUSES = {401, 403}
MAX_NON_429_ATTEMPTS = 5
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)


class RunError(RuntimeError):
    """A deterministic failure that should never be mistaken for a provider miss."""


@dataclass(frozen=True)
class FileInfo:
    path: str
    sha256: str
    byte_count: int
    body_sha256: str | None = None
    body_byte_count: int | None = None


@dataclass
class AttemptResult:
    receipt: dict[str, Any]
    status: int | None
    body: bytes | None
    redirect_url: str | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    if pretty:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    return text.encode("utf-8")


def relpath(path: Path) -> str:
    return path.resolve().relative_to(EVIDENCE_ROOT.resolve()).as_posix()


def configure_evidence_root(value: str | Path) -> Path:
    """Select a stable, repository-contained evidence root for this process.

    This is intentionally process-local: a second capture cannot silently
    redirect the historical default package, and any caller must make the new
    root explicit in its command line and final manifest.
    """
    candidate = Path(value).expanduser().resolve()
    try:
        candidate.relative_to(REPO_ROOT.resolve())
    except ValueError as exc:
        raise RunError("evidence root must remain inside this repository") from exc
    global EVIDENCE_ROOT
    EVIDENCE_ROOT = candidate
    return candidate


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def write_atomic_bytes(path: Path, payload: bytes) -> None:
    ensure_parent(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def write_json(path: Path, value: Any, *, pretty: bool = True) -> None:
    write_atomic_bytes(path, canonical_json_bytes(value, pretty=pretty))


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    lines = b"".join(canonical_json_bytes(row, pretty=False) for row in rows)
    write_atomic_bytes(path, lines)


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    ensure_parent(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(row.get(key)) for key in fieldnames})
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def gzip_write(path: Path, body: bytes) -> FileInfo:
    # mtime=0 makes the stored compressed representation reproducible from the
    # same provider bytes, while the receipt records both compressed and body
    # hashes independently.
    stored = gzip.compress(body, mtime=0)
    write_atomic_bytes(path, stored)
    return FileInfo(
        path=relpath(path),
        sha256=sha256_bytes(stored),
        byte_count=len(stored),
        body_sha256=sha256_bytes(body),
        body_byte_count=len(body),
    )


def gzip_read(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())


def normalize_doi(value: Any) -> str | None:
    if value is None:
        return None
    doi = str(value).strip()
    doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE)
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    doi = doi.strip().lower()
    return doi or None


def normalize_openalex_work_id(value: Any) -> str | None:
    """Normalize an OpenAlex Work identifier without accepting arbitrary IDs."""
    if value is None:
        return None
    work_id = str(value).strip()
    work_id = re.sub(r"^https?://openalex\.org/", "", work_id, flags=re.IGNORECASE)
    if not re.fullmatch(r"W\d+", work_id, flags=re.IGNORECASE):
        return None
    return work_id.upper()


def valid_doi(value: str | None) -> bool:
    return bool(value and DOI_RE.match(value))


def load_canonical_input() -> list[str]:
    raw = INPUT_PATH.read_bytes()
    actual_sha = sha256_bytes(raw)
    lines = raw.decode("utf-8").splitlines()
    if len(lines) != EXPECTED_INPUT_COUNT:
        raise RunError(f"canonical input count mismatch: expected {EXPECTED_INPUT_COUNT}, got {len(lines)}")
    if actual_sha != EXPECTED_INPUT_SHA256:
        raise RunError("canonical input sha256 mismatch")
    normalized = [normalize_doi(line) for line in lines]
    if any(not valid_doi(doi) for doi in normalized):
        raise RunError("canonical input contains an invalid DOI")
    if len(set(normalized)) != EXPECTED_INPUT_COUNT:
        raise RunError("canonical input DOI universe is not unique")
    return [doi for doi in normalized if doi]


def input_manifest(dois: list[str]) -> dict[str, Any]:
    raw = INPUT_PATH.read_bytes()
    return {
        "schema_version": 1,
        "canonical_input_path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
        "count": len(dois),
        "sha256": sha256_bytes(raw),
        "source_order_preserved": True,
        "node_universe_expansion_allowed": False,
        "ordered_dois": [{"input_index": index, "doi": doi} for index, doi in enumerate(dois, start=1)],
    }


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RunError(f"invalid JSONL in {path} line {line_number}") from exc
        if not isinstance(parsed, dict):
            raise RunError(f"non-object JSONL record in {path} line {line_number}")
        rows.append(parsed)
    return rows


def allowlisted_headers(headers: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in headers.items():
        lowered = str(name).lower()
        if lowered in ALLOWLISTED_RESPONSE_HEADERS:
            result[lowered] = str(value)
    return dict(sorted(result.items()))


def retry_after_seconds(headers: dict[str, str], retry_number: int) -> float:
    raw = headers.get("retry-after")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                return max(0.0, (parsedate_to_datetime(raw).astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    # Persisted outer requeue pacing.  It is intentionally conservative and
    # capped; 429 has no terminal retry cap and will return to this scheduler.
    return float(min(300, 5 * (2 ** min(retry_number, 6))))


def later_iso(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sleep_until(value: str | None) -> None:
    if not value:
        return
    while True:
        remaining = (parse_utc(value) - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            return
        # Wake periodically so an interrupted process leaves an intelligible,
        # resume-ready state rather than a hidden long sleep.
        time.sleep(min(remaining, 60.0))


class ProviderStore:
    def __init__(self, provider: str, dois: list[str]) -> None:
        self.provider = provider
        self.dois = dois
        self.root = EVIDENCE_ROOT / provider
        self.state_path = self.root / "checkpoint-state.json"
        self.receipts_path = self.root / "request-attempt-receipts.jsonl"
        self.guard_events_path = self.root / "guard-events.jsonl"
        self._attempts: defaultdict[str, int] = defaultdict(int)
        for receipt in read_jsonl(self.receipts_path):
            logical_id = receipt.get("logical_request_id")
            attempt = receipt.get("attempt")
            if isinstance(logical_id, str) and isinstance(attempt, int):
                self._attempts[logical_id] = max(self._attempts[logical_id], attempt)

    def initialize(self, provider_details: dict[str, Any]) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        if self.state_path.exists():
            state = read_json(self.state_path)
            if state.get("provider") != self.provider:
                raise RunError(f"provider checkpoint mismatch at {self.state_path}")
            if state.get("input_sha256") != EXPECTED_INPUT_SHA256:
                raise RunError(f"input hash mismatch in provider checkpoint for {self.provider}")
            return state
        state = {
            "schema_version": 1,
            "provider": self.provider,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "input_sha256": EXPECTED_INPUT_SHA256,
            "input_count": len(self.dois),
            "provider_details": provider_details,
            "metadata": {},
            "references": {},
            "terminal": False,
        }
        self.save_state(state)
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        state["updated_at"] = utc_now()
        write_json(self.state_path, state)

    def next_attempt(self, logical_id: str) -> int:
        return self._attempts[logical_id] + 1

    def append_receipt(self, receipt: dict[str, Any]) -> None:
        ensure_parent(self.receipts_path)
        with self.receipts_path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json_bytes(receipt, pretty=False).decode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        logical_id = receipt["logical_request_id"]
        self._attempts[logical_id] = max(self._attempts[logical_id], int(receipt["attempt"]))

    def request_artifact(self, logical_id: str, attempt: int, request_payload: dict[str, Any]) -> FileInfo:
        path = self.root / "raw" / "requests" / logical_id / f"attempt-{attempt:04d}.json.gz"
        return gzip_write(path, canonical_json_bytes(request_payload, pretty=False))

    def response_artifact(self, logical_id: str, attempt: int, body: bytes) -> FileInfo:
        path = self.root / "raw" / "responses" / logical_id / f"attempt-{attempt:04d}.body.gz"
        return gzip_write(path, body)


def archive_openalex_overlap_incident() -> None:
    """Recoverably archive a known concurrent-process OpenAlex capture incident.

    The initial sandbox process continued after its controller session was lost,
    then overlapped with the authorized network process.  Its attempts cannot
    be silently deleted or mixed into the canonical final lane: duplicate
    logical/attempt IDs would make the receipt contract ambiguous.  This helper
    moves the exact unmodified capture below a stable hidden audit root and
    records lossless relocation/checksum metadata before a clean single-process
    recapture is started at ``openalex/``.
    """
    source = EVIDENCE_ROOT / "openalex"
    incident_root = EVIDENCE_ROOT / OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT
    receipts_path = source / "request-attempt-receipts.jsonl"
    if not source.is_dir() or not receipts_path.is_file():
        raise RunError("openalex_overlap_incident_source_missing")
    if incident_root.exists():
        raise RunError("openalex_overlap_incident_destination_already_exists")
    receipts = read_jsonl(receipts_path)
    if not receipts:
        raise RunError("openalex_overlap_incident_has_no_receipts")
    original_files = [path for path in sorted(source.rglob("*")) if path.is_file() and not path.name.endswith(".tmp")]
    retained_files: list[dict[str, Any]] = []
    for path in original_files:
        relative = path.relative_to(source).as_posix()
        retained_files.append(
            {
                "original_path": f"openalex/{relative}",
                "relocated_path": f"{OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT}/{relative}",
                "sha256": sha256_bytes(path.read_bytes()),
                "byte_count": path.stat().st_size,
            }
        )
    descriptor_paths: dict[str, dict[str, Any]] = {}
    receipt_descriptor_counts: Counter[str] = Counter()
    for receipt in receipts:
        for descriptor_name in ("raw_request_payload", "raw_request_body", "response_body"):
            descriptor = receipt.get(descriptor_name)
            if descriptor is None:
                continue
            if not isinstance(descriptor, dict) or not isinstance(descriptor.get("artifact_path"), str):
                raise RunError("openalex_overlap_incident_invalid_descriptor")
            original_path = descriptor["artifact_path"]
            if not original_path.startswith("openalex/"):
                raise RunError("openalex_overlap_incident_descriptor_prefix_mismatch")
            path = EVIDENCE_ROOT / original_path
            if not path.is_file():
                raise RunError("openalex_overlap_incident_descriptor_file_missing")
            previous = descriptor_paths.get(original_path)
            if previous is not None and previous != descriptor:
                raise RunError("openalex_overlap_incident_descriptor_collision")
            descriptor_paths[original_path] = descriptor
            receipt_descriptor_counts[original_path] += 1
    duplicate_receipt_ids = {
        receipt_id: count
        for receipt_id, count in Counter(str(receipt.get("receipt_id")) for receipt in receipts).items()
        if count > 1
    }
    if not duplicate_receipt_ids:
        raise RunError("openalex_overlap_incident_requires_duplicate_receipts")
    incident_root.parent.mkdir(parents=True, exist_ok=True)
    source.rename(incident_root)
    write_json(
        incident_root / "incident-manifest.json",
        {
            "schema_version": 1,
            "kind": "openalex-concurrent-process-overlap",
            "provider": "openalex",
            "canonical_final_provider_root": "openalex/",
            "incident_root": OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT,
            "original_artifact_path_prefix": "openalex/",
            "relocation_rule": "replace original openalex/ prefix with incident_root/; source bytes are unmodified",
            "reason": "controller session loss allowed a sandbox process and the authorized network process to overlap; duplicate logical request and attempt identifiers make this capture non-canonical",
            "resolution": "all attempts and raw artifacts are retained here; a new single-process OpenAlex capture at canonical_final_provider_root is required before finalization",
            "receipt_file": {
                "original_path": "openalex/request-attempt-receipts.jsonl",
                "relocated_path": f"{OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT}/request-attempt-receipts.jsonl",
                "sha256": sha256_bytes((incident_root / "request-attempt-receipts.jsonl").read_bytes()),
                "byte_count": (incident_root / "request-attempt-receipts.jsonl").stat().st_size,
            },
            "receipt_count": len(receipts),
            "http_status_counts": count_values(receipts, "http_status"),
            "duplicate_receipt_ids": duplicate_receipt_ids,
            "descriptor_relocations": [
                {
                    "original_artifact_path": original_path,
                    "relocated_artifact_path": f"{OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT}/{original_path.removeprefix('openalex/')}",
                    "receipt_reference_count": receipt_descriptor_counts[original_path],
                    "descriptor": descriptor_paths[original_path],
                }
                for original_path in sorted(descriptor_paths)
            ],
            "retained_files": retained_files,
        },
    )


def append_sys_path(path: Path) -> None:
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)


def install_guard(provider: str, events_path: Path, *, interval_seconds: float | None = None) -> None:
    append_sys_path(RUNTIME_SCRIPTS)
    from api_guard import install_api_guard  # type: ignore

    override: dict[str, dict[str, Any]] = {provider: {"max_retries": 0}}
    if interval_seconds is not None:
        override[provider]["interval_seconds"] = interval_seconds
    # Guard-level retries are deliberately disabled: every HTTP attempt must be
    # captured by this durable outer scheduler, including every 429 body.
    install_api_guard(providers=(provider,), policy_overrides=override, events_path=str(events_path))


def uninstall_guard() -> None:
    """Reset api_guard between provider lanes when one CLI invocation runs both."""
    try:
        from api_guard import uninstall_api_guard  # type: ignore

        uninstall_api_guard()
    except ImportError:
        return


def response_file_dict(info: FileInfo) -> dict[str, Any]:
    return {
        "artifact_path": info.path,
        "stored_file_sha256": info.sha256,
        "stored_file_byte_count": info.byte_count,
        "uncompressed_body_sha256": info.body_sha256,
        "uncompressed_body_byte_count": info.body_byte_count,
    }


def request_file_dict(info: FileInfo) -> dict[str, Any]:
    return {
        "artifact_path": info.path,
        "stored_file_sha256": info.sha256,
        "stored_file_byte_count": info.byte_count,
        "uncompressed_body_sha256": info.body_sha256,
        "uncompressed_body_byte_count": info.body_byte_count,
    }


def make_receipt(
    *,
    store: ProviderStore,
    logical_id: str,
    logical_kind: str,
    attempt: int,
    method: str,
    host: str,
    path: str,
    request_payload: dict[str, Any],
    start: str,
    end: str,
    status: int | None,
    headers: dict[str, str],
    wire_request_body: bytes | None,
    body: bytes | None,
    retry_action: str,
    retry_delay: float | None,
    exception_type: str | None = None,
    redirect_target: dict[str, str] | None = None,
    response_capture_mode: str = "httpx response.content with Accept-Encoding: identity",
) -> dict[str, Any]:
    request_info = store.request_artifact(logical_id, attempt, request_payload)
    request_body: dict[str, Any] | None = None
    if wire_request_body is not None:
        request_body_info = gzip_write(
            store.root / "raw" / "request-bodies" / logical_id / f"attempt-{attempt:04d}.body.gz",
            wire_request_body,
        )
        request_body = request_file_dict(request_body_info)
    response: dict[str, Any] | None = None
    if body is not None:
        response_info = store.response_artifact(logical_id, attempt, body)
        response = {
            **response_file_dict(response_info),
            "capture_mode": response_capture_mode,
        }
    receipt = {
        "schema_version": 1,
        "receipt_id": f"{logical_id}:attempt-{attempt:04d}",
        "provider": store.provider,
        "logical_request_id": logical_id,
        "logical_request_kind": logical_kind,
        "attempt": attempt,
        "method": method,
        "host": host,
        "path": path,
        "sanitized_request": request_payload,
        "raw_request_payload": request_file_dict(request_info),
        "raw_request_body": request_body,
        "started_at": start,
        "ended_at": end,
        "http_status": status,
        "allowlisted_response_headers": headers,
        "response_body": response,
        "retry_action": retry_action,
        "retry_delay_seconds": retry_delay,
        "next_eligible_at": later_iso(retry_delay) if retry_delay is not None else None,
        "exception_type": exception_type,
        "redirect_target": redirect_target,
    }
    store.append_receipt(receipt)
    return receipt


def outcome_for_status(status: int | None, retry_number: int) -> tuple[str, float | None]:
    if status is None:
        if retry_number < MAX_NON_429_ATTEMPTS:
            return "requeued_transport_exception", retry_after_seconds({}, retry_number)
        return "terminal_transport_exception", None
    if 200 <= status < 300:
        return "terminal_success", None
    if status == 429:
        return "requeued_429", None  # caller fills header-aware delay
    if status in TRANSIENT_STATUSES:
        if retry_number < MAX_NON_429_ATTEMPTS:
            return "requeued_transient", retry_after_seconds({}, retry_number)
        return "terminal_transient_failure", None
    if status in AUTH_BLOCK_STATUSES:
        return "terminal_authorization_blocked", None
    return "terminal_http_failure", None


def latest_receipt_by_logical(receipts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for receipt in receipts:
        logical = receipt.get("logical_request_id")
        if isinstance(logical, str):
            grouped[logical].append(receipt)
    for values in grouped.values():
        values.sort(key=lambda item: int(item.get("attempt", 0)))
    return grouped


def last_success(receipts: list[dict[str, Any]]) -> dict[str, Any] | None:
    for receipt in reversed(receipts):
        status = receipt.get("http_status")
        if isinstance(status, int) and 200 <= status < 300:
            return receipt
    return None


def parse_json_body(receipt: dict[str, Any]) -> Any:
    response = receipt.get("response_body")
    if not isinstance(response, dict):
        raise RunError(f"receipt has no response body: {receipt.get('receipt_id')}")
    artifact = response.get("artifact_path")
    if not isinstance(artifact, str):
        raise RunError(f"receipt has no response artifact path: {receipt.get('receipt_id')}")
    try:
        return json.loads(gzip_read(EVIDENCE_ROOT / artifact).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunError(f"invalid JSON response body at {artifact}") from exc


def is_s2_null_data_page(payload: Any) -> bool:
    """Recognize S2's explicit, valid-but-unavailable references envelope."""
    return isinstance(payload, dict) and "data" in payload and payload.get("data") is None


def receipt_by_id(provider: str, receipt_id: str | None) -> dict[str, Any] | None:
    if not isinstance(receipt_id, str):
        return None
    for receipt in reversed(read_jsonl(EVIDENCE_ROOT / provider / "request-attempt-receipts.jsonl")):
        if receipt.get("receipt_id") == receipt_id:
            return receipt
    return None


def extract_s2_batch_records(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    return None


def coerce_s2_paper(raw: Any, expected_doi: str) -> tuple[str, dict[str, Any] | None, str | None]:
    if raw is None:
        return "not_found", None, "batch_null"
    if not isinstance(raw, dict):
        return "terminal_failure", None, "batch_record_not_object"
    paper_id = raw.get("paperId")
    external_ids = raw.get("externalIds") if isinstance(raw.get("externalIds"), dict) else {}
    returned_doi = normalize_doi(external_ids.get("DOI"))
    if not isinstance(paper_id, str) or not paper_id.strip():
        return "terminal_failure", None, "missing_s2_paper_id"
    if returned_doi != expected_doi:
        return "identity_collision", None, "returned_doi_mismatch"
    return "resolved", raw, None


def map_s2_batch_records(batch: list[Any] | None, positions: list[int], dois: list[str]) -> dict[int, tuple[str, dict[str, Any] | None, str | None]]:
    """Reconcile a batch by DOI, retaining positional null as not-found evidence.

    The API normally returns one list element per requested ID, but the durable
    normalizer must not silently depend on that ordering.  A reordering is
    harmless when each returned DOI maps uniquely to this exact batch; an
    unmatched or duplicate DOI claim fails closed.
    """
    output: dict[int, tuple[str, dict[str, Any] | None, str | None]] = {}
    if not isinstance(batch, list):
        for input_index in positions:
            output[input_index] = ("terminal_failure", None, "s2_batch_response_not_list")
        return output
    expected = {dois[input_index - 1]: input_index for input_index in positions}
    candidates: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in batch:
        if not isinstance(raw, dict):
            continue
        external_ids = raw.get("externalIds") if isinstance(raw.get("externalIds"), dict) else {}
        returned_doi = normalize_doi(external_ids.get("DOI"))
        if returned_doi in expected:
            candidates[returned_doi].append(raw)
    for array_index, input_index in enumerate(positions):
        doi = dois[input_index - 1]
        claimed = candidates.get(doi, [])
        if len(claimed) == 1:
            output[input_index] = coerce_s2_paper(claimed[0], doi)
        elif len(claimed) > 1:
            output[input_index] = ("identity_collision", None, "duplicate_returned_doi_in_batch")
        else:
            positional = batch[array_index] if array_index < len(batch) else "__cardinality_failure__"
            status, paper, reason = coerce_s2_paper(positional, doi)
            if positional is None:
                output[input_index] = (status, paper, reason)
            elif status == "identity_collision":
                output[input_index] = ("terminal_failure", None, "unmatched_returned_doi_in_batch")
            else:
                output[input_index] = (status, paper, reason)
    return output


def normalize_s2_reference_entry(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    candidate = value.get("citedPaper") if isinstance(value.get("citedPaper"), dict) else value
    if not isinstance(candidate, dict):
        return None
    paper_id = candidate.get("paperId")
    external_ids = candidate.get("externalIds") if isinstance(candidate.get("externalIds"), dict) else {}
    return {
        "paperId": paper_id if isinstance(paper_id, str) and paper_id.strip() else None,
        "externalIds": external_ids,
    }


async def send_s2_attempt(
    *,
    store: ProviderStore,
    client: Any,
    logical_id: str,
    logical_kind: str,
    method: str,
    path: str,
    params: dict[str, Any],
    body: bytes | None,
    headers: dict[str, str],
    request_payload: dict[str, Any],
    retry_number: int,
) -> AttemptResult:
    attempt = store.next_attempt(logical_id)
    start = utc_now()
    status: int | None = None
    response_headers: dict[str, str] = {}
    response_body: bytes | None = None
    exception_type: str | None = None
    try:
        response = await client.request(
            method,
            "https://api.semanticscholar.org" + path,
            params=params,
            content=body,
            headers=headers,
        )
        status = int(response.status_code)
        response_headers = allowlisted_headers(response.headers)
        response_body = bytes(response.content)
    except Exception as exc:  # transport errors must be receipts too
        exception_type = type(exc).__name__
    end = utc_now()
    action, delay = outcome_for_status(status, retry_number)
    if action.startswith("requeued_"):
        delay = retry_after_seconds(response_headers, retry_number)
    receipt = make_receipt(
        store=store,
        logical_id=logical_id,
        logical_kind=logical_kind,
        attempt=attempt,
        method=method,
        host="api.semanticscholar.org",
        path=path,
        request_payload=request_payload,
        start=start,
        end=end,
        status=status,
        headers=response_headers,
        wire_request_body=body,
        body=response_body,
        retry_action=action,
        retry_delay=delay,
        exception_type=exception_type,
    )
    return AttemptResult(receipt=receipt, status=status, body=response_body)


def crossref_redirect_url(location: str | None) -> tuple[str | None, dict[str, str] | None]:
    """Allow only a same-host /works redirect and strip any query string.

    Redirects are followed by the outer scheduler as a separately receipted
    HTTP attempt; never let an HTTP client hide an intermediate hop.
    """
    if not isinstance(location, str) or not location.strip():
        return None, None
    candidate = urljoin("https://api.crossref.org", location)
    parsed = urlsplit(candidate)
    if parsed.scheme != "https" or parsed.hostname != "api.crossref.org" or not parsed.path.startswith("/works/"):
        return None, None
    target = urlunsplit(("https", "api.crossref.org", parsed.path, "", ""))
    return target, {"host": "api.crossref.org", "path": parsed.path}


def crossref_verified_redirect_alias(attempts: list[dict[str, Any]], success: dict[str, Any], input_doi: str, returned_doi: str | None) -> bool:
    """Accept only a captured same-host redirect as an alias proof.

    A generic Crossref DOI mismatch remains a fail-closed identity collision.
    The alias exception retains the input DOI as the closed-set node identity.
    """
    if returned_doi is None or returned_doi == input_doi:
        return False
    request = success.get("sanitized_request")
    if not isinstance(request, dict) or request.get("route_variant") != "same_host_allowlisted_redirect":
        return False
    success_path = success.get("path")
    for attempt in attempts:
        target = attempt.get("redirect_target")
        if (
            attempt.get("retry_action") == "requeued_redirect"
            and isinstance(target, dict)
            and target.get("host") == "api.crossref.org"
            and target.get("path") == success_path
        ):
            return True
    return False


def send_crossref_attempt(
    *,
    store: ProviderStore,
    httpx: Any,
    logical_id: str,
    request_payload: dict[str, Any],
    url: str,
    headers: dict[str, str],
    retry_number: int,
) -> AttemptResult:
    attempt = store.next_attempt(logical_id)
    start = utc_now()
    status: int | None = None
    response_headers: dict[str, str] = {}
    response_body: bytes | None = None
    exception_type: str | None = None
    redirect_url: str | None = None
    redirect_target: dict[str, str] | None = None
    try:
        # api_guard patches module-level httpx.get before this import/use.
        response = httpx.get(
            url,
            params={"mailto": CROSSREF_EFFECTIVE_MAILTO},
            headers=headers,
            timeout=30.0,
            follow_redirects=False,
        )
        status = int(response.status_code)
        response_headers = allowlisted_headers(response.headers)
        response_body = bytes(response.content)
        redirect_url, redirect_target = crossref_redirect_url(response.headers.get("location"))
    except Exception as exc:  # transport errors must be receipts too
        exception_type = type(exc).__name__
    end = utc_now()
    action, delay = outcome_for_status(status, retry_number)
    if status is not None and 300 <= status < 400 and redirect_url is not None:
        action, delay = "requeued_redirect", None
    if action.startswith("requeued_"):
        delay = retry_after_seconds(response_headers, retry_number)
        if action == "requeued_redirect":
            delay = None
    parsed_url = urlsplit(url)
    receipt = make_receipt(
        store=store,
        logical_id=logical_id,
        logical_kind="work_metadata",
        attempt=attempt,
        method="GET",
        host=parsed_url.hostname or "api.crossref.org",
        path=parsed_url.path,
        request_payload=request_payload,
        start=start,
        end=end,
        status=status,
        headers=response_headers,
        wire_request_body=None,
        body=response_body,
        retry_action=action,
        retry_delay=delay,
        exception_type=exception_type,
        redirect_target=redirect_target,
    )
    return AttemptResult(receipt=receipt, status=status, body=response_body, redirect_url=redirect_url)


def openalex_list_query(dois: list[str]) -> dict[str, str]:
    return {
        "filter": "doi:" + "|".join(dois),
        "select": ",".join(OPENALEX_FIELDS),
        "per-page": str(OPENALEX_BATCH_LIMIT),
    }


def openalex_list_url_length(dois: list[str]) -> int:
    return len("https://api.openalex.org/works?" + urlencode(openalex_list_query(dois)))


def openalex_exact_path(doi: str) -> str:
    return "/works/" + quote("https://doi.org/" + doi, safe="")


def send_openalex_attempt(
    *,
    store: ProviderStore,
    requests: Any,
    logical_id: str,
    logical_kind: str,
    path: str,
    params: dict[str, str],
    headers: dict[str, str],
    request_payload: dict[str, Any],
    retry_number: int,
) -> AttemptResult:
    """Capture one guarded OpenAlex attempt without persisting auth material."""
    attempt = store.next_attempt(logical_id)
    start = utc_now()
    status: int | None = None
    response_headers: dict[str, str] = {}
    response_body: bytes | None = None
    exception_type: str | None = None
    try:
        # api_guard patches requests.sessions.Session.request before requests is
        # imported below.  Authorization stays only in this in-memory header.
        response = requests.get(
            "https://api.openalex.org" + path,
            params=params,
            headers=headers,
            timeout=30.0,
            allow_redirects=False,
        )
        status = int(response.status_code)
        response_headers = allowlisted_headers(response.headers)
        response_body = bytes(response.content)
    except Exception as exc:  # transport errors are still durable receipts
        exception_type = type(exc).__name__
    end = utc_now()
    action, delay = outcome_for_status(status, retry_number)
    if action.startswith("requeued_"):
        delay = retry_after_seconds(response_headers, retry_number)
    receipt = make_receipt(
        store=store,
        logical_id=logical_id,
        logical_kind=logical_kind,
        attempt=attempt,
        method="GET",
        host="api.openalex.org",
        path=path,
        request_payload=request_payload,
        start=start,
        end=end,
        status=status,
        headers=response_headers,
        wire_request_body=None,
        body=response_body,
        retry_action=action,
        retry_delay=delay,
        exception_type=exception_type,
        response_capture_mode="requests response.content with Accept-Encoding: identity",
    )
    return AttemptResult(receipt=receipt, status=status, body=response_body)


def s2_metadata_tasks(state: dict[str, Any], dois: list[str]) -> list[dict[str, Any]]:
    metadata = state.setdefault("metadata", {})
    tasks: list[dict[str, Any]] = []
    for chunk_number, start in enumerate(range(0, len(dois), 500), start=1):
        positions = list(range(start + 1, min(start + 500, len(dois)) + 1))
        logical_id = f"s2-metadata-batch-{chunk_number:04d}"
        task = metadata.get(logical_id)
        if not isinstance(task, dict):
            task = {
                "logical_id": logical_id,
                "input_positions": positions,
                "status": "pending",
                "retry_number": 0,
                "next_eligible_at": None,
            }
            metadata[logical_id] = task
        tasks.append(task)
    return tasks


def s2_metadata_from_state(state: dict[str, Any], dois: list[str]) -> dict[str, Any]:
    records: dict[str, Any] = {}
    for task in state.get("metadata", {}).values():
        if not isinstance(task, dict) or task.get("status") != "complete":
            continue
        receipt_id = task.get("final_receipt_id")
        if not isinstance(receipt_id, str):
            continue
        logical_id = task.get("logical_id")
        if not isinstance(logical_id, str):
            continue
        receipts = latest_receipt_by_logical(read_jsonl(EVIDENCE_ROOT / "semantic-scholar" / "request-attempt-receipts.jsonl")).get(logical_id, [])
        success = last_success(receipts)
        if success is None:
            continue
        payload = parse_json_body(success)
        batch = extract_s2_batch_records(payload)
        positions = task.get("input_positions", [])
        if not isinstance(batch, list) or not isinstance(positions, list):
            continue
        mapping = map_s2_batch_records(batch, positions, dois)
        for input_index in positions:
            if not isinstance(input_index, int) or not (1 <= input_index <= len(dois)):
                continue
            status, paper, reason = mapping[input_index]
            records[str(input_index)] = {
                "lookup_status": status,
                "paper_id": paper.get("paperId") if paper else None,
                "reason": reason,
                "metadata_receipt_id": success.get("receipt_id"),
            }
    return records


async def run_s2(dois: list[str]) -> None:
    append_sys_path(S2_SCRIPTS)
    from s2_env import load_s2_api_key  # type: ignore

    # Passing an empty mapping guarantees this process reads the approved file,
    # rather than silently taking an unrelated shell environment value.
    api_key = load_s2_api_key(ENV_PATH, environ={})
    store = ProviderStore("semantic-scholar", dois)
    install_guard("s2", store.guard_events_path, interval_seconds=1.2)
    import httpx  # imported only after guard installation

    state = store.initialize(
        {
            "api": "Semantic Scholar Graph API",
            "credential_loader": "S2_KEY then SEMANTIC_SCHOLAR_API_KEY from approved .env",
            "api_key_loaded": bool(api_key),
            "api_key_persisted": False,
            "guard": "api_guard",
            "guard_interval_seconds": 1.2,
            "guard_concurrency": 1,
            "guard_level_retries": 0,
            "metadata_field_names": S2_METADATA_FIELDS,
            "reference_field_names": S2_REFERENCE_FIELDS,
        }
    )
    metadata_tasks = s2_metadata_tasks(state, dois)
    store.save_state(state)
    headers = {
        "x-api-key": api_key,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Content-Type": "application/json",
        "User-Agent": "LocalCitationNetwork-full-provider-rerun/1.0",
    }
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
        for task in metadata_tasks:
            if task.get("status") in {"complete", "terminal_failure", "authorization_blocked"}:
                continue
            while True:
                sleep_until(task.get("next_eligible_at"))
                positions = task["input_positions"]
                identifiers = ["DOI:" + dois[position - 1] for position in positions]
                body = canonical_json_bytes({"ids": identifiers}, pretty=False).rstrip(b"\n")
                payload = {
                    "input_positions": positions,
                    "dois": [dois[position - 1] for position in positions],
                    "field_names": S2_METADATA_FIELDS,
                    "request_body_kind": "json_ids",
                }
                result = await send_s2_attempt(
                    store=store,
                    client=client,
                    logical_id=task["logical_id"],
                    logical_kind="batch_metadata",
                    method="POST",
                    path="/graph/v1/paper/batch",
                    params={"fields": ",".join(S2_METADATA_FIELDS)},
                    body=body,
                    headers=headers,
                    request_payload=payload,
                    retry_number=int(task.get("retry_number", 0)),
                )
                action = result.receipt["retry_action"]
                if action.startswith("requeued_"):
                    task["retry_number"] = int(task.get("retry_number", 0)) + 1
                    task["next_eligible_at"] = result.receipt["next_eligible_at"]
                    task["last_receipt_id"] = result.receipt["receipt_id"]
                    store.save_state(state)
                    continue
                if action == "terminal_success":
                    try:
                        parsed = extract_s2_batch_records(json.loads((result.body or b"").decode("utf-8")))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        parsed = None
                    if not isinstance(parsed, list) or len(parsed) != len(positions):
                        task["status"] = "terminal_failure"
                        task["failure_reason"] = "s2_batch_response_cardinality_or_json"
                    else:
                        task["status"] = "complete"
                    task["final_receipt_id"] = result.receipt["receipt_id"]
                    task["next_eligible_at"] = None
                    store.save_state(state)
                    break
                task["status"] = "authorization_blocked" if action == "terminal_authorization_blocked" else "terminal_failure"
                task["failure_reason"] = action
                task["final_receipt_id"] = result.receipt["receipt_id"]
                task["next_eligible_at"] = None
                store.save_state(state)
                break

        metadata_by_index = s2_metadata_from_state(state, dois)
        state["metadata_by_input_index"] = metadata_by_index
        store.save_state(state)
        references = state.setdefault("references", {})
        for input_index, doi in enumerate(dois, start=1):
            metadata = metadata_by_index.get(str(input_index), {})
            if metadata.get("lookup_status") != "resolved":
                continue
            paper_id = metadata.get("paper_id")
            if not isinstance(paper_id, str) or not paper_id:
                continue
            ref_state = references.get(str(input_index))
            if not isinstance(ref_state, dict):
                ref_state = {
                    "input_index": input_index,
                    "doi": doi,
                    "paper_id": paper_id,
                    "next_offset": 0,
                    "seen_offsets": [],
                    "pages": [],
                    "status": "pending",
                    "retry_number": 0,
                    "next_eligible_at": None,
                }
                references[str(input_index)] = ref_state
                store.save_state(state)
            # Older interrupted captures classified a valid ``{"data": null}``
            # envelope as a terminal parsing error.  Reconcile that durable raw
            # receipt without making a duplicate live request: the endpoint was
            # reached, but this paper's reference payload is unavailable.
            if (
                ref_state.get("status") == "terminal_failure"
                and ref_state.get("failure_reason") == "s2_references_response_not_data_list"
            ):
                prior_receipt = receipt_by_id("semantic-scholar", ref_state.get("final_receipt_id"))
                try:
                    prior_payload = parse_json_body(prior_receipt) if prior_receipt else None
                except RunError:
                    prior_payload = None
                if is_s2_null_data_page(prior_payload) and prior_payload.get("next") is None:
                    offset = int(ref_state.get("next_offset", 0))
                    if not ref_state.get("pages"):
                        ref_state["pages"] = [{
                            "offset": offset,
                            "receipt_id": ref_state.get("final_receipt_id"),
                            "entry_count": None,
                            "next": None,
                            "data_state": "provider_returned_null_data",
                        }]
                    if offset not in ref_state.get("seen_offsets", []):
                        ref_state.setdefault("seen_offsets", []).append(offset)
                    ref_state["status"] = "complete"
                    ref_state.pop("failure_reason", None)
                    ref_state["reference_data_state"] = "provider_returned_null_data"
                    ref_state["retry_number"] = 0
                    ref_state["next_eligible_at"] = None
                    store.save_state(state)
            while ref_state.get("status") not in {"complete", "terminal_failure", "authorization_blocked"}:
                sleep_until(ref_state.get("next_eligible_at"))
                offset = int(ref_state.get("next_offset", 0))
                logical_id = f"s2-references-{input_index:04d}-offset-{offset:06d}"
                encoded_paper_id = quote(paper_id, safe="")
                payload = {
                    "input_index": input_index,
                    "doi": doi,
                    "s2_paper_id": paper_id,
                    "page_offset": offset,
                    "page_limit": 100,
                    "field_names": S2_REFERENCE_FIELDS,
                }
                result = await send_s2_attempt(
                    store=store,
                    client=client,
                    logical_id=logical_id,
                    logical_kind="outbound_references_page",
                    method="GET",
                    path=f"/graph/v1/paper/{encoded_paper_id}/references",
                    params={"fields": ",".join(S2_REFERENCE_FIELDS), "limit": 100, "offset": offset},
                    body=None,
                    headers={key: value for key, value in headers.items() if key != "Content-Type"},
                    request_payload=payload,
                    retry_number=int(ref_state.get("retry_number", 0)),
                )
                action = result.receipt["retry_action"]
                if action.startswith("requeued_"):
                    ref_state["retry_number"] = int(ref_state.get("retry_number", 0)) + 1
                    ref_state["next_eligible_at"] = result.receipt["next_eligible_at"]
                    ref_state["last_receipt_id"] = result.receipt["receipt_id"]
                    store.save_state(state)
                    continue
                if action != "terminal_success":
                    ref_state["status"] = "authorization_blocked" if action == "terminal_authorization_blocked" else "terminal_failure"
                    ref_state["failure_reason"] = action
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                    ref_state["next_eligible_at"] = None
                    store.save_state(state)
                    break
                try:
                    parsed = json.loads((result.body or b"").decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed = None
                page_data = parsed.get("data") if isinstance(parsed, dict) else None
                if is_s2_null_data_page(parsed) and parsed.get("next") is None:
                    ref_state["pages"].append(
                        {
                            "offset": offset,
                            "receipt_id": result.receipt["receipt_id"],
                            "entry_count": None,
                            "next": None,
                            "data_state": "provider_returned_null_data",
                        }
                    )
                    ref_state["seen_offsets"].append(offset)
                    ref_state["retry_number"] = 0
                    ref_state["next_eligible_at"] = None
                    ref_state["reference_data_state"] = "provider_returned_null_data"
                    ref_state["status"] = "complete"
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                    store.save_state(state)
                    break
                if is_s2_null_data_page(parsed):
                    ref_state["status"] = "terminal_failure"
                    ref_state["failure_reason"] = "s2_null_data_with_pagination_token"
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                    ref_state["next_eligible_at"] = None
                    store.save_state(state)
                    break
                if not isinstance(page_data, list):
                    ref_state["status"] = "terminal_failure"
                    ref_state["failure_reason"] = "s2_references_response_not_data_list"
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                    ref_state["next_eligible_at"] = None
                    store.save_state(state)
                    break
                raw_next = parsed.get("next") if isinstance(parsed, dict) else None
                next_offset: int | None
                if raw_next is None:
                    next_offset = None
                else:
                    try:
                        next_offset = int(raw_next)
                    except (TypeError, ValueError):
                        next_offset = -1
                ref_state["pages"].append(
                    {
                        "offset": offset,
                        "receipt_id": result.receipt["receipt_id"],
                        "entry_count": len(page_data),
                        "next": next_offset,
                    }
                )
                ref_state["seen_offsets"].append(offset)
                ref_state["retry_number"] = 0
                ref_state["next_eligible_at"] = None
                if next_offset is None:
                    ref_state["status"] = "complete"
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                elif next_offset < 0 or next_offset in ref_state["seen_offsets"] or next_offset <= offset:
                    ref_state["status"] = "terminal_failure"
                    ref_state["failure_reason"] = "s2_pagination_inconsistency_or_loop"
                    ref_state["final_receipt_id"] = result.receipt["receipt_id"]
                else:
                    ref_state["next_offset"] = next_offset
                store.save_state(state)
        state["terminal"] = True
        store.save_state(state)


def crossref_tasks(state: dict[str, Any], dois: list[str]) -> list[dict[str, Any]]:
    metadata = state.setdefault("metadata", {})
    tasks: list[dict[str, Any]] = []
    for input_index, doi in enumerate(dois, start=1):
        logical_id = f"crossref-work-{input_index:04d}"
        task = metadata.get(logical_id)
        if not isinstance(task, dict):
            task = {
                "logical_id": logical_id,
                "input_index": input_index,
                "doi": doi,
                "status": "pending",
                "retry_number": 0,
                "next_eligible_at": None,
            }
            metadata[logical_id] = task
        tasks.append(task)
    return tasks


def load_crossref_runtime_config() -> tuple[str | None, bool]:
    append_sys_path(CROSSREF_SCRIPTS)
    from crossref_env import load_crossref_config  # type: ignore

    # The approved file has no default CROSSREF_MAILTO in this environment.
    # Supply only the explicitly authorized run override while the loader still
    # reads optional User-Agent / Metadata Plus configuration from that file.
    config = load_crossref_config(ENV_PATH, environ={"CROSSREF_MAILTO": CROSSREF_EFFECTIVE_MAILTO})
    # The task mandates this mailto for this one run, regardless of the stored
    # default.  The optional token is read for provenance only and never sent.
    return config.user_agent, bool(config.api_token)


def run_crossref(dois: list[str]) -> None:
    configured_user_agent, optional_token_loaded = load_crossref_runtime_config()
    # api_guard's Crossref policy checks this process-local setting; it is an
    # explicit run override, not a mutation of the approved .env file.
    os.environ["CROSSREF_MAILTO"] = CROSSREF_EFFECTIVE_MAILTO
    store = ProviderStore("crossref", dois)
    install_guard("crossref", store.guard_events_path)
    import httpx  # imported only after guard installation

    state = store.initialize(
        {
            "api": "Crossref REST /works/{doi}",
            "effective_mailto": CROSSREF_EFFECTIVE_MAILTO,
            "configured_mailto_overridden_for_run": True,
            "user_agent_configured": bool(configured_user_agent),
            "optional_plus_token_loaded": optional_token_loaded,
            "optional_plus_token_sent": False,
            "guard": "api_guard",
            "guard_initial_interval_seconds": 1.0,
            "guard_concurrency": 1,
            "guard_level_retries": 0,
            "field_names": CROSSREF_FIELDS,
        }
    )
    tasks = crossref_tasks(state, dois)
    # Resume only a prior 3xx as a controlled recovery. The original redirect
    # response remains an immutable attempt receipt; this converts the task
    # back to pending so a fresh request can capture and validate Location.
    for task in tasks:
        if task.get("status") != "terminal_failure":
            continue
        prior = receipt_by_id("crossref", task.get("final_receipt_id"))
        prior_status = prior.get("http_status") if isinstance(prior, dict) else None
        if isinstance(prior_status, int) and 300 <= prior_status < 400:
            task["status"] = "pending"
            task["retry_number"] = 0
            task["next_eligible_at"] = None
            task["route_variant"] = "redirect_reprobe_after_3xx"
            task.pop("failure_reason", None)
            state["terminal"] = False
    # A previous redirect recovery may already have captured a successful
    # canonical Crossref DOI. Promote that narrow, evidenced mapping to a
    # resolved alias without issuing another live request.
    for task in tasks:
        if task.get("status") != "identity_collision":
            continue
        prior = receipt_by_id("crossref", task.get("final_receipt_id"))
        if not isinstance(prior, dict):
            continue
        try:
            payload = parse_json_body(prior)
        except RunError:
            payload = None
        message = payload.get("message") if isinstance(payload, dict) else None
        returned_doi = normalize_doi(message.get("DOI")) if isinstance(message, dict) else None
        if (
            isinstance(returned_doi, str)
            and returned_doi != task.get("doi")
            and isinstance(prior.get("sanitized_request"), dict)
            and prior["sanitized_request"].get("route_variant") == "same_host_allowlisted_redirect"
        ):
            task["status"] = "complete"
            task["identity_alias"] = {"input_doi": task.get("doi"), "provider_canonical_doi": returned_doi}
            task.pop("failure_reason", None)
    store.save_state(state)
    user_agent = configured_user_agent or "LocalCitationNetwork-full-provider-rerun/1.0"
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": user_agent,
    }
    for task in tasks:
        if task.get("status") in {"complete", "not_found", "invalid_input", "terminal_failure", "authorization_blocked", "identity_collision"}:
            continue
        while True:
            sleep_until(task.get("next_eligible_at"))
            doi = task["doi"]
            encoded = quote(doi, safe="")
            route_url = task.get("redirect_url")
            if not isinstance(route_url, str):
                route_url = "https://api.crossref.org/works/" + encoded
            payload = {
                "input_index": task["input_index"],
                "doi": doi,
                "encoded_doi_path_segment": encoded,
                "query_parameter_names": ["mailto"],
                "field_names": CROSSREF_FIELDS,
                "route_variant": task.get("route_variant", "canonical_encoded_doi_path"),
            }
            result = send_crossref_attempt(
                store=store,
                httpx=httpx,
                logical_id=task["logical_id"],
                request_payload=payload,
                url=route_url,
                headers=headers,
                retry_number=int(task.get("retry_number", 0)),
            )
            action = result.receipt["retry_action"]
            if action == "requeued_redirect":
                redirect_count = int(task.get("redirect_count", 0)) + 1
                if result.redirect_url is None or redirect_count > 3:
                    task["status"] = "terminal_failure"
                    task["failure_reason"] = "crossref_redirect_target_missing_or_loop"
                    task["final_receipt_id"] = result.receipt["receipt_id"]
                    task["next_eligible_at"] = None
                    store.save_state(state)
                    break
                task["redirect_count"] = redirect_count
                task["redirect_url"] = result.redirect_url
                task["route_variant"] = "same_host_allowlisted_redirect"
                task["next_eligible_at"] = None
                task["last_receipt_id"] = result.receipt["receipt_id"]
                store.save_state(state)
                continue
            if action.startswith("requeued_"):
                task["retry_number"] = int(task.get("retry_number", 0)) + 1
                task["next_eligible_at"] = result.receipt["next_eligible_at"]
                task["last_receipt_id"] = result.receipt["receipt_id"]
                store.save_state(state)
                continue
            status = result.status
            task["final_receipt_id"] = result.receipt["receipt_id"]
            task["next_eligible_at"] = None
            if action == "terminal_success":
                try:
                    parsed = json.loads((result.body or b"").decode("utf-8"))
                    message = parsed.get("message") if isinstance(parsed, dict) else None
                    returned_doi = normalize_doi(message.get("DOI")) if isinstance(message, dict) else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    returned_doi = None
                if returned_doi == doi:
                    task["status"] = "complete"
                elif task.get("route_variant") == "same_host_allowlisted_redirect" and isinstance(returned_doi, str):
                    task["status"] = "complete"
                    task["identity_alias"] = {"input_doi": doi, "provider_canonical_doi": returned_doi}
                else:
                    task["status"] = "identity_collision"
                    task["failure_reason"] = "crossref_returned_doi_mismatch_or_invalid_json"
            elif status == 404:
                task["status"] = "not_found"
            elif status == 400:
                task["status"] = "invalid_input"
            elif action == "terminal_authorization_blocked":
                task["status"] = "authorization_blocked"
            else:
                task["status"] = "terminal_failure"
                task["failure_reason"] = action
            store.save_state(state)
            break
    state["terminal"] = True
    store.save_state(state)


def openalex_initial_tasks(state: dict[str, Any], dois: list[str]) -> list[dict[str, Any]]:
    metadata = state.setdefault("metadata", {})
    tasks: list[dict[str, Any]] = []
    for chunk_number, start in enumerate(range(0, len(dois), OPENALEX_BATCH_LIMIT), start=1):
        positions = list(range(start + 1, min(start + OPENALEX_BATCH_LIMIT, len(dois)) + 1))
        logical_id = f"openalex-work-batch-{chunk_number:04d}"
        task = metadata.get(logical_id)
        if not isinstance(task, dict):
            task = {
                "logical_id": logical_id,
                "kind": "batch_works",
                "input_positions": positions,
                "status": "pending",
                "retry_number": 0,
                "next_eligible_at": None,
                "split_from_logical_id": None,
                "split_depth": 0,
            }
            metadata[logical_id] = task
        if task.get("input_positions") != positions or task.get("kind") not in {"batch_works", "split_work_batch"}:
            raise RunError("openalex_initial_task_resume_contract_mismatch")
        tasks.append(task)
    return tasks


def openalex_split_tasks(state: dict[str, Any], parent: dict[str, Any]) -> list[dict[str, Any]]:
    positions = parent.get("input_positions")
    if not isinstance(positions, list) or len(positions) < 2 or not all(isinstance(item, int) for item in positions):
        raise RunError("openalex_truncated_singleton_or_invalid_positions")
    midpoint = len(positions) // 2
    children: list[dict[str, Any]] = []
    metadata = state.setdefault("metadata", {})
    for child_number, child_positions in enumerate((positions[:midpoint], positions[midpoint:]), start=1):
        logical_id = f"{parent['logical_id']}-split-{child_number:02d}"
        child = metadata.get(logical_id)
        if not isinstance(child, dict):
            child = {
                "logical_id": logical_id,
                "kind": "split_work_batch",
                "input_positions": child_positions,
                "status": "pending",
                "retry_number": 0,
                "next_eligible_at": None,
                "split_from_logical_id": parent["logical_id"],
                "split_depth": int(parent.get("split_depth", 0)) + 1,
            }
            metadata[logical_id] = child
        if (
            child.get("input_positions") != child_positions
            or child.get("kind") != "split_work_batch"
            or child.get("split_from_logical_id") != parent["logical_id"]
        ):
            raise RunError("openalex_split_task_resume_contract_mismatch")
        children.append(child)
    parent["child_logical_ids"] = [child["logical_id"] for child in children]
    return children


def openalex_parse_list_payload(payload: Any, positions: list[int], dois: list[str]) -> dict[str, Any]:
    """Validate an OpenAlex list body against exactly one closed input chunk."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise RunError("openalex_list_response_missing_results")
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    meta_count = number_or_none(meta.get("count"))
    if meta_count is None:
        raise RunError("openalex_list_response_missing_meta_count")
    results = payload["results"]
    if meta_count < len(results):
        raise RunError("openalex_list_meta_count_smaller_than_results")
    expected_by_doi = {dois[input_index - 1]: input_index for input_index in positions}
    records_by_input_index: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for raw in results:
        if not isinstance(raw, dict):
            raise RunError("openalex_list_result_not_object")
        returned_doi = normalize_doi(raw.get("doi"))
        returned_id = normalize_openalex_work_id(raw.get("id"))
        if returned_doi is None:
            raise RunError("openalex_returned_record_without_doi")
        if returned_id is None:
            raise RunError("openalex_returned_record_without_id")
        input_index = expected_by_doi.get(returned_doi)
        if input_index is None:
            raise RunError("openalex_returned_unrequested_doi")
        records_by_input_index[input_index].append(raw)
    candidate_ids_by_input_index: dict[int, list[str]] = {}
    for input_index, records in records_by_input_index.items():
        candidate_id_set = {normalize_openalex_work_id(record.get("id")) for record in records}
        if None in candidate_id_set:
            raise RunError("openalex_returned_record_without_id")
        candidate_ids_by_input_index[input_index] = sorted(item for item in candidate_id_set if isinstance(item, str))
    truncated = meta_count > len(results)
    if truncated and len(positions) < 2:
        raise RunError("openalex_singleton_results_truncated")
    missing_positions = [input_index for input_index in positions if input_index not in records_by_input_index]
    return {
        "meta_count": meta_count,
        "returned_count": len(results),
        "truncated": truncated,
        "records_by_input_index": records_by_input_index,
        "candidate_ids_by_input_index": candidate_ids_by_input_index,
        "missing_positions": missing_positions,
    }


def openalex_checkpoint_analysis(parsed: dict[str, Any], positions: list[int]) -> dict[str, Any]:
    candidates = parsed["candidate_ids_by_input_index"]
    return {
        "meta_count": parsed["meta_count"],
        "returned_count": parsed["returned_count"],
        "truncated": parsed["truncated"],
        "resolved_count": sum(1 for input_index in positions if input_index in candidates),
        "not_found_count": len(parsed["missing_positions"]),
        "duplicate_input_positions": [
            input_index for input_index in positions if len(candidates.get(input_index, [])) > 1
        ],
        "candidate_provider_ids": {
            str(input_index): candidates[input_index]
            for input_index in positions
            if len(candidates.get(input_index, [])) > 1
        },
        "missing_input_positions": parsed["missing_positions"],
    }


def openalex_identity_task(state: dict[str, Any], parent: dict[str, Any], input_index: int, doi: str, candidates: list[str]) -> dict[str, Any]:
    metadata = state.setdefault("metadata", {})
    logical_id = f"openalex-identity-{input_index:04d}"
    task = metadata.get(logical_id)
    if not isinstance(task, dict):
        task = {
            "logical_id": logical_id,
            "kind": "exact_doi_identity",
            "input_index": input_index,
            "doi": doi,
            "candidate_provider_ids": candidates,
            "parent_logical_id": parent["logical_id"],
            "status": "pending",
            "retry_number": 0,
            "next_eligible_at": None,
        }
        metadata[logical_id] = task
    if (
        task.get("kind") != "exact_doi_identity"
        or task.get("input_index") != input_index
        or task.get("doi") != doi
        or task.get("candidate_provider_ids") != candidates
        or task.get("parent_logical_id") != parent["logical_id"]
    ):
        raise RunError("openalex_identity_task_resume_contract_mismatch")
    return task


def openalex_validate_exact_payload(payload: Any, doi: str, candidates: list[str]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise RunError("openalex_identity_response_not_object")
    returned_doi = normalize_doi(payload.get("doi"))
    returned_id = normalize_openalex_work_id(payload.get("id"))
    if returned_doi != doi or returned_id not in candidates:
        raise RunError("openalex_identity_singleton_mismatch")
    return {
        "returned_doi": returned_doi,
        "returned_provider_id": returned_id,
        "candidate_provider_ids": candidates,
    }


def run_openalex(dois: list[str]) -> None:
    append_sys_path(OPENALEX_SCRIPTS)
    from openalex_env import load_openalex_api_key  # type: ignore

    api_key = load_openalex_api_key(ENV_PATH, environ={})
    store = ProviderStore("openalex", dois)
    install_guard("openalex", store.guard_events_path, interval_seconds=1.0)
    import requests  # imported only after api_guard installation

    state = store.initialize(
        {
            "api": "OpenAlex REST /works",
            "credential_loader": "OA_KEY then OPENALEX_API_KEY from approved .env",
            "api_key_loaded": bool(api_key),
            "api_key_persisted": False,
            "authentication": "in-memory credential only; never persisted",
            "guard": "api_guard",
            "guard_interval_seconds": 1.0,
            "guard_concurrency": 1,
            "guard_level_retries": 0,
            "field_names": OPENALEX_FIELDS,
            "batch_limit": OPENALEX_BATCH_LIMIT,
            "max_encoded_request_url_length": OPENALEX_MAX_URL_LENGTH,
        }
    )
    openalex_initial_tasks(state, dois)
    if state.get("terminal"):
        return
    store.save_state(state)
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Authorization": "Bearer " + api_key,
        "User-Agent": "LocalCitationNetwork-full-provider-rerun/1.1",
    }

    def execute_primary(task: dict[str, Any]) -> None:
        positions = task.get("input_positions")
        if not isinstance(positions, list) or not positions or not all(isinstance(item, int) and 1 <= item <= len(dois) for item in positions):
            raise RunError("openalex_primary_task_positions_invalid")
        chunk_dois = [dois[input_index - 1] for input_index in positions]
        if len(chunk_dois) > OPENALEX_BATCH_LIMIT or openalex_list_url_length(chunk_dois) > OPENALEX_MAX_URL_LENGTH:
            raise RunError("openalex_chunk_plan_exceeds_bound")
        while True:
            sleep_until(task.get("next_eligible_at"))
            request_payload = {
                "input_positions": positions,
                "dois": chunk_dois,
                "field_names": OPENALEX_FIELDS,
                "query_parameter_names": ["filter", "select", "per-page"],
                "filter_kind": "doi_or",
                "route_variant": "batch_doi_or_filter",
                "split_from_logical_id": task.get("split_from_logical_id"),
                "split_depth": task.get("split_depth", 0),
                "final_request_url_length": openalex_list_url_length(chunk_dois),
            }
            result = send_openalex_attempt(
                store=store,
                requests=requests,
                logical_id=task["logical_id"],
                logical_kind=task["kind"],
                path="/works",
                params=openalex_list_query(chunk_dois),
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
                store.save_state(state)
                return
            try:
                parsed = json.loads((result.body or b"").decode("utf-8"))
                analysis = openalex_parse_list_payload(parsed, positions, dois)
            except (UnicodeDecodeError, json.JSONDecodeError, RunError) as exc:
                task["status"] = "terminal_failure"
                task["failure_reason"] = str(exc)
                store.save_state(state)
                return
            task["analysis"] = openalex_checkpoint_analysis(analysis, positions)
            if analysis["truncated"]:
                task["status"] = "partial_truncated"
                task["split_reason"] = "openalex_results_truncated"
                openalex_split_tasks(state, task)
            else:
                task["status"] = "complete"
            store.save_state(state)
            return

    while True:
        pending = [
            task
            for task in state.get("metadata", {}).values()
            if isinstance(task, dict)
            and task.get("kind") in {"batch_works", "split_work_batch"}
            and task.get("status") == "pending"
        ]
        if not pending:
            break
        for task in sorted(pending, key=lambda item: str(item.get("logical_id"))):
            execute_primary(task)

    for task in sorted(
        [
            item
            for item in state.get("metadata", {}).values()
            if isinstance(item, dict)
            and item.get("kind") in {"batch_works", "split_work_batch"}
            and item.get("status") == "complete"
        ],
        key=lambda item: str(item.get("logical_id")),
    ):
        analysis = task.get("analysis") if isinstance(task.get("analysis"), dict) else {}
        candidates = analysis.get("candidate_provider_ids") if isinstance(analysis.get("candidate_provider_ids"), dict) else {}
        for raw_index, raw_candidates in candidates.items():
            try:
                input_index = int(raw_index)
            except (TypeError, ValueError):
                raise RunError("openalex_identity_candidate_index_invalid")
            if not isinstance(raw_candidates, list) or len(raw_candidates) < 2 or not all(isinstance(item, str) for item in raw_candidates):
                raise RunError("openalex_identity_candidates_invalid")
            openalex_identity_task(state, task, input_index, dois[input_index - 1], sorted(raw_candidates))
    store.save_state(state)

    for task in sorted(
        [
            item
            for item in state.get("metadata", {}).values()
            if isinstance(item, dict) and item.get("kind") == "exact_doi_identity" and item.get("status") == "pending"
        ],
        key=lambda item: int(item.get("input_index", 0)),
    ):
        while True:
            sleep_until(task.get("next_eligible_at"))
            doi = task["doi"]
            path = openalex_exact_path(doi)
            request_payload = {
                "input_index": task["input_index"],
                "doi": doi,
                "candidate_provider_ids": task["candidate_provider_ids"],
                "parent_logical_id": task["parent_logical_id"],
                "field_names": OPENALEX_FIELDS,
                "query_parameter_names": ["select"],
                "route_variant": "exact_doi_identity",
                "encoded_doi_path_segment": path.rsplit("/", 1)[-1],
            }
            result = send_openalex_attempt(
                store=store,
                requests=requests,
                logical_id=task["logical_id"],
                logical_kind="exact_doi_identity",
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
                    parsed = json.loads((result.body or b"").decode("utf-8"))
                    validation = openalex_validate_exact_payload(parsed, doi, task["candidate_provider_ids"])
                except (UnicodeDecodeError, json.JSONDecodeError, RunError) as exc:
                    task["status"] = "identity_collision"
                    task["failure_reason"] = str(exc)
                else:
                    task["status"] = "complete"
                    task["validation"] = validation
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


def reference_status(
    *,
    lookup_status: str,
    field_present: bool,
    provider_reported: int | None,
    entries_returned: int | None,
    null_or_unusable: int,
    transport_complete: bool,
) -> tuple[str, str]:
    if lookup_status != "resolved":
        return "unavailable", "lookup_not_resolved"
    if not transport_complete:
        return "unavailable", "reference_endpoint_not_transport_complete"
    if not field_present or entries_returned is None:
        return "missing", "provider_response_missing_reference_field"
    if provider_reported is None:
        return "partial", "provider_reference_count_missing"
    if entries_returned == 0:
        if provider_reported == 0:
            return "empty", "provider_reported_zero_and_returned_zero"
        return "partial", "provider_reported_nonzero_but_returned_zero"
    if entries_returned != provider_reported:
        return "partial", "returned_reference_entries_do_not_match_provider_reference_count"
    if null_or_unusable:
        return "partial", "one_or_more_returned_references_lack_usable_target_identity"
    return "available", "pages_exhausted_and_reference_count_reconciled"


def number_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and float(value).is_integer():
        return int(value)
    return None


def authors_for_graph(raw_authors: Any, provider: str) -> list[dict[str, Any]]:
    if not isinstance(raw_authors, list):
        return []
    output: list[dict[str, Any]] = []
    for raw in raw_authors:
        if not isinstance(raw, dict):
            continue
        if provider == "Semantic Scholar":
            name = str(raw.get("name") or "").strip()
            parts = name.rsplit(" ", 1)
            output.append(
                {
                    "id": str(raw["authorId"]) if raw.get("authorId") is not None else None,
                    "FN": parts[0] if len(parts) == 2 else "",
                    "LN": parts[-1] if parts else "",
                    "orcid": None,
                    "url": None,
                    "affil": None,
                }
            )
        else:
            output.append(
                {
                    "id": None,
                    "FN": str(raw.get("given") or ""),
                    "LN": str(raw.get("family") or raw.get("name") or ""),
                    "orcid": None,
                    "url": None,
                    "affil": None,
                }
            )
    return output


def s2_derived(dois: list[str]) -> dict[str, Any]:
    provider_root = EVIDENCE_ROOT / "semantic-scholar"
    receipts = read_jsonl(provider_root / "request-attempt-receipts.jsonl")
    grouped = latest_receipt_by_logical(receipts)
    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    ref_entries: list[dict[str, Any]] = []
    metadata_by_index: dict[int, tuple[dict[str, Any], dict[str, Any] | None, str | None]] = {}
    metadata_attempts_by_index: dict[int, list[dict[str, Any]]] = {}
    metadata_logicals = sorted(
        [key for key, values in grouped.items() if values and values[0].get("logical_request_kind") == "batch_metadata"]
    )
    for logical_id in metadata_logicals:
        attempts = grouped[logical_id]
        success = last_success(attempts)
        if success is None:
            continue
        request = success.get("sanitized_request", {})
        positions = request.get("input_positions", []) if isinstance(request, dict) else []
        try:
            batch = extract_s2_batch_records(parse_json_body(success))
        except RunError:
            batch = None
        valid_positions = [input_index for input_index in positions if isinstance(input_index, int) and 1 <= input_index <= len(dois)] if isinstance(positions, list) else []
        mapping = map_s2_batch_records(batch, valid_positions, dois)
        for input_index in valid_positions:
            if not isinstance(input_index, int) or not (1 <= input_index <= len(dois)):
                continue
            metadata_attempts_by_index[input_index] = attempts
            status, paper, reason = mapping[input_index]
            metadata_by_index[input_index] = (success, paper, reason if status != "resolved" else None)
    for input_index, doi in enumerate(dois, start=1):
        metadata_receipt, paper, metadata_reason = metadata_by_index.get(input_index, ({}, None, "metadata_receipt_missing"))
        if paper is None:
            if metadata_reason == "batch_null":
                lookup_status = "not_found"
            elif metadata_reason == "returned_doi_mismatch":
                lookup_status = "identity_collision"
            elif metadata_reason == "metadata_receipt_missing":
                lookup_status = "terminal_failure"
            else:
                lookup_status = "terminal_failure"
            raw_metadata_attempts = [item.get("receipt_id") for item in metadata_attempts_by_index.get(input_index, [])]
            row = {
                "input_index": input_index,
                "doi": doi,
                "terminal_lookup_status": lookup_status,
                "lookup_reason": metadata_reason,
                "s2_paper_id": None,
                "external_ids": None,
                "metadata_attempt_receipt_ids": raw_metadata_attempts,
                "metadata_final_receipt_id": metadata_receipt.get("receipt_id") if metadata_receipt else None,
                "reference_count_reported": None,
                "reference_pages_attempted": 0,
                "reference_pages_completed": 0,
                "reference_response_locators": [],
                "usable_target_identifier_count": 0,
                "reference_transport_complete": False,
                "reference_transport_reason": "lookup_not_resolved",
                "reference_data_state": "lookup_not_resolved",
                "reference_completeness_classification": "unavailable",
                "reference_completeness_reason": "lookup_not_resolved",
                "had_requeue": any(str(item.get("retry_action", "")).startswith("requeued_") for item in metadata_attempts_by_index.get(input_index, [])),
            }
            rows.append(row)
            continue
        paper_id = str(paper.get("paperId"))
        external_ids = paper.get("externalIds") if isinstance(paper.get("externalIds"), dict) else {}
        ref_logicals = []
        for logical_id, attempts in grouped.items():
            if not attempts or attempts[0].get("logical_request_kind") != "outbound_references_page":
                continue
            request = attempts[0].get("sanitized_request", {})
            if isinstance(request, dict) and request.get("input_index") == input_index:
                offset = request.get("page_offset")
                ref_logicals.append((int(offset) if isinstance(offset, int) else 10**12, logical_id, attempts))
        ref_logicals.sort()
        all_entries: list[dict[str, Any]] = []
        locators: list[dict[str, Any]] = []
        transport_complete = True
        field_present = True
        reference_data_state = "list"
        expected_offset = 0
        completed_pages = 0
        for offset, logical_id, attempts in ref_logicals:
            if offset != expected_offset:
                transport_complete = False
            success = last_success(attempts)
            if success is None:
                transport_complete = False
                locators.append({"logical_request_id": logical_id, "receipt_ids": [item.get("receipt_id") for item in attempts], "outcome": "no_2xx_response"})
                continue
            try:
                body = parse_json_body(success)
            except RunError:
                body = None
            page_data = body.get("data") if isinstance(body, dict) else None
            if is_s2_null_data_page(body) and body.get("next") is None:
                field_present = False
                reference_data_state = "provider_returned_null_data"
                locators.append(
                    {
                        "logical_request_id": logical_id,
                        "receipt_ids": [item.get("receipt_id") for item in attempts],
                        "successful_receipt_id": success.get("receipt_id"),
                        "response_artifact": success.get("response_body", {}).get("artifact_path"),
                        "page_offset": offset,
                        "entry_count": None,
                        "next_offset": None,
                        "outcome": "provider_returned_null_data",
                    }
                )
                completed_pages += 1
                expected_offset = -1
                continue
            if is_s2_null_data_page(body):
                field_present = False
                reference_data_state = "provider_null_data_with_pagination_token"
                transport_complete = False
                locators.append(
                    {
                        "logical_request_id": logical_id,
                        "receipt_ids": [item.get("receipt_id") for item in attempts],
                        "successful_receipt_id": success.get("receipt_id"),
                        "response_artifact": success.get("response_body", {}).get("artifact_path"),
                        "page_offset": offset,
                        "entry_count": None,
                        "next_offset": body.get("next"),
                        "outcome": "provider_null_data_with_pagination_token",
                    }
                )
                completed_pages += 1
                expected_offset = -1
                continue
            if not isinstance(page_data, list):
                field_present = False
                transport_complete = False
                locators.append({
                    "logical_request_id": logical_id,
                    "receipt_ids": [item.get("receipt_id") for item in attempts],
                    "successful_receipt_id": success.get("receipt_id"),
                    "response_artifact": success.get("response_body", {}).get("artifact_path"),
                    "outcome": "malformed_page",
                })
                continue
            raw_next = body.get("next") if isinstance(body, dict) else None
            try:
                next_offset = int(raw_next) if raw_next is not None else None
            except (TypeError, ValueError):
                next_offset = None
                transport_complete = False
            locators.append(
                {
                    "logical_request_id": logical_id,
                    "receipt_ids": [item.get("receipt_id") for item in attempts],
                    "successful_receipt_id": success.get("receipt_id"),
                    "response_artifact": success.get("response_body", {}).get("artifact_path"),
                    "page_offset": offset,
                    "entry_count": len(page_data),
                    "next_offset": next_offset,
                }
            )
            completed_pages += 1
            for entry_index, raw_entry in enumerate(page_data):
                normalized = normalize_s2_reference_entry(raw_entry)
                all_entries.append(
                    {
                        "source_input_index": input_index,
                        "source_doi": doi,
                        "page_offset": offset,
                        "entry_index": entry_index,
                        "raw_response_receipt_id": success.get("receipt_id"),
                        "reference": normalized,
                    }
                )
            if next_offset is None:
                expected_offset = -1
            elif next_offset <= offset:
                transport_complete = False
                expected_offset = -1
            else:
                expected_offset = next_offset
        if not ref_logicals or expected_offset != -1:
            transport_complete = False
        provider_reported = number_or_none(paper.get("referenceCount"))
        row = {
            "input_index": input_index,
            "doi": doi,
            "terminal_lookup_status": "resolved",
            "lookup_reason": None,
            "s2_paper_id": paper_id,
            "external_ids": external_ids,
            "metadata_attempt_receipt_ids": [item.get("receipt_id") for item in metadata_attempts_by_index.get(input_index, [])],
            "metadata_final_receipt_id": metadata_receipt.get("receipt_id"),
            "reference_count_reported": provider_reported,
            "reference_pages_attempted": sum(len(attempts) for _, _, attempts in ref_logicals),
            "reference_pages_completed": completed_pages,
            "reference_response_locators": locators,
            "usable_target_identifier_count": sum(1 for item in all_entries if item["reference"] and item["reference"].get("paperId")),
            "reference_transport_complete": transport_complete,
            "reference_transport_reason": "s2_endpoint_returned_null_data" if reference_data_state == "provider_returned_null_data" else ("s2_null_data_with_pagination_token" if reference_data_state == "provider_null_data_with_pagination_token" else ("s2_pagination_exhausted" if transport_complete else "s2_pagination_not_proven_complete")),
            "reference_data_state": reference_data_state,
            "reference_completeness_classification": "pending_normalization",
            "reference_completeness_reason": "pending_normalization",
            "had_requeue": any(str(item.get("retry_action", "")).startswith("requeued_") for item in metadata_attempts_by_index.get(input_index, [])) or any(str(item.get("retry_action", "")).startswith("requeued_") for _, _, attempts in ref_logicals for item in attempts),
        }
        rows.append(row)
        records.append(
            {
                "doi": doi,
                "provider": "Semantic Scholar",
                "providerId": paper_id,
                "providerIdAliases": [],
                "title": paper.get("title"),
                "authors": paper.get("authors") if isinstance(paper.get("authors"), list) else [],
                "year": paper.get("year"),
                "referenceCounts": {"providerReported": provider_reported},
                "referenceFieldPresent": field_present,
                "referenceIdentityKind": "provider-id",
                "outboundReferences": [item["reference"] if item["reference"] is not None else {} for item in all_entries],
                "providerMetadata": {"externalIds": external_ids, "metadataReceiptId": metadata_receipt.get("receipt_id")},
            }
        )
        ref_entries.extend(all_entries)
    return {"provider": "semantic-scholar", "rows": rows, "records": records, "reference_entries": ref_entries, "receipts": receipts}


def crossref_derived(dois: list[str]) -> dict[str, Any]:
    provider_root = EVIDENCE_ROOT / "crossref"
    receipts = read_jsonl(provider_root / "request-attempt-receipts.jsonl")
    grouped = latest_receipt_by_logical(receipts)
    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    ref_entries: list[dict[str, Any]] = []
    for input_index, doi in enumerate(dois, start=1):
        logical_id = f"crossref-work-{input_index:04d}"
        attempts = grouped.get(logical_id, [])
        success = last_success(attempts)
        had_requeue = any(str(item.get("retry_action", "")).startswith("requeued_") for item in attempts)
        status_values = [item.get("http_status") for item in attempts]
        row: dict[str, Any] = {
            "input_index": input_index,
            "doi": doi,
            "metadata_attempt_receipt_ids": [item.get("receipt_id") for item in attempts],
            "metadata_final_receipt_id": attempts[-1].get("receipt_id") if attempts else None,
            "had_requeue": had_requeue,
            "crossref_is_referenced_by_count_ignored": True,
        }
        if success is not None:
            try:
                payload = parse_json_body(success)
            except RunError:
                payload = None
            message = payload.get("message") if isinstance(payload, dict) else None
            returned_doi = normalize_doi(message.get("DOI")) if isinstance(message, dict) else None
            redirect_alias = crossref_verified_redirect_alias(attempts, success, doi, returned_doi)
            if returned_doi != doi and not redirect_alias:
                row.update(
                    {
                        "terminal_lookup_status": "identity_collision",
                        "lookup_reason": "crossref_returned_doi_mismatch_or_invalid_json",
                        "reference_count_reported": None,
                        "reference_field_present": False,
                        "reference_response_locators": [],
                        "usable_target_identifier_count": 0,
                        "reference_transport_complete": False,
                        "reference_transport_reason": "lookup_not_resolved",
                        "reference_completeness_classification": "unavailable",
                        "reference_completeness_reason": "lookup_not_resolved",
                    }
                )
                rows.append(row)
                continue
            reference_present = "reference" in message
            raw_references = message.get("reference") if reference_present else None
            if raw_references is not None and not isinstance(raw_references, list):
                raw_references = None
                reference_present = False
            reported = number_or_none(message.get("reference-count"))
            references = raw_references or []
            locator = {
                "receipt_id": success.get("receipt_id"),
                "response_artifact": success.get("response_body", {}).get("artifact_path"),
                "reference_field_present": reference_present,
                "reference_entry_count": len(references),
            }
            row.update(
                {
                    "terminal_lookup_status": "resolved",
                    "lookup_reason": "crossref_verified_same_host_redirect_alias" if redirect_alias else None,
                    "crossref_doi": returned_doi,
                    "crossref_input_doi_alias": doi if redirect_alias else None,
                    "reference_count_reported": reported,
                    "reference_field_present": reference_present,
                    "reference_response_locators": [locator],
                    "usable_target_identifier_count": sum(1 for item in references if isinstance(item, dict) and normalize_doi(item.get("DOI"))),
                    "reference_transport_complete": True,
                    "reference_transport_reason": "single_work_response_captured",
                    "reference_completeness_classification": "pending_normalization",
                    "reference_completeness_reason": "pending_normalization",
                }
            )
            rows.append(row)
            records.append(
                {
                    "doi": doi,
                    "provider": "Crossref",
                    "providerId": returned_doi,
                    "providerIdAliases": [doi] if redirect_alias else [],
                    "title": (message.get("title") or [None])[0] if isinstance(message.get("title"), list) else None,
                    "authors": message.get("author") if isinstance(message.get("author"), list) else [],
                    "year": number_or_none(((message.get("issued") or {}).get("date-parts") or [[None]])[0][0]) if isinstance(message.get("issued"), dict) else None,
                    "referenceCounts": {"providerReported": reported},
                    "referenceFieldPresent": reference_present,
                    "referenceIdentityKind": "doi",
                    "outboundReferences": references,
                    "providerMetadata": {
                        "metadataReceiptId": success.get("receipt_id"),
                        "redirectAlias": {
                            "inputDoi": doi,
                            "providerCanonicalDoi": returned_doi,
                            "proof": "same_host_allowlisted_redirect",
                        }
                        if redirect_alias
                        else None,
                    },
                }
            )
            for entry_index, raw_reference in enumerate(references):
                ref_entries.append(
                    {
                        "source_input_index": input_index,
                        "source_doi": doi,
                        "entry_index": entry_index,
                        "raw_response_receipt_id": success.get("receipt_id"),
                        "reference": raw_reference if isinstance(raw_reference, dict) else None,
                    }
                )
            continue
        final_status = status_values[-1] if status_values else None
        if final_status == 404:
            lookup_status, reason = "not_found", "crossref_http_404"
        elif final_status == 400:
            lookup_status, reason = "invalid_input", "crossref_http_400"
        elif final_status in AUTH_BLOCK_STATUSES:
            lookup_status, reason = "authorization_blocked", "crossref_auth_or_access_block"
        elif not attempts:
            lookup_status, reason = "terminal_failure", "missing_request_receipt"
        else:
            lookup_status, reason = "terminal_failure", "no_successful_metadata_response"
        row.update(
            {
                "terminal_lookup_status": lookup_status,
                "lookup_reason": reason,
                "reference_count_reported": None,
                "reference_field_present": False,
                "reference_response_locators": [],
                "usable_target_identifier_count": 0,
                "reference_transport_complete": False,
                "reference_transport_reason": "lookup_not_resolved",
                "reference_completeness_classification": "unavailable",
                "reference_completeness_reason": "lookup_not_resolved",
            }
        )
        rows.append(row)
    return {"provider": "crossref", "rows": rows, "records": records, "reference_entries": ref_entries, "receipts": receipts}


def openalex_status_from_attempts(attempts: list[dict[str, Any]]) -> tuple[str, str]:
    if any(item.get("retry_action") == "terminal_authorization_blocked" for item in attempts):
        return "authorization_blocked", "openalex_auth_or_access_block"
    statuses = [item.get("http_status") for item in attempts]
    if 400 in statuses:
        return "invalid_input", "openalex_http_400"
    return "terminal_failure", "openalex_no_valid_terminal_success"


def openalex_derived(dois: list[str]) -> dict[str, Any]:
    """Rebuild OpenAlex rows strictly from captured receipt bodies and descriptors."""
    provider_root = EVIDENCE_ROOT / "openalex"
    receipts = read_jsonl(provider_root / "request-attempt-receipts.jsonl")
    grouped = latest_receipt_by_logical(receipts)
    primary_attempts_by_index: dict[int, list[dict[str, Any]]] = defaultdict(list)
    identity_attempts_by_index: dict[int, list[dict[str, Any]]] = defaultdict(list)
    active_by_index: dict[int, dict[str, Any]] = {}
    failures_by_index: dict[int, tuple[str, str]] = {}
    invalid_active_positions: set[int] = set()

    for logical_id, attempts in grouped.items():
        if not attempts or attempts[0].get("logical_request_kind") not in {"batch_works", "split_work_batch"}:
            continue
        request = attempts[0].get("sanitized_request")
        positions = request.get("input_positions") if isinstance(request, dict) else None
        if not isinstance(positions, list) or not positions or not all(isinstance(item, int) and 1 <= item <= len(dois) for item in positions):
            continue
        for input_index in positions:
            primary_attempts_by_index[input_index].extend(attempts)
        success = last_success(attempts)
        if success is None:
            status, reason = openalex_status_from_attempts(attempts)
            for input_index in positions:
                failures_by_index.setdefault(input_index, (status, reason))
            continue
        try:
            parsed = openalex_parse_list_payload(parse_json_body(success), positions, dois)
        except RunError as exc:
            for input_index in positions:
                failures_by_index.setdefault(input_index, ("terminal_failure", str(exc)))
            continue
        if parsed["truncated"]:
            continue
        for input_index in positions:
            if input_index in active_by_index:
                invalid_active_positions.add(input_index)
            active_by_index[input_index] = {
                "logical_id": logical_id,
                "success": success,
                "parsed": parsed,
            }

    for logical_id, attempts in grouped.items():
        if not attempts or attempts[0].get("logical_request_kind") != "exact_doi_identity":
            continue
        request = attempts[0].get("sanitized_request")
        input_index = request.get("input_index") if isinstance(request, dict) else None
        if isinstance(input_index, int) and 1 <= input_index <= len(dois):
            identity_attempts_by_index[input_index].extend(attempts)

    rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    ref_entries: list[dict[str, Any]] = []
    for input_index, doi in enumerate(dois, start=1):
        metadata_attempts = sorted(
            primary_attempts_by_index.get(input_index, []) + identity_attempts_by_index.get(input_index, []),
            key=lambda item: (str(item.get("started_at")), str(item.get("receipt_id"))),
        )
        common = {
            "input_index": input_index,
            "doi": doi,
            "metadata_attempt_receipt_ids": [item.get("receipt_id") for item in metadata_attempts],
            "metadata_final_receipt_id": None,
            "had_requeue": any(str(item.get("retry_action", "")).startswith("requeued_") for item in metadata_attempts),
            "openalex_id": None,
            "external_ids": None,
        }
        active = active_by_index.get(input_index)
        if input_index in invalid_active_positions:
            rows.append(
                {
                    **common,
                    "terminal_lookup_status": "terminal_failure",
                    "lookup_reason": "openalex_active_batch_coverage_overlap",
                    "reference_count_reported": None,
                    "reference_pages_attempted": 0,
                    "reference_pages_completed": 0,
                    "reference_response_locators": [],
                    "usable_target_identifier_count": 0,
                    "reference_transport_complete": False,
                    "reference_transport_reason": "lookup_not_resolved",
                    "reference_data_state": "lookup_not_resolved",
                    "reference_completeness_classification": "unavailable",
                    "reference_completeness_reason": "lookup_not_resolved",
                }
            )
            continue
        if active is None:
            lookup_status, reason = failures_by_index.get(input_index, ("terminal_failure", "openalex_active_batch_coverage_missing"))
            rows.append(
                {
                    **common,
                    "terminal_lookup_status": lookup_status,
                    "lookup_reason": reason,
                    "reference_count_reported": None,
                    "reference_pages_attempted": 0,
                    "reference_pages_completed": 0,
                    "reference_response_locators": [],
                    "usable_target_identifier_count": 0,
                    "reference_transport_complete": False,
                    "reference_transport_reason": "lookup_not_resolved",
                    "reference_data_state": "lookup_not_resolved",
                    "reference_completeness_classification": "unavailable",
                    "reference_completeness_reason": "lookup_not_resolved",
                }
            )
            continue
        parsed = active["parsed"]
        candidates = parsed["candidate_ids_by_input_index"].get(input_index, [])
        candidate_records = parsed["records_by_input_index"].get(input_index, [])
        if not candidates:
            rows.append(
                {
                    **common,
                    "terminal_lookup_status": "not_found",
                    "lookup_reason": "openalex_batch_no_matching_work",
                    "metadata_final_receipt_id": active["success"].get("receipt_id"),
                    "reference_count_reported": None,
                    "reference_pages_attempted": 0,
                    "reference_pages_completed": 0,
                    "reference_response_locators": [],
                    "usable_target_identifier_count": 0,
                    "reference_transport_complete": False,
                    "reference_transport_reason": "lookup_not_resolved",
                    "reference_data_state": "lookup_not_resolved",
                    "reference_completeness_classification": "unavailable",
                    "reference_completeness_reason": "lookup_not_resolved",
                }
            )
            continue
        selected_work: dict[str, Any] | None = None
        selected_receipt = active["success"]
        selected_id: str | None = None
        aliases: list[str] = []
        lookup_reason: str | None = None
        if len(candidates) == 1:
            selected_id = candidates[0]
            selected_work = next(
                (record for record in candidate_records if normalize_openalex_work_id(record.get("id")) == selected_id),
                None,
            )
        else:
            identity_logical_id = f"openalex-identity-{input_index:04d}"
            identity_attempts = grouped.get(identity_logical_id, [])
            identity_success = last_success(identity_attempts)
            if identity_success is None:
                lookup_status, reason = openalex_status_from_attempts(identity_attempts)
                rows.append(
                    {
                        **common,
                        "terminal_lookup_status": lookup_status,
                        "lookup_reason": "openalex_identity_resolution_" + reason,
                        "reference_count_reported": None,
                        "reference_pages_attempted": 0,
                        "reference_pages_completed": 0,
                        "reference_response_locators": [],
                        "usable_target_identifier_count": 0,
                        "reference_transport_complete": False,
                        "reference_transport_reason": "lookup_not_resolved",
                        "reference_data_state": "lookup_not_resolved",
                        "reference_completeness_classification": "unavailable",
                        "reference_completeness_reason": "lookup_not_resolved",
                    }
                )
                continue
            try:
                candidate = parse_json_body(identity_success)
                validation = openalex_validate_exact_payload(candidate, doi, candidates)
            except RunError as exc:
                rows.append(
                    {
                        **common,
                        "terminal_lookup_status": "identity_collision",
                        "lookup_reason": str(exc),
                        "reference_count_reported": None,
                        "reference_pages_attempted": 0,
                        "reference_pages_completed": 0,
                        "reference_response_locators": [],
                        "usable_target_identifier_count": 0,
                        "reference_transport_complete": False,
                        "reference_transport_reason": "lookup_not_resolved",
                        "reference_data_state": "lookup_not_resolved",
                        "reference_completeness_classification": "unavailable",
                        "reference_completeness_reason": "lookup_not_resolved",
                    }
                )
                continue
            selected_work = candidate
            selected_receipt = identity_success
            selected_id = validation["returned_provider_id"]
            aliases = [candidate_id for candidate_id in candidates if candidate_id != selected_id]
            lookup_reason = "openalex_exact_doi_identity_selected"
        if selected_work is None or selected_id is None:
            rows.append(
                {
                    **common,
                    "terminal_lookup_status": "terminal_failure",
                    "lookup_reason": "openalex_selected_work_missing_from_raw_response",
                    "reference_count_reported": None,
                    "reference_pages_attempted": 0,
                    "reference_pages_completed": 0,
                    "reference_response_locators": [],
                    "usable_target_identifier_count": 0,
                    "reference_transport_complete": False,
                    "reference_transport_reason": "lookup_not_resolved",
                    "reference_data_state": "lookup_not_resolved",
                    "reference_completeness_classification": "unavailable",
                    "reference_completeness_reason": "lookup_not_resolved",
                }
            )
            continue
        reference_present = isinstance(selected_work.get("referenced_works"), list)
        raw_references = selected_work.get("referenced_works") if reference_present else []
        reported = number_or_none(selected_work.get("referenced_works_count"))
        locator = {
            "receipt_id": selected_receipt.get("receipt_id"),
            "response_artifact": selected_receipt.get("response_body", {}).get("artifact_path"),
            "reference_field_present": reference_present,
            "reference_entry_count": len(raw_references),
            "source": "exact_doi_identity" if selected_receipt is not active["success"] else "batch_doi_or_filter",
        }
        row = {
            **common,
            "terminal_lookup_status": "resolved",
            "lookup_reason": lookup_reason,
            "openalex_id": selected_id,
            "external_ids": {"doi": normalize_doi(selected_work.get("doi"))},
            "metadata_final_receipt_id": selected_receipt.get("receipt_id"),
            "reference_count_reported": reported,
            "reference_field_present": reference_present,
            "reference_pages_attempted": len(metadata_attempts),
            "reference_pages_completed": 1,
            "reference_response_locators": [locator],
            "usable_target_identifier_count": sum(1 for item in raw_references if normalize_openalex_work_id(item)),
            "reference_transport_complete": True,
            "reference_transport_reason": "work_record_captured",
            "reference_data_state": "list" if reference_present else "provider_response_missing_or_nonlist_reference_field",
            "reference_completeness_classification": "pending_normalization",
            "reference_completeness_reason": "pending_normalization",
        }
        rows.append(row)
        records.append(
            {
                "doi": doi,
                "provider": "OpenAlex",
                "providerId": selected_id,
                "providerIdAliases": aliases,
                "title": selected_work.get("title"),
                "authors": selected_work.get("authorships") if isinstance(selected_work.get("authorships"), list) else [],
                "year": number_or_none(selected_work.get("publication_year")),
                "date": selected_work.get("publication_date"),
                "type": selected_work.get("type"),
                "referenceCounts": {"providerReported": reported},
                "referenceFieldPresent": reference_present,
                "referenceIdentityKind": "provider-id",
                "outboundReferences": raw_references,
                "providerMetadata": {
                    "metadataReceiptId": selected_receipt.get("receipt_id"),
                    "batchReceiptId": active["success"].get("receipt_id"),
                    "candidateProviderIds": candidates,
                    "identitySelection": "exact_doi_identity" if aliases else "unique_batch_candidate",
                },
            }
        )
        for entry_index, raw_reference in enumerate(raw_references):
            ref_entries.append(
                {
                    "source_input_index": input_index,
                    "source_doi": doi,
                    "entry_index": entry_index,
                    "raw_response_receipt_id": selected_receipt.get("receipt_id"),
                    "reference": raw_reference,
                }
            )
    return {"provider": "openalex", "rows": rows, "records": records, "reference_entries": ref_entries, "receipts": receipts}


def derive_graph_and_ledgers(derived: dict[str, Any], dois: list[str]) -> dict[str, Any]:
    provider = derived["provider"]
    rows = derived["rows"]
    records_by_doi = {record["doi"]: record for record in derived["records"]}
    row_by_doi = {row["doi"]: row for row in rows}
    id_to_dois: dict[str, list[str]] = defaultdict(list)
    for doi, record in records_by_doi.items():
        provider_identifiers = {record.get("providerId")}
        aliases = record.get("providerIdAliases")
        if isinstance(aliases, list):
            provider_identifiers.update(alias for alias in aliases if isinstance(alias, str) and alias)
        for provider_identifier in provider_identifiers:
            if isinstance(provider_identifier, str) and provider_identifier:
                id_to_dois[provider_identifier].append(doi)
    identity_collisions: list[dict[str, Any]] = []
    identity_aliases: list[dict[str, Any]] = []
    for input_index, doi in enumerate(dois, start=1):
        record = records_by_doi.get(doi)
        aliases = record.get("providerIdAliases") if isinstance(record, dict) else None
        if isinstance(aliases, list) and aliases:
            identity_aliases.append(
                {
                    "input_index": input_index,
                    "doi": doi,
                    "provider_id": record.get("providerId"),
                    "provider_id_aliases": aliases,
                    "proof": (record.get("providerMetadata") or {}).get("redirectAlias") if isinstance(record.get("providerMetadata"), dict) else None,
                }
            )
    id_to_node: dict[str, str] = {}
    for provider_id, claimed_dois in sorted(id_to_dois.items()):
        if len(claimed_dois) > 1:
            identity_collisions.append({"provider_id": provider_id, "dois": sorted(claimed_dois)})
            for doi in claimed_dois:
                row = row_by_doi[doi]
                row["terminal_lookup_status"] = "identity_collision"
                row["lookup_reason"] = "provider_id_collision"
        else:
            doi = claimed_dois[0]
            if row_by_doi[doi]["terminal_lookup_status"] == "resolved":
                id_to_node[provider_id] = "doi:" + doi
    if provider == "crossref":
        # Crossref reference identities are DOI values.  Input-induced graph
        # membership is therefore determined directly by the immutable DOI
        # universe, not by whether Crossref also returned metadata for the
        # target.  This mirrors the browser graph's nodeByDoi induction and
        # keeps a reference to an in-pool 404 target as an internal edge.
        # Proven aliases outside the input remain available through the map
        # built above, but a literal input DOI always names its own node.
        for doi in dois:
            id_to_node[doi] = "doi:" + doi
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    drops: list[dict[str, Any]] = []
    usable_identifiers: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str]] = set()
    reference_entries_by_source: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for entry in derived["reference_entries"]:
        reference_entries_by_source[int(entry["source_input_index"])].append(entry)
    for input_index, doi in enumerate(dois, start=1):
        row = row_by_doi[doi]
        record = records_by_doi.get(doi)
        lookup_status = row["terminal_lookup_status"]
        counts = {
            "providerReported": row.get("reference_count_reported"),
            "entriesReturned": None,
            "usable": None,
            "internal": 0,
            "externalDropped": 0,
            "nullOrUnusableDropped": 0,
            "duplicateDropped": 0,
            "selfLoopDropped": 0,
        }
        targets: list[str] = []
        field_present = False
        transport_complete = bool(row.get("reference_transport_complete")) if "reference_transport_complete" in row else lookup_status == "resolved"
        entries = reference_entries_by_source.get(input_index, [])
        if record and lookup_status == "resolved":
            field_present = bool(record.get("referenceFieldPresent"))
            if field_present:
                counts["entriesReturned"] = len(entries)
                counts["usable"] = 0
                seen_targets: set[str] = set()
                for ledger_entry in entries:
                    raw = ledger_entry.get("reference")
                    if provider == "semantic-scholar":
                        target_identifier = raw.get("paperId") if isinstance(raw, dict) else None
                        target_kind = "s2_paper_id"
                    elif provider == "openalex":
                        target_identifier = normalize_openalex_work_id(raw.get("id") if isinstance(raw, dict) else raw)
                        target_kind = "openalex_work_id"
                    else:
                        target_identifier = normalize_doi(raw.get("DOI")) if isinstance(raw, dict) else None
                        target_kind = "doi"
                    base_ledger = {
                        "provider": provider,
                        "source_input_index": input_index,
                        "source_doi": doi,
                        "raw_response_receipt_id": ledger_entry.get("raw_response_receipt_id"),
                        "page_offset": ledger_entry.get("page_offset"),
                        "entry_index": ledger_entry.get("entry_index"),
                        "target_identifier_kind": target_kind,
                        "target_identifier": target_identifier,
                    }
                    if not isinstance(target_identifier, str) or not target_identifier:
                        counts["nullOrUnusableDropped"] += 1
                        drops.append({**base_ledger, "drop_reason": "missing_or_unusable_target_identifier"})
                        continue
                    counts["usable"] += 1
                    usable_identifiers.append(base_ledger)
                    target_node = id_to_node.get(target_identifier)
                    if target_node is None:
                        counts["externalDropped"] += 1
                        drops.append({**base_ledger, "drop_reason": "target_identifier_outside_resolved_closed_pool"})
                        continue
                    source_node = "doi:" + doi
                    if target_node == source_node:
                        counts["selfLoopDropped"] += 1
                        drops.append({**base_ledger, "drop_reason": "self_loop"})
                        continue
                    if target_node in seen_targets:
                        counts["duplicateDropped"] += 1
                        drops.append({**base_ledger, "drop_reason": "duplicate_internal_target"})
                        continue
                    seen_targets.add(target_node)
                    targets.append(target_node)
        if lookup_status == "resolved" and row.get("reference_data_state") == "provider_returned_null_data":
            ref_status, ref_reason = "unavailable", "s2_endpoint_returned_null_data"
        elif lookup_status == "resolved" and row.get("reference_data_state") == "provider_null_data_with_pagination_token":
            ref_status, ref_reason = "unavailable", "s2_null_data_with_pagination_token"
        else:
            ref_status, ref_reason = reference_status(
                lookup_status=lookup_status,
                field_present=field_present,
                provider_reported=counts["providerReported"],
                entries_returned=counts["entriesReturned"],
                null_or_unusable=int(counts["nullOrUnusableDropped"]),
                transport_complete=transport_complete,
            )
        row["reference_transport_complete"] = transport_complete
        row.setdefault("reference_transport_reason", "pagination_or_metadata_transport_complete" if transport_complete else "reference_transport_incomplete")
        row["reference_completeness_classification"] = ref_status
        row["reference_completeness_reason"] = ref_reason
        row["usable_target_identifier_count"] = counts["usable"] or 0
        targets.sort(key=lambda node_id: dois.index(node_id.removeprefix("doi:")) + 1)
        node = {
            "id": "doi:" + doi,
            "doi": doi,
            "input_order": input_index,
            "lookup_status": lookup_status,
            "lookup_reason": row.get("lookup_reason"),
            "provider_id": record.get("providerId") if record and lookup_status == "resolved" else None,
            "reference_status": ref_status,
            "reference_reason": ref_reason,
            "reference_counts": counts,
            "references": targets,
            "title": record.get("title") if record else None,
            "year": record.get("year") if record else None,
        }
        nodes.append(node)
        for target_node in targets:
            edge_key = (node["id"], target_node)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                edges.append(
                    {
                        "provider": provider,
                        "source": node["id"],
                        "target": target_node,
                        "source_input_index": input_index,
                        "target_input_index": dois.index(target_node.removeprefix("doi:")) + 1,
                    }
                )
    edges.sort(key=lambda item: (item["source_input_index"], item["target_input_index"]))
    summary = {
        "input_rows": len(dois),
        "nodes": len(nodes),
        "internal_edges": len(edges),
        "lookup_status_counts": count_values(rows, "terminal_lookup_status"),
        "reference_status_counts": count_values(rows, "reference_completeness_classification"),
        "drop_reason_counts": count_values(drops, "drop_reason"),
        "identity_alias_count": len(identity_aliases),
    }
    return {
        "rows": rows,
        "nodes": nodes,
        "edges": edges,
        "drops": drops,
        "usable_identifiers": usable_identifiers,
        "identity_collisions": identity_collisions,
        "identity_aliases": identity_aliases,
        "summary": summary,
    }


def count_values(rows: Iterable[dict[str, Any]], field: str) -> dict[str, int]:
    output: dict[str, int] = defaultdict(int)
    for row in rows:
        value = row.get(field)
        output[str(value)] += 1
    return dict(sorted(output.items()))


def categories_for(provider: str, result: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    rows = result["rows"]
    categories: dict[str, list[dict[str, Any]]] = {}
    for status in ["resolved", "not_found", "retry_exhausted", "identity_collision", "authorization_blocked", "terminal_failure", "invalid_input"]:
        categories[f"lookup-{status}"] = [
            {"input_index": row["input_index"], "doi": row["doi"], "reason": row.get("lookup_reason")}
            for row in rows
            if row.get("terminal_lookup_status") == status
        ]
    for status in ["available", "empty", "partial", "missing", "unavailable"]:
        categories[f"references-{status}"] = [
            {"input_index": row["input_index"], "doi": row["doi"], "reason": row.get("reference_completeness_reason")}
            for row in rows
            if row.get("reference_completeness_classification") == status
        ]
    categories["had-requeue"] = [
        {"input_index": row["input_index"], "doi": row["doi"]}
        for row in rows
        if row.get("had_requeue")
    ]
    categories["records-with-reference-field"] = [
        {"input_index": row["input_index"], "doi": row["doi"]}
        for row in rows
        if row.get("reference_completeness_classification") in {"available", "empty", "partial"}
    ]
    categories["records-without-reference-field"] = [
        {"input_index": row["input_index"], "doi": row["doi"]}
        for row in rows
        if row.get("reference_completeness_classification") == "missing"
    ]
    if provider == "crossref":
        categories["references-with-doi"] = list(result["usable_identifiers"])
        categories["references-without-doi-or-unstructured"] = [
            item for item in result["drops"] if item.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
    if provider == "openalex":
        categories["references-with-work-id"] = list(result["usable_identifiers"])
        categories["references-without-work-id"] = [
            item for item in result["drops"] if item.get("drop_reason") == "missing_or_unusable_target_identifier"
        ]
    return categories


def project_lookup_status(runner_status: str) -> str:
    """Translate durable-run terminal names to the browser schema's enum."""
    return {
        "resolved": "resolved",
        "not_found": "not_found",
        "identity_collision": "identity_collision",
        "authorization_blocked": "blocked_authorization",
        # The browser schema has no terminal_failure/invalid_input value.  Both
        # are deliberately fail-closed as retry-exhausted placeholders; the
        # original durable status remains authoritative in per-doi-status.
        "retry_exhausted": "retry_exhausted",
        "terminal_failure": "retry_exhausted",
        "invalid_input": "retry_exhausted",
    }.get(runner_status, "retry_exhausted")


def write_node_graph(provider: str, directory: Path) -> None:
    replay_input = directory / "replay-input.json"
    replay_output = directory / "induced-graph-js.json"
    command = [
        "node",
        str(REPO_ROOT / "tools" / "rebuild_induced_graph.cjs"),
        "--input",
        str(replay_input),
        "--output",
        str(replay_output),
    ]
    completed = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "node graph rebuild failed")[:1000]
        raise RunError(f"{provider} Node graph rebuild failed: {detail}")


def write_derived(provider: str, derived: dict[str, Any], result: dict[str, Any], directory: Path, dois: list[str]) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    rows = result["rows"]
    write_jsonl(directory / "per-doi-status.jsonl", rows)
    csv_fields = [
        "input_index",
        "doi",
        "terminal_lookup_status",
        "lookup_reason",
        "s2_paper_id",
        "crossref_doi",
        "reference_count_reported",
        "reference_field_present",
        "reference_pages_attempted",
        "reference_pages_completed",
        "usable_target_identifier_count",
        "reference_transport_complete",
        "reference_transport_reason",
        "reference_data_state",
        "reference_completeness_classification",
        "reference_completeness_reason",
        "had_requeue",
    ]
    # Preserve the already-sealed S2/Crossref CSV byte schema. OpenAlex has a
    # provider-specific Work identifier, so only its new lane gets this column.
    if provider == "openalex":
        csv_fields.insert(csv_fields.index("reference_count_reported"), "openalex_id")
    write_csv(directory / "per-doi-status.csv", rows, csv_fields)
    write_jsonl(directory / "provider-records.jsonl", derived["records"])
    records_by_doi = {record.get("doi"): record for record in derived["records"] if isinstance(record.get("doi"), str)}
    identity_ledger = []
    for row in rows:
        doi = row["doi"]
        record = records_by_doi.get(doi, {})
        identity_ledger.append(
            {
                "input_index": row["input_index"],
                "doi": doi,
                "terminal_lookup_status": row["terminal_lookup_status"],
                "lookup_reason": row.get("lookup_reason"),
                "provider_id": record.get("providerId") if isinstance(record, dict) else None,
                "provider_id_aliases": record.get("providerIdAliases", []) if isinstance(record, dict) else [],
                "external_ids": row.get("external_ids"),
                "metadata_attempt_receipt_ids": row.get("metadata_attempt_receipt_ids", []),
                "metadata_final_receipt_id": row.get("metadata_final_receipt_id"),
            }
        )
    write_jsonl(directory / "identity-resolution-ledger.jsonl", identity_ledger)
    write_jsonl(directory / "identity-aliases.jsonl", result["identity_aliases"])
    write_jsonl(directory / "reference-entries.jsonl", derived["reference_entries"])
    write_jsonl(directory / "nodes.jsonl", result["nodes"])
    write_jsonl(directory / "edges.jsonl", result["edges"])
    write_jsonl(directory / "dropped-references.jsonl", result["drops"])
    write_jsonl(directory / "usable-target-identifiers.jsonl", result["usable_identifiers"])
    write_json(directory / "identity-collisions.json", result["identity_collisions"])
    write_json(directory / "summary.json", result["summary"])
    graph_records = [dict(record) for record in derived["records"]]
    # The browser graph adapter maps provider IDs, while OpenAlex returns
    # referenced_works as canonical Work URLs. Keep the lossless provider
    # record unchanged above, but normalize only this adapter input to the
    # same W… identity representation used by its providerId map.
    if provider == "openalex":
        for record in graph_records:
            raw_references = record.get("outboundReferences")
            if not isinstance(raw_references, list):
                continue
            record["outboundReferences"] = [
                normalize_openalex_work_id(item.get("id") if isinstance(item, dict) else item) or item
                for item in raw_references
            ]
    graph_records.extend(
        {
            "doi": row["doi"],
            "terminalStatus": project_lookup_status(str(row["terminal_lookup_status"])),
            "lookupFailureReason": row.get("lookup_reason"),
        }
        for row in rows
        if row.get("terminal_lookup_status") != "resolved"
    )
    write_json(
        directory / "replay-input.json",
        {
            "input_dois": dois,
            "provider_records": graph_records,
            "runner_to_project_lookup_status": {
                status: project_lookup_status(status)
                for status in ("resolved", "not_found", "identity_collision", "authorization_blocked", "retry_exhausted", "terminal_failure", "invalid_input")
            },
        },
    )
    write_node_graph(provider, directory)
    category_directory = directory / "categories"
    for name, members in categories_for(provider, result).items():
        write_json(category_directory / f"{name}.json", members)
    hashes: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            hashes[path.relative_to(directory).as_posix()] = sha256_bytes(path.read_bytes())
    return hashes


def compare_derivations(provider: str, normalized_hashes: dict[str, str], replay_hashes: dict[str, str]) -> dict[str, Any]:
    paths = sorted(set(normalized_hashes) | set(replay_hashes))
    comparisons = [
        {
            "path": path,
            "normalized_sha256": normalized_hashes.get(path),
            "replay_sha256": replay_hashes.get(path),
            "match": normalized_hashes.get(path) == replay_hashes.get(path),
        }
        for path in paths
    ]
    return {
        "provider": provider,
        "network_calls": 0,
        "byte_for_byte_match": all(item["match"] for item in comparisons),
        "files": comparisons,
    }


def provider_manifest(provider: str, result: dict[str, Any], derived: dict[str, Any], replay: dict[str, Any]) -> dict[str, Any]:
    receipts = derived["receipts"]
    status_counts = count_values(receipts, "http_status")
    raw_response_count = sum(1 for receipt in receipts if isinstance(receipt.get("response_body"), dict))
    raw_response_bytes = sum(
        int(receipt["response_body"].get("uncompressed_body_byte_count") or 0)
        for receipt in receipts
        if isinstance(receipt.get("response_body"), dict)
    )
    metadata = read_json(EVIDENCE_ROOT / provider / "checkpoint-state.json").get("provider_details", {})
    capture_mode = (
        "requests response.content with Accept-Encoding: identity"
        if provider == "openalex"
        else "httpx response.content with Accept-Encoding: identity"
    )
    return {
        "schema_version": 1,
        "provider": provider,
        "scope_mode": "input-induced",
        "canonical_input": {
            "path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
            "count": EXPECTED_INPUT_COUNT,
            "sha256": EXPECTED_INPUT_SHA256,
            "source_order_preserved": True,
            "node_universe_expansion_allowed": False,
        },
        "runtime": metadata,
        "transport": {
            "attempt_receipt_count": len(receipts),
            "http_status_counts": status_counts,
            "raw_response_file_count": raw_response_count,
            "raw_response_uncompressed_byte_count": raw_response_bytes,
            "guard_events_path": f"{provider}/guard-events.jsonl",
            "outer_retry_policy": "all 429 responses are persisted then requeued until a non-429 terminal outcome; non-429 transient retries are bounded",
        },
        "results": result["summary"],
        "offline_replay": replay,
        "artifact_contract": {
            "raw_response_bodies_retained": True,
            "raw_request_payloads_retained": True,
            "raw_response_capture_mode": capture_mode,
            "private_tmp_is_not_a_canonical_locator": True,
        },
    }


def write_audit_guide() -> None:
    path = EVIDENCE_ROOT / "AUDIT_GUIDE_zh-TW.md"
    text = """# Full provider rerun 稽核指南

這個資料夾保存同一組固定 804 DOI 的 `Semantic Scholar`、`Crossref` 與 `OpenAlex` 完整 provider run。canonical input 是 `input/input-manifest.json`；其中的 DOI 順序、數量與 SHA256 必須等於 `data/induced-citation-network/input/doi_set.txt`。

## 請分開讀四個層次

1. **Request completion**：每個 provider 的 `request-attempt-receipts.jsonl` 是逐次 HTTP attempt 的收據。每筆 `response_body.artifact_path` 都指到該次的 lossless gzip body；`guard-events.jsonl` 只是不含 secret 的額外 telemetry。
2. **DOI resolution**：`normalized/per-doi-status.jsonl` 和 `.csv` 各有 804 個最後列。`resolved`、`not_found`、`identity_collision`、`authorization_blocked` 與 `terminal_failure` 是互斥的 DOI lookup 結果；不要把 `not_found` 當成移除 node。
3. **Reference completeness**：`reference_transport_complete` 與 `reference_completeness_classification` 是兩個不同欄位。前者證明 request/pagination 已得到可判讀的 provider 結果；後者描述 reference 資料是否完整。`available` / `empty` 表示 provider-reported count 與 captured entries 可對上；`partial`、`missing`、`unavailable` 會保留原因和 raw locator。`Semantic Scholar` 使用專用 relation endpoint，逐頁直到 exhaustion；不能把 batch 的 nested `references` 當完整資料。`OpenAlex` 使用 Work record 的 `referenced_works` 與 `referenced_works_count`，若 count 不相符、field 缺失或 target Work ID 不可用，就會誠實標記為 `partial` 或 `missing`。`Crossref` 的 reference metadata 若缺欄位，表示 metadata limitation，不會被偽裝成空 reference。
4. **Induced-edge result**：`normalized/nodes.jsonl`、`edges.jsonl`、`reference-entries.jsonl`、`dropped-references.jsonl`、`usable-target-identifiers.jsonl` 保持 closed-set 限制。`identity-resolution-ledger.jsonl` 對每個 DOI 保存 provider identity、alias、external IDs 與 metadata receipt；`identity-aliases.jsonl` 只記錄有 provider redirect proof 的 alias。edge 的兩端都必須屬於 canonical 804 DOI；外部、無法用的、duplicate 和 self-loop reference 都在 ledger 中，不可被靜默丟棄。

`Crossref` 的 `reference[].DOI`、`Semantic Scholar` 的 outbound relation，以及 `OpenAlex` 的 `referenced_works`，各自只用來產生自己的 outbound internal edge。`is-referenced-by-count`、OpenAlex cited-by count 與 OpenURL cited-by count 都沒有被當成 incoming citation edge。

## 離線驗證

在 repository root 執行：

```bash
python3 tools/full_provider_rerun.py --replay --provider all
python3 tools/audit_full_provider_rerun.py --root evidence/induced-citation-network/full-provider-rerun
node --test test/induced-network.test.cjs test/induced-adapters.test.cjs
```

第一個命令不會送出 network request；它從 `raw/responses/**/*.body.gz` 重建 `replay/`，並以 `replay-comparison.json` 比對 `normalized/` 的 canonical hash。第二個命令驗證 receipts、gzip bodies、checksums、inventory、category reconciliation、closed graph 與 secret scan。

## 路徑索引

- `manifest.json` 與 `run-info.json`：整體 scope、canonical input、明確設定的 Crossref `mailto` 與 provider manifest locator
- `semantic-scholar/`：S2 raw request/response、attempt receipt、checkpoint、normalized/replay 輸出
- `crossref/`：Crossref raw request/response、attempt receipt、checkpoint、normalized/replay 輸出
- `openalex/`：OpenAlex `/works` batch、必要的 exact DOI identity request、raw request/response、attempt receipt、checkpoint、normalized/replay 輸出
- `file-inventory.jsonl`：artifact path、provider、role、bytes、SHA256、record count
- `root-checksums.sha256`：所有內容 artifact 的 checksum；它本身與 inventory 是 self-referential manifest exception，例外在檔案開頭明記
- `validation-report.json` 和 `audit/`：controller 與獨立 readback 的結論
- `audit/normalization-rebaseline.json` 與 `audit/openalex-project-graph-rebaseline.json`：若存在，分別記錄既有 Crossref closed-set 修正與 OpenAlex Work URL adapter 修正的 network-free normalized output rebaseline、前後 hash 與零 live API call 證據
- `audit/independent-readback.md`：獨立 reviewer 的 no-live final verdict、範圍與 exact locator
- `.capture-incidents/openalex-concurrent-process-overlap/`：若存在，保留已排除於 canonical graph 的 concurrent-process capture 及其 relocation/checksum incident manifest
"""
    write_atomic_bytes(path, text.encode("utf-8"))


def root_run_info(providers: list[str] | None = None) -> None:
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    dois = load_canonical_input()
    input_dir = EVIDENCE_ROOT / "input"
    write_json(input_dir / "input-manifest.json", input_manifest(dois))
    write_jsonl(input_dir / "ordered-dois.jsonl", [{"input_index": i, "doi": doi} for i, doi in enumerate(dois, start=1)])
    run_path = EVIDENCE_ROOT / "run-info.json"
    existing = read_json(run_path) if run_path.exists() else {}
    captured = [provider for provider in PROVIDER_LANES if (EVIDENCE_ROOT / provider / "checkpoint-state.json").exists()]
    if providers is not None:
        # Preserve already captured lanes when this command adds a second
        # provider to a partial source root.  This keeps run-info honest for
        # the S2/OpenAlex DOI rerun executed as two guarded processes.
        selected_or_captured = set(captured) | set(providers)
        provider_lanes = [provider for provider in PROVIDER_LANES if provider in selected_or_captured]
    else:
        provider_lanes = captured or existing.get("provider_lanes") or ["semantic-scholar", "crossref"]
    if not existing:
        existing = {
            "schema_version": 1,
            "kind": "full-provider-rerun",
            "scope_mode": "input-induced",
            "created_at": utc_now(),
            "canonical_input": {
                "path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
                "count": EXPECTED_INPUT_COUNT,
                "sha256": EXPECTED_INPUT_SHA256,
                "source_order_preserved": True,
                "node_universe_expansion_allowed": False,
            },
            "crossref": {"effective_mailto": CROSSREF_EFFECTIVE_MAILTO},
            "provider_lanes": provider_lanes,
            "openalex_called": "openalex" in captured,
            "private_tmp_canonical_locator": False,
        }
    existing["provider_lanes"] = provider_lanes
    existing["openalex_called"] = "openalex" in captured
    existing["updated_at"] = utc_now()
    write_json(run_path, existing)


def hash_directory(directory: Path) -> dict[str, str]:
    if not directory.exists():
        return {}
    return {
        path.relative_to(directory).as_posix(): sha256_bytes(path.read_bytes())
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".tmp")
    }


def rebuild_provider(provider: str, dois: list[str], *, rebaseline_normalized: bool = False) -> dict[str, Any]:
    if provider == "semantic-scholar":
        derived = s2_derived(dois)
    elif provider == "crossref":
        derived = crossref_derived(dois)
    elif provider == "openalex":
        derived = openalex_derived(dois)
    else:
        raise RunError(f"unknown provider for rebuild: {provider}")
    result = derive_graph_and_ledgers(derived, dois)
    normalized = EVIDENCE_ROOT / provider / "normalized"
    replay_dir = EVIDENCE_ROOT / provider / "replay"
    # The first post-capture materialization establishes the canonical output.
    # Ordinary --replay runs leave it untouched, so a corrupted/stale output
    # cannot be silently healed and then declared reproducible. A separately
    # recorded --rebaseline-normalized invocation is the only way to replace a
    # derived output after an independently evidenced normalizer correction.
    previous_normalized_hashes = hash_directory(normalized)
    normalized_hashes = previous_normalized_hashes
    canonical_created = not bool(normalized_hashes)
    if canonical_created or rebaseline_normalized:
        normalized_hashes = write_derived(provider, derived, result, normalized, dois)
    # Deliberately derive again from the captured raw bodies.  No state,
    # network, or provider client is consulted by this second construction.
    if provider == "semantic-scholar":
        replay_derived = s2_derived(dois)
    elif provider == "crossref":
        replay_derived = crossref_derived(dois)
    else:
        replay_derived = openalex_derived(dois)
    replay_result = derive_graph_and_ledgers(replay_derived, dois)
    replay_hashes = write_derived(provider, replay_derived, replay_result, replay_dir, dois)
    comparison = compare_derivations(provider, normalized_hashes, replay_hashes)
    comparison["canonical_normalized_created_this_pass"] = canonical_created
    write_json(EVIDENCE_ROOT / provider / "replay-comparison.json", comparison)
    write_json(EVIDENCE_ROOT / provider / "run-manifest.json", provider_manifest(provider, result, derived, comparison))
    return {
        "provider": provider,
        "result": result,
        "comparison": comparison,
        "normalization_rebaseline": {
            "performed": rebaseline_normalized,
            "previous_hashes": previous_normalized_hashes,
            "replacement_hashes": normalized_hashes,
        },
    }


def file_role(path: Path) -> tuple[str, str]:
    relative = relpath(path)
    if "/raw/responses/" in "/" + relative:
        return (relative.split("/", 1)[0], "raw_response")
    if "/raw/requests/" in "/" + relative:
        return (relative.split("/", 1)[0], "raw_request")
    if "/raw/request-bodies/" in "/" + relative:
        return (relative.split("/", 1)[0], "raw_request_body")
    if relative.endswith("request-attempt-receipts.jsonl"):
        return (relative.split("/", 1)[0], "attempt_receipts")
    if relative.endswith("guard-events.jsonl"):
        return (relative.split("/", 1)[0], "guard_telemetry")
    if "/normalized/" in "/" + relative:
        return (relative.split("/", 1)[0], "normalized")
    if "/replay/" in "/" + relative:
        return (relative.split("/", 1)[0], "offline_replay")
    return ("shared", "manifest_or_audit")


def record_count(path: Path) -> int | None:
    if path.suffix == ".jsonl":
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return None


def generate_integrity_files() -> None:
    inventory_path = EVIDENCE_ROOT / "file-inventory.jsonl"
    checksums_path = EVIDENCE_ROOT / "root-checksums.sha256"
    excluded = {inventory_path.resolve(), checksums_path.resolve()}
    rows: list[dict[str, Any]] = []
    checksum_lines = ["# SHA256 path; this manifest excludes itself and file-inventory.jsonl to avoid an impossible self-hash.\n"]
    for path in sorted(EVIDENCE_ROOT.rglob("*")):
        if not path.is_file() or path.resolve() in excluded or path.name.endswith(".tmp"):
            continue
        provider, role = file_role(path)
        data = path.read_bytes()
        digest = sha256_bytes(data)
        rows.append(
            {
                "path": relpath(path),
                "provider": provider,
                "role": role,
                "byte_count": len(data),
                "sha256": digest,
                "record_count": record_count(path),
            }
        )
        checksum_lines.append(f"{digest}  {relpath(path)}\n")
    write_jsonl(inventory_path, rows)
    # The inventory is a covered content artifact, but neither integrity
    # manifest claims a recursive hash for itself.
    inventory_hash = sha256_bytes(inventory_path.read_bytes())
    checksum_lines.append(f"{inventory_hash}  file-inventory.jsonl\n")
    write_atomic_bytes(checksums_path, "".join(checksum_lines).encode("utf-8"))


def secret_scan(
    *,
    scan_root: Path | None = None,
    excluded_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Scan a durable evidence collection without exposing any secret value.

    ``excluded_paths`` are relative to ``scan_root``.  The final seal uses the
    parent evidence collection so the hidden, recoverably archived pre-final
    material is held to the same no-secret standard as the canonical package.
    """
    values: list[bytes] = []
    try:
        append_sys_path(S2_SCRIPTS)
        from s2_env import load_s2_api_key  # type: ignore

        values.append(load_s2_api_key(ENV_PATH, environ={}).encode("utf-8"))
    except Exception:
        pass
    try:
        append_sys_path(OPENALEX_SCRIPTS)
        from openalex_env import load_openalex_api_key  # type: ignore

        values.append(load_openalex_api_key(ENV_PATH, environ={}).encode("utf-8"))
    except Exception:
        pass
    try:
        append_sys_path(CROSSREF_SCRIPTS)
        from crossref_env import load_crossref_config  # type: ignore

        token = load_crossref_config(ENV_PATH, environ={"CROSSREF_MAILTO": CROSSREF_EFFECTIVE_MAILTO}).api_token
        if token:
            values.append(token.encode("utf-8"))
    except Exception:
        pass
    forbidden_header_patterns = [
        re.compile(rb"(?im)^\s*(authorization|x-api-key|crossref-plus-api-token)\s*:\s*[^\r\n]+"),
    ]
    hits: list[dict[str, Any]] = []
    checked = 0
    scan_root = scan_root or EVIDENCE_ROOT
    resolved_scan_root = scan_root.resolve()
    exclusions = excluded_paths or set()
    for path in sorted(scan_root.rglob("*")):
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        relative_path = path.resolve().relative_to(resolved_scan_root).as_posix()
        if relative_path in exclusions:
            continue
        data = path.read_bytes()
        candidates = [data]
        if path.suffix == ".gz":
            try:
                candidates.append(gzip.decompress(data))
            except OSError:
                hits.append({"path": relative_path, "kind": "invalid_gzip"})
                continue
        checked += 1
        if any(value and value in candidate for value in values for candidate in candidates):
            hits.append({"path": relative_path, "kind": "secret_value"})
        if any(pattern.search(candidate) for pattern in forbidden_header_patterns for candidate in candidates):
            hits.append({"path": relative_path, "kind": "auth_header_literal"})
    return {
        "scan_root": scan_root.resolve().relative_to(REPO_ROOT.resolve()).as_posix(),
        "checked_file_count": checked,
        "secret_value_count": len(values),
        "excluded_paths": sorted(exclusions),
        "hit_count": len(hits),
        "hits": hits,
    }


def provider_acceptance(provider: str, result: dict[str, Any], comparison: dict[str, Any]) -> dict[str, Any]:
    """Separate honest provider limitations from disqualifying transport failure."""
    rows = result["rows"]
    lookup_counts = count_values(rows, "terminal_lookup_status")
    reference_counts = count_values(rows, "reference_completeness_classification")
    lookup_failures = sum(
        lookup_counts.get(status, 0)
        for status in ("retry_exhausted", "identity_collision", "authorization_blocked", "terminal_failure", "invalid_input")
    )
    resolved_reference_transport_failures = sum(
        1
        for row in rows
        if row.get("terminal_lookup_status") == "resolved"
        and row.get("reference_transport_complete") is not True
    )
    # S2's dedicated relation endpoint and OpenAlex's selected Work record
    # must be transport-complete for every resolved DOI. Crossref may honestly
    # omit a reference field, so that remains metadata incompleteness rather
    # than an API failure.
    reference_gate = resolved_reference_transport_failures == 0 if provider in {"semantic-scholar", "openalex"} else True
    checks = {
        "exactly_804_final_rows": len(rows) == EXPECTED_INPUT_COUNT,
        "no_terminal_lookup_failure_or_collision": lookup_failures == 0,
        "retry_exhausted_empty": lookup_counts.get("retry_exhausted", 0) == 0,
        "offline_replay_byte_for_byte": comparison.get("byte_for_byte_match") is True,
        "resolved_reference_transport_complete": reference_gate,
    }
    return {
        "provider": provider,
        "passed": all(checks.values()),
        "checks": checks,
        "lookup_status_counts": lookup_counts,
        "reference_status_counts": reference_counts,
        "resolved_reference_transport_failure_count": resolved_reference_transport_failures,
        "resolved_reference_availability_limit_count": sum(
            1
            for row in rows
            if row.get("terminal_lookup_status") == "resolved"
            and row.get("reference_completeness_classification") in {"partial", "missing", "unavailable"}
        ),
    }


def finalize(dois: list[str], providers: list[str], *, rebaseline_normalized: bool = False) -> None:
    root_run_info(providers)
    outputs = [
        rebuild_provider(provider, dois, rebaseline_normalized=rebaseline_normalized)
        for provider in providers
    ]
    provider_gates = [provider_acceptance(output["provider"], output["result"], output["comparison"]) for output in outputs]
    for gate in provider_gates:
        write_json(EVIDENCE_ROOT / gate["provider"] / "acceptance.json", gate)
    full_package = providers == list(PROVIDER_LANES)
    acceptance = {
        "schema_version": 1,
        "required_providers": list(PROVIDER_LANES),
        "final_package": full_package,
        "passed": False,
        "provider_gates": provider_gates,
        "secret_scan_zero_hits": False,
        "seal_state": "pending_secret_scan",
        "meaning": "partial reference metadata is honest provider evidence; transport, authorization, retry exhaustion, identity collision, and terminal lookup failures cannot pass acceptance",
    }
    write_json(EVIDENCE_ROOT / "acceptance.json", acceptance)
    write_json(EVIDENCE_ROOT / "replay-comparison.json", {"providers": [output["comparison"] for output in outputs]})
    if rebaseline_normalized and providers == ["openalex"]:
        write_json(
            EVIDENCE_ROOT / "audit" / "openalex-project-graph-rebaseline.json",
            {
                "schema_version": 1,
                "performed_at": utc_now(),
                "mode": "network-free normalized-output rebaseline",
                "live_api_calls": 0,
                "reason": "offline audit found the project graph adapter received OpenAlex referenced_works URLs while its provider-id map uses normalized Work IDs; the lossless provider records and raw-body-derived edge ledger are unchanged, and only the adapter replay representation is normalized",
                "providers": [
                    {
                        "provider": output["provider"],
                        "previous_normalized_hashes": output["normalization_rebaseline"]["previous_hashes"],
                        "replacement_normalized_hashes": output["normalization_rebaseline"]["replacement_hashes"],
                        "offline_replay_byte_for_byte_match": output["comparison"]["byte_for_byte_match"],
                    }
                    for output in outputs
                ],
            },
        )
    elif rebaseline_normalized:
        write_json(
            EVIDENCE_ROOT / "audit" / "normalization-rebaseline.json",
            {
                "schema_version": 1,
                "performed_at": utc_now(),
                "mode": "network-free normalized-output rebaseline",
                "live_api_calls": 0,
                "reason": "offline review found Crossref direct DOI references to canonical input nodes were incorrectly dropped when target metadata lookup was not_found; input-induced membership is determined by the fixed DOI universe",
                "providers": [
                    {
                        "provider": output["provider"],
                        "previous_normalized_hashes": output["normalization_rebaseline"]["previous_hashes"],
                        "replacement_normalized_hashes": output["normalization_rebaseline"]["replacement_hashes"],
                        "offline_replay_byte_for_byte_match": output["comparison"]["byte_for_byte_match"],
                    }
                    for output in outputs
                ],
            },
        )
    write_audit_guide()
    normalization_rebaselines = [
        locator
        for locator in (
            "audit/normalization-rebaseline.json",
            "audit/openalex-project-graph-rebaseline.json",
        )
        if (EVIDENCE_ROOT / locator).exists()
    ]
    write_json(
        EVIDENCE_ROOT / "manifest.json",
        {
            "schema_version": 1,
            "kind": "full-provider-rerun",
            "scope_mode": "input-induced",
            "canonical_input": {
                "path": INPUT_PATH.relative_to(REPO_ROOT).as_posix(),
                "count": EXPECTED_INPUT_COUNT,
                "sha256": EXPECTED_INPUT_SHA256,
                "source_order_preserved": True,
                "node_universe_expansion_allowed": False,
            },
            "crossref": {"effective_mailto": CROSSREF_EFFECTIVE_MAILTO},
            "provider_lanes": providers,
            "provider_run_manifests": [f"{provider}/run-manifest.json" for provider in providers],
            "offline_replay_comparison": "replay-comparison.json",
            "acceptance": "acceptance.json",
            "validation_report": "validation-report.json",
            "normalization_rebaseline": "audit/normalization-rebaseline.json"
            if (EVIDENCE_ROOT / "audit" / "normalization-rebaseline.json").exists()
            else None,
            "normalization_rebaselines": normalization_rebaselines,
            "inventory": "file-inventory.jsonl",
            "root_checksums": "root-checksums.sha256",
            "capture_incidents": [
                f"{OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT}/incident-manifest.json"
            ]
            if (EVIDENCE_ROOT / OPENALEX_OVERLAP_INCIDENT_RELATIVE_ROOT / "incident-manifest.json").exists()
            else [],
            "openalex_called": "openalex" in providers,
            "private_tmp_is_not_a_canonical_locator": True,
        },
    )
    # Scan the complete tracked evidence collection after the human guide,
    # manifest, and provisional acceptance exist.  This includes the hidden,
    # recoverably archived pre-final results.  The result itself is the only
    # excluded file: it cannot recursively scan its own bytes. Inventory and
    # checksum files are regenerated after this pass and contain only
    # paths/digests.
    evidence_collection_root = EVIDENCE_ROOT.parent
    secret_scan_exclusion = {f"{EVIDENCE_ROOT.name}/secret-scan.json"}
    scan = secret_scan(scan_root=evidence_collection_root, excluded_paths=secret_scan_exclusion)
    acceptance["secret_scan_zero_hits"] = scan["hit_count"] == 0
    acceptance["passed"] = full_package and all(gate["passed"] for gate in provider_gates) and acceptance["secret_scan_zero_hits"]
    acceptance["seal_state"] = "secret_scan_complete"
    write_json(EVIDENCE_ROOT / "acceptance.json", acceptance)
    summary = {
        "schema_version": 1,
        "status": "ready_for_offline_audit" if acceptance["passed"] else "acceptance_failed_or_incomplete",
        "canonical_input_count": len(dois),
        "canonical_input_sha256": EXPECTED_INPUT_SHA256,
        "providers": [
            {
                "provider": output["provider"],
                "summary": output["result"]["summary"],
                "offline_replay_byte_for_byte_match": output["comparison"]["byte_for_byte_match"],
            }
            for output in outputs
        ],
        "secret_scan": scan,
        "acceptance": acceptance,
    }
    write_json(EVIDENCE_ROOT / "run-summary.json", summary)
    final_scan = secret_scan(scan_root=evidence_collection_root, excluded_paths=secret_scan_exclusion)
    if final_scan["hit_count"] != scan["hit_count"]:
        raise RunError("secret scan changed after acceptance sealing")
    write_json(EVIDENCE_ROOT / "secret-scan.json", final_scan)
    generate_integrity_files()
    if full_package and not acceptance["passed"]:
        raise RunError("provider artifacts were captured, but final acceptance gates did not pass")


def preflight() -> dict[str, Any]:
    dois = load_canonical_input()
    append_sys_path(S2_SCRIPTS)
    append_sys_path(CROSSREF_SCRIPTS)
    append_sys_path(OPENALEX_SCRIPTS)
    from s2_env import load_s2_api_key  # type: ignore
    from crossref_env import load_crossref_config  # type: ignore
    from openalex_env import load_openalex_api_key  # type: ignore

    s2_key = load_s2_api_key(ENV_PATH, environ={})
    openalex_key = load_openalex_api_key(ENV_PATH, environ={})
    crossref = load_crossref_config(ENV_PATH, environ={"CROSSREF_MAILTO": CROSSREF_EFFECTIVE_MAILTO})
    return {
        "canonical_input_count": len(dois),
        "canonical_input_sha256_matches": sha256_bytes(INPUT_PATH.read_bytes()) == EXPECTED_INPUT_SHA256,
        "s2_key_loaded": bool(s2_key),
        "openalex_key_loaded": bool(openalex_key),
        "crossref_config_loaded": bool(crossref.mailto),
        "crossref_effective_mailto": CROSSREF_EFFECTIVE_MAILTO,
        "optional_crossref_token_loaded": bool(crossref.api_token),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=(*PROVIDER_LANES, *PROVIDER_SELECTIONS), default="all")
    parser.add_argument(
        "--evidence-root",
        help="stable repository-relative or absolute evidence root for this process; defaults to the canonical final package",
    )
    parser.add_argument("--run", action="store_true", help="perform guarded live API work")
    parser.add_argument("--replay", action="store_true", help="perform network-free raw-body replay and finalize artifacts")
    parser.add_argument("--rebaseline-normalized", action="store_true", help="replace normalized output only during an explicitly recorded network-free rebaseline")
    parser.add_argument("--preflight", action="store_true", help="verify input and credentials without a network call")
    parser.add_argument("--archive-openalex-overlap-incident", action="store_true", help="recoverably archive a known non-canonical concurrent-process OpenAlex capture before clean recapture")
    args = parser.parse_args()
    if not any((args.run, args.replay, args.preflight, args.archive_openalex_overlap_incident)):
        parser.error("choose at least one of --preflight, --run, --replay, or --archive-openalex-overlap-incident")
    if args.rebaseline_normalized and (not args.replay or args.run):
        parser.error("--rebaseline-normalized requires --replay and cannot accompany --run")
    if args.archive_openalex_overlap_incident and any((args.run, args.replay, args.preflight, args.rebaseline_normalized)):
        parser.error("--archive-openalex-overlap-incident is a standalone recovery action")
    try:
        if args.evidence_root:
            configure_evidence_root(args.evidence_root)
        dois = load_canonical_input()
        if args.archive_openalex_overlap_incident:
            archive_openalex_overlap_incident()
            print("openalex_overlap_incident=archived")
            return 0
        if args.preflight:
            print(json.dumps(preflight(), sort_keys=True))
        selected = PROVIDER_SELECTIONS.get(args.provider, [args.provider])
        if args.run:
            # A deliberately partial source capture (for example the fresh
            # DOI-only S2/OpenAlex rerun used by the canonical-candidate
            # integration) must describe only the lanes it will actually
            # execute.  Do not let the historical default imply a Crossref
            # capture that did not occur in this evidence root.
            root_run_info(selected)
            for provider in selected:
                try:
                    if provider == "semantic-scholar":
                        asyncio.run(run_s2(dois))
                    elif provider == "crossref":
                        run_crossref(dois)
                    else:
                        run_openalex(dois)
                finally:
                    # api_guard's active runtime is process-global.  Clearing
                    # it here guarantees that a subsequent provider gets its
                    # own event sink even under --provider all.
                    uninstall_guard()
                print(f"provider={provider} live_run=terminal_checkpoint")
        if args.replay:
            for provider in selected:
                checkpoint = EVIDENCE_ROOT / provider / "checkpoint-state.json"
                if not checkpoint.exists() or not read_json(checkpoint).get("terminal"):
                    raise RunError(f"cannot replay before terminal checkpoint: {provider}")
            finalize(dois, selected, rebaseline_normalized=args.rebaseline_normalized)
            print("offline_replay=complete")
    except RunError as exc:
        print(f"full_provider_rerun_error={exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
