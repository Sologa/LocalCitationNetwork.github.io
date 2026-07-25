# Input-Induced Citation Network Software Design Document

Status: `implementation-ready`

Target baseline: `d55b8ac57bb72f9ef8279a91981e5788bf8a1249`

Pinned upstream audit commit: `6a21efc4b946b3ec098bb29e7d039731848e93a6`

Target schema: `schemaVersion = 2`

Target scope: `scopeMode = "input-induced"`

---

## 1. Executive decision

### 1.1 直接答案

不需要整體重寫原本的三個 backend。

實作應採用 surgical changes：

1. 保留現有 `callAPI`、`currentGraph`、Vue UI 與 legacy graph flow。
2. 新增 provider-neutral 的 DOI normalization、input ledger、chunk scheduler、response reconciliation、closed-set edge induction。
3. 對 Semantic Scholar、OpenAlex、Crossref 各自增加一條 `input-induced` adapter path。
4. `legacy-expanded` 繼續走現有流程；不改變其 provider identity、Top/All Cited/Citing 行為與既有 `10/10` preference。
5. `ENABLE_INPUT_INDUCED=true` 時，新的 source-free DOI custom-list import 預設走 `input-induced`；flag off 時維持 legacy behavior/default。

這樣能解決真正的問題：

- Semantic Scholar 由單一超大 request 改成合法的 `500`-item chunks。
- OpenAlex 由 `804` 次 singleton lookup，加上不必要的 `cites:` calls，改為最多 `100` DOI 的 OR batches。
- Crossref 因沒有正式等價的 POST batch，不能假裝已具備 batch；改用 bounded singleton scheduler、pacing、resume 與 terminal status，避免目前無限 recursive `120s` retry。

### 1.2 Citation information 的答案

本功能只需要 outbound references，不需要 Top Citing 或任何 external paper expansion。

- Semantic Scholar batch 可回傳 `references.paperId`。
- OpenAlex DOI OR batch 可回傳 `referenced_works`。
- Crossref work record 可回傳 `reference[].DOI`，但只是一部分有 DOI 的 outbound references。

這些資料足以建立「input set 內」的 citation edge；它們不是完整的 incoming citation identity list，也不能被描述成完整 citation coverage。

`A → B` 的唯一語義是：provider 回報 `A references B`，而且 A、B 都在本次 input DOI set。

### 1.3 不納入外部 papers

`input-induced` 永遠不加入不在 input set 的 papers。

- 不建立 external nodes。
- 不建立 external edges。
- 不執行 Top Cited、All Cited、Top Citing、All Citing。
- 不執行 OpenAlex `cites:`。
- 不把 provider 回傳的外部 reference metadata 補成新 node。

外部 reference occurrence 只做計數，記為 `externalDropped`。

---

## 2. Problem statement

目前 Local Citation Network 的 source-free custom list 仍沿用 expanded-network pipeline：

1. 先把輸入轉成 provider article objects。
2. 再根據 references/citations 計算 Top/All Cited/Citing。
3. provider IDs 同時被當作 graph identity。
4. renderer 只保留有年份且有連線的 nodes。

這與本次需求不同。本次輸入本身就是完整、封閉的研究範圍；系統只需回答：

> 這 804 個 DOI 之間，provider 能證實哪些 outbound citation relationships？

目前設計造成四類問題：

- Semantic Scholar `/paper/batch` 有 `500` ids 上限，但現有 code 是單一未分 chunk 的 call。
- OpenAlex input path 逐筆 lookup，並且 source/input phase 即使 Citing 設為 0，仍會呼叫 `cites:`。
- Crossref 逐筆呼叫且 retry 無上限；長時間 429 或 network failure 可能永不終止。
- 現有 renderer 排除 isolated、provider unresolved 與 missing-year nodes，因此不能保證 804-node closed universe。

---

## 3. Goals

### 3.1 Functional goals

1. 接受 ordered DOI input。
2. 對實際 canonical dataset 建立 804 個 unique DOI nodes。
3. 保留全部 842 個 source rows 的 provenance，其中 38 個 no-DOI rows 明確排除於本版 DOI run。
4. 只用單一、使用者選定的 provider 完成一次 run。
5. 只取 input papers 的 outbound references。
6. 只在 reference target 也屬於 input set 時建立 edge。
7. 無論 provider resolution、reference availability、年份或 degree，所有 input DOI nodes 都保留。
8. 支援 bounded batching、bounded retry、cancel、resume failed chunks。
9. JSON、URL、localStorage 可分辨 `input-induced` 與 `legacy-expanded`。
10. legacy graphs 與現有 10/10 preference 保持不變。

### 3.2 Reliability goals

1. 所有 chunk 最終必須進入 terminal state。
2. UI loading 必須結束。
3. 不依賴 provider response order。
4. 不把 missing value 當成 0。
5. provider identity collision 必須 fail closed。
6. 不做 silent provider fallback 或 provider mixing。

### 3.3 Reproducibility goals

1. input order 可回溯至 Sheet row。
2. 每個 node 可回溯至 input ledger positions。
3. 每個 provider run 可輸出 bounded request/chunk receipts。
4. graph JSON 保存 scope、provider、status、counts 與 normalization contract。
5. 不在 evidence、JSON export 或 console receipt 中保存 API secrets。

---

## 4. Non-goals

本版明確不處理：

- 38 筆沒有 `canonical_doi` 的 BibTeX-only rows。
- 由 BibTeX、title、author、arXiv ID 推測或補 DOI。
- Zotero item schema、Zotero library sync 或 attachment ingest。
- abstract、full text、reference context 或 citation context。
- Top/All Cited/Citing expansion。
- external-node discovery。
- provider merge、provider voting 或 automatic fallback。
- Crossref incoming citing-work identities。
- Co*Citation Network、RICS 或 OpenCitations induced adapter。
- 改寫 legacy graph identity。
- 宣稱任一 provider 提供完整 reference coverage。

### 4.1 Input format boundary

`input-induced` v1 的 canonical input 是 DOI。

可接受：

- textarea 中一行一個 DOI；
- DOI-only text file；
- 明確帶 `scopeMode=input-induced` 的 URL list；
- schema v2 JSON graph reload。

Zotero export 只有在它被當作「含 DOI 的文字載體」並能明確抽出 DOI 時，才可能提供 DOI 值；本 SDD 不實作 Zotero/BibTeX semantic parser。沒有 DOI 的 Zotero/BibTeX item 本版仍排除。

---

## 5. Baseline and evidence

### 5.1 Repository baseline

Evidence package：

- `evidence/induced-citation-network/README.md`
- `evidence/induced-citation-network/probe_manifest.json`
- `evidence/induced-citation-network/code_audit.md`
- `evidence/induced-citation-network/normalized/offline_fixture_results.json`
- `evidence/induced-citation-network/normalized/semantic_scholar.json`
- `evidence/induced-citation-network/normalized/openalex.json`

Pinned audit 顯示 current fork 與 audited upstream 的 `index.js` blob 相同：

- current baseline：`d55b8ac57bb72f9ef8279a91981e5788bf8a1249`
- pinned audit：`6a21efc4b946b3ec098bb29e7d039731848e93a6`
- shared `index.js` blob：`62a24166762f29e78bb2e3f2fcc7607b8edfc112`

### 5.2 Existing code locators

| Concern | Current locator | Baseline behavior |
|---|---:|---|
| Semantic Scholar wrapper | `index.js:54-147` | `/paper/batch` path exists, but input batch is not chunked |
| S2 batch call | `index.js:123-140` | one call; comment states max 500 |
| S2 retry | `index.js:149-165` | recursive 120s retry without max attempts |
| OpenAlex wrapper | `index.js:209-269` | input/source uses singleton loop |
| OpenAlex singleton/cites | `index.js:249-265` | extra `cites:` call at `257-262` |
| OpenAlex retry | `index.js:271-286` | recursive 120s retry without max attempts |
| Crossref wrapper | `index.js:419-430` | singleton loop |
| Crossref retry | `index.js:432-449` | recursive 120s retry without max attempts |
| Crossref reference mapping | `index.js:452-492` | `reference[].DOI`; missing DOI positions become undefined |
| Renderer | `index.js:567-766` | removes missing-year and singleton nodes |
| Relationship helper | `index.js:1384-1403` | deduplicates relationships; direction is source cites target |
| Custom input dispatch | `index.js:1436-1447` | sends source references to current provider |
| Graph creation/expansion | `index.js:1449-1546` | constructs Seed/Cited/Citing arrays and triggers expansions |
| `currentGraph` push | `index.js:1548-1564` | seals and stores current graph |
| Provider routing | `index.js:1815-1830` | central `callAPI` switch |
| Response conversion/sort | `index.js:1831-1862` | dedupes by provider id and re-sorts, losing input order |
| localStorage save | `index.js:1872-1898` | saves graphs and legacy preferences |
| JSON migration | `index.js:1969-1999` | has older naming migration but no scope/schema migration |
| Custom-list import | `index.js:2042-2056` | no scope enum |
| JSON export | `index.js:2143-2145` | exports current graph object |
| URL/localStorage load | `index.js:2164-2217` | URLs have no `scopeMode`; URL input is capped at 500 |
| Import UI | `index.html:1922-1987` | DOI list and API options |
| Graph container | `index.html:1781-1799` | renderer has no 0-edge/all-node status UI |
| Script entry | `index.html:2374` | only `index.js` app script |

### 5.3 Live probe facts

The live probe intentionally used only three DOI values:

- `10.7759/cureus.90026`
- `10.7717/peerj.8871`
- `10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6`

Observed:

| Provider | Requests | Resolved | Not found | Outbound reference observation |
|---|---:|---:|---:|---|
| Semantic Scholar | 1 | 2 | 1 | 119 entries claimed across resolved records; 81 usable provider IDs |
| OpenAlex | 1 | 3 | 0 | 125 referenced-work IDs |
| Crossref | 0 | not tested | not tested | `blocked_authorization` |

The three-paper set had zero internal edges. All returned references were outside that three-paper set and were dropped.

Current normalized evidence representation：

- Semantic Scholar graph 已保存三個 probe nodes，對應 canonical input indices `1`、`2`、`804`。
- 前兩個 nodes 的 artifact fields 是 `resolution_status=resolved`、`references_status=partial`。
- 第三個 legacy SICI node 的 artifact fields 是 `resolution_status=not_found`、`references_status=unavailable`。
- Production mapping 固定為 `resolution_status -> lookupStatus`、`references_status -> referencesStatus`；artifact keys 與 runtime keys 不得混寫成同一 schema。
- 這與 production invariant 一致：provider unresolved input 仍是 isolated placeholder，不會從 node universe 消失。

### 5.4 Offline probe facts

Eight check records collectively covered：

- DOI prefix/case normalization；
- legacy SICI angle bracket preservation；
- input order、duplicate 與 missing representation；
- S2 chunk boundaries；
- OpenAlex chunk boundaries；
- shuffled/missing response reconciliation；
- closed-set external filtering；
- edge direction/deduplication；
- bounded 429 success/exhaustion。

Authoritative index convention：

- `canonical_input_index` is 1-based and points into the full 804-DOI canonical set；
- `probe_request_index` is 0-based and only describes order inside the bounded three-request probe；
- `fixture_input_index` is 1-based and synthetic-only；
- repository artifact `input_index` is 1-based；
- runtime serialized `inputPosition` is 1-based；
- `sourceRow` is the actual Google Sheet row number；
- a zero-based local variable such as `arrayIndex` must never be exported or labeled `input_index` or `canonical_input_index`。

---

## 6. Canonical data provenance and storage

### 6.1 Source

Canonical data comes from：

- workbook：`0504 - Merged Canonical`
- tab：`Work_Canonical`
- spreadsheet ID：`1Yka8sGcvqi0dc049kz0tbfX65V6D-P_ET7uC8gpmPWE`
- sheet ID：`910000004`
- header row：4
- data rows：5-846

Source receipt：

- `data/induced-citation-network/input/source_receipt.json`

### 6.2 Frozen counts

| Count | Value |
|---|---:|
| canonical rows | 842 |
| canonical DOI present | 804 |
| canonical DOI missing | 38 |
| missing DOI with BibTeX present | 38 |
| normalized DOI duplicate groups | 0 |
| standard DOI syntax | 803 |
| retained legacy SICI DOI | 1 |

### 6.3 Stored artifacts

| Artifact | Role |
|---|---|
| `data/induced-citation-network/input/doi_rows.csv` | 842-row provenance ledger |
| `data/induced-citation-network/input/doi_set.txt` | 804 normalized DOI values in source order |
| `data/induced-citation-network/input/doi_set.json` | 804 machine-readable DOI entries |
| `data/induced-citation-network/input/source_receipt.json` | source, policy, counts, sizes and SHA256 |

Raw `bibtex_raw` is not copied into this repo. `doi_rows.csv` only stores `bibtex_present`.

### 6.4 DOI normalization contract

Apply exactly, in order：

1. trim leading/trailing whitespace；
2. remove case-insensitive leading `doi:`；
3. remove case-insensitive leading `https://doi.org/`；
4. lowercase；
5. preserve all remaining characters exactly, including `<` and `>`。

The canonical DOI value must not be percent-encoded in storage. URL encoding happens only while building a request.

The legacy SICI DOI at Sheet row 808 remains included：

`10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6`

### 6.5 Duplicate policy

The actual dataset has no normalized duplicate DOI groups.

The runtime still must support duplicates safely：

- input ledger keeps every original position；
- unique node universe contains one node per normalized DOI；
- node stores every `inputPosition` and `sourceRow` that led to it；
- first occurrence defines node order；
- later exact duplicates are marked `duplicate_of`；
- no duplicate input row disappears silently。

---

## 7. Terminology and invariants

### 7.1 Terms

`input ledger`
: Ordered record of every submitted DOI position, including exact duplicates, invalid/missing entries and provenance.

`node universe`
: Ordered unique set of normalized DOI values that passed the DOI input contract.

`provider record`
: One normalized response record for one canonical DOI and one provider.

`provider ID`
: S2 `paperId`, OpenAlex Work ID, or Crossref DOI identity used only for provider reconciliation.

`internal reference`
: An outbound reference whose target resolves to a DOI in the node universe.

`external reference`
: An outbound reference outside the node universe, or a provider ID that cannot be mapped to an input DOI.

`input-induced graph`
: Graph whose node universe is fixed before provider lookup and whose edges are the internal subset of outbound references.

### 7.2 Hard invariants

For every `input-induced` run：

1. `nodeCount === uniqueIncludedInputDoiCount`。
2. For the canonical dataset, `nodeCount === 804`。
3. Every node canonical ID derives from normalized DOI。
4. Every edge source and target belongs to the node universe。
5. `externalNodeCount === 0`。
6. `externalEdgeCount === 0`。
7. Edge direction is always `source cites target`。
8. Duplicate edges collapse to one ordered pair。
9. Self-loops are dropped and counted。
10. Provider unresolved nodes remain in the graph。
11. Missing-year nodes remain in the graph。
12. Isolated nodes remain in the graph。
13. A zero-edge graph still renders every input node。
14. One run uses exactly one provider。
15. There is no automatic provider fallback。
16. `citedArticles` and `citingArticles` are empty arrays。
17. Missing reference information is never coerced to zero。
18. Every created/scheduled chunk reaches a terminal state；a preflight-blocked run creates no chunks。
19. `isLoading` and graph loading indicators terminate。
20. A `blocked_authorization` run preserves every input node with non-pending node/reference statuses and sends zero requests。
21. Lookup-status totals and references-status totals each equal `nodeCount` at every terminal run state。

---

## 8. Scope selection and backward compatibility

### 8.1 Enum

```text
scopeMode = "input-induced" | "legacy-expanded"
```

The enum is persisted in graph JSON, localStorage graph records and new URLs.

### 8.2 Defaults

- `ENABLE_INPUT_INDUCED=true`：new source-free DOI custom-list import defaults to `input-induced`。
- `ENABLE_INPUT_INDUCED=false`：induced creation UI is hidden/disabled and the same import keeps the legacy behavior/default。
- New source workflow：default `legacy-expanded`。
- Existing saved graph without `scopeMode`：migrate to `legacy-expanded`。
- Existing JSON without `schemaVersion`/`scopeMode`：migrate to `legacy-expanded`。
- Existing URL without `scopeMode`：interpret as `legacy-expanded`。
- URL with `scopeMode=input-induced` and a nonblank `source`：reject with a clear message；induced mode accepts a DOI set, not a source-plus-expansion request。

### 8.3 Legacy preferences

Existing values remain independent：

- `retrieveCitedArticles`
- `retrieveCitingArticles`

The current defaults `10` and `10` remain unchanged for `legacy-expanded`.

Selecting or running `input-induced` must not overwrite them with zero. Induced mode ignores them during the run and sets graph-local：

```text
citedArticles = []
citingArticles = []
```

Returning to `legacy-expanded` restores the prior preference values.

### 8.4 Scope immutability per graph

Once a provider run starts, `currentGraph.scopeMode` is immutable.

To switch scope, the user creates a new graph/run. This prevents a fetched expanded graph from being relabeled as induced, or an induced graph from silently triggering expansion.

---

## 9. Architecture

### 9.1 High-level data flow

```text
DOI text/file
  -> parse without semantic enrichment
  -> normalize DOI
  -> build ordered input ledger
  -> build ordered unique node universe
  -> select exactly one provider
  -> build provider chunks
  -> bounded scheduler
  -> normalize provider records
  -> reconcile by normalized DOI
  -> build providerId -> canonicalDoi map
  -> classify lookup/reference status
  -> intersect outbound references with input universe
  -> dedupe edges and drop self-loops
  -> materialize all input nodes
  -> persist currentGraph schema v2
  -> render tables, status and graph
```

### 9.2 Components

#### A. `InputLedger`

Responsibilities：

- parse input；
- normalize DOI；
- preserve raw position and canonical value；
- identify exact duplicates；
- establish node order；
- reject non-DOI values for induced mode。

#### B. `ProviderAdapter`

Responsibilities：

- declare chunk size；
- build a request without secrets in receipts；
- normalize response records；
- return outbound reference identities only；
- never perform external expansion。

#### C. `ChunkScheduler`

Responsibilities：

- sequential bounded execution by default；
- Retry-After/backoff/jitter；
- terminal state；
- progress；
- cancel/resume；
- no recursive retry。

#### D. `Reconciler`

Responsibilities：

- match records by normalized returned DOI；
- preserve request/input order；
- detect duplicate DOI identities；
- detect provider-ID collisions；
- assign unresolved statuses。

#### E. `InducedGraphBuilder`

Responsibilities：

- create every input node before edge construction；
- map provider references to canonical DOI；
- retain only internal references；
- dedupe edges；
- drop/count self-loops；
- compute exportable counts。

#### F. Vue integration

Responsibilities：

- dispatch by `scopeMode`；
- retain `currentGraph` container；
- render status table/banner；
- render all nodes including unknown-year and zero-edge cases；
- migrate JSON/URL/localStorage。

### 9.3 Adapter interface

Conceptual interface：

```text
ProviderAdapter {
  name
  maxChunkSize
  buildRequest(chunk, runtimeConfig) -> RequestDescriptor
  execute(request, abortSignal) -> RawResult
  normalize(rawResult, chunk) -> NormalizedProviderResult
  referenceIdentityKind -> "provider-id" | "doi"
}
```

All adapters return the same normalized provider record schema. Provider-specific raw response shapes must not leak into graph construction.

---

## 10. Data model

### 10.1 Graph schema v2

`currentGraph` remains the top-level app object. Add only the fields required by induced mode：

```text
CurrentGraphV2 {
  schemaVersion: 2
  scopeMode: "input-induced"
  source
  seedArticles
  citedArticles: []
  citingArticles: []
  inputLedger
  providerRun
  statusSummary
  API
  tabLabel
  tabTitle
  timestamp
  localCitationNetworkVersion
}
```

Existing legacy fields remain valid. Legacy graphs are not rewritten to induced node identity.

### 10.2 Source placeholder

For source-free induced list：

```text
source.id = null
source.references = ordered normalized DOI values
source.citations = []
```

`source.references` is provenance/input compatibility data. It is not an external expansion list.

Serialized schema v2 must not contain JavaScript `undefined` semantics：declared nullable fields use `null`，arrays contain no undefined slots, and the literal string `"undefined"` is invalid。Legacy graphs may retain their existing in-memory behavior and are not rewritten solely for this rule.

### 10.3 Input ledger entry

```text
InputLedgerEntry {
  inputPosition: integer, 1-based
  sourceRow: integer | null
  workId: string | null
  rawDoi: string
  normalizedDoi: string | null
  canonicalNodeId: string | null
  syntaxStatus: "valid_standard" | "review_legacy_sici" | "invalid" | "missing"
  include: boolean
  duplicateOfPosition: integer | null
  exclusionReason: string | null
}
```

For repo dataset import, values should remain traceable to `doi_set.json` and `doi_rows.csv`.

### 10.4 Canonical node identity

Decision：

```text
node.doi = lowercase normalized DOI
node.id = "doi:" + node.doi
```

The `doi:` namespace prevents accidental collision with provider IDs. It does not alter `node.doi`.

Provider IDs are stored separately：

```text
node.providerId
```

Legacy mode continues using existing provider identity behavior.

### 10.5 Node schema

```text
InducedNode {
  id: canonicalNodeId
  doi: normalizedDoi
  providerId: string | null
  inputOrder: integer
  numberInSourceReferences: integer
  inputPositions: integer[]
  sourceRows: integer[]
  title: string
  authors: Author[]
  type: string | string[] | null
  year: integer | null
  date: string | null
  journal: string
  volume: string | null
  issue: string | null
  firstPage: string | null
  lastPage: string | null
  lookupStatus: LookupStatus
  lookupFailureReason: string | null
  referencesStatus: ReferencesStatus
  referenceCounts: ReferenceCounts
  referencesCount: integer | null
  citationsCount: integer | null
  references: canonicalNodeId[]
  providerMetadata: bounded provider-specific identifiers only
}
```

Compatibility rules：

- `numberInSourceReferences` is 1-based and always equals `inputOrder`。
- `referenceCounts` is the sole authoritative reference-count object。
- `referencesCount` is a read-only compatibility alias derived from `referenceCounts.providerReported`；if that value is unknown, it may fall back to an explicitly present `referenceCounts.entriesReturned`，otherwise it is `null`。
- `citationsCount` is provider aggregate metadata only；unknown is `null` and must never become 0。
- Compatibility aliases must be generated from normalized state during materialization/load；adapters and UI must not maintain a second independent source of truth。

Provider-neutral author shape：

```text
Author {
  id: string | null
  FN: string
  LN: string
  orcid: string | null
  url: string | null
  affil: string | null
}
```

Author normalization：

- S2 `{authorId,name}` → `id`、`FN`、`LN`；fields not requested are `null`。
- OpenAlex `authorship.author.display_name` → `FN`、`LN`，並從 author/authorship fields取得可用的 `id`、`orcid`、`affil`。
- Crossref `{given,family/name}` → `FN`、`LN`，並 normalize `ORCID`、`affiliation`。
- When only one display name is available, reuse the existing comma-or-last-space split policy。
- If the name cannot be split, set `LN` to the full name and `FN=""`。
- Never emit JavaScript `undefined` in an `Author` field。

Defaults for unresolved nodes：

- `title = "[Unresolved] " + doi`
- `authors = []`
- `numberInSourceReferences = inputOrder`
- UI/export author display fallback = `"Unknown author"` when `authors=[]`
- optional compatibility fields = `null` or empty string as declared above
- `year = null`
- `journal = ""`
- `providerId = null`
- `references = []`
- counts remain `null` where unknown。

### 10.6 Lookup status

```text
LookupStatus =
  "pending"
  | "resolved"
  | "not_found"
  | "retry_exhausted"
  | "identity_collision"
  | "blocked_authorization"
```

Meaning：

| Status | Meaning |
|---|---|
| `pending` | request has not reached a terminal result |
| `resolved` | exactly one provider record reconciled to DOI |
| `not_found` | provider run succeeded but no record reconciled |
| `retry_exhausted` | provider retrieval ended in a terminal request/config failure；exact reason and attempts are separate |
| `identity_collision` | DOI/provider identity is ambiguous; fail closed |
| `blocked_authorization` | preflight ended before any request because required explicit authorization is absent |

HTTP auth/config errors are represented at chunk/run level. For schema v2 consistency, every node must still leave `pending` at run termination. A non-retryable request/config failure therefore uses `lookupStatus=retry_exhausted` as the required terminal retrieval-failure bucket, plus a precise `lookupFailureReason` such as `non_retryable_http_401` and the actual `attemptCount`。The name does not imply five requests were sent.

### 10.7 References status

```text
ReferencesStatus =
  "pending"
  | "available"
  | "empty"
  | "partial"
  | "missing"
  | "unavailable"
```

Meaning：

| Status | Meaning |
|---|---|
| `pending` | lookup or reference normalization is incomplete |
| `available` | reference field exists and every reported entry is usable |
| `empty` | provider explicitly reports an empty reference list |
| `partial` | list exists, but null/unusable/unidentified entries or count mismatch exist |
| `missing` | record resolved, but reference field is absent/null |
| `unavailable` | node did not resolve, collided, exhausted retry, authorization was blocked, or provider cannot supply identities |

`missing` and `unavailable` are never displayed or exported as zero references.

### 10.8 Reference counts

```text
ReferenceCounts {
  providerReported: integer | null
  entriesReturned: integer | null
  usable: integer | null
  internal: integer | null
  externalDropped: integer | null
  nullOrUnusableDropped: integer | null
  duplicateDropped: integer
  selfLoopDropped: integer
}
```

Rules：

- `providerReported` comes from provider count field when present。
- `entriesReturned` is the raw array length when the field exists。
- `usable` counts reference identities that can be normalized。
- `internal` counts unique non-self internal targets。
- `externalDropped` counts usable identities outside the input set or unmappable provider IDs。
- `nullOrUnusableDropped` counts null/malformed identities。
- `duplicateDropped` counts repeated same-target occurrences。
- `selfLoopDropped` counts source-to-self occurrences。
- Unknown values are `null`, not `0`。

### 10.9 Edge schema

Edges may be derived from each node's canonical `references` array rather than duplicated in serialized state：

```text
Edge {
  source: canonicalNodeId
  target: canonicalNodeId
}
```

For every edge：

```text
source !== target
source in nodeUniverse
target in nodeUniverse
```

Edge order is deterministic：

1. source by node `inputOrder`；
2. target by node `inputOrder`。

### 10.10 Provider run

```text
ProviderRun {
  runId: random non-secret identifier
  provider: "Semantic Scholar" | "OpenAlex" | "Crossref"
  scopeMode: "input-induced"
  status: "idle" | "running" | "partial" | "complete" | "cancelled" | "failed" | "blocked_authorization"
  requestCount: integer
  startedAt
  finishedAt
  adapterVersion
  chunkSize
  chunks: ChunkReceipt[]
  failedChunkIds: string[]
  crossrefIdentityApproval: boolean | null
}
```

`blocked_authorization` is a terminal preflight/run state：

- `requestCount=0`；
- `chunks=[]`；
- scheduler sends no request；
- `isLoading=false` and `isLoadingTotal=0`；
- all input placeholders remain materialized；
- every affected node uses `lookupStatus=blocked_authorization` and `referencesStatus=unavailable`；
- for the canonical dataset, lookup and reference status totals both reconcile to 804；
- retry/resume is disabled until a new explicit approval is obtained；after approval, start a new authorized attempt receipt without mutating the blocked receipt。

### 10.11 Chunk receipt

```text
ChunkReceipt {
  chunkId
  inputStart
  inputEnd
  inputPositions: integer[]
  itemCount
  attemptCount
  status:
    "pending"
    | "in_flight"
    | "succeeded"
    | "partial"
    | "failed_terminal"
    | "retry_exhausted"
    | "cancelled"
  httpStatus: integer | null
  retryAfterMs: integer | null
  nextEligibleAt: timestamp | null
  splitReason: string | null
  finalRequestUrlLength: integer | null
  resolvedCount
  notFoundCount
  warningCodes: string[]
  requestDescriptor
  identityResolutionReceipts?: ChunkReceipt[]
  referenceRecoveryReceipts?: ChunkReceipt[]
  recoveryStage?: "batch" | "singleton_batch" | "references_page"
  recoveryOffset?: integer
}
```

`requestDescriptor` contains host, path, method, field names and item count；it excludes API keys, personal email values and full query/body payload.

`identityResolutionReceipts` is an OpenAlex-only, bounded child-receipt list. Active top-level leaf receipts must cover every input position exactly once；superseded truncation parents remain immutable provenance and therefore overlap their descendants by design. A child receipt may map to exactly one position already covered by its parent and records a collision-only exact-DOI request. Child receipts cannot nest again or supersede top-level receipts. `ProviderRun.requestCount` is the recursive sum of top-level and child `attemptCount` values. A child failure/cancellation is reflected in the parent status so the existing chunk-level resume contract remains deterministic.

`referenceRecoveryReceipts` is a Semantic-Scholar-only child-receipt list. It records only requests for input positions already covered by its parent and may contain a reference-budgeted batch、one singleton batch per still-incomplete DOI and paginated `references_page` requests. Recovery children cannot nest or supersede top-level receipts. Per parent and input position, at most one multi-item `batch` and one `singleton_batch` are allowed；a `references_page` requires that position's earlier singleton and its offsets start at zero and then increase uniquely. A multi-item `batch` contains `2..500` positions；a one-item POST must be labelled `singleton_batch`. Repeated positions are allowed only in this ordered `batch -> singleton_batch -> references_page*` progression. `recoveryOffset` is required only for `references_page`。The parent status reflects transport failure/cancellation and whether a count-mismatched record remains incomplete after recovery.

`ProviderRun.requestCount` is the recursive sum of top-level、identity-resolution and reference-recovery `attemptCount` values. Validation is strict for primary and child receipts：counts are non-negative integers；`warningCodes` is an array of unique non-empty strings；successful HTTP receipts are 2xx；OpenAlex request URLs are bounded at 7500 characters；and `requestDescriptor.fieldNames` exactly matches the selected provider/stage contract. `resolvedCount + notFoundCount` cannot exceed `itemCount`. A non-cancelled zero-attempt receipt is valid only for a preflight-blocked overlong URL.

---

## 11. Provider contracts

### 11.1 Semantic Scholar

#### Request

- Method：`POST`
- Path：`/graph/v1/paper/batch`
- Max chunk：`500`
- Canonical 804 run：`500 + 304`。
- Request IDs：`DOI:<normalized-doi>`
- Default scheduler concurrency：`1`
- Default S2 scheduler pacing：`1200ms` between scheduler dispatch starts across initial、recovery、pagination and retry attempts. The extra `100ms` instrumentation margin is required so guarded network-start evidence remains at least `1100ms`, safely above the documented 1 request/second key limit。

Required fields：

```text
paperId
externalIds
title
year
authors
referenceCount
references.paperId
```

For UI, `authors` must normalize every `{authorId,name}` into the provider-neutral `Author` shape. Set unavailable `orcid`、`url`、`affil` to `null`。Set `numberInSourceReferences=inputOrder` after reconciliation。Map S2 `referenceCount` to authoritative `referenceCounts.providerReported`；derive compatibility `referencesCount` from it。Existing UI can tolerate blank journal/date/type；therefore `venue`、`journal`、`publicationDate`、`publicationTypes` are not required for v1 core and should not be requested unless a concrete UI acceptance test requires them. S2 `citationCount` is not requested, so compatibility `citationsCount=null`。

Explicitly excluded：

- `abstract`
- `tldr`
- `citations.paperId`
- reference contexts
- citations endpoint
- any citing-paper or out-of-pool metadata expansion

#### Reconciliation

Algorithm：

1. Require the response array length to equal the requested ID count；a mismatch is a protocol failure, not `not_found`。
2. Bind each response position to the canonical DOI requested at that position, so a resolved S2 paper remains attached to the 804-node input universe even when `externalIds.DOI` is absent。
3. When `externalIds.DOI` is present, normalize it and require it to equal the DOI at that request position；a conflict is a protocol failure。
4. A null response position is an explicit `not_found` for that requested DOI。
5. A returned DOI cannot introduce a node outside the input set。
6. Duplicate canonical DOI claims or one `paperId` assigned to multiple input DOIs becomes `identity_collision`。

#### Reference mapping

1. Build `paperId -> canonicalNodeId` only from non-colliding resolved input records。
2. For each `references.paperId`：
   - only a nonblank string `paperId` is a usable provider identity；
   - null、numeric、blank or otherwise malformed values → `nullOrUnusableDropped`；
   - matching input `paperId` → candidate internal edge；
   - otherwise → `externalDropped`。
3. Do not fetch referenced paper metadata。

#### Reference completeness and bounded recovery

Transport success and citation completeness are separate：

- `referenceCount=0` with an explicit empty `references` array is `referencesStatus=empty`。
- `referenceCount>0` with zero returned entries is `partial`, never `empty`。
- a missing `references` field is `missing` until a recovery response supplies an explicit list；
- equal returned/provider counts with null or malformed `paperId` values remains `partial`, but is terminal because re-querying cannot safely invent inaccessible identities；
- unknown `referenceCount` cannot be certified `available`。

Recovery is entered only when `referenceCount` is known and the returned entry count is missing or unequal. Complete records and count-complete lists with inaccessible identities are frozen and never resent.

Recovery order：

1. Partition only incomplete DOI records under each primary parent into deterministic batches of at most 500 IDs and at most 8000 cumulative reported references。
2. Request the same minimal paper/reference fields from `POST /graph/v1/paper/batch`。
3. Freeze every record whose returned entry count now equals `referenceCount`。
4. Send one singleton batch request for each still count-incomplete DOI that has not already passed through a singleton recovery batch。
5. For a still-incomplete record with a known S2 `paperId`, paginate `GET /graph/v1/paper/{paperId}/references?fields=paperId&limit=1000&offset=...` until `next=null`。
6. Accept both `data=[]` and the observed HTTP-200 `data=null` unavailable shape as transport success；the latter remains citation-incomplete when `referenceCount>0`。
7. Require every recovery batch record to retain the initial S2 `paperId`；a changed provider identity becomes fail-closed `identity_collision`。
8. A repeated/invalid offset、premature end、null identities or final count mismatch never becomes complete。

Every stage uses the same API key、AbortSignal、`1200ms` S2 scheduler pacing and retry policy；acceptance requires the redacted live guard to show at least `1100ms` between observed network starts. A 429 retries the same logical request until success or explicit cancellation；it never becomes `empty` and never triggers provider fallback.

#### Probe interpretation

The small live probe showed：

- 16 reported / 15 usable IDs for Cureus；
- 103 reported / 66 usable IDs for PeerJ；
- legacy SICI DOI not found。

This confirms that `referenceCount` and usable `paperId` count can differ. Such records are `referencesStatus=partial`, not complete and not missing. A later live recovery probe also observed HTTP 200 with `data=null` for a resolved paper whose `referenceCount` remained positive；this is terminal citation unavailability, not a transport failure and not an empty bibliography.

### 11.2 OpenAlex

#### Request

- Method：`GET`
- Path：`/works`
- Filter：DOI OR batch
- Count ceiling：`100`
- `maxRequestUrlLength=7500` characters after final encoding。
- Canonical 804 nominal plan for short DOI values：eight chunks of `100` and one chunk of `4`；actual chunks may be smaller after URL-length preflight or a response-truncation split。
- `per-page=100`
- Default scheduler concurrency：`1`
- Every DOI must be encoded via `URLSearchParams` or equivalent；never concatenate the legacy SICI DOI unescaped。

Chunk preflight is deterministic：

1. preserve input order and first group by count ceiling 100；
2. build the complete final encoded URL, including `select`、`filter`、`per-page` and auth/query configuration；
3. if URL length is `<=7500`, send that chunk；
4. if longer, split at `floor(itemCount/2)` into left/right ordered halves and recurse；
5. record `splitReason=encoded_url_length`、pre-split length、actual chunk size and final URL length；
6. if a single encoded DOI still exceeds 7500, send nothing；persist a zero-attempt `failed_terminal` receipt with `warningCodes=["request_url_too_long"]`, while the corresponding node is marked `retry_exhausted` with `lookupFailureReason=request_url_too_long`。

Required fields：

```text
id
doi
title
publication_year
authorships
primary_location
type
publication_date
referenced_works
referenced_works_count
```

Core graph only requires：

```text
id
doi
referenced_works
referenced_works_count
```

The additional title/year/authorship/location/type/date fields are the minimum retained for current article table, tooltip and article-link UX. Normalize every `authorship.author.display_name` and associated IDs/ORCID/institutions into the provider-neutral `Author` shape；set `numberInSourceReferences=inputOrder`。Map `referenced_works_count` to authoritative `referenceCounts.providerReported`；derive compatibility `referencesCount` from it。OpenAlex `cited_by_count` is not requested, so compatibility `citationsCount=null`。Exclude：

- `abstract_inverted_index`
- `cited_by_count`
- citation result lists
- `cites:` queries
- `cited_by:` expansion queries

#### Hard request prohibition

When `scopeMode === "input-induced"`：

- never enter current `phase === "citations"` branch；
- never call `filter=cites:`；
- never call Top/All Cited/Citing lookup；
- do not issue a second request for an ordinarily unique or missing input DOI。

Two narrowly scoped same-provider follow-up phases are allowed；neither may introduce a DOI outside the input set.

First, after a successful DOI OR batch returns more than one OpenAlex Work for the same requested DOI：

1. schedule one exact-DOI `GET /works/https%3A%2F%2Fdoi.org%2F<encoded-doi>` child request for that collided DOI only；
2. use the same OpenAlex API key、selected fields、AbortSignal、one-second lane pacing and retry policy；
3. accept the singleton only when its normalized DOI matches the requested DOI and its Work ID matches exactly one candidate returned by the parent batch；
4. replace all collided batch candidates with that one selected record；retain every other distinct candidate Work ID only as a target-side alias for that same canonical DOI；
5. otherwise retain one fail-closed `identity_collision` record；
6. never merge alternate candidate metadata or `referenced_works` into the selected record, and never persist aliases as graph nodes or canonical node IDs；
7. store the singleton attempts in `identityResolutionReceipts` under the parent chunk；never hide them in the parent `attemptCount`；
8. never use this route to fetch external references、citations or any DOI that was not already in the input set。

Second, when a list response reports finite `meta.count > results.length`：

1. retain the HTTP-2xx parent receipt as `partial` with `warningCodes=["openalex_results_truncated"]` and zero resolved/not-found claims；
2. do not use the truncated records、do not attach any `identityResolutionReceipts` to that parent and do not classify any missing input as `not_found`；
3. create two ordered half-chunks whose `resumedFromChunkIds` contains only that parent and whose `splitReason="openalex_results_truncated"`；
4. send those two batches through the same adapter、key、AbortSignal、one-second lane pacing and retry policy；
5. recursively bisect only a child that is itself truncated；
6. fail terminally if a one-DOI child is still truncated；
7. persist every original and split HTTP attempt as a separate top-level receipt；never hide a page or split request in the parent `attemptCount`。

Direct split children must be strict subsets whose ordered union exactly partitions the parent positions. The parent is superseded only after both child receipts exist. A new split scheduler waits one full lane interval before its first request because scheduler-local pacing state starts empty.

#### Reconciliation

OpenAlex results may be reordered.

1. Normalize returned `doi` after removing `https://doi.org/`。
2. Match by normalized DOI。
3. Before assigning `not_found`, require that a finite `meta.count` does not exceed `results.length`；otherwise discard that page for reconciliation and enter the bounded adaptive split phase because a duplicate may have pushed a requested result onto another page。
4. Require every returned list row to contain both a DOI and a nonblank OpenAlex Work `id`；a missing identity is a non-retryable protocol failure and cannot become a resolved node。
5. Unmatched input DOI becomes `not_found` only after the no-truncation check。
6. Duplicate returned DOI enters the bounded exact-DOI resolution gate above；it is not silently selected by list order。Repeated rows with the same Work ID count as one candidate。
7. A singleton mismatch、zero/multiple distinct candidate match, or any primary/alias OpenAlex Work ID claimed by two canonical DOI nodes becomes `identity_collision`。
8. `meta.count` is not used as input ordering evidence, but it is mandatory truncation evidence when present。

#### Reference mapping

1. Normalize Work IDs by removing `https://openalex.org/` only in provider-identity space。
2. Build Work-ID-to-canonical-node map from each resolved input's selected Work ID plus its collision-candidate target aliases。
3. Intersect `referenced_works` with that map。
4. Drop and count all other Work IDs。
5. Use only the selected Work for node metadata and outbound references；aliases can resolve inbound targets only。
6. Do not resolve them by extra API call。
7. `providerIdAliases` is transient reconciliation state only；graph construction must omit it from nodes, direct validation rejects it on persisted nodes, and import migration strips it before validation。

#### Probe interpretation

The small live probe resolved all three inputs and returned `14 + 69 + 42 = 125` referenced-work IDs. All 125 were external to the three-input set and were dropped.

The probe validates only the three-item response shape. It does not validate 100 items。`100` is a client count ceiling, not a claimed provider guarantee；the 7500-character final-URL guard is independently mandatory.

The final canonical 804-DOI live run on code commit `dd5c1344464f06db7a82cc73939f5dcc118207a0` exposed four provider-side duplicate identities：

- `10.3233/ssw200037` → candidates `W3158794813`、`W3014089773`；exact DOI selected `W3014089773`；
- `10.18653/v1/2023.acl-short.119` → candidates `W39629494`、`W4385571667`；exact DOI selected `W4385571667`；
- `10.1108/jd-07-2025-0207` → candidates `W4417287242`、`W7128430305`；exact DOI selected `W4417287242`；
- `10.1016/j.eswa.2022.118841` → candidates `W36157791`、`W4296143727`；exact DOI selected `W36157791`。

The first observed 100-DOI collision batch reported `meta.count=99` and returned 99 works, so it was not page-truncated. In the final full run, both the sixth and seventh 100-DOI batches reported `meta.count=101` with only 100 returned rows：each duplicate displaced one requested DOI beyond the first page. Adaptive bisection produced four complete 50-input children with result counts `50/50`、`51/51`、`50/50` and `51/51`. This evidence selects response-triggered adaptive bisection rather than global 50-item batches or an unreceipted page-2 call.

The complete provider run retained `13` top-level batch receipts (`9` nominal plus `4` split)、`4` nested exact-DOI receipts and `17` total HTTP attempts. Every attempt returned HTTP 200；429 count was zero. Production-adapter replay produced `804` closed nodes、`921` internal edges、zero outside edges、`773` resolved and `31` `not_found`, with zero active failure、identity collision or retry exhaustion and a valid JSON roundtrip.

Guarded exact-DOI singletons selected exactly one parent candidate. An attempted `openalex_id` OR filter with DOI URLs was rejected as invalid, so it is not a batch replacement. These observations justify only the collision and truncation follow-up gates above；they do not permit arbitrary singleton fallback.

### 11.3 Crossref

#### Current evidence status

```text
status = "blocked_authorization"
request_count = 0
```

No Crossref live multi-DOI request was sent. The SDD must not describe the repeated-filter candidate as verified.

#### Batch decision

Crossref REST has no formally equivalent POST batch contract for this use case.

Default v1 path：

- bounded singleton scheduler；
- method and endpoint：`GET https://api.crossref.org/works`；
- query is built with `URL`/`URLSearchParams`；
- exactly one `filter=doi:<normalized-doi>` value per request；
- `select=DOI,title,author,issued,container-title,reference,is-referenced-by-count,type`；
- concurrency `1`；
- adjacent request start times are at least `1000ms` apart；
- max attempts `5` per DOI；
- resumable failed items。

Do not request `abstract`。

`/works/{encoded-doi}` is only a future alternative and is not the v1 default contract.

The repeated exact DOI filter candidate may be implemented only as：

```text
experimentalCrossrefRepeatedDoiFilter = false
```

It remains default-off until：

1. identity egress is explicitly authorized；
2. response matching、missing semantics、URL length and provider behavior are live-probed；
3. evidence receipt is committed；
4. tests cover reordered/missing items。

#### Identity authorization gate

Static-browser v1 has exactly one active identity source：a session-only Vue/UI field named `crossrefMailto` in API options/preflight.

Input contract：

- render as `<input type="email">`；
- trim before validation；
- require browser email validity (`checkValidity()` or equivalent)；
- do not read an environment variable；
- do not use the existing hard-coded mailto；
- do not persist the value to localStorage、URL、graph JSON、CSV、receipt or console。

Approval contract：

- approval copy states that the normalized session email is sent as Crossref `mailto` and the browser will passively send its normal browser `User-Agent`；
- frontend code cannot and must not attempt to set a custom `User-Agent` header；
- approval is bound only to the current normalized `crossrefMailto` value in the current page session；
- any value change immediately clears approval；
- page reload naturally clears both the field and approval；
- choosing Crossref alone does not imply approval；
- after approval, put only the session email into structured URL query parameter `mailto`；
- `ProviderRun` stores only historical approval boolean/status, never the email value；that persisted history cannot authorize a future request or post-reload resume。

Missing、invalid or declined preflight all produce：

- `ProviderRun.status=blocked_authorization`；
- `requestCount=0`、`chunks=[]`；
- scheduler sends nothing；
- `isLoading=false`、`isLoadingTotal=0`；
- all input nodes remain as `lookupStatus=blocked_authorization`、`referencesStatus=unavailable`。

`lookupFailureReason` stores category only：

- `crossref_mailto_missing`
- `crossref_mailto_invalid`
- `crossref_identity_declined`

It must never contain the email。Resume/retry first requires a currently valid session email and a new explicit approval, then creates a new attempt receipt.

#### Fields and semantics

The request uses exactly：

```text
DOI
title
author
issued
container-title
reference
is-referenced-by-count
type
```

Response processing reads only `message.items`：

1. HTTP 2xx with `message.items=[]` → requested DOI is `not_found`。
2. HTTP 2xx with exactly one item whose normalized `DOI` exactly equals the requested normalized DOI → `resolved`。
3. HTTP 2xx with multiple items or DOI mismatch → node `lookupStatus=identity_collision` with a protocol reason；fail closed and create no edges from that response。
4. HTTP 2xx with missing/malformed `message.items` → non-retryable protocol failure represented by terminal `retry_exhausted` plus precise `lookupFailureReason`；do not infer `not_found`。
5. HTTP 404 from this list endpoint is a non-retryable request failure, not evidence that the paper is absent。
6. HTTP 429 and 5xx use the bounded scheduler and Retry-After policy。

Adapter normalization：

- normalize Crossref `{given,family/name,ORCID,affiliation}` to provider-neutral `Author`；
- if only `name` is present, use the common comma-or-last-space split policy；
- set `numberInSourceReferences=inputOrder`；
- set `referenceCounts.providerReported` from `reference.length` when present；
- derive compatibility `referencesCount` only from authoritative `referenceCounts`；
- set compatibility `citationsCount` from `is-referenced-by-count` when present, otherwise `null`；
- never render/export a JavaScript `undefined` string。

For graph construction：

1. normalize record DOI and require exact match to requested DOI；
2. normalize each `reference[].DOI`；
3. intersect with input DOI map directly；
4. reference entries without DOI are unusable and counted；
5. `is-referenced-by-count` is aggregate metadata only and must not create incoming edges。

Crossref reference lists are not guaranteed complete. A Crossref work may contain reference entries with no DOI. Therefore：

- DOI-bearing internal references can create edges；
- missing DOI entries cause `referencesStatus=partial`；
- no incoming citing-work identities are inferred。

The repeated exact DOI-filter batch remains an independent experimental path with multiple `filter=doi:` values；it is default-off and must not alter this singleton v1 contract.

#### 429 interpretation

Lower request count does not automatically mean lower 429 risk. Endpoint class、rate policy、bursting、concurrency and identity configuration all matter.

Crossref remains the least efficient lane for 804 DOI under the default singleton design. S2 or OpenAlex should be preferred for the first full dataset run, without silently substituting them when Crossref is chosen.

---

## 12. Scheduler, retry and terminal behavior

### 12.1 No recursive retry

Replace induced-mode recursive provider calls with an iterative scheduler.

Legacy retry code may remain temporarily behind `legacy-expanded`, but induced mode must not call：

- `semanticScholarPaper()` recursive retry at `index.js:153-160`；
- `openAlexWorks()` recursive retry at `index.js:275-281`；
- `crossrefWorks()` recursive retry at `index.js:439-445`。

### 12.2 Retry policy

Default：

```text
maxAttempts = 5
baseDelayMs = 1000
maxComputedBackoffMs = 60000
jitterRatio = 0.20
```

Retryable：

- HTTP `408`
- HTTP `425`
- HTTP `429`
- HTTP `500-599`
- transient network failure

Non-retryable：

- malformed input；
- HTTP `400` not attributable to a splittable request；
- HTTP `401`/`403` configuration/auth failure；
- explicit provider not-found result；
- identity collision。

### 12.3 Retry-After

If `Retry-After` is valid：

1. parse seconds or HTTP-date；
2. use it in preference to computed backoff；
3. add only non-negative jitter after the required wait；
4. do not send before `nextEligibleAt`；
5. store `retryAfterMs` and `nextEligibleAt` in the chunk receipt。

HTTP `429` never becomes `retry_exhausted` merely because the general retry-attempt cap was reached. The scheduler remains active, obeys `Retry-After` or bounded computed backoff, and retries until the request succeeds or the user explicitly cancels. A zero or sub-lane `Retry-After` still observes the one-second provider-lane pacing floor, preventing a hot loop. Other retryable failures retain the finite attempt cap and record `nextEligibleAt` before becoming `retry_exhausted`.

Deadlines larger than the browser's native timer limit are awaited as sequential abortable timer slices. The scheduler must not pass an overflowing delay directly to `setTimeout`, retry early, or hot-loop.

An OpenAlex response-truncation split phase and identity-resolution child phase each wait at least one lane interval before their first request. A split-child `429` retries only that child batch；an identity-child `429` retries only that singleton. Neither may replay an already successful, unsuperseded primary batch. Follow-up attempts use the same Retry-After and cancellation rules.

### 12.4 Chunk lifecycle

Every chunk follows：

```text
pending
  -> in_flight
  -> succeeded | partial | failed_terminal | retry_exhausted | cancelled
```

No transition returns to `pending`. Resume creates a new attempt receipt linked to the failed chunk. An OpenAlex truncation parent is a special HTTP-2xx `partial` receipt that contributes no records and is superseded by exactly two ordered split receipts. Recursive splits use the same lineage rule.

### 12.5 Run terminal state

`complete`
: All chunks succeeded and every input node has a terminal lookup status.

`partial`
: At least one chunk returned a partial/collision result, or at least one chunk succeeded while another item/chunk failed or exhausted.

`failed`
: No chunk produced usable normalized records, or a run-level configuration failure occurred.

`cancelled`
: User explicitly cancelled；completed chunk results remain usable, but cancelled chunks are not silently restarted. Starting a new run requires current authorization.

`blocked_authorization`
: Preflight is terminal before scheduler startup；zero requests/chunks, all input nodes remain with non-pending blocked/unavailable statuses, and loading is false.

After all scheduled chunks are terminal：

- `isLoading = false`
- `isLoadingTotal = 0`
- graph/table loading indicators stop
- status banner remains visible

### 12.6 Retry exhausted requests

`Retry exhausted requests`：

- uses the same provider；
- retries only active, unsuperseded `retry_exhausted` items that are eligible；
- never resends `failed_terminal` items；a corrected new run is required for non-retryable HTTP/protocol failures；
- does not overwrite resolved records；
- does not mix in another provider；
- reruns graph induction deterministically after reconciliation；
- appends receipts instead of erasing prior attempts。

If an OpenAlex identity-resolution child exhausts a finite non-429 retry, the parent chunk becomes `retry_exhausted`. Resume supersedes and reruns that whole primary chunk, then deterministically rebuilds any required child receipts. This preserves exact primary coverage and avoids depending on unexported raw collision candidates.

If an active OpenAlex truncation-split leaf exhausts a finite non-429 retry, resume retries only that leaf's exact input positions under a new top-level receipt. Earlier truncated parents and successful sibling leaves remain immutable；active receipt lineage still covers each input position exactly once.

For `blocked_authorization`, `Retry exhausted requests` is unavailable because there are no request receipts. The user must first grant a new explicit approval；then the app starts a new authorized run with the same provider and input ledger.

---

## 13. Reconciliation and graph construction

### 13.1 Reconciliation rules

1. Normalize every returned DOI with the same input contract。
2. Reconcile returned records to the unique input DOI map。
3. Never use response index as identity。
4. Never use title/author fuzzy matching。
5. Never use an alternate DOI unless it is itself the submitted canonical DOI。
6. Never substitute a no-DOI BibTeX row。
7. A record whose returned DOI is absent or outside input cannot claim an input node。
8. A provider ID mapped to multiple input DOI values is a collision。
9. Collision nodes are kept, marked `identity_collision`, and contribute no edges。

### 13.2 Provider ID map

For S2/OpenAlex：

```text
providerIdToNodeId = Map()
```

Insert only if：

- node lookup is `resolved`；
- returned DOI exactly reconciles；
- provider ID is nonblank；
- provider ID has not been assigned to a different DOI。

On collision：

- remove the ambiguous mapping；
- mark every affected input node `identity_collision`；
- drop all incident reference candidates；
- record collision details without raw secrets。

Crossref does not need a separate provider-ID map because its reference identity is DOI.

### 13.3 Pseudocode

```text
function buildInputInducedGraph(inputLedger, providerRecords):
    nodesByDoi = ordered map from first included DOI occurrence

    for each doi in nodesByDoi:
        create unresolved placeholder node

    reconciled = reconcileByNormalizedDoi(providerRecords, nodesByDoi)
    apply lookup metadata and status to existing nodes

    providerIdMap = buildFailClosedProviderIdMap(reconciled)
    edgeSet = empty set

    for each sourceNode in input order:
        record = reconciled[sourceNode.doi]

        if sourceNode.lookupStatus != "resolved":
            sourceNode.referencesStatus = "unavailable"
            continue

        if reference field is absent:
            sourceNode.referencesStatus = "missing"
            continue

        classify explicit empty/available/partial

        for each rawReference in record.outboundReferences:
            targetNodeId = mapReferenceToInputNode(rawReference, providerIdMap, nodesByDoi)

            if rawReference is null or unusable:
                increment nullOrUnusableDropped
                continue

            if targetNodeId is absent:
                increment externalDropped
                continue

            if targetNodeId == sourceNode.id:
                increment selfLoopDropped
                continue

            edgeKey = sourceNode.id + "->" + targetNodeId

            if edgeSet already contains edgeKey:
                increment duplicateDropped
                continue

            add edgeKey
            append targetNodeId to sourceNode.references
            increment internal

    sort every sourceNode.references by target input order
    sort edges by source input order then target input order

    assert node count equals unique included input DOI count
    assert every edge endpoint exists
    assert no self-loop

    return all nodes, edges, status summary
```

### 13.4 Direction

If paper A's outbound reference list contains paper B：

```text
edge.source = A
edge.target = B
```

This matches current renderer semantics at `index.js:605-627` and the offline probe.

### 13.5 Missing and partial are not zero

Examples：

- resolved record with `references=[]` and reported count 0 → `empty`, counts 0。
- resolved record without reference field → `missing`, counts null。
- not-found input → `unavailable`, counts null。
- S2 reference array containing null `paperId` values → `partial`。
- Crossref 50 reference entries, 12 with DOI → `partial`, `providerReported=50`, `usable=12`。

---

## 14. Vue and rendering integration

### 14.1 Dispatch

At custom-list import：

```text
if scopeMode == "input-induced":
    createInputInducedNetwork(listOfDois, API)
else:
    createNewNetwork(existingSourceShape)
```

`createInputInducedNetwork` must not enter `retrievedSeedArticles` expansion logic at `index.js:1496-1534`.

### 14.2 `currentGraph` compatibility

For induced graphs：

- `seedArticles` contains all unique input nodes；
- `citedArticles=[]`；
- `citingArticles=[]`；
- `coCitedArticles=[]` or absent；
- `coCitingArticles=[]` or absent；
- each `seedArticle.references` contains canonical internal node IDs only。

Existing `computeSeedArticlesRelationships` may be reused after self-loop/external filtering. It must not determine the node universe.

### 14.3 Renderer branch

Current `initCitationNetwork` cannot be reused unchanged because it：

- filters `article.year` at `index.js:579-596`；
- starts with an empty node set and adds only connected articles at `index.js:603-649`。

For `input-induced`：

1. initialize `articles` with every `seedArticle`；
2. do not apply degree filtering to input nodes；
3. build edges only from canonical internal `references`；
4. do not use Cited/Citing/CoCited/CoCiting arrays；
5. render even if `edges.length === 0`；
6. stop loading after nodes are passed to vis-network。

Legacy renderer branch remains unchanged.

### 14.4 Unknown year

Unknown year is a valid node state.

Deterministic rendering：

1. sort known year values numerically；
2. assign known-year levels in that order；
3. assign all unknown-year nodes to one final `UNKNOWN_YEAR` display level；
4. order nodes within a level by `inputOrder`；
5. label as `Unknown year`；
6. do not imply that unknown-year papers are newer；the final band is a display sentinel only。

If hierarchical layout cannot preserve usable performance for 804 nodes, a deterministic non-hierarchical fallback may be used, but it must still include all nodes.

### 14.5 Unresolved nodes

Unresolved nodes：

- remain selectable；
- show DOI；
- show `lookupStatus` and `referencesStatus`；
- do not expose a provider article link；
- may still use `https://doi.org/<encoded DOI>` as DOI link；
- use a stable visual group such as `lookupStatus`；
- never disappear because author/year/title is missing。

Induced-mode deep-link rule：

- hide/disable existing `referencesLink` and `citationsLink` expansion actions because Top/All Cited/Citing is a non-goal；
- never concatenate canonical `node.id="doi:..."` into an S2 or OpenAlex provider URL；
- keep legacy link behavior unchanged；
- minimal v1 implementation hides the expansion links；
- if a future single-paper provider direct link is retained, it must use non-null `providerId` only and have a provider-specific URL test。

### 14.6 Zero-edge graph

When `edgeCount === 0`：

- render all nodes；
- show banner `No internal citation edges were found by <provider>`；
- distinguish this from `references unavailable`；
- show summary counts so users can see whether zero edges came from external references, unresolved inputs or empty lists。

### 14.7 Status banner and table

Banner must show：

- provider；
- scope mode；
- total input rows；
- unique included DOI nodes；
- excluded no-DOI rows when known；
- resolved；
- not found；
- retry exhausted；
- identity collisions；
- authorization blocked；
- references available/empty/partial/missing/unavailable；
- internal edges；
- external references dropped；
- null/unusable dropped；
- self-loops dropped；
- run terminal status。

Node table adds：

- `numberInSourceReferences`
- author display with `Unknown author` fallback, never the string `undefined`
- `lookupStatus`
- `referencesStatus`
- `providerId`
- `providerReported`
- `usable`
- `internal`
- `externalDropped`

### 14.8 Export

JSON export persists the complete v2 normalized state.

CSV export for induced graphs adds the status/count columns above. Legacy CSV column order remains unchanged unless the implementation can add new optional columns without breaking existing consumers.

No raw API response、API key、Crossref email or User-Agent value is exported.

---

## 15. JSON, URL and localStorage migration

### 15.1 Central migration function

Add a pure `migrateGraph(graph)` before `pushGraph` in all load paths.

Rules：

```text
if graph.scopeMode is missing:
    graph.scopeMode = "legacy-expanded"

if graph.schemaVersion is missing:
    treat as schemaVersion 1

if graph.scopeMode == "legacy-expanded":
    apply existing historical field-name migrations
    do not rewrite article ids

if graph.scopeMode == "input-induced":
    validate schemaVersion == 2
    validate input ledger and node invariants
    reject invalid graph with actionable message
```

### 15.2 JSON

`downloadJSON()` continues exporting `[currentGraph]`, now including schema fields.

`addGraphs()`：

1. validates array/object shape；
2. migrates each graph；
3. does not infer induced mode from empty Cited/Citing arrays；
4. reports validation error without deleting other valid tabs。

### 15.3 localStorage

New setting：

```text
localStorage.customListScopeMode
```

If missing, UI default for a new source-free custom list is conditional：`input-induced` only when `ENABLE_INPUT_INDUCED=true`；otherwise `legacy-expanded`.

Do not change：

```text
localStorage.retrieveCitedArticles
localStorage.retrieveCitingArticles
```

Existing `localStorage.graphs` records without scope migrate to `legacy-expanded`.

Do not use `localStorage.clear()` for one malformed graph if valid unrelated settings can be preserved；remove or quarantine only the malformed key where practical.

### 15.4 URL

New induced URL must include：

```text
scopeMode=input-induced
```

Backward compatibility：

- URL missing scope → `legacy-expanded`；
- invalid scope → reject, do not guess；
- `scopeMode=input-induced` requires DOI-only source-free input。

The current URL loader slices at 500 (`index.js:2188-2192`). An 804 dataset should normally be imported by DOI file/JSON, not assumed safe in a browser URL. If URL support is raised above 500, add a documented bound and encoded-length guard；if the safe URL length is exceeded, disable share-link generation and direct the user to JSON export.

### 15.5 State roundtrip acceptance

The following must be byte-semantically stable after normalize/save/load：

- DOI order；
- input ledger positions；
- canonical node IDs；
- node statuses；
- references statuses/counts；
- provider；
- scope；
- internal edge set；
- chunk terminal receipts；
- legacy preferences。

Timestamps/run IDs may differ only when a new run is intentionally created.

---

## 16. Security and privacy

### 16.1 Secrets

- Semantic Scholar API key remains runtime-only。
- Never place API key in request receipt、error text、JSON export、CSV、console log or committed fixture。
- Do not add API secrets to URL parameters。
- Evidence descriptors use `[REDACTED]` only。

### 16.2 Crossref identity

- Crossref live requests are blocked until explicit approval。
- `crossrefMailto` exists only in current Vue/page memory and is never persisted or logged。
- UI validates the trimmed email and discloses transmission of `mailto` plus the browser's passive normal `User-Agent`。
- Frontend never sets a custom `User-Agent` header。
- ProviderRun/export records approval status only, not the email。
- Any email-field change invalidates approval；reload clears both。

### 16.3 Data minimization

Provider request fields are limited to：

- identity；
- current UI minimum metadata；
- outbound reference identifiers；
- provider-reported reference count。

Do not request abstract/full text/citation contexts.

### 16.4 DOI handling

DOIs are not treated as secrets, but unusual characters must be escaped at request boundaries to prevent malformed URLs or query injection.

Use structured URL construction, never raw string concatenation for the legacy SICI DOI.

### 16.5 Fail closed

On identity ambiguity：

- preserve input node；
- mark `identity_collision`；
- omit ambiguous edges；
- show an error/status；
- do not choose the first record silently。

---

## 17. Observability and evidence receipts

### 17.1 Runtime summary

Every run stores bounded summary metrics：

```text
inputRows
uniqueIncludedDoi
excludedNoDoi
resolved
notFound
retryExhausted
identityCollision
authorizationBlocked
referencesAvailable
referencesEmpty
referencesPartial
referencesMissing
referencesUnavailable
internalEdges
externalDropped
nullOrUnusableDropped
duplicateDropped
selfLoopDropped
chunkSucceeded
chunkPartial
chunkFailed
requestAttempts
requestCount
```

### 17.2 Request receipts

Store per chunk：

- provider；
- method；
- endpoint host/path；
- requested item count；
- field list；
- attempt count；
- status codes；
- Retry-After-derived timing；
- terminal status；
- resolved/not-found counts；
- warnings。

For OpenAlex collision resolution, store each exact-DOI request as a bounded child receipt with its own endpoint、attempt count、HTTP status、Retry-After timing and terminal status. The parent remains the only receipt that participates in whole-input coverage.

Do not store：

- auth header value；
- Crossref email or full browser User-Agent value；
- full response body；
- full 804 DOI query/body duplicate。

### 17.3 Evidence package relationship

Committed design-time evidence remains in：

`evidence/induced-citation-network/`

Implementation should not overwrite this package. New live probe evidence, if later authorized, must use a new immutable run receipt or an explicit versioned artifact rather than editing past facts to claim Crossref was tested.

### 17.4 User-facing export

JSON export is the canonical run receipt.

Optional CSV/table exports are views. They must not be treated as topology-complete if edge pairs are omitted.

---

## 18. Test plan

All automated tests must be network-free. No automated test may call live S2、OpenAlex or Crossref.

### 18.1 Pure unit tests

Use Node built-in `node:test` or an equally dependency-free runner.

#### DOI normalization

- trim；
- `doi:` prefix；
- `https://doi.org/` prefix；
- mixed case；
- legacy SICI `< >` preservation；
- empty/missing；
- no percent-encoding in canonical storage。

#### Input ledger

- order preserved；
- 1-based persisted positions；
- duplicate occurrence retained；
- first occurrence defines node order；
- missing/invalid entry excluded with reason；
- actual 804 fixture has no duplicate node loss。

#### Chunking

- S2: 0, 1, 499, 500, 501, 804, 1001；
- OpenAlex: 0, 1, 99, 100, 101, 804；
- Crossref: 804 singleton work items；
- expected nominal 804 boundaries with short synthetic DOI values：
  - S2 `500,304`；
  - OpenAlex `100,100,100,100,100,100,100,100,4`；
- OpenAlex `meta.count > results.length` produces two ordered split descendants that exactly partition the parent positions；
- recursively truncated descendants split again；a one-item truncation terminates；
- OpenAlex final encoded URL is always `<=7500` characters；
- deterministic URL-length bisection preserves input order；
- legacy SICI DOI is encoded and remains intact after decode；
- synthetic long DOI forces split；
- single DOI over the final URL bound sends zero requests and becomes terminal。

#### Reconciliation

- provider response shuffled；
- missing response；
- null response；
- returned DOI case/prefix variation；
- duplicate returned DOI；
- provider ID reused by two DOI values；
- extra external response record；
- not-found node remains present。

#### Reference classification

- explicit empty；
- field missing；
- null entries；
- claimed/usable mismatch；
- outside-input IDs；
- duplicate references；
- self-loop；
- missing is not converted to 0。

#### Article compatibility

- every node has 1-based `numberInSourceReferences===inputOrder`；
- S2 `{authorId,name}` normalizes to complete `Author` keys；
- OA `authorship.author.display_name` normalizes to complete `Author` keys；
- Crossref `{given,family/name}` normalizes to complete `Author` keys；
- comma、last-space and unsplittable-name cases；
- unresolved/no-author table and export show `Unknown author` or an intentional blank field, never `undefined`；
- `referencesCount` is derived from `referenceCounts`, not independently mutated；
- unknown `referencesCount`/`citationsCount` remains `null`, never 0。

#### Graph induction

- edge direction；
- edge dedupe；
- deterministic order；
- both endpoints in input set；
- no external nodes/edges；
- 0-edge graph still has all nodes；
- unresolved and unknown-year nodes remain。

#### Retry state machine

- 429,429,200 success；
- 429 until max attempts；
- Retry-After seconds；
- Retry-After HTTP-date；
- 5xx then success；
- terminal 400；
- Crossref list-endpoint 404 is terminal request failure, not `not_found`；
- cancellation；
- resume failed chunks；
- `blocked_authorization` sends zero requests, creates zero chunks, preserves 804 nodes and stops loading；
- blocked run cannot resume before new explicit approval；
- loading terminates in every branch；
- no recursive call path。

#### Migration

- schema-less JSON → `legacy-expanded`；
- schema-less URL → `legacy-expanded`；
- new source-free UI import → `input-induced` when the flag is on and `legacy-expanded` when off；
- feature flag on/off does not alter loaded graph scope；
- schema v2 source-free graph roundtrip keeps `source.id=null` and contains no JavaScript undefined semantics；
- localStorage old 10/10 values unchanged；
- invalid scope rejected；
- v2 save/load preserves edge set/status/order。

### 18.2 Provider adapter stub fixtures

Semantic Scholar fixture：

- reordered resolved records；
- null record；
- references with null `paperId`；
- 500/304 request chunks；
- provider-ID collision。

OpenAlex fixture：

- OR results returned in different order；
- missing DOI；
- full URL DOI prefix；
- 100-item chunk boundary；
- duplicate DOI resolved only by a matching exact-DOI child；
- repeated rows with one Work ID do not invent multiple candidates；
- `meta.count=101` with 100 rows triggers ordered `50 + 50` response-truncation receipts；
- the canonical profile covers two truncated parents、four exact DOI collisions、`13` top-level receipts and `17` total attempts；
- recursive response-truncation bisection；
- one-DOI truncation fails terminally；
- split-child and identity-child 429 retry beyond the general finite cap；
- cancellation during split and identity pre-request pacing；
- finite child 5xx exhaustion and deterministic resume；
- nested identity-receipt and top-level split-lineage tamper rejection；
- strict receipt counts、warning arrays、provider fields and URL bounds；
- final encoded URL length bisection at 7500 characters；
- legacy SICI and long-DOI URL vectors；
- assertion that no request contains `cites:`。

Crossref fixture：

- exact `GET /works?filter=doi:<one DOI>` request shape with required `select` and no `abstract`；
- request start spacing `>=1000ms`；
- singleton success from exactly one exact-matching `message.items` record；
- 2xx empty `message.items` → `not_found`；
- multiple items、missing items shape and DOI mismatch → fail-closed protocol/identity collision；
- list-endpoint 404 → terminal request failure；
- reference entries with/without DOI；
- 429 retry/exhaustion；
- authorization blocked sends zero requests, preserves all nodes and reconciles status totals；
- resume requires a new explicit approval；
- missing、invalid、declined and approved session-mailto preflight cases；
- changing `crossrefMailto` invalidates approval；
- reload has no persisted email or approval；
- approved URL contains structured `mailto` while graph/receipt/descriptor/console contains no email；
- frontend never attempts to set a custom `User-Agent` header；
- author/number/table/export compatibility；
- experimental repeated filter disabled by default。

### 18.3 Synthetic 804 test

Generate 804 deterministic fake DOI values in memory.

Assert for each provider adapter：

- node count 804；
- correct chunk count；
- response order does not alter node order；
- missing records remain nodes；
- blocked authorization run keeps all 804 nodes with no pending status；
- only internal references become edges；
- no provider mixing；
- status totals sum correctly。

### 18.4 Rendering tests

Cypress with stubbed/local fixtures：

- 804 nodes and 0 edges；
- isolated nodes visible；
- unresolved nodes visible；
- unknown-year nodes visible；
- deterministic unknown-year band；
- status banner counts；
- provider-neutral author and 1-based number columns contain no `undefined` string；
- Crossref blocked banner shows 804 blocked/unavailable nodes and loading false；
- partial/failed chunk retry button；
- loading stops after exhaustion；
- JSON download/reload roundtrip；
- URL scope migration；
- feature flag on/off defaults and creation-UI visibility；
- induced `referencesLink`/`citationsLink` actions are hidden/disabled；
- canonical `doi:` node ID is never used to construct an S2/OA provider URL；
- legacy example graphs unchanged。

### 18.5 Legacy regression

Run existing local `examples.json` checks.

The current `load-bookmarklet-examples-from-scratch.cy.js` reaches live providers. It must not be part of automated acceptance in its current form. Either：

1. convert it to `cy.intercept` fixtures；or
2. classify it as an explicitly manual live smoke test and replace it with an offline equivalent。

Automated CI must fail any unexpected request to：

- `api.semanticscholar.org`
- `api.openalex.org`
- `api.crossref.org`

### 18.6 Test commands

Expected no-new-dependency commands after implementation：

```text
node --test test/induced-network.test.cjs
npx cypress run --spec cypress/e2e/check-examples.cy.js,cypress/e2e/induced-network.cy.js
```

If Cypress is not locally installed, record that environment gap；do not replace verification with a live API test.

---

## 19. Staged rollout

Stages 0-1 are the code implementation acceptance path。Stages 2-4 are operational/deployment gates and are not required to close the Terra implementation task. No live provider call is implied by code completion.

### Stage 0 — offline contract

- implement pure module；
- run normalization/chunk/reconcile/induce/retry tests；
- run synthetic 804；
- run legacy local examples；
- confirm secret scan。

Exit criteria：

- all unit/stub tests pass；
- 804 synthetic nodes；
- no external nodes/edges；
- legacy examples unchanged。

### Stage 1 — saved three-DOI fixtures

Replay committed S2/OpenAlex probe fixtures without network.

Exit criteria：

- S2 retains three nodes even though one is not found；
- OpenAlex retains three nodes；
- both produce zero internal edges；
- all external references counted/dropped；
- no raw fixture copied into UI state。

### Stage 2 — bounded live three-DOI smoke

Operational gate；requires separate authorization to send live requests.

Run one provider at a time：

1. Semantic Scholar；
2. OpenAlex；
3. Crossref only after a valid session-only `crossrefMailto` and explicit approval of its transmission plus the browser's passive normal `User-Agent`。

Exit criteria：

- one run uses one provider；
- request receipts match intended fields；
- no citations/cites expansion；
- terminal status reached；
- no secret persisted。

### Stage 3 — canonical 804 provider lane

Operational gate；every full 804 live provider run requires separate explicit user authorization, even if its three-DOI smoke already passed.

Run provider lanes separately, never merged：

- S2 expected chunk plan：`500 + 304`；
- OpenAlex nominal count plan：`8 × 100 + 4`，with additional deterministic splits whenever the final encoded URL exceeds 7500 characters or a finite `meta.count` proves the first page was truncated；
- Crossref：first obtain session-mailto approval and pass a three-DOI smoke；then obtain another explicit approval for the 804 singleton run。

Recorded live completion snapshots remain provider-specific and must not be merged：

- S2：804 nodes、724 resolved、80 `not_found`、586 internal edges；
- OpenAlex：804 nodes、773 resolved、31 `not_found`、921 internal edges；two superseded truncation parents、four exact identity children、17 total attempts；
- Crossref：still blocked before request because no approved session `mailto` identity is available。

Exit criteria per provider：

- exactly 804 nodes；
- `providerRun.status === complete`；
- every planned request completed with HTTP 2xx；
- zero active `partial`、`failed_terminal`、`retry_exhausted`、`cancelled` or `blocked_authorization` chunks；a superseded HTTP-2xx truncation parent remains immutable evidence and is not an active chunk；
- `statusSummary.identityCollision === 0`；
- provider `not_found` and missing-reference results remain valid data outcomes and do not count as transport failures；
- no external nodes/edges；
- input order traceable；
- JSON roundtrip passes；
- status/count totals reconcile；
- run receipt exported。

An OpenAlex run may add two top-level response-truncation split requests for a truncated parent and one nested exact-DOI child request per provider-returned duplicate DOI. These requests are part of the same provider lane and must satisfy the same HTTP、receipt、pacing、zero-collision and no-mixing exit criteria；they do not change the nominal primary batch plan.

### Stage 4 — default enablement

Deployment decision；not a code-task completion requirement.

Stage 4 only decides the production deployment setting：set `ENABLE_INPUT_INDUCED=true` to activate the already implemented/tested induced default。This is not new code logic and is not live-run acceptance.

With the flag on, keep an explicit `legacy-expanded` option.

---

## 20. Feature flag and rollback

### 20.1 Controls

Use both：

```text
ENABLE_INPUT_INDUCED
customListScopeMode
```

`ENABLE_INPUT_INDUCED` has exact behavior：

- on：new source-free DOI custom lists default to `input-induced` and the user may explicitly choose `legacy-expanded`；
- off：induced creation UI is hidden/disabled and new source-free custom lists use the pre-feature legacy behavior/default；
- either value may still allow schema v2 load/export support；the flag controls new induced creation, not mutation of saved graph scope。

`customListScopeMode` is the user-visible mode for a new custom list only while the feature is enabled.

### 20.2 Rollback

If induced mode is unstable：

1. set `ENABLE_INPUT_INDUCED=false`；
2. stop offering new induced runs；
3. keep schema v2 load/export support if possible；
4. default new custom list back to explicit legacy flow；
5. do not delete or rewrite v2 saved graphs；
6. do not modify legacy 10/10 settings；
7. do not route incomplete induced data into legacy expansion silently。

Rollback success means legacy existing examples/URLs/JSON continue to work as before.

---

## 21. Risks and open gates

### 21.1 Crossref authorization

Status：blocking for Crossref live probe/run.

Required action：user enters a valid session-only `crossrefMailto` and explicitly approves transmission of that `mailto` plus the browser's passive normal `User-Agent`.

Until then：

- `request_count=0`
- `status=blocked_authorization`
- all input placeholders remain with `lookupStatus=blocked_authorization` and `referencesStatus=unavailable`
- status totals reconcile to node count
- `isLoading=false`
- missing/invalid/declined reason is category-only and contains no email
- resume requires a currently valid session email and new explicit approval
- repeated-filter path remains unverified。

### 21.2 Crossref repeated DOI filter

Status：experimental, default off.

Open questions：

- formal maximum DOI count；
- URL length；
- missing-item semantics；
- response ordering；
- duplicate behavior；
- rate class。

No implementation may describe it as production batch without new evidence.

### 21.3 Provider completeness

All providers may omit or fail to identify references. Edge absence means：

> this provider/run did not supply an internal reference identity

It does not prove that no citation exists.

### 21.4 804-node rendering

Existing vis-network hierarchical rendering was designed around connected, dated subsets. Keeping 804 nodes may expose performance/layout limits.

Mitigation：

- deterministic node ordering；
- no duplicate edges；
- explicit unknown-year band；
- renderer performance smoke；
- bounded fallback layout；
- status/table remains usable even if graph stabilization is slow。

### 21.5 Browser storage

Normalized 804 nodes plus receipts may exceed localStorage on some browsers.

Mitigation：

- do not store raw responses；
- keep receipts bounded；
- JSON download as durable export；
- show storage failure without losing in-memory graph；
- do not clear unrelated localStorage keys。

### 21.6 DOI parser compatibility

Current generic file regex can mishandle unusual DOI characters. The canonical legacy SICI DOI is a required acceptance vector.

Mitigation：

- DOI-list mode parses nonblank lines first；
- broad `^10\.\d{4,9}/\S+$` validation after prefix normalization；
- preserve `< >`；
- structured URL encoding。

### 21.7 API contract drift

Live provider APIs can change limits/fields.

Mitigation：

- adapter constants；
- bounded status receipts；
- small smoke before 804；
- no fallback mixing；
- provider-specific failure remains visible。

---

## 22. File-level implementation plan

### 22.1 New pure module

Add：

`induced-network.js`

Browser/Node-compatible, dependency-free functions：

- `normalizeDoi`
- `normalizeAuthor`
- `parseDoiList`
- `buildInputLedger`
- `chunkByLimit`
- `splitByEncodedUrlLength`
- `classifyReferencesStatus`
- `reconcileProviderRecords`
- `buildProviderIdMap`
- `buildInputInducedGraph`
- `computeRetryDelay`
- `runBoundedScheduler`
- `migrateGraph`
- `validateInputInducedGraph`

Expose to browser global and `module.exports` for Node tests. Do not add a framework/bundler solely for this feature.

### 22.2 `index.html`

Changes：

- load `induced-network.js` before `index.js` near `index.html:2374`；
- add custom-list scope selector near `index.html:1922-1987`；
- add induced status banner/table；
- add retry/cancel actions；
- add session-only `<input type="email">` for `crossrefMailto` and identity approval gate；
- hide induced-mode `referencesLink`/`citationsLink` actions；
- add status/count export columns；
- preserve legacy UI when `scopeMode=legacy-expanded`。

### 22.3 `index.js`

Surgical change surfaces：

1. Add induced provider adapter builders near existing wrappers。
2. Keep legacy wrapper entry points intact。
3. Route `importList` at `index.js:2042-2056` by scope。
4. Add `createInputInducedNetwork` beside `createNewNetwork`。
5. Use chunk scheduler instead of current recursive retry for induced runs。
6. Implement the exact Crossref singleton list-filter contract and authorization preflight state。
7. Keep `crossrefMailto`/approval session-only, invalidate on change and never persist/log them。
8. Apply OpenAlex count and final encoded-URL chunk guards。
9. Normalize provider authors and materialize compatibility aliases from authoritative state。
10. Reconcile by normalized DOI before `responseToArray` sorting。
11. Add graph v2 fields before `pushGraph`。
12. Branch renderer at `initCitationNetwork`。
13. Disable induced expansion deep links without changing legacy links。
14. Add central `migrateGraph` in `addGraphs`。
15. Implement and test both `ENABLE_INPUT_INDUCED` states。
16. Persist `customListScopeMode` without touching legacy Cited/Citing values。
17. Add `scopeMode` to generated share URLs；guard long URL lists。
18. Extend JSON/CSV export for induced status/counts。

Do not：

- rewrite all provider wrappers；
- change legacy provider IDs；
- run induced data through Top/All retrieval；
- modify RICS/Co*Citation behavior；
- add abstract/full-text fields。

### 22.4 Tests

Add：

- `test/induced-network.test.cjs`
- `cypress/e2e/induced-network.cy.js`
- bounded synthetic/stub fixtures under `cypress/fixtures/induced-network/`

Update only as needed：

- `cypress/e2e/load-bookmarklet-examples-from-scratch.cy.js` to intercept provider calls or mark manual；
- existing legacy example test remains a regression gate。

### 22.5 Documentation

Update：

- `README.md` with the two scope modes and DOI-only induced contract；
- `CHANGELOG` with schema v2 migration behavior；
- FAQ/UI copy for provider completeness and Crossref authorization。

Do not modify the frozen source/evidence artifacts except to add a separately versioned, explicitly authorized future probe receipt.

---

## 23. Acceptance checklist

The checked items in this section are code implementation acceptance and must be satisfied with network-free fixtures/tests. Live provider smoke/full runs are listed separately and do not block code-task closure.

### Data

- [ ] Source receipt validates 842 canonical rows。
- [ ] Exactly 804 DOI values enter the canonical run。
- [ ] Exactly 38 no-DOI rows are excluded with explicit reason。
- [ ] Legacy SICI DOI is preserved。
- [ ] Input order remains traceable to source rows。
- [ ] Exact duplicate positions cannot disappear silently。

### Scope

- [ ] With `ENABLE_INPUT_INDUCED=true`, new source-free DOI custom list defaults to `input-induced`。
- [ ] With `ENABLE_INPUT_INDUCED=false`, induced creation UI is hidden/disabled and legacy behavior/default is preserved。
- [ ] Old JSON/URL without scope migrates to `legacy-expanded`。
- [ ] No external node is created。
- [ ] No external edge is created。
- [ ] No Top/All Cited/Citing call occurs。
- [ ] OpenAlex induced requests never contain `cites:`。
- [ ] No provider fallback/mixing occurs。

### Nodes and edges

- [ ] Every canonical provider run has exactly 804 nodes。
- [ ] `not_found` nodes remain。
- [ ] `retry_exhausted` nodes remain。
- [ ] `identity_collision` nodes remain but contribute no ambiguous edges。
- [ ] `blocked_authorization` nodes remain with unavailable references and no pending status。
- [ ] isolated nodes remain。
- [ ] missing-year nodes remain。
- [ ] zero-edge graph renders all 804 nodes。
- [ ] Edge direction is source cites target。
- [ ] Duplicate edges collapse。
- [ ] Self-loops are dropped and counted。

### Provider behavior

- [ ] S2 uses `/paper/batch` in `500 + 304` chunks for 804 inputs。
- [ ] S2 reconciliation does not depend on response order。
- [ ] OpenAlex uses DOI OR batches with nominal design limit 100 and response-triggered adaptive bisection when `meta.count` proves truncation。
- [ ] Every OpenAlex final encoded request URL is at most 7500 characters；long chunks split deterministically。
- [ ] OpenAlex performs no cited/citing expansion。
- [ ] Induced `referencesLink`/`citationsLink` actions are hidden/disabled；canonical `doi:` node IDs never build S2/OA URLs。
- [ ] Crossref default is the exact singleton `GET /works?filter=doi:<one DOI>` list-filter contract with the declared `select` fields and no abstract。
- [ ] Crossref request starts are at least 1000ms apart。
- [ ] Crossref repeated-filter path is default off。
- [ ] Crossref sends zero requests before explicit identity authorization。
- [ ] Crossref uses only validated session-only `crossrefMailto`；missing/invalid/declined/changed/reloaded states behave as specified。
- [ ] Crossref email/approval is absent from localStorage、URL state、graph JSON、CSV、receipt、descriptor and console。
- [ ] Frontend does not attempt to set a custom `User-Agent` header。
- [ ] Crossref blocked state preserves all nodes, reconciles status totals and stops loading。
- [ ] Crossref 2xx empty/exact-one/multiple-or-mismatch and list-endpoint 404 semantics pass stub tests。
- [ ] Crossref output is not described as complete citation coverage。

### Status and counts

- [ ] Lookup and reference status axes are separate。
- [ ] missing/unavailable values remain null, not 0。
- [ ] providerReported/entriesReturned/usable/internal/externalDropped are exportable。
- [ ] lookup-status and references-status totals each equal node count at terminal state。
- [ ] loading terminates in success、partial、failure、cancel and retry exhaustion。
- [ ] failed chunks can resume without losing resolved chunks。
- [ ] every created/scheduled chunk is terminal；blocked preflight creates no chunks。

### State and compatibility

- [ ] JSON v2 roundtrip preserves order/status/edges。
- [ ] Source-free schema v2 roundtrip preserves `source.id=null` and contains no JavaScript undefined semantics。
- [ ] localStorage v1 graphs migrate to legacy。
- [ ] URL without scope remains legacy。
- [ ] legacy 10/10 preference is unchanged。
- [ ] `numberInSourceReferences` is 1-based and equals input order。
- [ ] provider authors normalize to the common `Author` shape；table/export never renders `undefined`。
- [ ] `referencesCount` is derived from authoritative `referenceCounts` and unknown compatibility counts remain null。
- [ ] existing legacy examples pass。
- [ ] feature flag on/off semantics and rollback pass without corrupting saved graphs。

### Testing and privacy

- [ ] All automated tests are network-free。
- [ ] 804 synthetic chunk/graph test passes。
- [ ] S2/OA/Crossref adapter stubs pass。
- [ ] 429 success/exhaustion tests pass。
- [ ] no API key or Crossref identity appears in committed/output artifacts。
- [ ] Crossref live remains a separately authorized gate。

### Operational live gates — not code acceptance

- [ ] Any live three-DOI smoke is separately authorized。
- [ ] Any full 804 provider run is separately authorized and is not required for Terra code completion。
- [ ] Valid session-mailto approval precedes the Crossref three-DOI smoke。
- [ ] Crossref 804 run receives a second explicit approval after the three-DOI smoke。

---

## 24. Definition of Done

### 24.1 Code implementation DoD

The Terra code task is complete when all of the following pass without live provider calls：

1. `input-induced` is a persisted, explicit scope mode。
2. Feature-flag tests prove：with `ENABLE_INPUT_INDUCED=true`, new source-free DOI lists default to induced；with `ENABLE_INPUT_INDUCED=false`, induced creation is hidden/disabled and legacy behavior/default is preserved。
3. The canonical 804 DOI dataset can be loaded without truncation or loss。
4. Every provider stub/synthetic lane materializes 804 nodes regardless of resolution outcome。
5. S2 chunking, OpenAlex count/URL splitting and Crossref singleton list-filter scheduling pass network-free adapter tests。
5a. OpenAlex duplicate-DOI fixtures prove exact-DOI candidate selection、fail-closed mismatch、child-receipt roundtrip、singleton-only 429 retry and cancellation without replaying the primary batch。
6. Crossref session-mailto missing/invalid/declined/approved/change/reload cases pass；blocked state is terminal with zero requests/chunks, all nodes retained, status totals reconciled and loading false, and no identity value persists/leaks。
7. Provider authors、1-based `numberInSourceReferences` and compatibility aliases pass table/export tests without `undefined` strings or unknown-to-zero coercion。
8. Only outbound references are used。
9. Every edge is internal, deduplicated, non-self and correctly directed。
10. All status/count fields survive JSON/localStorage roundtrip；source-free v2 uses `source.id=null` and no JavaScript undefined semantics。
11. UI fixture tests show unresolved、isolated、unknown-year、blocked and zero-edge nodes；induced expansion links are hidden and canonical DOI node IDs do not form provider URLs。
12. No infinite recursive retry remains in the induced path。
13. Automated tests use only fixtures/stubs, including synthetic 804, and pass。
14. Legacy JSON、URL、localStorage、examples and 10/10 preferences remain unchanged。
15. The feature flag rollback path passes。

No live three-DOI or full 804 provider run is required to close this code task.

### 24.2 Operational live rollout gates

These are separately authorized operations after code completion：

1. Run a bounded three-DOI smoke for each approved provider。
2. Approve each full 804 live provider run separately；do not infer permission from code completion or a prior small smoke。
3. For Crossref, first explicitly approve identifying request metadata and pass the three-DOI smoke。
4. Obtain a second explicit approval before any Crossref 804 singleton run。
5. Store bounded receipts and validate 804 nodes、terminal status totals、zero external nodes/edges and no provider mixing。

An unapproved or unexecuted operational gate must not block Terra implementation completion.
