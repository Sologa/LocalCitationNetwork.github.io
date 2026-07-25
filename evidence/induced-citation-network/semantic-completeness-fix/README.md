# Citation completeness production hardening

這個 evidence package 記錄 canonical 804 DOI `ref pool` 的 production
hardening。Plugin/MCP 不在本次目標內；本次只修 LCN 的 closed-set provider
lane、citation completeness、receipt validation 與 live pacing。

## 最終結論

- Final implementation commit：`6a49a17c4ac7f3283415e0f4cfed7bec8dae3865`
- Canonical input：804 DOI，source order 完整保留
- S2 initial lookup：真正的 `500 + 304` batch
- S2 selective recovery：3 `batch`、209 `singleton_batch`、209
  `references_page`
- Logical receipts：423，全部 terminal，0 failed / cancelled
- HTTP attempts：665；HTTP 200：423；HTTP 429：242
- 429 最後全部回到同一 logical request 成功，沒有 provider fallback
- Configured S2 dispatch interval：1200ms
- Observed final guard minimum gap：1197ms
- Observed gaps below 1100ms：0
- Graph：804 nodes、1099 internal edges、0 outside edges
- Lookup：724 resolved、80 `not_found`
- Reference status：45 `available`、71 `empty`、608 `partial`、0
  `missing`、80 `unavailable`
- Schema validation、JSON roundtrip、source order、closed set、secret scan：pass
- Independent Terra readback：pass，0 findings

`providerRun.status=partial` 不是 HTTP 或程式失敗。它表示 S2 對部分 resolved
papers 仍回傳 null、blank 或其他不可用的 reference identities；程式現在會
誠實保留 `referencesStatus=partial`，不再把它們偽裝成 `empty`。

## 為什麼不能只停在兩個 batch

兩個 initial batches 能完成 804 DOI 的 paper lookup，但
`references.paperId` 可能被截斷、回傳 `data=null`，或只有部分 entries。
歷史 pre-recovery baseline 因而只有 586 internal edges，並把 453 篇標成
`empty`。Selective same-provider recovery 後得到 1099 internal edges，真正
的 `empty` 降為 71。

Recovery 不會把 ref pool 外的 papers 加進 graph。它只補齊已在 804
canonical inputs 內的 source paper outbound reference identities，再把
target 與 ref pool 的 provider-ID map 做交集。

## 修正內容

### Semantic Scholar

- 依 request position 綁定 canonical DOI；returned DOI 若存在必須吻合。
- `referenceCount > 0` 且 returned entries 為 0 時標 `partial`，不能標
  `empty`。
- 只針對 count-incomplete records 做 bounded batch、singleton 與
  references pagination。
- Recovery provider identity 漂移時 fail closed。
- S2 object reference 只有 nonblank string `paperId` 可用；numeric、blank
  或 malformed identity 計入 `nullOrUnusableDropped`。
- 429 不受一般 finite attempt cap 截斷；只有 explicit Cancel 能停止。
- Dispatch interval 從 1100ms 提高到 1200ms，讓 guarded network starts
  保持至少 1100ms。

### OpenAlex

- Exact-DOI collision resolution 只選一個 canonical Work。
- 其他 collision-candidate Work IDs 只作 target-side aliases；不合併
  metadata/outbound references，也不落在 graph nodes。
- Alias identity 若被兩個 DOI claims，整體 fail closed。
- List row 缺 nonblank Work `id` 時是 protocol failure，不能生成無法映射的
  resolved node。
- Current raw replay：804 nodes、924 internal edges、0 outside edges；相較
  歷史 921-edge replay，target aliases 恢復 3 條原本漏掉的 inbound edges。

### Receipt/import validation

- `referenceRecoveryReceipts` 驗證每個 parent/input position 最多一個
  multi-item `batch` 與一個 `singleton_batch`。
- `references_page` 必須在該 position 的 singleton 後，offset 從 0 開始且
  嚴格遞增、不重複。
- `providerIdAliases` 若出現在 persisted graph node，direct validation
  拒絕；migration 會剝除後再驗證。

## 1100ms diagnostic run

第一個 production-hardening run 使用 1100ms scheduler interval。它完成
804 nodes、1099 edges、739 attempts，且所有 gaps 都大於 1000ms；但 guard
量到 minimum 1092ms，738 個相鄰 gaps 中有 6 個低於 SDD 要求的 1100ms。
Terra 因此判定 FAIL，該 run 沒有被當成 final。

`guard-events-1100ms-diagnostic.jsonl` 完整保存這次 redacted failure
evidence。修正後的 `guard-events.jsonl` 才是 final PASS evidence。

## Artifact boundary

Git 保存：

- `manifest.json`：bounded machine-readable summary
- `review-summary.json`：review gates 與 resolved findings
- `guard-events.jsonl`：final redacted live events
- `guard-events-1100ms-diagnostic.jsonl`：已知 FAIL 的 redacted events
- `artifact-checksums.sha256`：tracked 與 local-only artifacts 的 hashes

完整 graphs、summary 與 raw replay artifacts 留在 `/private/tmp`，沒有加入
Git，也沒有把 bulk graph/body 灌入 controller context。API key、headers、
query/body payload 均未持久化。
