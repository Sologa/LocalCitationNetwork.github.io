# Pre-final evidence 封存說明

此隱藏資料夾保存 `full-provider-rerun/` 成為最終結果之前的 evidence data。所有內容以 Git move 方式保留，沒有刪除或改寫其 historical bytes。

## 已封存項目

- `semantic-completeness-fix/`：先前的 network-free replay evidence
- `full-live-validation/`：先前的 live-validation baseline
- `implementation-smoke/`、`normalized/`、`raw/`、`requests/`：bounded probe 與 implementation evidence
- `probe_manifest.json`、`probe_manifest.sha256`、`probe_runs.jsonl`、先前 `README.md`、`code_audit.md`

## 現在應使用的結果

請以同層的 `../full-provider-rerun/` 為唯一 final package。它包含同一個固定 804 DOI input 的 `Semantic Scholar`、`Crossref`、`OpenAlex` raw provider run、normalized graph、offline replay、checksum、inventory 與獨立 readback。

canonical input `data/induced-citation-network/input/doi_set.txt`、程式與測試沒有被移入本封存資料夾。
