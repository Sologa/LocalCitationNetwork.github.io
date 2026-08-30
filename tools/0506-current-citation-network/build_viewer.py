#!/usr/bin/env python3
"""Build the standalone local viewer for the 0506 canonical graph.

The viewer intentionally reads the eventual normalized graph at runtime.  This
keeps the generated UI deterministic without copying or rewriting the graph
builder's output.  The only JavaScript dependency is the repository-local
``lib/vis-network.min.js`` file.
"""

from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GRAPH_PATH = REPO_ROOT / "evidence" / "0506-current-citation-network" / "normalized" / "graph.json"
DEFAULT_VIEWER_ROOT = REPO_ROOT / "evidence" / "0506-current-citation-network" / "viewer"
DEFAULT_GRAPH_URL = "../normalized/graph.json"
DEFAULT_LIBRARY_URL = "../../../lib/vis-network.min.js"


class ViewerBuildError(RuntimeError):
    """The graph exists but does not satisfy the viewer input contract."""


def _read_graph(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ViewerBuildError(f"cannot read graph JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ViewerBuildError("graph JSON must be an object")
    if value.get("directed") is not True:
        raise ViewerBuildError("graph JSON must declare directed=true")
    nodes = value.get("nodes")
    edges = value.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ViewerBuildError("graph JSON must contain nodes and edges arrays")
    node_ids: set[str] = set()
    for index, node in enumerate(nodes, start=1):
        if not isinstance(node, dict):
            raise ViewerBuildError(f"node {index} is not an object")
        identifier = node.get("id") or node.get("work_id") or node.get("canonical_candidate_id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ViewerBuildError(f"node {index} has no usable id")
        identifier = identifier.strip()
        if identifier in node_ids:
            raise ViewerBuildError(f"duplicate node id: {identifier}")
        node_ids.add(identifier)
    for index, edge in enumerate(edges, start=1):
        if not isinstance(edge, dict):
            raise ViewerBuildError(f"edge {index} is not an object")
        source = edge.get("source")
        target = edge.get("target")
        if not isinstance(source, str) or not isinstance(target, str):
            raise ViewerBuildError(f"edge {index} has an invalid endpoint")
        if source not in node_ids or target not in node_ids:
            raise ViewerBuildError(f"edge {index} points outside the node set")
    return value


def _js_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _html(graph_url: str, library_url: str) -> str:
    return (
        VIEWER_HTML
        .replace("__GRAPH_URL__", _js_string(graph_url))
        .replace("__GRAPH_URL_ATTR__", escape(graph_url, quote=True))
        .replace("__LIBRARY_URL__", escape(library_url, quote=True))
    )


def _readme(graph_path: Path, graph_present: bool) -> str:
    graph_state = "目前已存在，build script 已完成 schema check。" if graph_present else "尚未存在；viewer 會在 graph 產生後自動讀取。"
    return f"""# 0506 Current Citation Graph Viewer

這是 standalone、network-free（資料讀取除外）的 interactive viewer。它使用 repository 內的 `lib/vis-network.min.js`，不依賴 external CDN。

## Graph input

- 預期 graph：`{graph_path}`
- 狀態：{graph_state}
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
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, default=DEFAULT_GRAPH_PATH, help="graph JSON used for validation")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_VIEWER_ROOT, help="directory for generated viewer files")
    parser.add_argument("--graph-url", default=DEFAULT_GRAPH_URL, help="runtime URL from viewer/index.html to graph JSON")
    parser.add_argument("--library-url", default=DEFAULT_LIBRARY_URL, help="runtime URL from viewer/index.html to local vis-network")
    parser.add_argument("--require-graph", action="store_true", help="fail when the eventual graph JSON is not present")
    args = parser.parse_args()

    graph_path = args.graph.expanduser().resolve()
    graph = _read_graph(graph_path)
    if graph is None and args.require_graph:
        raise ViewerBuildError(f"graph JSON is not present: {graph_path}")

    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "index.html").write_text(_html(args.graph_url, args.library_url), encoding="utf-8")
    (output_dir / "README.md").write_text(_readme(graph_path, graph is not None), encoding="utf-8")
    result = {
        "status": "viewer_written",
        "viewer": str(output_dir / "index.html"),
        "readme": str(output_dir / "README.md"),
        "graph_path": str(graph_path),
        "graph_present": graph is not None,
        "node_count": len(graph.get("nodes", [])) if graph else None,
        "edge_count": len(graph.get("edges", [])) if graph else None,
        "graph_url": args.graph_url,
        "library_url": args.library_url,
    }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


VIEWER_HTML = r'''<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="icon" href="data:,">
  <title>0506 Current Citation Graph</title>
  <script src="__LIBRARY_URL__"></script>
  <style>
    :root {
      color-scheme: light;
      --ink: #172033;
      --muted: #667085;
      --line: #dfe4ec;
      --panel: #ffffff;
      --wash: #f5f7fb;
      --accent: #2855d9;
      --accent-soft: #e9efff;
      --teal: #0f766e;
      --warning: #9a6700;
      --danger: #b42318;
      --shadow: 0 16px 42px rgba(23, 32, 51, 0.08);
    }
    * { box-sizing: border-box; }
    [hidden] { display: none !important; }
    html, body { min-height: 100%; }
    body {
      margin: 0;
      color: var(--ink);
      background: linear-gradient(160deg, #eef3ff 0%, var(--wash) 38%, #f8fafc 100%);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.45;
    }
    button, input { font: inherit; }
    button { cursor: pointer; }
    code, .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    .shell { width: min(1680px, calc(100% - 36px)); margin: 0 auto; padding: 28px 0 44px; }
    .hero {
      display: flex; justify-content: space-between; gap: 24px; align-items: flex-end;
      padding: 26px 28px; background: rgba(255,255,255,.82); border: 1px solid rgba(223,228,236,.9);
      border-radius: 22px; box-shadow: var(--shadow); backdrop-filter: blur(8px);
    }
    .eyebrow { color: var(--accent); font-weight: 700; letter-spacing: .08em; text-transform: uppercase; font-size: .76rem; }
    h1, h2, p { margin-top: 0; }
    h1 { margin-bottom: 8px; font-size: clamp(1.6rem, 2.4vw, 2.35rem); letter-spacing: -.03em; }
    .hero p { margin-bottom: 0; color: var(--muted); max-width: 840px; }
    .hero-actions { display: flex; gap: 10px; flex-wrap: wrap; }
    .button {
      border: 1px solid var(--line); border-radius: 10px; padding: 9px 14px; background: #fff; color: var(--ink); font-weight: 650;
    }
    .button:hover, .button:focus-visible { border-color: var(--accent); color: var(--accent); outline: none; }
    .button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    .button.primary:hover, .button.primary:focus-visible { background: #1f46c4; color: #fff; }
    .toolbar, .stats, .panel { margin-top: 18px; background: var(--panel); border: 1px solid var(--line); border-radius: 18px; box-shadow: 0 9px 28px rgba(23,32,51,.05); }
    .toolbar { padding: 18px; }
    .search-row { display: grid; grid-template-columns: minmax(260px, 1.5fr) minmax(160px, .5fr); gap: 14px; }
    .field label, fieldset legend { color: var(--muted); font-size: .82rem; font-weight: 700; }
    .field label { display: block; margin-bottom: 6px; }
    input[type="search"] { width: 100%; border: 1px solid var(--line); border-radius: 10px; padding: 11px 13px; color: var(--ink); background: #fbfcff; }
    input[type="search"]:focus { border-color: var(--accent); outline: 3px solid var(--accent-soft); }
    .filter-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }
    fieldset { min-width: 0; border: 1px solid var(--line); border-radius: 12px; padding: 10px 12px 12px; }
    fieldset legend { padding: 0 5px; }
    .checks { display: flex; gap: 7px 12px; flex-wrap: wrap; max-height: 96px; overflow: auto; }
    .check { display: inline-flex; align-items: flex-start; gap: 6px; color: #344054; font-size: .83rem; overflow-wrap: anywhere; }
    .check input { margin-top: 4px; accent-color: var(--accent); }
    .empty-filter { color: var(--muted); font-size: .82rem; }
    .stats { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 1px; overflow: hidden; }
    .stat { min-height: 84px; padding: 14px 15px; background: #fff; }
    .stat small { display: block; color: var(--muted); font-size: .76rem; font-weight: 700; }
    .stat strong { display: block; margin-top: 5px; font-size: 1.45rem; letter-spacing: -.03em; }
    .stat code { display: block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: .75rem; }
    .workspace { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(300px, .65fr); gap: 18px; margin-top: 18px; align-items: stretch; }
    .panel { overflow: hidden; }
    .panel-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; padding: 16px 18px; border-bottom: 1px solid var(--line); }
    .panel-head h2 { margin: 0; font-size: 1.05rem; }
    .panel-head span { color: var(--muted); font-size: .8rem; text-align: right; }
    #network { min-height: 680px; height: min(72vh, 820px); background: radial-gradient(circle at 50% 42%, #fff 0, #fbfcff 68%, #f2f5fb 100%); }
    .network-empty { display: grid; place-items: center; min-height: 680px; padding: 30px; color: var(--muted); text-align: center; }
    .detail { padding: 18px; }
    .detail h2 { margin-bottom: 4px; font-size: 1.08rem; }
    .detail .hint { color: var(--muted); font-size: .86rem; }
    .detail dl { display: grid; grid-template-columns: minmax(110px, .42fr) minmax(0, 1fr); gap: 9px 12px; margin: 18px 0 0; }
    .detail dt { color: var(--muted); font-size: .79rem; font-weight: 700; overflow-wrap: anywhere; }
    .detail dd { margin: 0; color: #344054; font-size: .84rem; overflow-wrap: anywhere; white-space: pre-wrap; }
    .detail a { display: inline-block; margin-top: 16px; color: var(--accent); font-weight: 650; }
    .status { margin-top: 18px; padding: 12px 15px; border: 1px solid #cbd5e1; border-radius: 12px; background: rgba(255,255,255,.82); color: #475467; font-size: .86rem; }
    .status.error { border-color: #f3b8b3; color: var(--danger); background: #fff7f6; }
    .status.ok { border-color: #a7dfd4; color: var(--teal); background: #f2fcfa; }
    .meta { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-top: 14px; color: var(--muted); font-size: .78rem; }
    .meta span { overflow-wrap: anywhere; }
    @media (max-width: 1100px) {
      .stats { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .workspace { grid-template-columns: 1fr; }
      #network, .network-empty { min-height: 560px; }
    }
    @media (max-width: 700px) {
      .shell { width: min(100% - 20px, 1680px); padding-top: 10px; }
      .hero { display: block; padding: 20px; }
      .hero-actions { margin-top: 18px; }
      .search-row, .filter-grid { grid-template-columns: 1fr; }
      .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      #network, .network-empty { height: 520px; min-height: 520px; }
      .meta { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <header class="hero">
      <div>
        <div class="eyebrow">0506 · Citation Graph</div>
        <h1>目前 paper population 的 Interactive Viewer</h1>
        <p>以 <code>work_id</code> 為 node identity，保留 directed edge、provider provenance、Lane、Full-text label 與 isolates。所有 graph data 由 frozen `normalized/graph.json` 提供。</p>
      </div>
      <div class="hero-actions">
        <button class="button primary" id="fit-button" type="button">置中 Graph</button>
        <button class="button" id="reset-button" type="button">重設篩選</button>
      </div>
    </header>

    <section class="toolbar" aria-label="Graph filters">
      <div class="search-row">
        <div class="field">
          <label for="search">搜尋（work_id / canonical_candidate_id / title / DOI）</label>
          <input id="search" type="search" placeholder="輸入關鍵字…" autocomplete="off">
        </div>
        <div class="field">
          <label for="graph-location">Graph source</label>
          <input id="graph-location" type="search" value="__GRAPH_URL_ATTR__" readonly aria-readonly="true">
        </div>
      </div>
      <div class="filter-grid">
        <fieldset>
          <legend>Lane 篩選</legend>
          <div class="checks" id="lane-filters"><span class="empty-filter">載入中…</span></div>
        </fieldset>
        <fieldset>
          <legend>Full-text label 篩選</legend>
          <div class="checks" id="label-filters"><span class="empty-filter">載入中…</span></div>
        </fieldset>
        <fieldset>
          <legend>Provider edge 篩選</legend>
          <div class="checks" id="provider-filters"><span class="empty-filter">載入中…</span></div>
        </fieldset>
      </div>
    </section>

    <section class="stats" aria-label="Graph statistics">
      <div class="stat"><small>全部 nodes</small><strong id="total-nodes">—</strong></div>
      <div class="stat"><small>目前顯示 nodes</small><strong id="visible-nodes">—</strong></div>
      <div class="stat"><small>全部 directed edges</small><strong id="total-edges">—</strong></div>
      <div class="stat"><small>目前顯示 edges</small><strong id="visible-edges">—</strong></div>
      <div class="stat"><small>全部 isolates</small><strong id="total-isolates">—</strong></div>
      <div class="stat"><small>目前可見 isolates</small><strong id="visible-isolates">—</strong></div>
    </section>

    <section class="workspace">
      <section class="panel">
        <div class="panel-head">
          <h2>Directed network</h2>
          <span id="filter-summary">保留所有 nodes（包含 isolates）</span>
        </div>
        <div id="network" aria-label="Interactive directed citation network"></div>
      </section>
      <aside class="panel detail" aria-live="polite">
        <h2>Node 詳細資料</h2>
        <p class="hint" id="detail-hint">點擊 graph 中的 node 以查看 metadata。</p>
        <dl id="detail-list" hidden></dl>
        <a id="doi-link" hidden target="_blank" rel="noopener noreferrer">開啟 DOI</a>
      </aside>
    </section>

    <div class="status" id="status">正在載入 `graph.json`…</div>
    <div class="meta">
      <span>Graph kind：<code id="graph-kind">—</code></span>
      <span>Source Spreadsheet：<code id="source-sheet">—</code></span>
      <span>Graph schema：<code id="graph-schema">—</code></span>
    </div>
  </main>

  <script>
  (() => {
    'use strict'

    const GRAPH_URL = __GRAPH_URL__
    const state = {
      graph: null,
      nodes: [],
      edges: [],
      network: null,
      visNodes: null,
      visEdges: null,
      selectedNodeId: null,
      search: '',
      lanes: new Set(),
      labels: new Set(),
      providers: new Set()
    }

    const $ = id => document.getElementById(id)
    const text = value => value === null || value === undefined || value === '' ? '—' : String(value)
    const list = value => {
      if (Array.isArray(value)) return value.map(item => String(item ?? '').trim()).filter(Boolean)
      if (typeof value === 'string') return value.split(/[;,|]/).map(item => item.trim()).filter(Boolean)
      return []
    }
    const numberOrNull = value => Number.isFinite(Number(value)) ? Number(value) : null
    const objectEntries = value => value && typeof value === 'object' && !Array.isArray(value)
      ? Object.entries(value).filter(([key]) => key && value[key] !== null && value[key] !== undefined)
      : []
    const escapeHtml = value => text(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;')

    function normaliseNode(raw, index) {
      const idValue = raw.id ?? raw.work_id ?? raw.canonical_candidate_id ?? raw.candidate_id
      if (typeof idValue !== 'string' || !idValue.trim()) throw new Error(`node ${index + 1} has no usable id`)
      const id = idValue.trim()
      const inDegree = numberOrNull(raw.in_degree ?? raw.inDegree) ?? 0
      const outDegree = numberOrNull(raw.out_degree ?? raw.outDegree) ?? 0
      return {
        raw,
        id,
        workId: raw.work_id ?? id,
        candidateId: raw.canonical_candidate_id ?? raw.candidate_id ?? null,
        title: raw.title ?? raw.display_name ?? null,
        year: raw.year ?? null,
        venue: raw.venue ?? raw.journal ?? null,
        doi: raw.canonical_doi ?? raw.doi ?? null,
        lanes: list(raw.lanes ?? raw.source_lanes ?? raw.source_lane),
        labels: list(raw.fulltext_labels ?? raw.fulltextLabels ?? raw.labels),
        candidateIds: list(raw.candidate_ids ?? raw.candidateIds),
        lookupStatus: raw.provider_lookup_status ?? raw.providerLookupStatus ?? {},
        referenceStatus: raw.provider_reference_status ?? raw.providerReferenceStatus ?? {},
        inDegree,
        outDegree,
        totalDegree: numberOrNull(raw.total_degree ?? raw.totalDegree) ?? inDegree + outDegree,
        isolated: raw.isolated === true || (inDegree + outDegree === 0)
      }
    }

    function normaliseEdge(raw, index, nodeIds) {
      if (!raw || typeof raw !== 'object' || typeof raw.source !== 'string' || typeof raw.target !== 'string') {
        throw new Error(`edge ${index + 1} has invalid endpoints`)
      }
      if (!nodeIds.has(raw.source) || !nodeIds.has(raw.target)) {
        throw new Error(`edge ${index + 1} points outside the node set`)
      }
      return {
        source: raw.source,
        target: raw.target,
        providers: list(raw.providers ?? raw.provider),
        raw
      }
    }

    function normaliseGraph(payload) {
      if (!payload || typeof payload !== 'object' || !Array.isArray(payload.nodes) || !Array.isArray(payload.edges)) {
        throw new Error('graph JSON must contain nodes and edges arrays')
      }
      if (payload.directed !== true) throw new Error('graph JSON must declare directed=true')
      const nodes = payload.nodes.map(normaliseNode)
      const ids = new Set()
      nodes.forEach(node => {
        if (ids.has(node.id)) throw new Error(`duplicate node id: ${node.id}`)
        ids.add(node.id)
      })
      const edges = payload.edges.map((edge, index) => normaliseEdge(edge, index, ids))
      return { payload, nodes, edges }
    }

    function selectedSet(key) {
      return state[key]
    }

    function matchesNode(node) {
      const needle = state.search.trim().toLocaleLowerCase()
      if (needle) {
        const haystack = [node.id, node.workId, node.candidateId, node.title, node.doi, node.venue, ...node.lanes, ...node.labels]
          .filter(value => value !== null && value !== undefined).join(' ').toLocaleLowerCase()
        if (!haystack.includes(needle)) return false
      }
      if (selectedSet('lanes').size && !node.lanes.some(value => selectedSet('lanes').has(value))) return false
      if (selectedSet('labels').size && !node.labels.some(value => selectedSet('labels').has(value))) return false
      return true
    }

    function matchesEdge(edge, visibleIds) {
      if (!visibleIds.has(edge.source) || !visibleIds.has(edge.target)) return false
      if (state.providers.size && !edge.providers.some(value => state.providers.has(value))) return false
      return true
    }

    function filterData() {
      const visibleNodes = state.nodes.filter(matchesNode)
      const visibleIds = new Set(visibleNodes.map(node => node.id))
      const visibleEdges = state.edges.filter(edge => matchesEdge(edge, visibleIds))
      return { visibleNodes, visibleEdges }
    }

    function nodeLabel(node) {
      const suffix = node.title ? `\n${String(node.title).slice(0, 62)}` : ''
      return `${node.id}${suffix}`
    }

    function nodeTooltip(node) {
      const providers = objectEntries(node.lookupStatus).map(([key, value]) => `${key}: ${value}`).join('\n')
      const title = node.title && String(node.title).length > 80
        ? `${String(node.title).slice(0, 79)}…`
        : node.title
      return escapeHtml([
        node.id,
        title,
        node.doi ? `DOI: ${node.doi}` : null,
        `in/out: ${node.inDegree}/${node.outDegree}`,
        node.isolated ? 'isolated' : null,
        providers ? `provider lookup:\n${providers}` : null
      ].filter(Boolean).join('\n'))
    }

    function colour(node) {
      if (node.isolated) return { background: '#c7d2fe', border: '#6366f1', highlight: { background: '#a5b4fc', border: '#4338ca' } }
      return { background: '#99d5cd', border: '#0f766e', highlight: { background: '#5bb9ad', border: '#115e59' } }
    }

    function createVisNode(node) {
      return {
        id: node.id,
        label: nodeLabel(node),
        title: nodeTooltip(node),
        shape: 'dot',
        value: Math.max(3, Math.min(34, 3 + Math.sqrt(Math.max(0, node.totalDegree)) * 3.4)),
        color: colour(node),
        group: node.isolated ? 'isolated' : 'connected'
      }
    }

    function createVisEdge(edge) {
      return {
        id: `${edge.source}→${edge.target}`,
        from: edge.source,
        to: edge.target,
        arrows: 'to',
        title: edge.providers.length ? `Provider: ${edge.providers.join(', ')}` : 'Provider provenance unavailable',
        color: { color: '#aab4c3', highlight: '#2855d9', hover: '#2855d9' }
      }
    }

    function setStatus(message, kind) {
      const node = $('status')
      node.textContent = message
      node.className = `status${kind ? ` ${kind}` : ''}`
    }

    function updateStats(visibleNodes, visibleEdges) {
      const visibleDegree = new Map(state.nodes.map(node => [node.id, 0]))
      visibleEdges.forEach(edge => {
        visibleDegree.set(edge.source, (visibleDegree.get(edge.source) || 0) + 1)
        visibleDegree.set(edge.target, (visibleDegree.get(edge.target) || 0) + 1)
      })
      const visibleIsolates = visibleNodes.filter(node => (visibleDegree.get(node.id) || 0) === 0).length
      $('total-nodes').textContent = String(state.nodes.length)
      $('visible-nodes').textContent = String(visibleNodes.length)
      $('total-edges').textContent = String(state.edges.length)
      $('visible-edges').textContent = String(visibleEdges.length)
      $('total-isolates').textContent = String(state.nodes.filter(node => node.isolated).length)
      $('visible-isolates').textContent = String(visibleIsolates)
      const filterCount = state.lanes.size + state.labels.size + state.providers.size + (state.search ? 1 : 0)
      $('filter-summary').textContent = filterCount ? `${visibleNodes.length} nodes · ${visibleEdges.length} edges · ${filterCount} 個篩選條件` : '保留所有 nodes（包含 isolates）'
    }

    function renderNetwork() {
      const { visibleNodes, visibleEdges } = filterData()
      const visibleNodeIds = new Set(visibleNodes.map(node => node.id))
      const visibleEdgeIds = new Set(visibleEdges.map(edge => `${edge.source}→${edge.target}`))
      updateStats(visibleNodes, visibleEdges)
      if (!state.network) {
        $('network').replaceChildren()
        state.visNodes = new vis.DataSet(state.nodes.map(createVisNode))
        state.visEdges = new vis.DataSet(state.edges.map(createVisEdge))
        state.network = new vis.Network(
          $('network'),
          { nodes: state.visNodes, edges: state.visEdges },
          {
            autoResize: true,
            layout: { improvedLayout: false, randomSeed: '0506-current-citation-network' },
            nodes: { borderWidth: 1, font: { face: '-apple-system, BlinkMacSystemFont, Segoe UI, sans-serif', size: 12, color: '#172033', strokeWidth: 3, strokeColor: '#ffffff' }, scaling: { min: 3, max: 34, label: { enabled: true, min: 10, max: 18, maxVisible: 150 } } },
            edges: { arrows: { to: { enabled: true, scaleFactor: .72 } }, smooth: { type: 'dynamic' }, width: 1 },
            interaction: { hover: true, navigationButtons: true, keyboard: { enabled: true, bindToWindow: false }, tooltipDelay: 90, hideEdgesOnDrag: true },
            physics: { enabled: true, stabilization: { enabled: true, iterations: 180, fit: true }, barnesHut: { gravitationalConstant: -4200, centralGravity: .08, springLength: 120, springConstant: .035, damping: .1 } }
          }
        )
        state.network.once('stabilizationIterationsDone', () => {
          state.network?.setOptions({ physics: { enabled: false } })
          state.network?.fit({ animation: false })
        })
        state.network.on('click', event => {
          const id = event.nodes && event.nodes[0]
          if (id) showDetail(state.nodes.find(node => node.id === id))
        })
        state.network.on('doubleClick', event => {
          if (!event.nodes || !event.nodes.length) state.network.fit({ animation: { duration: 350, easingFunction: 'easeInOutQuad' } })
        })
      } else {
        state.visNodes.update(state.nodes.map(node => ({ id: node.id, hidden: !visibleNodeIds.has(node.id) })))
        state.visEdges.update(state.edges.map(edge => {
          const id = `${edge.source}→${edge.target}`
          return { id, hidden: !visibleEdgeIds.has(id) }
        }))
        window.setTimeout(() => {
          if (visibleNodes.length === 1) {
            state.network?.focus(visibleNodes[0].id, { scale: 1, animation: false })
          } else {
            state.network?.fit({ animation: false })
          }
        }, 0)
      }
      if (state.selectedNodeId && visibleNodes.some(node => node.id === state.selectedNodeId)) state.network.selectNodes([state.selectedNodeId])
    }

    function addDetailRow(listNode, key, value) {
      const dt = document.createElement('dt')
      dt.textContent = key
      const dd = document.createElement('dd')
      dd.textContent = text(value)
      listNode.append(dt, dd)
    }

    function formatStatuses(value) {
      const rows = objectEntries(value).map(([key, item]) => `${key}: ${item}`)
      return rows.length ? rows.join('\n') : '—'
    }

    function showDetail(node) {
      if (!node) return
      state.selectedNodeId = node.id
      $('detail-hint').textContent = node.title ? String(node.title) : 'Selected node'
      const detailList = $('detail-list')
      detailList.replaceChildren()
      detailList.hidden = false
      addDetailRow(detailList, 'work_id', node.workId)
      addDetailRow(detailList, 'canonical_candidate_id', node.candidateId)
      addDetailRow(detailList, 'DOI', node.doi)
      addDetailRow(detailList, 'title', node.title)
      addDetailRow(detailList, 'year', node.year)
      addDetailRow(detailList, 'venue', node.venue)
      addDetailRow(detailList, 'lanes', node.lanes.join(', '))
      addDetailRow(detailList, 'fulltext_labels', node.labels.join(', '))
      addDetailRow(detailList, 'in_degree', node.inDegree)
      addDetailRow(detailList, 'out_degree', node.outDegree)
      addDetailRow(detailList, 'total_degree', node.totalDegree)
      addDetailRow(detailList, 'isolated', node.isolated)
      addDetailRow(detailList, 'provider_lookup_status', formatStatuses(node.lookupStatus))
      addDetailRow(detailList, 'provider_reference_status', formatStatuses(node.referenceStatus))
      const link = $('doi-link')
      if (node.doi && /^10\.\d{4,9}\/\S+$/i.test(String(node.doi))) {
        link.hidden = false
        link.href = `https://doi.org/${encodeURIComponent(String(node.doi))}`
        link.textContent = '開啟 DOI'
      } else {
        link.hidden = true
        link.removeAttribute('href')
      }
    }

    function addFilterOptions(containerId, values, key) {
      const container = $(containerId)
      container.replaceChildren()
      if (!values.length) {
        const empty = document.createElement('span')
        empty.className = 'empty-filter'
        empty.textContent = '沒有可用欄位'
        container.append(empty)
        return
      }
      values.forEach(value => {
        const label = document.createElement('label')
        label.className = 'check'
        const input = document.createElement('input')
        input.type = 'checkbox'
        input.value = value
        input.addEventListener('change', () => {
          state[key].has(value) ? state[key].delete(value) : state[key].add(value)
          renderNetwork()
        })
        const caption = document.createElement('span')
        caption.textContent = value
        label.append(input, caption)
        container.append(label)
      })
    }

    function populateFilters() {
      const lanes = [...new Set(state.nodes.flatMap(node => node.lanes))].sort()
      const labels = [...new Set(state.nodes.flatMap(node => node.labels))].sort()
      const providers = [...new Set(state.edges.flatMap(edge => edge.providers))].sort()
      addFilterOptions('lane-filters', lanes, 'lanes')
      addFilterOptions('label-filters', labels, 'labels')
      addFilterOptions('provider-filters', providers, 'providers')
    }

    function resetFilters() {
      state.search = ''
      state.lanes.clear(); state.labels.clear(); state.providers.clear()
      $('search').value = ''
      document.querySelectorAll('.checks input[type="checkbox"]').forEach(input => { input.checked = false })
      renderNetwork()
    }

    function load(payload) {
      const normalised = normaliseGraph(payload)
      state.graph = normalised.payload
      state.nodes = normalised.nodes
      state.edges = normalised.edges
      populateFilters()
      $('graph-kind').textContent = text(state.graph.summary?.kind ?? state.graph.kind ?? '0506-live-work-canonical-directed-provider-union')
      $('source-sheet').textContent = text(state.graph.summary?.source_spreadsheet_id ?? state.graph.source_spreadsheet_id)
      $('graph-schema').textContent = text(state.graph.schema_version)
      renderNetwork()
      setStatus(`已載入 ${state.nodes.length} nodes、${state.edges.length} directed edges；isolates 也已保留。`, 'ok')
    }

    $('search').addEventListener('input', event => { state.search = event.target.value; renderNetwork() })
    $('reset-button').addEventListener('click', resetFilters)
    $('fit-button').addEventListener('click', () => state.network?.fit({ animation: { duration: 350, easingFunction: 'easeInOutQuad' } }))

    fetch(GRAPH_URL, { cache: 'no-store' })
      .then(response => {
        if (!response.ok) throw new Error(`HTTP ${response.status} while loading ${GRAPH_URL}`)
        return response.json()
      })
      .then(load)
      .catch(error => {
        $('network').replaceChildren()
        const empty = document.createElement('div')
        empty.className = 'network-empty'
        empty.textContent = `尚未載入 graph.json：${error.message}`
        $('network').append(empty)
        setStatus(`Graph load failed：${error.message}`, 'error')
      })
  })()
  </script>
</body>
</html>
'''


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ViewerBuildError as exc:
        print(f"viewer_build_error={exc}")
        raise SystemExit(2)
