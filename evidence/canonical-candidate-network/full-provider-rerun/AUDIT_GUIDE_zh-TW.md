# Canonical candidate directed graph 稽核指南

這個 package 的 node key 是 Google Sheet `Work_Canonical` 的 `canonical_candidate_id`。固定 universe 有 842 個 candidate：804 個有 DOI、38 個無 DOI；順序與 membership 在 `data/canonical-candidate-network/input/canonical_candidate_manifest.jsonl`，以及 `normalized/canonical-candidate-membership.jsonl`。

## 請分開閱讀四個層次

1. **Request completion**：所有 live HTTP raw request、raw response、attempt receipt、guard telemetry 都在上層 `../sources/`。`sources/doi-s2-openalex-rerun/` 是新跑的 DOI S2/OpenAlex；`sources/no-doi-provider-rerun/` 是新跑的無 DOI provider-ID lane；`sources/crossref-doi-rerun/` 是 lossless Crossref DOI-only source copy。每一個 receipt 的 `artifact_path` 都相對於其 source root；若有非 canonical capture incident，會明列在 `manifest.json` 的 `source_roots.capture_incidents`，不會混進 final graph。
2. **Identifier resolution**：`normalized/providers/<provider>/per-candidate-status.jsonl` 各有 842 列。S2/OpenAlex 的無 DOI candidate 使用 Sheet snapshot 的 `s2_paper_ids` / `openalex_ids`；唯一兩種 ID 都缺失的 candidate 仍是 node，但會是明確的 `unavailable_no_identifier`。Crossref 僅處理 DOI，所以其 38 個無 DOI 列清楚標作 `crossref_doi_only_provider_scope`。
3. **Reference completeness**：provider status 的 `reference_transport_complete` 和 `reference_completeness_classification` 分開表示 transport 與 provider metadata completeness。S2 的 relation endpoint pagination、OpenAlex `referenced_works`、以及 Crossref `reference[].DOI` 各保留自己的 evidence；沒有把 cited-by count 當 directed edge。
4. **Directed union result**：`normalized/nodes.jsonl` 只有 842 個 `canonical_candidate_id` nodes；`normalized/edges.jsonl` 是去重後的 directed edge。`provider-edge-ledger.jsonl` 保存每個 provider evidence；`edge-overlap-ledger.jsonl` 只記錄合併時被去重的重疊證據。外部、null/unusable、self-loop、provider-internal duplicate 全在相應 dropped ledger，沒有靜默捨棄。

## 離線驗證

在 repository root 執行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/integrate_canonical_candidate_graph.py --replay --verify
PYTHONDONTWRITEBYTECODE=1 python3 tools/audit_canonical_candidate_graph.py --root evidence/canonical-candidate-network
```

第一個命令不會呼叫 network；它用已保存的 source normalized/raw evidence 重建 `replay/`，並以 `replay-comparison.json` 比對 `normalized/` 的 byte hash。第二個命令驗證 source receipt gzip checksum、完整 membership、category reconciliation、directed closed graph、root inventory 與 secret scan。
