# Full live validation

> Historical baseline：這個 package 是 citation-completeness recovery 與
> OpenAlex target-alias 修正前的 evidence，不是目前 final acceptance。
> Current evidence 在
> [`../semantic-completeness-fix/`](../semantic-completeness-fix/)。

這個 evidence root 保存 canonical 804 DOI set 的 provider-specific live
validation。根目錄的 `manifest.json` 與以下內容記錄 `Semantic Scholar`；
`OpenAlex` 的完整結果在 [`openalex/README.md`](openalex/README.md)。
兩個 provider lane 永遠不會混合。Git 只保存可公開、redacted 的 receipts；
API key 與完整 provider payload 不會進 Git。

## 結果

- Code commit：`65a62ffc4c1f6f40e0193ac47dcd006371e85872`
- Canonical input：804 DOI
- Input SHA256：`d5f79be44575a7f32bf25b0f58dededbcfd489388e7e3ed69fd3096e99d70954`
- Smoke gate：3 DOI，1 batch，HTTP 200，3 resolved
- Full run：兩個 batch，大小為 `500 + 304`
- Full request attempts：`1 + 1`
- Full HTTP statuses：`200 + 200`
- Full 429 次數：`0 + 0`
- Lookup result：724 resolved，80 not found，合計 804
- Graph：804 nodes，586 internal edges
- `retryExhausted`：0
- `identityCollision`：0
- `authorizationBlocked`：0
- Current schema validation：pass
- JSON roundtrip：pass

`Semantic Scholar /paper/batch` 的單次上限是 500，所以 804 DOI 不能放進
單一 700+ request；正確的完整計畫是 `500 + 304`。這次兩個 full batch
都在第一次嘗試成功，因此沒有實際觸發 429。429 的持續 retry 與 explicit
Cancel 行為另由 network-free scheduler tests 驗證。

## S2 的 not found 與 citation data

80 個 `not found` 表示 S2 沒有回傳可由該 DOI 對應的 paper record，不表示
這 80 個 DOI 被刪除。Closed-set graph 仍保留全部 804 nodes，這些 nodes
使用 `lookupStatus=not_found` 與 `referencesStatus=unavailable`。

Request 明確包含 `references.paperId`，因此 S2 確實回傳 outbound citation
identities，而不只是 DOI metadata。LCN 先建立 804 個 input papers 的
`paperId -> DOI node` map，再只保留兩端都在 input set 內的 references；
本次得到 586 條 internal edges。12,333 個指向 input set 外的 references
被正確丟棄，沒有生成外部 nodes。

Reference status 為：

- `available`：28
- `empty`：453
- `partial`：243
- `missing`：0
- `unavailable`：80

`referencesPartial` 是 citation-data completeness 狀態，不是 request
失敗。它表示 provider-reported reference count 與可用的 returned
reference identities 不完全相等，或 returned list 含不可用值。

## Runtime 與 secrets

Live calls 使用：

- `scholarly-api-runtime`
- `semantic-scholar-api-wrapper`
- `/Users/xjp/Desktop/Paper_DB/API/.env`
- `S2_KEY`，缺少時才 fallback 到 `SEMANTIC_SCHOLAR_API_KEY`
- `api_guard`，S2 lane concurrency 1、至少 1 request/second
- `semanticscholar 0.12.0`，`retry=False`，`debug=False`

Persisted receipts 只包含 host、path、method、status、timing 與 counts。
`x-api-key`、Authorization header、query string 與 request/response body
不在 guard events。Secret marker scan 沒有命中。

## Artifact boundary

完整 provider responses、checkpoint 與 derived graph 保留於本機
`/private/tmp/lcn_full_live/s2`，沒有加入 Git，也沒有把 raw payload
灌入 controller context。`artifact-checksums.sha256` 保存這些 local-only
artifacts 的 byte-for-byte receipts；`manifest.json` 保存 bounded summary。

獨立 readback 由 `gpt-5.6-terra` subagent 執行；它沒有打 live API，也沒有
修改檔案。它重算 artifact hashes、核對 guard events、重新執行目前
`induced-network.js` 的 validation 與 JSON roundtrip，結果為
`safe_to_publish: yes`。
