# Induced citation network evidence

目前可作為最終結果使用的封包是 `full-provider-rerun/`。

- `full-provider-rerun/manifest.json`：固定 804 DOI universe、三條 provider lane 與 artifact locator
- `full-provider-rerun/AUDIT_GUIDE_zh-TW.md`：離線驗證與結果解讀方式
- `full-provider-rerun/semantic-scholar/`、`crossref/`、`openalex/`：各 provider 的 raw receipts、raw bodies、normalized graph 與 network-free replay
- `.capture-incidents/`：與最終封包相關、但明確不參與 canonical graph 的 capture incident；必須依其 incident manifest 解讀

先前的 probe、historical live validation 與 pre-final normalized evidence 已保留在 `.archived-pre-final/`，不應與 `full-provider-rerun/` 的最終結果混用。
