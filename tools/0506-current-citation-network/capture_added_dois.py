#!/usr/bin/env python3
"""Run the validated provider harness against only the 69 added 0506 DOIs."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import full_provider_rerun as shared


INPUT_PATH = REPO_ROOT / "evidence" / "0506-current-citation-network" / "input" / "added_dois.txt"
EVIDENCE_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network" / "sources" / "added-doi-provider-rerun"


def main() -> int:
    payload = INPUT_PATH.read_bytes()
    count = len([line for line in payload.decode("utf-8").splitlines() if line.strip()])
    if count != 69:
        raise shared.RunError(f"expected 69 added DOI rows, got {count}")
    shared.INPUT_PATH = INPUT_PATH
    shared.EXPECTED_INPUT_COUNT = count
    shared.EXPECTED_INPUT_SHA256 = hashlib.sha256(payload).hexdigest()
    shared.DEFAULT_EVIDENCE_ROOT = EVIDENCE_ROOT
    shared.EVIDENCE_ROOT = EVIDENCE_ROOT
    sys.argv = [sys.argv[0], "--evidence-root", str(EVIDENCE_ROOT), *sys.argv[1:]]
    return shared.main()


if __name__ == "__main__":
    raise SystemExit(main())
