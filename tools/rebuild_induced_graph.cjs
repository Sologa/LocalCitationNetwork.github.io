#!/usr/bin/env node
/* Build a deterministic, network-free project-semantic graph from replay input. */
'use strict'

const fs = require('node:fs')
const path = require('node:path')
const InducedNetwork = require(path.resolve(__dirname, '..', 'induced-network.js'))

function arg (name) {
  const index = process.argv.indexOf(name)
  if (index < 0 || !process.argv[index + 1]) throw new Error('Missing ' + name)
  return process.argv[index + 1]
}

const inputPath = arg('--input')
const outputPath = arg('--output')
const input = JSON.parse(fs.readFileSync(inputPath, 'utf8'))
const graph = InducedNetwork.buildInputInducedGraph(input.input_dois, input.provider_records)
const output = {
  schema_version: 1,
  scope_mode: 'input-induced',
  input_ledger: graph.inputLedger,
  nodes: graph.nodes,
  edges: graph.edges,
  status_summary: graph.statusSummary,
  reconciliation_warnings: graph.reconciliationWarnings
}
fs.mkdirSync(path.dirname(outputPath), { recursive: true })
fs.writeFileSync(outputPath, JSON.stringify(output, null, 2) + '\n', 'utf8')
