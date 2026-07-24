const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const induced = require('../induced-network.js')

const sici = '10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6'

function fakeDois (count) {
  return Array.from({ length: count }, (_, index) => `10.1234/item-${String(index + 1).padStart(4, '0')}`)
}

test('normalizes DOI storage values without escaping the legacy SICI DOI', () => {
  assert.equal(induced.normalizeDoi(' DOI:10.1000/ABC '), '10.1000/abc')
  assert.equal(induced.normalizeDoi('https://doi.org/10.1000/ABC'), '10.1000/abc')
  assert.equal(induced.normalizeDoi('http://doi.org/10.1000/ABC'), '10.1000/abc')
  assert.equal(induced.normalizeDoi('https://dx.doi.org/10.1000/ABC'), '10.1000/abc')
  assert.equal(induced.normalizeDoi(''), null)
  assert.equal(induced.normalizeDoi(sici.toUpperCase()), sici)
  assert.equal(induced.isValidDoi(sici), true)
})

test('selects the feature-flag default without mutating saved graph scope', () => {
  assert.equal(induced.defaultScopeMode(true), 'input-induced')
  assert.equal(induced.defaultScopeMode(false), 'legacy-expanded')
  const legacy = induced.migrateGraph({ source: {}, seedArticles: [] })
  assert.equal(legacy.scopeMode, 'legacy-expanded')
})

test('legacy example graphs retain their data while migrating to the explicit legacy scope', () => {
  const examples = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'examples.json'), 'utf8'))
  const migrated = examples.map(induced.migrateGraph)
  assert.equal(migrated.length, examples.length)
  assert.ok(migrated.every(graph => graph.scopeMode === 'legacy-expanded' && graph.schemaVersion === 1))
  assert.deepEqual(migrated.map(graph => graph.seedArticles?.length), examples.map(graph => graph.seedArticles?.length))
  assert.deepEqual(migrated.map(graph => graph.source?.id), examples.map(graph => graph.source?.id))
})

test('loads the frozen canonical DOI input without truncation or source-order loss', () => {
  const inputDirectory = path.join(__dirname, '..', 'data', 'induced-citation-network', 'input')
  const receipt = JSON.parse(fs.readFileSync(path.join(inputDirectory, 'source_receipt.json'), 'utf8'))
  const doiSet = JSON.parse(fs.readFileSync(path.join(inputDirectory, 'doi_set.json'), 'utf8'))
  const rows = fs.readFileSync(path.join(inputDirectory, 'doi_rows.csv'), 'utf8').trim().split('\n')
  assert.equal(receipt.counts.source_rows, 842)
  assert.equal(receipt.counts.included_in_doi_set, 804)
  assert.equal(receipt.counts.excluded_missing, 38)
  assert.equal(doiSet.length, 804)
  assert.equal(rows.length - 1, 842)
  const model = induced.buildInputLedger(doiSet.map(item => ({ rawDoi: item.doi, sourceRow: item.source_row_number, workId: item.work_id })))
  assert.equal(model.nodes.length, 804)
  assert.equal(model.nodes[0].inputOrder, 1)
  assert.equal(model.nodes.at(-1).doi, sici)
  assert.deepEqual(model.nodes.at(-1).sourceRows, [808])
})

test('parses a DOI-only file by nonblank line without dropping SICI characters or duplicate positions', () => {
  const doiSetPath = path.join(__dirname, '..', 'data', 'induced-citation-network', 'input', 'doi_set.txt')
  const expected = fs.readFileSync(doiSetPath, 'utf8').trim().split(/\r?\n/)
  assert.deepEqual(induced.extractDoiOccurrences(fs.readFileSync(doiSetPath, 'utf8')), expected)
  assert.equal(induced.extractDoiOccurrences(fs.readFileSync(doiSetPath, 'utf8')).at(-1), sici)
  assert.deepEqual(induced.extractDoiOccurrences('10.1000/a\n10.1000/a\n' + sici), ['10.1000/a', '10.1000/a', sici])
})

test('fallback DOI scanning strips BibTeX/RIS wrappers but retains SICI angle brackets and URL prefixes', () => {
  const bibliographyText = [
    '@article{example,',
    '  doi = {10.1000/bibtex},',
    '}',
    'DO  - 10.1000/ris',
    'URL: http://doi.org/10.1000/http',
    'URL: https://dx.doi.org/10.1000/dx',
    'See (10.1000/parenthetical).',
    'DO  - ' + sici
  ].join('\n')
  assert.deepEqual(induced.extractDoiOccurrences(bibliographyText), ['10.1000/bibtex', '10.1000/ris', '10.1000/http', '10.1000/dx', '10.1000/parenthetical', sici])
})

test('input ledger preserves 1-based order, duplicates, source rows, and exclusions', () => {
  const model = induced.buildInputLedger([
    { rawDoi: ' DOI:10.1000/A ', sourceRow: 5, workId: 'WK1' },
    { rawDoi: '10.1000/a', sourceRow: 6, workId: 'WK2' },
    { rawDoi: '', sourceRow: 7, workId: 'WK3' },
    { rawDoi: sici, sourceRow: 808, workId: 'WK4' }
  ])
  assert.equal(model.inputLedger.length, 4)
  assert.equal(model.nodes.length, 2)
  assert.deepEqual(model.nodes[0].inputPositions, [1, 2])
  assert.deepEqual(model.nodes[0].sourceRows, [5, 6])
  assert.equal(model.inputLedger[1].duplicateOfPosition, 1)
  assert.equal(model.inputLedger[2].syntaxStatus, 'missing')
  assert.equal(model.inputLedger[2].include, false)
  assert.equal(model.inputLedger[3].syntaxStatus, 'review_legacy_sici')
  assert.equal(model.inputLedger[3].canonicalNodeId, 'doi:' + sici)
})

test('chunks S2 and OpenAlex boundaries deterministically', () => {
  assert.deepEqual(induced.chunkByLimit(fakeDois(804), 500).map(chunk => chunk.length), [500, 304])
  assert.deepEqual(induced.chunkByLimit(fakeDois(804), 100).map(chunk => chunk.length), [100, 100, 100, 100, 100, 100, 100, 100, 4])
  assert.deepEqual(induced.chunkByLimit([], 100), [])
})

test('splits OpenAlex URL batches after final encoding and blocks a too-long singleton', () => {
  const long = '10.1234/' + 'x'.repeat(400)
  const chunks = induced.splitByEncodedUrlLength(['10.1234/a', long, '10.1234/b'], items => {
    const url = new URL('https://api.openalex.org/works')
    url.searchParams.set('filter', 'doi:' + items.join('|'))
    url.searchParams.set('select', 'id,doi,referenced_works')
    return url.href
  }, 180)
  assert.deepEqual(chunks.flatMap(chunk => chunk.items), ['10.1234/a', long, '10.1234/b'])
  assert.ok(chunks.every(chunk => chunk.blocked || chunk.finalRequestUrlLength <= 180))
  assert.equal(chunks.find(chunk => chunk.items[0] === long).blocked, true)
})

test('normalizes provider authors into one complete compatibility shape', () => {
  assert.deepEqual(induced.normalizeAuthor({ authorId: 'a1', name: 'Smith, Jane' }, 'Semantic Scholar'), {
    id: 'a1', FN: 'Jane', LN: 'Smith', orcid: null, url: null, affil: null
  })
  assert.deepEqual(induced.normalizeAuthor({ author: { id: 'https://openalex.org/A2', display_name: 'John Doe', orcid: 'https://orcid.org/0000-0002' }, institutions: [{ display_name: 'U', country_code: 'TW' }] }, 'OpenAlex'), {
    id: 'A2', FN: 'John', LN: 'Doe', orcid: '0000-0002', url: null, affil: 'U (TW)'
  })
  assert.deepEqual(induced.normalizeAuthor({ name: 'Solo' }, 'Crossref'), {
    id: null, FN: '', LN: 'Solo', orcid: null, url: null, affil: null
  })
})

test('reconciles shuffled records by DOI, preserves unresolved nodes, and fails provider collisions closed', () => {
  const model = induced.buildInputLedger(['10.1000/a', '10.1000/b', '10.1000/c'])
  const reconciled = induced.reconcileProviderRecords(model, [
    { doi: 'https://doi.org/10.1000/b', providerId: 'B' },
    { doi: '10.1000/a', providerId: 'A' },
    { doi: '10.1000/c', providerId: 'A' },
    { doi: '10.1000/external', providerId: 'X' }
  ])
  assert.equal(reconciled.lookupByDoi['10.1000/b'], 'resolved')
  assert.equal(reconciled.lookupByDoi['10.1000/a'], 'identity_collision')
  assert.equal(reconciled.lookupByDoi['10.1000/c'], 'identity_collision')
  assert.equal(reconciled.recordsByDoi['10.1000/a'], undefined)
})

test('induces only internal outbound edges, drops self/duplicate/external values, and preserves zero-degree nodes', () => {
  const model = induced.buildInputLedger(['10.1000/a', '10.1000/b', '10.1000/c'])
  const graph = induced.buildInputInducedGraph(model, [
    {
      doi: '10.1000/b', providerId: 'PB', provider: 'Semantic Scholar', title: 'B', authors: [], year: 2020,
      referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
    },
    {
      doi: '10.1000/a', providerId: 'PA', provider: 'Semantic Scholar', title: 'A', authors: [{ authorId: 'one', name: 'A, Author' }], year: null,
      referenceFieldPresent: true, outboundReferences: ['PB', 'PB', 'PA', null, 'OUT'], referenceCounts: { providerReported: 5 }
    }
  ])
  assert.equal(graph.nodes.length, 3)
  assert.deepEqual(graph.edges, [{ source: 'doi:10.1000/a', target: 'doi:10.1000/b' }])
  const a = graph.nodes[0]
  const c = graph.nodes[2]
  assert.equal(a.referencesStatus, 'partial')
  assert.equal(a.referenceCounts.internal, 1)
  assert.equal(a.referenceCounts.duplicateDropped, 1)
  assert.equal(a.referenceCounts.selfLoopDropped, 1)
  assert.equal(a.referenceCounts.externalDropped, 1)
  assert.equal(a.referenceCounts.nullOrUnusableDropped, 1)
  assert.equal(a.numberInSourceReferences, 1)
  assert.equal(a.year, null)
  assert.equal(c.lookupStatus, 'not_found')
  assert.equal(c.referencesStatus, 'unavailable')
  assert.equal(c.referencesCount, null)
})

test('distinguishes explicit empty and missing reference fields without coercing unknown to zero', () => {
  const graph = induced.buildInputInducedGraph(['10.1000/a', '10.1000/b'], [
    { doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 } },
    { doi: '10.1000/b', providerId: 'B', referenceFieldPresent: false, referenceCounts: {} }
  ])
  assert.equal(graph.nodes[0].referencesStatus, 'empty')
  assert.equal(graph.nodes[0].referencesCount, 0)
  assert.equal(graph.nodes[1].referencesStatus, 'missing')
  assert.equal(graph.nodes[1].referencesCount, null)
})

test('bounded scheduler retries 429 then succeeds and exhausts finite retries without recursion', async () => {
  let calls = 0
  let clock = 0
  const success = await induced.runBoundedScheduler([{ chunkId: 'one', items: ['a'] }], async () => {
    calls++
    if (calls < 3) throw { status: 429, retryAfter: '1' }
    return { httpStatus: 200, resolvedCount: 1 }
  }, {
    now: () => clock,
    random: () => 0,
    sleep: async ms => { clock += ms },
    maxAttempts: 5
  })
  assert.equal(calls, 3)
  assert.equal(success.receipts[0].status, 'succeeded')
  assert.equal(success.receipts[0].attemptCount, 3)
  assert.equal(success.terminal, true)

  const exhausted = await induced.runBoundedScheduler([{ chunkId: 'two', items: ['b'] }], async () => {
    throw { status: 429 }
  }, { now: () => 0, random: () => 0, sleep: async () => {}, maxAttempts: 2 })
  assert.equal(exhausted.receipts[0].status, 'retry_exhausted')
  assert.deepEqual(exhausted.failedChunkIds, ['two'])
})

test('scheduler honors retry-after HTTP dates and Crossref-style start pacing', async () => {
  const start = Date.UTC(2026, 0, 1, 0, 0, 0)
  const retry = induced.computeRetryDelay(1, {
    now: start,
    retryAfter: new Date(start + 5000).toUTCString(),
    random: () => 0
  })
  assert.equal(retry.retryAfterMs, 5000)
  assert.equal(retry.delayMs, 5000)

  let clock = 0
  const starts = []
  await induced.runBoundedScheduler([{ items: ['a'] }, { items: ['b'] }], async () => {
    starts.push(clock)
    return { httpStatus: 200 }
  }, {
    now: () => clock,
    sleep: async milliseconds => { clock += milliseconds },
    minIntervalMs: 1000
  })
  assert.deepEqual(starts, [0, 1000])
})

test('scheduler cancels promptly during retry backoff without a recursive retry', async () => {
  const controller = new AbortController()
  let attempts = 0
  const pending = induced.runBoundedScheduler([{ chunkId: 'cancelled', items: ['a'] }], async () => {
    attempts++
    throw { status: 429 }
  }, {
    signal: controller.signal,
    now: () => 0,
    random: () => 0,
    sleep: () => new Promise(() => {})
  })
  await new Promise(resolve => setImmediate(resolve))
  controller.abort()
  const result = await pending
  assert.equal(attempts, 1)
  assert.equal(result.status, 'cancelled')
  assert.equal(result.receipts[0].status, 'cancelled')
  assert.equal(result.results.length, 1)
  assert.deepEqual(result.cancelledChunkIds, ['cancelled'])
})

test('scheduler records every unstarted cancelled chunk for later resume', async () => {
  const controller = new AbortController()
  const result = await induced.runBoundedScheduler([
    { chunkId: 'first', items: ['a'] },
    { chunkId: 'second', items: ['b'] }
  ], async () => {
    controller.abort()
    return { httpStatus: 200, resolvedCount: 1 }
  }, { signal: controller.signal })
  assert.deepEqual(result.receipts.map(receipt => receipt.status), ['succeeded', 'cancelled'])
  assert.equal(result.results.length, 2)
  assert.equal(result.results[1].error.code, 'cancelled')
  assert.deepEqual(result.cancelledChunkIds, ['second'])
})

test('blocked authorization creates no chunks and leaves a synthetic 804-node universe terminal', () => {
  const graph = induced.buildInputInducedGraph(fakeDois(804), [], { blockedAuthorizationReason: 'crossref_mailto_missing' })
  assert.equal(graph.nodes.length, 804)
  assert.equal(graph.edges.length, 0)
  assert.equal(graph.statusSummary.authorizationBlocked, 804)
  assert.equal(graph.statusSummary.referencesUnavailable, 804)
  assert.ok(graph.nodes.every(node => node.lookupStatus === 'blocked_authorization' && node.referencesStatus === 'unavailable'))
})

test('migrates schema-less graphs to legacy and validates lossless induced schema v2 state', () => {
  const built = induced.buildInputInducedGraph(['10.1000/a'], [{
    doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
  }])
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    source: { id: null, references: ['10.1000/a'], citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: {
      provider: 'Semantic Scholar',
      scopeMode: 'input-induced',
      status: 'complete',
      requestCount: 0,
      chunks: [],
      failedChunkIds: [],
      cancelledChunkIds: []
    }
  }
  const migrated = induced.migrateGraph(graph)
  assert.equal(migrated.scopeMode, 'input-induced')
  assert.equal(migrated.seedArticles[0].id, 'doi:10.1000/a')
  assert.equal(induced.validateInputInducedGraph(migrated).valid, true)
  assert.equal(induced.migrateGraph({ source: {}, seedArticles: [] }).scopeMode, 'legacy-expanded')
  assert.throws(() => induced.migrateGraph({ scopeMode: 'bad' }), /Invalid scopeMode/)
})

test('rejects imported v2 graphs that escape the ledger universe or carry expansion arrays', () => {
  const built = induced.buildInputInducedGraph(['10.1000/a'], [{
    doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
  }])
  const base = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    source: { id: null, references: ['10.1000/a'], citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: {
      provider: 'Semantic Scholar', scopeMode: 'input-induced', status: 'complete', requestCount: 0, chunks: [], failedChunkIds: [], cancelledChunkIds: []
    }
  }
  const escaped = structuredClone(base)
  escaped.seedArticles[0].doi = '10.1000/external'
  escaped.seedArticles[0].id = 'doi:10.1000/external'
  assert.throws(() => induced.migrateGraph(escaped), /ordered ledger node identities/)

  const expanded = structuredClone(base)
  expanded.citedArticles = [{ id: 'outside' }]
  assert.throws(() => induced.migrateGraph(expanded), /citedArticles must be an empty array/)
})

test('validates terminal receipts and sanitizes leaked receipt identity fields before a JSON-style reload', () => {
  const built = induced.buildInputInducedGraph(['10.1000/a'], [{
    doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
  }])
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    source: { id: null, references: ['10.1000/a'], citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: {
      provider: 'Semantic Scholar', scopeMode: 'input-induced', status: 'complete', requestCount: 1,
      chunks: [{
        chunkId: 's2-1', inputStart: 1, inputEnd: 1, inputPositions: [1], itemCount: 1, attemptCount: 1,
        status: 'succeeded', httpStatus: 200, retryAfterMs: null, nextEligibleAt: null, splitReason: null,
        finalRequestUrlLength: 120, resumedFromChunkIds: [], resolvedCount: 1, notFoundCount: 0, warningCodes: [],
        requestDescriptor: { host: 'api.semanticscholar.org', path: '/graph/v1/paper/batch', method: 'POST', fieldNames: ['paperId'], itemCount: 1 }
      }],
      failedChunkIds: [],
      cancelledChunkIds: []
    }
  }
  const localStorageLike = { currentGraphs: JSON.stringify(graph) }
  const restored = induced.migrateGraph(JSON.parse(localStorageLike.currentGraphs))
  assert.deepEqual(restored.source.references, ['10.1000/a'])
  assert.deepEqual(restored.providerRun.chunks[0].inputPositions, [1])

  const leaked = structuredClone(graph)
  leaked.crossrefMailto = 'test@example.org'
  leaked.providerRun.chunks[0].requestDescriptor.mailto = 'test@example.org'
  assert.equal(induced.validateInputInducedGraph(leaked).valid, false)
  const sanitized = induced.migrateGraph(leaked)
  assert.equal(JSON.stringify(sanitized).includes('test@example.org'), false)
  assert.equal(Object.hasOwn(sanitized.providerRun.chunks[0].requestDescriptor, 'mailto'), false)

  const inFlight = structuredClone(graph)
  inFlight.providerRun.chunks[0].status = 'in_flight'
  assert.throws(() => induced.migrateGraph(inFlight), /terminal providerRun cannot contain pending or in-flight chunks/)

  const outOfUniverse = structuredClone(graph)
  outOfUniverse.providerRun.chunks[0].inputPositions = [2]
  outOfUniverse.providerRun.chunks[0].inputStart = 2
  outOfUniverse.providerRun.chunks[0].inputEnd = 2
  assert.throws(() => induced.migrateGraph(outOfUniverse), /inputPositions must be ordered, unique, and within the input universe/)

  const mismatchedFailures = structuredClone(graph)
  mismatchedFailures.providerRun.chunks[0].status = 'retry_exhausted'
  assert.throws(() => induced.migrateGraph(mismatchedFailures), /failedChunkIds must match active failed terminal receipts/)

  const selfResumed = structuredClone(graph)
  selfResumed.providerRun.chunks[0].status = 'retry_exhausted'
  selfResumed.providerRun.chunks[0].resumedFromChunkIds = ['s2-1']
  assert.throws(() => induced.migrateGraph(selfResumed), /resumedFromChunkIds must reference unique earlier receipts/)

  const futureResumed = structuredClone(graph)
  futureResumed.providerRun.requestCount = 2
  futureResumed.providerRun.chunks.push(Object.assign({}, futureResumed.providerRun.chunks[0], {
    chunkId: 's2-2',
    attemptCount: 1,
    resumedFromChunkIds: []
  }))
  futureResumed.providerRun.chunks[0].resumedFromChunkIds = ['s2-2']
  assert.throws(() => induced.migrateGraph(futureResumed), /resumedFromChunkIds must reference unique earlier receipts/)
})
