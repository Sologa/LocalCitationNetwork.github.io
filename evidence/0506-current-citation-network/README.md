# 0506 Current Citation Network

這個 package 以 live Google Sheet `0506 - Merged Canonical` 的
`Work_Canonical` 全部 911 個 works 為固定 node population。
`work_id` 是 graph node identity；`canonical_candidate_id` 與 scholarly
identifiers 保留為 aliases。

## 目前結果

- Nodes：911
- Directed citation edges：1,641
- Isolated nodes：284（保留，沒有因零 edge 被移除）
- Provider edge evidence：3,175
- Providers：Semantic Scholar、Crossref、OpenAlex
- Population delta：842 retained + 69 added + 0 removed + 0 rekeyed

## 直接查看

在 repository root 執行：

~~~bash
python3 -m http.server 8765 --bind 127.0.0.1
~~~

然後開啟：

`http://127.0.0.1:8765/evidence/0506-current-citation-network/viewer/`

## 主要交付物

- `normalized/graph.json`
- `normalized/nodes.jsonl`、`normalized/nodes.csv`
- `normalized/edges.jsonl`、`normalized/edges.csv`
- `normalized/provider-edge-ledger.jsonl`
- `normalized/provider_status.csv`
- `normalized/summary.json`
- `viewer/index.html`
- `RUN_VERIFICATION.md`
- `verification/report.json`

## Provenance

- Spreadsheet ID：`1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg`
- Sheet：`Work_Canonical`
- Captured range：`A4:AP915`
- GSheet mutation：none
- 舊 842-work provider evidence 被原樣重用；live request 只針對新增的 69 DOI。
- `normalized/` 與 `replay/` 的核心輸出已 byte-for-byte 一致。
