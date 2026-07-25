#!/usr/bin/env python3
"""Recoverably seal the superseded DOI-only provider package in a dot directory.

The canonical-candidate package is self-contained: its Crossref source lane is
already a byte-verified copy.  This tool is deliberately narrow: it moves only
the prior ``full-provider-rerun`` package after the new package has passed both
automated and independent offline audit checks.  It never deletes a file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import integrate_canonical_candidate_graph as integration


SOURCE = REPO_ROOT / "evidence" / "induced-citation-network" / "full-provider-rerun"
ARCHIVE_PARENT = REPO_ROOT / "evidence" / "induced-citation-network" / ".archived-pre-canonical-candidate-rerun"
DESTINATION = ARCHIVE_PARENT / "full-provider-rerun"
FINAL_ROOT = REPO_ROOT / "evidence" / "canonical-candidate-network" / "full-provider-rerun"


class ArchiveError(RuntimeError):
    """The old package cannot safely be sealed."""


def file_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): integration.sha256_bytes(path.read_bytes())
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".tmp")
    }


def require_new_package_acceptance() -> None:
    acceptance_path = FINAL_ROOT / "acceptance.json"
    audit_path = FINAL_ROOT / "audit" / "independent-readback.json"
    if not acceptance_path.is_file() or not audit_path.is_file():
        raise ArchiveError("new canonical-candidate acceptance or independent audit is missing")
    acceptance = integration.read_json(acceptance_path)
    audit = integration.read_json(audit_path)
    if acceptance.get("passed") is not True:
        raise ArchiveError("new canonical-candidate acceptance is not passed")
    if audit.get("verdict") != "PASS" or audit.get("network_calls") != 0:
        raise ArchiveError("new canonical-candidate independent offline audit is not PASS")


def archive() -> dict[str, Any]:
    require_new_package_acceptance()
    if not SOURCE.is_dir():
        raise ArchiveError(f"legacy package is missing: {SOURCE}")
    if DESTINATION.exists():
        raise ArchiveError(f"archive destination already exists: {DESTINATION}")
    before = file_hashes(SOURCE)
    if not before:
        raise ArchiveError("refuse to archive an empty legacy package")
    ARCHIVE_PARENT.mkdir(parents=True, exist_ok=False)
    SOURCE.replace(DESTINATION)
    after = file_hashes(DESTINATION)
    if after != before:
        # The move is on one workspace filesystem.  Restore the original
        # location before failing if the post-move verification is unexpected.
        DESTINATION.replace(SOURCE)
        ARCHIVE_PARENT.rmdir()
        raise ArchiveError("post-move checksum verification failed; original location restored")
    manifest = {
        "schema_version": 1,
        "kind": "sealed-superseded-doi-only-provider-package",
        "reason": "Superseded by the canonical_candidate_id 842-node integration; retained losslessly for audit rather than used as final output.",
        "original_path": SOURCE.relative_to(REPO_ROOT).as_posix(),
        "archived_path": DESTINATION.relative_to(REPO_ROOT).as_posix(),
        "move_method": "Path.replace within one workspace filesystem; no payload transformed or deleted",
        "file_count": len(before),
        "file_hashes": before,
    }
    integration.write_json(ARCHIVE_PARENT / "archive-manifest.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true", help="perform the verified, recoverable archive move")
    args = parser.parse_args()
    try:
        if not args.archive:
            raise ArchiveError("pass --archive to perform the sealed move")
        result = archive()
        print(json.dumps({"archived_path": result["archived_path"], "file_count": result["file_count"]}, sort_keys=True))
        return 0
    except (ArchiveError, integration.IntegrationError) as exc:
        print(f"legacy_evidence_archive_error={exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
