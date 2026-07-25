# Full provider rerun 稽核指南

這個資料夾保存同一組固定 804 DOI 的 `Semantic Scholar` 與 `Crossref` 完整 provider run。canonical input 是 `input/input-manifest.json`；其中的 DOI 順序、數量與 SHA256 必須等於 `data/induced-citation-network/input/doi_set.txt`。

## 請分開讀四個層次

1. **Request completion**：每個 provider 的 `request-attempt-receipts.jsonl` 是逐次 HTTP attempt 的收據。每筆 `response_body.artifact_path` 都指到該次的 lossless gzip body；`guard-events.jsonl` 只是不含 secret 的額外 telemetry。
2. **DOI resolution**：`normalized/per-doi-status.jsonl` 和 `.csv` 各有 804 個最後列。`resolved`、`not_found`、`identity_collision`、`authorization_blocked` 與 `terminal_failure` 是互斥的 DOI lookup 結果；不要把 `not_found` 當成移除 node。
3. **Reference completeness**：`reference_transport_complete` 與 `reference_completeness_classification` 是兩個不同欄位。前者證明 request/pagination 已得到可判讀的 provider 結果；後者描述 reference 資料是否完整。`available` / `empty` 表示 page exhaustion 與 provider count 可對上；`partial`、`missing`、`unavailable` 會保留原因和 raw locator。`Semantic Scholar` 若回傳有效的 `data: null`，會標成 transport complete 但 `unavailable`，不會偽裝成空 reference。不能把 batch 的 nested `references` 當完整資料。
4. **Induced-edge result**：`normalized/nodes.jsonl`、`edges.jsonl`、`reference-entries.jsonl`、`dropped-references.jsonl`、`usable-target-identifiers.jsonl` 保持 closed-set 限制。`identity-resolution-ledger.jsonl` 對每個 DOI 保存 provider identity、alias、external IDs 與 metadata receipt；`identity-aliases.jsonl` 只記錄有 provider redirect proof 的 alias。edge 的兩端都必須屬於 canonical 804 DOI；外部、無法用的、duplicate 和 self-loop reference 都在 ledger 中，不可被靜默丟棄。

`Crossref` 的 `reference[].DOI` 只用來產生其自己的 outbound internal edge。`is-referenced-by-count` 與 OpenURL cited-by count 沒有被當成 incoming citation edge。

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
- `file-inventory.jsonl`：artifact path、provider、role、bytes、SHA256、record count
- `root-checksums.sha256`：所有內容 artifact 的 checksum；它本身與 inventory 是 self-referential manifest exception，例外在檔案開頭明記
- `validation-report.json` 和 `audit/`：controller 與獨立 readback 的結論
- `audit/normalization-rebaseline.json`：若存在，記錄 network-free normalized output rebaseline 的原因、前後 hash 與零 live API call 證據
- `audit/independent-readback.md`：獨立 reviewer 的 no-live final verdict、範圍與 exact locator
