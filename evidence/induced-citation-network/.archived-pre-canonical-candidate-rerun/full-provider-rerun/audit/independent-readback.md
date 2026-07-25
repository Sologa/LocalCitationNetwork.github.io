# 獨立 no-live readback

## Verdict: PASS

Package manifest SHA256: `6ae124e7c50df6bd400dc5310e2afdfb2cb78ceedfe236092b2f09ba8627e4d0`

此文件記錄一位獨立 reviewer 對本封包所做的 read-only、network-free final check。reviewer 沒有修改檔案、沒有呼叫任何 provider API，也沒有把 raw provider body 放進 review context。核心 evidence checks 為 **43/43 PASS**；最後重新封存後的完整 automated readback 為 **5,313/5,313 PASS**、`live_api_calls=0`。

| Provider | HTTP receipts | nodes / internal edges | DOI lookup | normalized ↔ replay |
|---|---:|---:|---|---|
| `Semantic Scholar` | 879；200=785、429=93、500=1 | 804 / 1,099 | 724 resolved、80 not_found | 29 files exact |
| `Crossref` | 806；200=629、301=2、404=175 | 804 / 803 | 629 resolved、175 not_found | 31 files exact |
| `OpenAlex` | 17；200=17 | 804 / 924 | 773 resolved、31 not_found | 31 files exact |

## 已獨立確認

- canonical input 為有序 804 DOI，SHA256 是 `d5f79be44575a7f32bf25b0f58dededbcfd489388e7e3ed69fd3096e99d70954`；`input/input-manifest.json`、`input/ordered-dois.jsonl` 與 source file 一致。
- 三個 canonical provider checkpoint 都是 terminal。每一筆 receipt 的 raw request/response gzip descriptor、stored/uncompressed hash、locator、host、guard-event status sequence 與 transport totals 都能對上。
- 每個 `normalized/` 與 `replay/` tree 都 byte-for-byte identical；每條 graph 都保留完整有序的 804 nodes，所有 edge 都在 closed set 內，且 `edges.jsonl`、`nodes.jsonl` 與 `induced-graph-js.json` 的 edge/status parity 一致。
- `acceptance.json` 的三條 provider gate 都是 PASS；`secret-scan.json` 對 `evidence/induced-citation-network` 下的 3,704 個檔案（包括 `.archived-pre-final/`）掃描為 0 hits，唯一排除的是其自身 `full-provider-rerun/secret-scan.json`；獨立 auth-header pattern recheck 也為 0。
- `audit/normalization-rebaseline.json` 與 `audit/openalex-project-graph-rebaseline.json` 都記錄了 zero live API call 的原因與 replacement hash；後者只修正 OpenAlex Work URL 到 Work ID 的 project adapter representation，不改寫 lossless provider record 或 raw body。

## Concurrent-process incident

`.capture-incidents/openalex-concurrent-process-overlap/` 保存 controller session 異常造成的非 canonical OpenAlex capture：28 original receipts、46 retained files、26 raw requests、17 raw responses。兩個重複 receipt ID 都在 `incident-manifest.json` 中明確列出，且 relocation descriptor/hash 全部可驗證。

此 incident **不參與** canonical `openalex/` graph；新的 canonical lane 是獨立的單一 process capture。由於 incident 與 canonical lane 都會出現一些相同的 logical receipt ID，讀取時必須以 provider lane/response artifact path 為 scope；canonical reference locators 一律指向 `openalex/raw/responses/`。

## Provider limitations

- `Semantic Scholar` 有 631 個 resolved DOI 的 reference availability limitation；這些是 provider completeness classification，不是 transport failure。
- `Crossref` 有 616 個 resolved DOI 的 reference metadata limitation；`reference[].DOI` 只產生 Crossref 自己的 outbound internal edge，沒有把 cited-by count 當 incoming edge。
- `OpenAlex` 的 resolved record 都有 transport-complete `referenced_works` evidence；其 31 個 not_found DOI 仍保留為 canonical nodes。

## Exact locators

- `manifest.json`、`acceptance.json`、`validation-report.json`、`secret-scan.json`
- `semantic-scholar/normalized/{nodes.jsonl,edges.jsonl,summary.json}`
- `crossref/normalized/{nodes.jsonl,edges.jsonl,summary.json}`
- `openalex/normalized/{nodes.jsonl,edges.jsonl,summary.json}`
- `.capture-incidents/openalex-concurrent-process-overlap/incident-manifest.json`
- `file-inventory.jsonl`、`root-checksums.sha256`
