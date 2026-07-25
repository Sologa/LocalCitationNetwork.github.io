#!/usr/bin/env python3
"""Recoverably isolate a non-canonical provider capture incident.

The tool never deletes payloads.  It moves one provider directory to
``.capture-incidents/<stable-name>/<provider>/`` and writes a checksum manifest
that explains why the capture cannot be part of the canonical source lane.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import integrate_canonical_candidate_graph as integration


class IncidentError(RuntimeError):
    """The incident cannot safely be archived."""


def file_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): integration.sha256_bytes(path.read_bytes())
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".tmp")
    }


def archive(
    source_root: Path,
    provider: str,
    incident_name: str,
    reason: str,
    unreceipted_logical_request_id: str | None,
    allow_nonterminal: bool,
) -> dict[str, Any]:
    if provider not in integration.PROVIDERS:
        raise IncidentError(f"unsupported provider: {provider}")
    if not incident_name or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for character in incident_name):
        raise IncidentError("incident name must be a stable lowercase ASCII slug")
    source = source_root / provider
    state_path = source / "checkpoint-state.json"
    receipts_path = source / "request-attempt-receipts.jsonl"
    if not source.is_dir() or not state_path.is_file() or not receipts_path.is_file():
        raise IncidentError("source provider directory is incomplete")
    state = integration.read_json(state_path)
    if state.get("terminal") is not True and not allow_nonterminal:
        raise IncidentError("refuse to move a non-terminal provider capture")
    incident_root = source_root / ".capture-incidents" / incident_name
    archived_provider = incident_root / provider
    if incident_root.exists():
        raise IncidentError(f"incident root already exists: {incident_root}")
    hashes = file_hashes(source)
    receipts = integration.read_jsonl(receipts_path)
    duplicate_receipts = {
        receipt_id: count
        for receipt_id, count in Counter(str(row.get("receipt_id")) for row in receipts).items()
        if count > 1
    }
    incident_root.mkdir(parents=True, exist_ok=False)
    # Same workspace filesystem: rename is recoverable, exact, and avoids a
    # second copy of possibly large raw response bodies.
    source.replace(archived_provider)
    observed = file_hashes(archived_provider)
    if observed != hashes:
        raise IncidentError("archive move checksum mismatch")
    manifest = {
        "schema_version": 1,
        "kind": "non-canonical-provider-capture-incident",
        "provider": provider,
        "original_provider_path": source.relative_to(REPO_ROOT).as_posix(),
        "archived_provider_path": archived_provider.relative_to(REPO_ROOT).as_posix(),
        "reason": reason,
        "checkpoint_terminal_before_archive": state.get("terminal") is True,
        "nonterminal_archive_explicitly_allowed": allow_nonterminal,
        "receipt_count": len(receipts),
        "duplicate_receipt_ids": duplicate_receipts,
        "unreceipted_attempt": {
            "known": unreceipted_logical_request_id is not None,
            "logical_request_id": unreceipted_logical_request_id,
            "meaning": "A concurrent controller resume reached the provider request stage but failed during local atomic receipt-artifact creation; no raw response bytes or receipt were persisted for that non-canonical request. The clean replacement source run is required and this incident is retained rather than silently ignored.",
        },
        "file_count": len(hashes),
        "file_hashes": hashes,
    }
    integration.write_json(incident_root / "incident-manifest.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, help="source capture root inside this repository")
    parser.add_argument("--provider", required=True, choices=integration.PROVIDERS)
    parser.add_argument("--incident-name", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--unreceipted-logical-request-id")
    parser.add_argument("--allow-nonterminal", action="store_true", help="only for a stopped non-canonical incident")
    args = parser.parse_args()
    try:
        source_root = Path(args.source_root).resolve()
        source_root.relative_to(REPO_ROOT.resolve())
        manifest = archive(
            source_root,
            args.provider,
            args.incident_name,
            args.reason,
            args.unreceipted_logical_request_id,
            args.allow_nonterminal,
        )
        print(json.dumps({"provider": manifest["provider"], "file_count": manifest["file_count"]}, sort_keys=True))
    except (IncidentError, integration.IntegrationError) as exc:
        print(f"provider_capture_incident_error={exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
