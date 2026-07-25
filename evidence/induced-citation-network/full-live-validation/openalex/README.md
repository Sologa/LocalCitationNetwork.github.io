# OpenAlex full live validation

> Historical pre-alias replay：這個 package 的 921-edge graph 沒有把 duplicate
> DOI 的 alternate Work IDs 作為 target-only aliases。Current replay 是 924
> edges、0 outside edges，記錄在
> [`../../semantic-completeness-fix/`](../../semantic-completeness-fix/)。

這個 evidence package 記錄 canonical 804 DOI set 的完整 live `OpenAlex`
驗證。Production code 固定在
`dd5c1344464f06db7a82cc73939f5dcc118207a0`；完整 provider responses 與
derived graph 留在本機，Git 只保存 redacted receipts、bounded manifest 與
byte-for-byte checksums。

## 結果

- Canonical input：804 DOI
- Input SHA256：`d5f79be44575a7f32bf25b0f58dededbcfd489388e7e3ed69fd3096e99d70954`
- Nominal batch plan：`8 × 100 + 4`
- Original batch receipts：9
- Response-truncation split receipts：4
- Active top-level receipts：11
- Exact-DOI identity receipts：4
- Full HTTP attempts：17
- Full HTTP 200：17
- Full 429：0
- Lookup result：773 resolved，31 `not_found`
- Graph：804 nodes，921 internal edges，0 outside edges
- `retryExhausted`：0
- `identityCollision`：0
- `authorizationBlocked`：0
- Current schema validation：pass
- Raw-to-production `not_found` set：逐筆一致
- JSON roundtrip：pass

兩個 superseded truncation parents 保留為 immutable HTTP-200 `partial`
receipts；它們不是 active failures。兩者各被兩個 complete half receipts
取代，因此 active leaves 對 804 個 input positions 恰好完整覆蓋一次。

## Batch 仍然可用

這次不需要把 OpenAlex 全域 batch 從 100 降成 50，也不需要把 804 DOI
改成逐筆 requests。`oa-6` 與 `oa-7` 各自出現：

```text
meta.count = 101
results.length = 100
unique requested DOI = 99
```

原因是同一個 requested DOI 對應兩個 OpenAlex Works，導致另一個
requested DOI 被推到第一頁之外。Production adapter 保留原 parent
receipt、不使用 truncated records，也不把被擠出的 DOI 誤判為
`not_found`；它只對該 parent 做 ordered `50 + 50` split。四個 children
分別得到 `50/50`、`51/51`、`50/50`、`51/51`，因此不需要 unreceipted
page-2 request。

## Exact DOI collision resolution

四個 collision 都只用同一個 provider 的 exact-DOI child request：

| DOI | Parent candidates | Exact selected Work |
| --- | --- | --- |
| `10.3233/ssw200037` | `W3014089773`, `W3158794813` | `W3014089773` |
| `10.18653/v1/2023.acl-short.119` | `W39629494`, `W4385571667` | `W4385571667` |
| `10.1108/jd-07-2025-0207` | `W4417287242`, `W7128430305` | `W4417287242` |
| `10.1016/j.eswa.2022.118841` | `W36157791`, `W4296143727` | `W36157791` |

每個 exact child 都匹配 parent candidates 中恰好一個 Work。沒有 provider
fallback、沒有外部 DOI lookup，也沒有把 child attempt 隱藏在 parent
`attemptCount`。

## Citation data 與 closed set

Request 明確包含 `referenced_works` 與 `referenced_works_count`，所以 batch
回傳的是可建 outbound citation edges 的資料，不只是 DOI metadata。
Production adapter 先建立 804 個 input Works 的 provider-ID map，再只保留
兩端都在 input set 內的 references：

- 921 internal edges 被保留；
- 22,546 external references 被丟棄；
- 16 self loops 被丟棄；
- 0 external nodes/edges 被加入。

31 個 `not_found` 只表示這次 OpenAlex snapshot 沒有回傳可匹配 Work；
這 31 個 DOI nodes 仍保留在 graph，並標記
`lookupStatus=not_found`、`referencesStatus=unavailable`。

這條 lane 沒有執行 Top Citing、All Citing、Top Cited 或任何 citation
expansion。範圍外 papers 不會進 graph。

## 與 Semantic Scholar 的差異

同一份 804 DOI input 在 S2 得到 724 resolved、80 `not_found`、586
internal edges；OpenAlex 得到 773 resolved、31 `not_found`、921 internal
edges。這是兩個 provider 的 coverage 與 citation identity snapshot
不同，不代表應把結果混合，也不代表其中一個 provider 的 `not_found`
可以用另一個 provider 靜默補值。

S2 的正式 batch path 是 `POST /graph/v1/paper/batch`，804 inputs 使用
`500 + 304`；OpenAlex 使用 DOI OR list filters，nominal 100-item batches
再加 response-triggered adaptive splits。兩條 lane 都保留完整 804-node
universe。

## Smoke runner incident

3-DOI smoke 的唯一 provider request 本身是 HTTP 200、3/3 resolved。Request
完成後，local evidence runner 因缺少 `read_json()` helper 發生 `NameError`。
修正後使用 checkpoint resume 完成 post-processing，沒有刪除 checkpoint，
也沒有重送 provider request。Resume 前後
`request_receipts.jsonl` SHA256 都是
`2c1e8f7fa1d386aadf84f8c874f6a6b6217a1ea504f827ff398326541fc87488`。
Final aggregate log 的前兩行已另存為 tracked
`smoke-request-receipts.jsonl`；第三方可直接重算同一個 SHA，並確認只有
一個 `request_attempt` 與一個 HTTP-200 `request_succeeded`。

這個 incident 只影響 local evidence packaging；production adapter 的
network-free replay 另行通過。

## Production adapter replay

Raw live bodies 被送入 commit `dd5c134...` 的真正
`openAlexInducedAdapter`，使用 stub transport，因此 replay 本身 network
calls 為 0。結果：

- `adapterVersion=input-induced-v3`
- `providerRun.status=complete`
- 13 top-level receipts、4 identity receipts、17 attempts
- request starts：`0..16000 ms`，minimum gap 1000 ms
- 804 nodes、921 internal edges、0 outside edges
- 773 resolved、31 `not_found`
- schema validation、exact not-found set comparison、JSON roundtrip 全部通過
- runtime placeholder key 沒有進 graph

## Runtime、429 與 secrets

Live calls 使用：

- `scholarly-api-runtime`
- `openalex-api-wrapper`
- `/Users/xjp/Desktop/Paper_DB/API/.env`
- exact `OA_KEY` loader
- `api_guard`
- `PyAlex 0.21`，`pyalex.config.max_retries=0`
- provider concurrency 1
- request-start minimum interval 1 second

17 個 full-run attempts 都在第一次得到 HTTP 200，所以這次沒有實際 429。
429 beyond finite cap、Retry-After、Cancel、split-leaf retry 與 resume 由
network-free tests 驗證。`api_guard` 對最後一個 exact child 另記錄一次
internal `delayed` event，證明 guard 仍有第二層 pacing。

Secret-value scan 對 local evidence root 的 27 個檔案逐一比對實際
`OA_KEY` bytes，命中數為 0。Persisted artifacts 沒有 API key、
Authorization header 或 query string；Git-tracked artifacts 也不包含
raw response body。

## Artifact boundary

完整 raw root：

```text
/private/tmp/lcn_full_live/openalex_adaptive
```

總大小約 8.6 MB，包含：

- 1 個 smoke chunk；
- 13 個 full batch/split payloads；
- 4 個 exact-DOI identity payloads；
- full checkpoint；
- production replay calls、summary 與 1.56 MB graph；
- request receipts、guard events、live runner 與 replay driver。

Raw provider bodies 沒有加入 Git，也沒有進 primary controller context。
Terra reviewer 在隔離 worker context 中曾做一次 limited/truncated local search；
回傳 primary controller 的仍只有 bounded audit、hashes 與 locators。
`artifact-checksums.sha256` 保存 local-only artifacts 的 byte-for-byte
receipts；每個 locator 都是相對 `/private/tmp` 的可直接解析路徑。
`manifest.json` 保存 bounded summary。

獨立 readback 由 `gpt-5.6-terra` subagent 執行；reviewer 沒有 live API
calls，也沒有修改檔案。38/38 checksums、68/68 tests 與 production replay
均獨立通過；最終 P0/P1/P2 都是 0。完整 verdict 與 implementation review
gates 記錄在 `manifest.json` 與 `review-gates.json`。
