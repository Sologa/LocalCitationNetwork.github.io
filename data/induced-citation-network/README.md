# Induced Citation Network Data

這個資料夾保存 induced citation network 的 canonical DOI input。資料來源是 Google Sheets workbook `0504 - Merged Canonical` 的 `Work_Canonical` tab，並保留原始 Sheet row order；資料中沒有 silent dedupe。

## Data scope

- canonical works：842
- `include_in_doi_set=true`：804
- 缺少 `canonical_doi`、但 `bibtex_present=true`：38
- normalized DOI duplicate groups：0
- `review_legacy_sici`：1（保留在 DOI set，不因特殊字元被排除）

目前只處理 DOI lane。38 筆沒有 `canonical_doi` 的 rows 仍完整保留於 `input/doi_rows.csv`，但不進入 `doi_set.txt` 與 `doi_set.json`。本資料夾不保存 `bibtex_raw`；只保存 `bibtex_present` flag。

## Files

- `input/doi_rows.csv`：842 筆 row-level canonical manifest，保留 Sheet provenance、status 與 exclusion reason。
- `input/doi_set.txt`：804 筆 normalized DOI，一行一筆，依原始 Sheet order。
- `input/doi_set.json`：804 筆 machine-readable DOI objects，含 DOI-set index 與 source row locator。
- `input/source_receipt.json`：source metadata、normalization/deduplication policy、counts、legacy locator，以及其他 data files 的 byte size 與 SHA256。

## Contract

- `input_order` 是全部 842 筆 canonical rows 的 1-based order。
- `input_index` 是 804 筆 DOI set 的 1-based order。
- `source_row_number` 是 `Work_Canonical` 的實際 Sheet row。
- DOI normalization：trim、移除開頭的 `doi:` 或 `https://doi.org/`、lowercase。
- 不合併、不重新排序、不補造 DOI。
- legacy SICI DOI 使用 `doi_syntax_status=review_legacy_sici`，仍設為 `include_in_doi_set=true`。
- 缺少 DOI 的 rows 使用 `doi_syntax_status=missing` 與 `exclusion_reason=missing_canonical_doi_bibtex_available`。

Source live read time：`2026-07-24T20:01:52.231Z`
