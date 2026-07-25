# Independent offline audit

Verdict: **PASS**

此稽核不呼叫任何 provider API。它重新讀取 frozen input、source receipts/raw gzip、normalized graph、replay hash、root inventory/checksum 與 secret scan。

## Exact locators

- `data/canonical-candidate-network/input/canonical_candidate_manifest.jsonl`
- `evidence/canonical-candidate-network/full-provider-rerun/normalized/nodes.jsonl`
- `evidence/canonical-candidate-network/full-provider-rerun/normalized/edges.jsonl`
- `evidence/canonical-candidate-network/full-provider-rerun/replay-comparison.json`
- `evidence/canonical-candidate-network/root-file-inventory.jsonl`
- `evidence/canonical-candidate-network/root-checksums.sha256`

## Findings

- 無 error finding。842 ordered nodes、directed deduplicated edges、三個 842-row status table、source receipt/raw gzip、offline replay、inventory/checksum 與 secret scan 全部通過。
