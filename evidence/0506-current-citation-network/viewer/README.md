# 0506 Current Citation Graph Viewer

這是 standalone、network-free（資料讀取除外）的 interactive viewer。它使用 repository 內的 `lib/vis-network.min.js`，不依賴 external CDN。

## Graph input

- 預期 graph：`/Users/xjp/Desktop/LocalCitationNetwork.github.io/.worktrees/0506-current-citation-graph/evidence/0506-current-citation-network/normalized/graph.json`
- 狀態：目前已存在，build script 已完成 schema check。
- Runtime URL：`../normalized/graph.json`
- Viewer 會保留所有 nodes，包含 `isolated=true` 或目前沒有可見 edge 的 nodes。

## Local HTTP server

在 repository root 執行：

```bash
python3 -m http.server 8000
```

然後開啟：

`http://127.0.0.1:8000/evidence/0506-current-citation-network/viewer/`

不要以 `file://` 開啟，因為 browser 的 fetch policy 可能阻擋 `graph.json`。

## Controls

- `搜尋`：搜尋 `work_id`、`canonical_candidate_id`、title、DOI、venue。
- `Lane`、`Full-text label`：以 node metadata 篩選。
- `Provider`：以 edge 的 provider provenance 篩選；同一 directed edge 若由多個 provider 支持，只要命中其中一個 selected provider 就保留。
- 點擊 node：顯示完整 node detail；按 `重設篩選` 恢復全部 nodes 與 edges。
