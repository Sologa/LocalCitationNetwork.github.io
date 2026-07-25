const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const induced = require('../induced-network.js')

const sici = '10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6'
const s2Fields = ['paperId', 'externalIds', 'title', 'year', 'authors', 'referenceCount', 'references.paperId']

function fakeDois (count) {
  return Array.from({ length: count }, (_, index) => `10.1234/item-${String(index + 1).padStart(4, '0')}`)
}

function completeS2ProviderRun () {
  return {
    provider: 'Semantic Scholar',
    scopeMode: 'input-induced',
    status: 'complete',
    requestCount: 1,
    chunks: [{
      chunkId: 's2-1', inputStart: 1, inputEnd: 1, inputPositions: [1], itemCount: 1, attemptCount: 1,
      status: 'succeeded', httpStatus: 200, retryAfterMs: null, nextEligibleAt: null, splitReason: null,
      finalRequestUrlLength: 120, resumedFromChunkIds: [], resolvedCount: 1, notFoundCount: 0, warningCodes: [],
      requestDescriptor: { host: 'api.semanticscholar.org', path: '/graph/v1/paper/batch', method: 'POST', fieldNames: s2Fields, itemCount: 1 }
    }],
    failedChunkIds: [],
    cancelledChunkIds: []
  }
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

test('fails provider aliases closed when one target identity is claimed by two DOI nodes', () => {
  const reconciled = induced.reconcileProviderRecords(['10.1000/a', '10.1000/b'], [
    { doi: '10.1000/a', providerId: 'W1', providerIdAliases: ['W2'] },
    { doi: '10.1000/b', providerId: 'W2' }
  ])
  assert.equal(reconciled.lookupByDoi['10.1000/a'], 'identity_collision')
  assert.equal(reconciled.lookupByDoi['10.1000/b'], 'identity_collision')
  assert.equal(reconciled.recordsByDoi['10.1000/a'], undefined)
  assert.equal(reconciled.recordsByDoi['10.1000/b'], undefined)
  assert.ok(reconciled.warnings.includes('provider_id_collision:W2'))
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

test('rejects numeric or blank S2 paperId references instead of coercing them into internal edges', () => {
  const graph = induced.buildInputInducedGraph(['10.1000/a', '10.1000/b'], [
    {
      doi: '10.1000/a',
      provider: 'Semantic Scholar',
      providerId: 'PA',
      referenceIdentityKind: 'provider-id',
      referenceFieldPresent: true,
      outboundReferences: [{ paperId: 123 }, { paperId: ' ' }],
      referenceCounts: { providerReported: 2 }
    },
    {
      doi: '10.1000/b',
      provider: 'Semantic Scholar',
      providerId: '123',
      referenceIdentityKind: 'provider-id',
      referenceFieldPresent: true,
      outboundReferences: [],
      referenceCounts: { providerReported: 0 }
    }
  ])
  assert.deepEqual(graph.edges, [])
  assert.equal(graph.nodes[0].referencesStatus, 'partial')
  assert.equal(graph.nodes[0].referenceCounts.usable, 0)
  assert.equal(graph.nodes[0].referenceCounts.nullOrUnusableDropped, 2)
})

test('classifies zero returned or uncounted references as partial unless the provider reports a true zero', () => {
  const graph = induced.buildInputInducedGraph(['10.1000/a', '10.1000/b', '10.1000/c', '10.1000/d'], [
    { doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 4 } },
    { doi: '10.1000/b', providerId: 'B', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 } },
    { doi: '10.1000/c', providerId: 'C', referenceFieldPresent: true, outboundReferences: [], referenceCounts: {} },
    { doi: '10.1000/d', providerId: 'D', referenceFieldPresent: true, outboundReferences: ['OUT'], referenceCounts: {} }
  ])
  assert.equal(graph.nodes[0].referencesStatus, 'partial')
  assert.equal(graph.nodes[1].referencesStatus, 'empty')
  assert.equal(graph.nodes[2].referencesStatus, 'partial')
  assert.equal(graph.nodes[3].referencesStatus, 'partial')
  assert.equal(graph.statusSummary.referencesPartial, 3)
  assert.equal(graph.statusSummary.referencesEmpty, 1)
})

test('bounded scheduler keeps retrying 429 beyond the general attempt cap until success', async () => {
  let calls = 0
  let clock = 0
  const success = await induced.runBoundedScheduler([{ chunkId: 'one', items: ['a'] }], async () => {
    calls++
    if (calls < 6) throw { status: 429, retryAfter: '1', retryable: false }
    return { httpStatus: 200, resolvedCount: 1 }
  }, {
    now: () => clock,
    random: () => 0,
    sleep: async ms => { clock += ms },
    maxAttempts: 2
  })
  assert.equal(calls, 6)
  assert.equal(clock, 5000)
  assert.equal(success.receipts[0].status, 'succeeded')
  assert.equal(success.receipts[0].attemptCount, 6)
  assert.equal(success.terminal, true)
})

test('bounded scheduler exhausts finite non-429 retries without recursion', async () => {
  const exhausted = await induced.runBoundedScheduler([{ chunkId: 'two', items: ['b'] }], async () => {
    throw { status: 503, retryAfter: '10' }
  }, { now: () => 0, random: () => 0, sleep: async () => {}, maxAttempts: 2 })
  assert.equal(exhausted.receipts[0].status, 'retry_exhausted')
  assert.equal(exhausted.receipts[0].retryAfterMs, 10000)
  assert.equal(exhausted.receipts[0].nextEligibleAt, '1970-01-01T00:00:10.000Z')
  assert.deepEqual(exhausted.failedChunkIds, ['two'])
})

test('scheduler marks a provider partial result as a partial run', async () => {
  const run = await induced.runBoundedScheduler([{ chunkId: 'partial', items: ['a'] }], async () => {
    return { httpStatus: 200, partial: true, resolvedCount: 0 }
  })
  assert.equal(run.receipts[0].status, 'partial')
  assert.equal(run.status, 'partial')
  assert.equal(induced.deriveProviderRunStatus([]), 'idle')
  assert.equal(induced.deriveProviderRunStatus([{ chunkId: 'pending', status: 'pending' }]), 'running')
  assert.equal(induced.deriveProviderRunStatus([{ chunkId: 'in-flight', status: 'in_flight' }]), 'running')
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
  assert.equal(induced.retryEligibilityDelay([{ nextEligibleAt: new Date(start + 5000).toISOString() }], start), 5000)
  assert.equal(induced.retryEligibilityDelay([{ nextEligibleAt: new Date(start - 1).toISOString() }], start), 0)
})

test('scheduler can delay the first request for a separately paced follow-up phase', async () => {
  let clock = 0
  const starts = []
  const result = await induced.runBoundedScheduler([
    { chunkId: 'follow-up', items: ['10.1000/a'], inputStart: 1, inputEnd: 1, inputPositions: [1] }
  ], async () => {
    starts.push(clock)
    return { httpStatus: 200, records: [], resolvedCount: 0, notFoundCount: 1 }
  }, {
    initialDelayMs: 1000,
    minIntervalMs: 1000,
    now: () => clock,
    sleep: async milliseconds => { clock += milliseconds }
  })
  assert.deepEqual(starts, [1000])
  assert.equal(result.status, 'complete')
  assert.equal(result.receipts[0].attemptCount, 1)
})

test('scheduler slices Retry-After values beyond the native timer limit', async () => {
  const sleeps = []
  let attempts = 0
  const result = await induced.runBoundedScheduler([{ chunkId: 'long-wait', items: ['a'] }], async () => {
    attempts++
    if (attempts === 1) throw { status: 429, retryAfter: '3000000' }
    return { httpStatus: 200, resolvedCount: 1 }
  }, {
    now: () => 0,
    random: () => 0,
    minIntervalMs: 0,
    sleep: async milliseconds => { sleeps.push(milliseconds) }
  })
  assert.deepEqual(sleeps, [2147483647, 852516353])
  assert.equal(result.status, 'complete')
  assert.equal(attempts, 2)
})

test('scheduler applies a pacing floor to Retry-After zero', async () => {
  const sleeps = []
  let attempts = 0
  const result = await induced.runBoundedScheduler([{ chunkId: 'zero-wait', items: ['a'] }], async () => {
    attempts++
    if (attempts === 1) throw { status: 429, retryAfter: '0' }
    return { httpStatus: 200, resolvedCount: 1 }
  }, {
    now: () => 0,
    random: () => 0,
    minIntervalMs: 0,
    sleep: async milliseconds => { sleeps.push(milliseconds) }
  })
  assert.deepEqual(sleeps, [1000])
  assert.equal(result.receipts[0].nextEligibleAt, '1970-01-01T00:00:01.000Z')
  assert.equal(result.status, 'complete')
})

test('aborting a long native timer slice clears the scheduled timer', async () => {
  const controller = new AbortController()
  let scheduled = null
  let cleared = null
  const pending = induced.runBoundedScheduler([{ chunkId: 'clear-long-wait', items: ['a'] }], async () => {
    throw { status: 429, retryAfter: '3000000' }
  }, {
    signal: controller.signal,
    now: () => 0,
    random: () => 0,
    setTimeout: (callback, milliseconds) => {
      scheduled = { callback, milliseconds, id: 'fixture-timer' }
      return scheduled.id
    },
    clearTimeout: timerId => { cleared = timerId }
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(scheduled.milliseconds, 2147483647)
  controller.abort()
  const result = await pending
  assert.equal(cleared, 'fixture-timer')
  assert.equal(result.status, 'cancelled')
  assert.equal(result.receipts[0].attemptCount, 1)
})

test('scheduler cancels promptly after 429 retries exceed the general attempt cap', async () => {
  const controller = new AbortController()
  let attempts = 0
  const pending = induced.runBoundedScheduler([{ chunkId: 'cancelled', items: ['a'] }], async () => {
    attempts++
    throw { status: 429 }
  }, {
    signal: controller.signal,
    now: () => 0,
    random: () => 0,
    maxAttempts: 2,
    sleep: async () => {
      if (attempts === 6) controller.abort()
    }
  })
  const result = await pending
  assert.equal(attempts, 6)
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
    API: 'Semantic Scholar',
    source: { id: null, references: ['10.1000/a'], citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: completeS2ProviderRun()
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
    API: 'Semantic Scholar',
    source: { id: null, references: ['10.1000/a'], citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: completeS2ProviderRun()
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
    API: 'Semantic Scholar',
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
        requestDescriptor: { host: 'api.semanticscholar.org', path: '/graph/v1/paper/batch', method: 'POST', fieldNames: s2Fields, itemCount: 1 }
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

  const invalidEligibility = structuredClone(graph)
  invalidEligibility.providerRun.chunks[0].nextEligibleAt = 'not-a-date'
  assert.throws(() => induced.migrateGraph(invalidEligibility), /nextEligibleAt must be a canonical ISO timestamp or null/)
  assert.equal(induced.retryEligibilityDelay([{ nextEligibleAt: 'not-a-date' }]), Infinity)

  const invalidRetryAfter = structuredClone(graph)
  invalidRetryAfter.providerRun.chunks[0].retryAfterMs = -1
  assert.throws(() => induced.migrateGraph(invalidRetryAfter), /retryAfterMs must be a non-negative integer or null/)

  const invalidUrlLength = structuredClone(graph)
  invalidUrlLength.providerRun.chunks[0].finalRequestUrlLength = 'not-an-integer'
  assert.throws(() => induced.migrateGraph(invalidUrlLength), /finalRequestUrlLength must be a non-negative integer or null/)

  const invalidResolvedCount = structuredClone(graph)
  invalidResolvedCount.providerRun.chunks[0].resolvedCount = -1
  assert.throws(() => induced.migrateGraph(invalidResolvedCount), /resolvedCount must be a non-negative integer/)

  const invalidNotFoundCount = structuredClone(graph)
  invalidNotFoundCount.providerRun.chunks[0].notFoundCount = 'not-an-integer'
  assert.throws(() => induced.migrateGraph(invalidNotFoundCount), /notFoundCount must be a non-negative integer/)

  const invalidWarningCodes = structuredClone(graph)
  invalidWarningCodes.providerRun.chunks[0].warningCodes = 'not-an-array'
  assert.throws(() => induced.migrateGraph(invalidWarningCodes), /warningCodes must be an array of non-empty strings/)

  const invalidProviderFields = structuredClone(graph)
  invalidProviderFields.providerRun.chunks[0].requestDescriptor.fieldNames = ['paperId']
  assert.throws(() => induced.migrateGraph(invalidProviderFields), /fieldNames must exactly match provider fields/)

  const oversizedOpenAlexUrl = structuredClone(graph)
  oversizedOpenAlexUrl.API = 'OpenAlex'
  oversizedOpenAlexUrl.providerRun.provider = 'OpenAlex'
  oversizedOpenAlexUrl.providerRun.chunkSize = 100
  oversizedOpenAlexUrl.providerRun.chunks[0].finalRequestUrlLength = 7501
  Object.assign(oversizedOpenAlexUrl.providerRun.chunks[0].requestDescriptor, {
    host: 'api.openalex.org',
    path: '/works',
    method: 'GET',
    fieldNames: ['id', 'doi', 'title', 'publication_year', 'authorships', 'primary_location', 'type', 'publication_date', 'referenced_works', 'referenced_works_count']
  })
  assert.throws(() => induced.migrateGraph(oversizedOpenAlexUrl), /attempted OpenAlex chunk receipt exceeds the URL length limit/)

  const oversizedFailedOpenAlexUrl = structuredClone(oversizedOpenAlexUrl)
  oversizedFailedOpenAlexUrl.providerRun.status = 'failed'
  oversizedFailedOpenAlexUrl.providerRun.failedChunkIds = ['s2-1']
  Object.assign(oversizedFailedOpenAlexUrl.providerRun.chunks[0], {
    status: 'failed_terminal',
    httpStatus: 414,
    resolvedCount: 0,
    notFoundCount: 0
  })
  assert.throws(() => induced.migrateGraph(oversizedFailedOpenAlexUrl), /attempted OpenAlex chunk receipt exceeds the URL length limit/)

  const inconsistentStatus = structuredClone(graph)
  inconsistentStatus.providerRun.chunks[0].status = 'partial'
  assert.throws(() => induced.migrateGraph(inconsistentStatus), /providerRun status must match active chunk receipts/)

  const non2xxSuccess = structuredClone(graph)
  non2xxSuccess.providerRun.chunks[0].httpStatus = 429
  assert.throws(() => induced.migrateGraph(non2xxSuccess), /succeeded or partial chunk receipts require HTTP 2xx/)

  const zeroAttemptSuccess = structuredClone(graph)
  zeroAttemptSuccess.providerRun.chunks[0].attemptCount = 0
  zeroAttemptSuccess.providerRun.requestCount = 0
  assert.throws(() => induced.migrateGraph(zeroAttemptSuccess), /succeeded or partial chunk receipts require at least one attempt/)

  for (const staleStatus of ['idle', 'running']) {
    const staleRun = structuredClone(graph)
    staleRun.providerRun.status = staleStatus
    assert.throws(() => induced.migrateGraph(staleRun), /providerRun status must match active chunk receipts/)
  }

  const emptyRunning = structuredClone(graph)
  emptyRunning.providerRun.status = 'running'
  emptyRunning.providerRun.requestCount = 0
  emptyRunning.providerRun.chunks = []
  assert.throws(() => induced.migrateGraph(emptyRunning), /providerRun status must match active chunk receipts/)

  const emptyIdle = structuredClone(emptyRunning)
  emptyIdle.providerRun.status = 'idle'
  assert.doesNotThrow(() => induced.migrateGraph(emptyIdle))

  for (const terminalStatus of ['identity_collision', 'retry_exhausted']) {
    const terminalBuilt = induced.buildInputInducedGraph(['10.1000/a'], [{
      doi: '10.1000/a',
      terminalStatus,
      lookupFailureReason: 'fixture_terminal_state'
    }])
    const falseComplete = structuredClone(graph)
    falseComplete.seedArticles = terminalBuilt.nodes
    falseComplete.edges = terminalBuilt.edges
    falseComplete.statusSummary = terminalBuilt.statusSummary
    assert.throws(() => induced.migrateGraph(falseComplete), /complete providerRun requires zero terminal lookup failures or collisions/)
  }
  const blockedBuilt = induced.buildInputInducedGraph(['10.1000/a'], [], { blockedAuthorizationReason: 'fixture_blocked' })
  const falseCompleteBlocked = structuredClone(graph)
  falseCompleteBlocked.seedArticles = blockedBuilt.nodes
  falseCompleteBlocked.edges = blockedBuilt.edges
  falseCompleteBlocked.statusSummary = blockedBuilt.statusSummary
  assert.throws(() => induced.migrateGraph(falseCompleteBlocked), /complete providerRun requires zero terminal lookup failures or collisions/)

  const mismatchedProvider = structuredClone(graph)
  mismatchedProvider.API = 'OpenAlex'
  assert.throws(() => induced.migrateGraph(mismatchedProvider), /graph API must match providerRun provider/)

  const mismatchedEndpoint = structuredClone(graph)
  mismatchedEndpoint.providerRun.chunks[0].requestDescriptor.host = 'api.openalex.org'
  assert.throws(() => induced.migrateGraph(mismatchedEndpoint), /requestDescriptor endpoint must match provider/)

  const resumed = structuredClone(graph)
  const succeededReceipt = structuredClone(resumed.providerRun.chunks[0])
  resumed.providerRun.chunks[0].status = 'retry_exhausted'
  resumed.providerRun.chunks[0].httpStatus = 503
  succeededReceipt.chunkId = 's2-1-retry-1'
  succeededReceipt.resumedFromChunkIds = ['s2-1']
  resumed.providerRun.chunks.push(succeededReceipt)
  resumed.providerRun.requestCount = 2
  resumed.providerRun.failedChunkIds = []
  const resumedRoundtrip = induced.migrateGraph(resumed)
  assert.deepEqual(induced.activeChunkIdsForStatuses(resumedRoundtrip.providerRun.chunks, new Set(['retry_exhausted'])), [])

  const coverageBuilt = induced.buildInputInducedGraph(['10.1000/a', '10.1000/b'], [
    { doi: '10.1000/a', providerId: 'A', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 } },
    { doi: '10.1000/b', providerId: 'B', referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 } }
  ])
  const partialCoverage = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    API: 'Semantic Scholar',
    source: { id: null, references: ['10.1000/a', '10.1000/b'], citations: [] },
    inputLedger: coverageBuilt.inputLedger,
    seedArticles: coverageBuilt.nodes,
    citedArticles: [],
    citingArticles: [],
    edges: coverageBuilt.edges,
    statusSummary: coverageBuilt.statusSummary,
    providerRun: completeS2ProviderRun()
  }
  assert.throws(() => induced.migrateGraph(partialCoverage), /active chunk receipts must cover every input position exactly once/)
})
