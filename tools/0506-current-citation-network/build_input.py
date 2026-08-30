#!/usr/bin/env python3
"""Freeze the live 0506 Work_Canonical snapshot for citation graph work."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network"
INPUT_ROOT = PACKAGE_ROOT / "input"
SNAPSHOT_PATH = INPUT_ROOT / "work_canonical_snapshot.jsonl"
OLD_MANIFEST_PATH = REPO_ROOT / "data" / "canonical-candidate-network" / "input" / "canonical_candidate_manifest.jsonl"


class InputError(RuntimeError):
    """The live Sheet snapshot cannot form an unambiguous work population."""


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise InputError(f"non-object row at {path}:{line_number}")
        rows.append(value)
    return rows


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for row in rows), encoding="utf-8")


def normalized_doi(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text if text.startswith("10.") and "/" in text else None


def split_values(value: Any) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return []
    text = value.replace("\r", "\n").replace(";", "\n").replace("|", "\n")
    values: list[str] = []
    for chunk in text.split("\n"):
        item = chunk.strip()
        if item and item not in values:
            values.append(item)
    return values


def require_unique(rows: list[dict[str, Any]], field: str) -> None:
    values = [str(row.get(field) or "").strip() for row in rows]
    if any(not value for value in values):
        raise InputError(f"blank {field}")
    if len(set(values)) != len(values):
        raise InputError(f"duplicate {field}")


def build_manifest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sheet_rows = [int(row.get("_sheet_row") or 0) for row in rows]
    if sheet_rows != list(range(5, 916)):
        raise InputError("Sheet row provenance must be the ordered range 5..915")
    require_unique(rows, "work_id")
    require_unique(rows, "canonical_candidate_id")
    manifest: list[dict[str, Any]] = []
    seen_dois: dict[str, str] = {}
    for index, row in enumerate(rows, start=1):
        doi = normalized_doi(row.get("canonical_doi"))
        work_id = str(row["work_id"]).strip()
        if doi:
            previous = seen_dois.get(doi)
            if previous and previous != work_id:
                raise InputError(f"DOI {doi} maps to both {previous} and {work_id}")
            seen_dois[doi] = work_id
        manifest.append(
            {
                "work_index": index,
                "work_id": work_id,
                "canonical_candidate_key": str(row.get("canonical_candidate_key") or ""),
                "canonical_candidate_id": str(row["canonical_candidate_id"]).strip(),
                "candidate_ids": split_values(row.get("candidate_ids")),
                "title": str(row.get("title") or ""),
                "year": row.get("year") or None,
                "venue": str(row.get("venue") or ""),
                "canonical_doi": doi,
                "alternate_dois": [item for item in (normalized_doi(value) for value in split_values(row.get("alternate_dois"))) if item],
                "arxiv_ids": split_values(row.get("arxiv_ids")),
                "s2_paper_ids": split_values(row.get("s2_paper_ids")),
                "openalex_ids": split_values(row.get("openalex_ids")),
                "fulltext_labels": split_values(row.get("fulltext_labels")),
                "lanes": split_values(row.get("lanes")),
                "populations": split_values(row.get("populations")),
                "source_flows": split_values(row.get("source_flows")),
                "needs_human_review_any": bool(row.get("needs_human_review_any")),
                "label_review_required_any": bool(row.get("label_review_required_any")),
                "source_sheet_row": int(row["_sheet_row"]),
            }
        )
    return manifest


def main() -> int:
    rows = read_jsonl(SNAPSHOT_PATH)
    if len(rows) != 911:
        raise InputError(f"expected 911 live Work_Canonical rows, got {len(rows)}")
    manifest = build_manifest(rows)
    old_rows = read_jsonl(OLD_MANIFEST_PATH)
    old_by_work = {str(row["work_id"]): row for row in old_rows}
    new_by_work = {str(row["work_id"]): row for row in manifest}
    retained = sorted(set(old_by_work) & set(new_by_work))
    added = [row for row in manifest if row["work_id"] not in old_by_work]
    removed = sorted(set(old_by_work) - set(new_by_work))
    rekeyed = [
        {
            "work_id": work_id,
            "old_canonical_candidate_id": old_by_work[work_id].get("canonical_candidate_id"),
            "new_canonical_candidate_id": new_by_work[work_id].get("canonical_candidate_id"),
            "old_canonical_doi": old_by_work[work_id].get("canonical_doi"),
            "new_canonical_doi": new_by_work[work_id].get("canonical_doi"),
        }
        for work_id in retained
        if old_by_work[work_id].get("canonical_candidate_id") != new_by_work[work_id].get("canonical_candidate_id")
        or normalized_doi(old_by_work[work_id].get("canonical_doi")) != new_by_work[work_id].get("canonical_doi")
    ]
    if removed or rekeyed:
        raise InputError(f"unexpected destructive population delta: removed={len(removed)} rekeyed={len(rekeyed)}")
    added_dois = [row["canonical_doi"] for row in added]
    if len(added) != 69 or len(added_dois) != 69 or any(doi is None for doi in added_dois):
        raise InputError("expected exactly 69 added DOI-addressable works")
    write_jsonl(INPUT_ROOT / "canonical_work_manifest.jsonl", manifest)
    write_jsonl(INPUT_ROOT / "added_work_manifest.jsonl", added)
    (INPUT_ROOT / "added_dois.txt").write_text("\n".join(str(doi) for doi in added_dois) + "\n", encoding="utf-8")
    delta = {
        "schema_version": 1,
        "old_population": len(old_rows),
        "current_population": len(manifest),
        "retained_work_count": len(retained),
        "added_work_count": len(added),
        "removed_work_count": len(removed),
        "rekeyed_work_count": len(rekeyed),
        "added_work_ids": [row["work_id"] for row in added],
        "added_canonical_candidate_ids": [row["canonical_candidate_id"] for row in added],
        "added_doi_count": len(added_dois),
    }
    write_json(INPUT_ROOT / "population_delta.json", delta)
    input_bytes = (INPUT_ROOT / "added_dois.txt").read_bytes()
    summary = {
        **delta,
        "doi_work_count": sum(row["canonical_doi"] is not None for row in manifest),
        "no_doi_work_count": sum(row["canonical_doi"] is None for row in manifest),
        "added_dois_sha256": hashlib.sha256(input_bytes).hexdigest(),
    }
    write_json(INPUT_ROOT / "input_summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
