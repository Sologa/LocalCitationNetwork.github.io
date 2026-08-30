# 0506 Current Citation Graph — Run Verification

- Status: **PASS**
- Source: 0506 - Merged Canonical / Work_Canonical
- Spreadsheet ID: 1G3qmp99EG49DiX4XBFyAfsZ3x3H55l-aroLxvf2nuNg
- Population: **911 works**
- Directed edges: **1641**
- Isolated nodes retained: **284**
- Provider edge evidence rows: **3175**
- Offline replay byte-identical: **True**
- GSheet mutation: **none**

## Commands

~~~
python3 tools/0506-current-citation-network/build_input.py
python3 tools/0506-current-citation-network/capture_added_dois.py --provider all --run
python3 tools/0506-current-citation-network/capture_added_dois.py --provider all --replay
python3 tools/0506-current-citation-network/build_graph.py
python3 tools/0506-current-citation-network/build_graph.py --output-dir evidence/0506-current-citation-network/replay
python3 tools/0506-current-citation-network/build_viewer.py
python3 tools/0506-current-citation-network/verify_package.py
~~~

## Deliverables

- normalized/graph.json
- normalized/nodes.jsonl and nodes.csv
- normalized/edges.jsonl and edges.csv
- normalized/provider-edge-ledger.jsonl
- normalized/provider_status.csv
- normalized/summary.json
- viewer/index.html
- verification/report.json

## Test and viewer QA

- Existing Python regression suite: **23/23 PASS**
- Existing Node regression suite: **79/79 PASS**
- Current-package tests: **4/4 PASS**
- Real viewer stats: **911 nodes / 1641 directed edges / 284 isolates**
- Narrow viewport: **PASS** at 390×844; document and major panels have no horizontal overflow
- Search and node click: **PASS** for WK000113; node is focused and detail metadata is shown
- Lane, full-text label, and provider filters: **PASS**
- Directed arrowheads: **enabled and rendered**
- Browser console errors: **0**
- Viewer screenshots:
  - verification/screenshots/narrow.png
  - verification/screenshots/directed-filtered.png
  - verification/screenshots/node-detail.png
