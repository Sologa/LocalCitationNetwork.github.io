# Induced citation network probe evidence

此 package 驗證固定 canonical DOI set 的 induced citation graph。Graph node universe 必須完整保留本次 requested canonical nodes；edges 只能連接 canonical input set 內的 nodes，不做 Top/All Cited/Citing expansion。

## Evidence index

- `semantic-completeness-fix/`：目前 canonical production evidence；包含 S2 selective citation recovery、OpenAlex target aliases、1200ms final live pacing、已知 FAIL diagnostic、Terra readback 與 checksums。
- `full-live-validation/`：歷史 pre-recovery baseline；保存當時的 S2/OpenAlex live evidence，不代表目前 final graph semantics。
- `implementation-smoke/`：implementation smoke evidence。
- `normalized/`、`requests/`、`raw/`：三筆 bounded provider probes。

## Index conventions

- `canonical_input_index`: 1-based，指向完整 804 筆 canonical set `data/induced-citation-network/input/doi_set.json`。
- `probe_request_index`: 0-based，只表示本次三筆 bounded probe 的 request 順序。
- `raw_json_pointer_index`: 0-based，只用於 raw response artifact 的 JSON pointer。
- Offline synthetic fixtures 僅可使用 `fixture_input_index`（1-based），不得冒充 canonical index。

| probe_request_index | canonical_input_index | source_row_number | work_id | DOI |
|---:|---:|---:|---|---|
| 0 | 1 | 5 | WK000113 | 10.7759/cureus.90026 |
| 1 | 2 | 6 | WK000114 | 10.7717/peerj.8871 |
| 2 | 804 | 808 | WK000549 | 10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6 |

## Probe summary

- Baseline commit: `d55b8ac57bb72f9ef8279a91981e5788bf8a1249`
- Pinned audit commit: `6a21efc4b946b3ec098bb29e7d039731848e93a6`
- Shared `index.js` blob: `62a24166762f29e78bb2e3f2fcc7607b8edfc112`
- Captured at: `2026-07-24T20:06:04.639120Z`
- Live requests: Semantic Scholar 1；OpenAlex 1；Crossref 0
- Crossref status: `blocked_authorization`
- Requested: metadata、provider IDs、outbound reference IDs only
- Not requested: abstract、full text、citations、`cites:` expansion
- Authentication values: never written；descriptors use `[REDACTED]`

## Node and reference status

Every requested canonical DOI is retained as a node. `resolution_status=not_found` keeps `provider_id=null`; `references_status=unavailable` uses null counts and must not be interpreted as zero references. `partial` means usable provider reference IDs are fewer than the provider-claimed count.

S2 retained all three nodes: two `resolved/partial` nodes and one `not_found/unavailable` node. OpenAlex retained three `resolved/available` nodes. Edges require resolved provider IDs and both canonical endpoints; this probe found zero internal edges.

## Receipts and reproducibility

`probe_manifest.json` indexes all non-manifest, non-sidecar artifacts. Its finalized SHA256 is stored in the standard sidecar `probe_manifest.sha256`; the sidecar is an external receipt and is intentionally not self-listed.

`probe_runs.jsonl` records runtime, method, exit status, and the absence of persistent harnesses. Exact commands/harness hashes were not retained, so reproducibility is limited to the request descriptors, raw bounded responses, normalized outputs, skills, and receipts.

The OpenAlex guard emitted `config_warning`, but exact code/message was not persisted. Impact observed: the subsequent guarded request returned HTTP 200 and 3/3 records.
