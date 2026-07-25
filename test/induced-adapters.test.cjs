const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const nodeVm = require('node:vm')
const test = require('node:test')
const InducedNetwork = require('../induced-network.js')

function loadAdapterSurface (options = {}) {
  function Vue (options) { return options }
  Vue.use = () => {}
  Vue.config = {}
  const browserWindow = { location: { origin: 'https://example.test', pathname: '/index.html', search: '', hash: '', href: 'https://example.test/index.html' } }
  const localStorage = Object.assign({ removeItem: function (key) { delete this[key] } }, options.localStorage || {})
  const sandbox = {
    URL,
    URLSearchParams,
    InducedNetwork,
    Vue,
    Buefy: {},
    fetch: options.fetchImpl || (async () => { throw new Error('Unexpected live fetch') }),
    localStorage,
    Blob: function () {},
    vis: {},
    document: { getElementById: () => null, createElement: () => ({}) },
    window: browserWindow,
    console: options.consoleImpl || console,
    setTimeout: options.setTimeoutImpl || setTimeout,
    clearTimeout: options.clearTimeoutImpl || clearTimeout,
    AbortController,
    globalThis: null
  }
  sandbox.globalThis = sandbox
  const context = nodeVm.createContext(sandbox)
  let indexSource = fs.readFileSync(path.join(__dirname, '..', 'index.js'), 'utf8')
  if (options.enableInputInduced === false) indexSource = indexSource.replace('const ENABLE_INPUT_INDUCED = true', 'const ENABLE_INPUT_INDUCED = false')
  nodeVm.runInContext(indexSource, context, { filename: 'index.js' })
  return {
    getAdapter: nodeVm.runInContext('getInputInducedAdapter', context),
    runAdapter: nodeVm.runInContext('runInputInducedAdapter', context),
    linkToShareAppendix: nodeVm.runInContext('vm.computed.linkToShareAppendix', context),
    vueErrorHandler: nodeVm.runInContext('Vue.config.errorHandler', context),
    applyInputInducedBuild: nodeVm.runInContext('vm.methods.applyInputInducedBuild', context),
    createInputInducedNetwork: nodeVm.runInContext('vm.methods.createInputInducedNetwork', context),
    retryFailedInputInducedChunks: nodeVm.runInContext('vm.methods.retryFailedInputInducedChunks', context),
    cancelInputInducedRun: nodeVm.runInContext('vm.methods.cancelInputInducedRun', context),
    hasActiveInputInducedRequest: nodeVm.runInContext('vm.computed.hasActiveInputInducedRequest', context),
    hasRetryableInputInducedChunks: nodeVm.runInContext('vm.computed.hasRetryableInputInducedChunks', context),
    inputFileDois: nodeVm.runInContext('inputFileDois', context),
    inputInducedPreflightReason: nodeVm.runInContext('vm.methods.inputInducedPreflightReason', context),
    saveState: nodeVm.runInContext('vm.methods.saveState', context),
    mounted: nodeVm.runInContext('vm.mounted', context),
    localStorage
  }
}

function jsonResponse (body, status = 200, retryAfter = null) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: name => name === 'Retry-After' ? retryAfter : null },
    json: async () => body
  }
}

function nodes (count) {
  return InducedNetwork.buildInputLedger(Array.from({ length: count }, (_, index) => `10.1234/item-${index + 1}`)).nodes
}

function openAlexWork (id, doi, title = id) {
  return {
    id: 'https://openalex.org/' + id,
    doi: 'https://doi.org/' + doi,
    title,
    publication_year: 2020,
    authorships: [],
    primary_location: null,
    type: 'article',
    publication_date: '2020-01-01',
    referenced_works: [],
    referenced_works_count: 0
  }
}

test('S2 induced adapter plans 500 + 304 chunks and has a receipt without an API key', async () => {
  const { getAdapter } = loadAdapterSurface()
  const calls = []
  const controller = new AbortController()
  const adapter = getAdapter('Semantic Scholar', {
    semanticScholarAPIKey: 'fixture-s2-key',
    signal: controller.signal,
    fetchImpl: async (url, init) => {
      calls.push({ url, init })
      return jsonResponse(JSON.parse(init.body).ids.map(() => null))
    }
  })
  const chunks = adapter.buildChunks(nodes(804))
  assert.deepEqual(chunks.map(chunk => chunk.items.length), [500, 304])
  assert.equal(adapter.minIntervalMs, 1000)
  assert.equal(JSON.stringify(chunks).includes('fixture-s2-key'), false)
  await adapter.execute(chunks[0])
  assert.equal(calls.length, 1)
  assert.equal(calls[0].init.method, 'POST')
  assert.equal(JSON.parse(calls[0].init.body).ids.length, 500)
  assert.equal(calls[0].init.signal, controller.signal)
})

test('OpenAlex induced adapter uses encoded DOI OR batches, runtime-only auth, and never a cites expansion', async () => {
  const { getAdapter } = loadAdapterSurface()
  const calls = []
  const controller = new AbortController()
  const adapter = getAdapter('OpenAlex', { openAlexAPIKey: 'fixture-oa-key', signal: controller.signal, fetchImpl: async (url, init) => {
    calls.push({ url, init })
    return jsonResponse({ results: [] })
  } })
  const legacySici = '10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6'
  const model = InducedNetwork.buildInputLedger(['10.1000/a', legacySici].concat(Array.from({ length: 99 }, (_, index) => `10.1234/x${index}`)))
  const chunks = adapter.buildChunks(model.nodes)
  assert.equal(chunks.length, 2)
  assert.equal(adapter.minIntervalMs, 1000)
  assert.ok(chunks.every(chunk => chunk.items.length <= 100 && (chunk.blocked || chunk.finalRequestUrlLength <= 7500)))
  assert.ok(chunks.every(chunk => !chunk.url.includes('cites%3A') && !decodeURIComponent(chunk.url).includes('cites:')))
  assert.ok(chunks.some(chunk => chunk.url.includes('%3C')))
  assert.equal(JSON.stringify(chunks).includes('fixture-oa-key'), false)
  await adapter.execute(chunks[0])
  assert.equal(calls[0].init.signal, controller.signal)
  assert.equal(calls[0].init.headers.Authorization, 'Bearer fixture-oa-key')
  assert.equal(calls[0].url.includes('fixture-oa-key'), false)
})

test('OpenAlex resolves a duplicate DOI through the exact same-provider route and records singleton 429 retries without replaying the batch', async () => {
  let clock = 0
  let singletonAttempts = 0
  const calls = []
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async (url, init) => {
      const parsed = new URL(url)
      calls.push({ pathname: parsed.pathname, startedAt: clock, init })
      if (parsed.pathname === '/works') {
        return jsonResponse({
          results: [
            openAlexWork('W1', '10.1000/a', 'A duplicate'),
            openAlexWork('W2', '10.1000/a', 'A canonical'),
            openAlexWork('W3', '10.1000/b', 'B')
          ]
        })
      }
      singletonAttempts++
      if (singletonAttempts <= 6) return jsonResponse({}, 429, '0')
      return jsonResponse(openAlexWork('W2', '10.1000/a', 'A canonical'))
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a', '10.1000/b'])
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.equal(calls.filter(call => call.pathname === '/works').length, 1)
  assert.equal(calls.filter(call => call.pathname.startsWith('/works/')).length, 7)
  assert.deepEqual(calls.map(call => call.startedAt), [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000])
  assert.ok(calls.every(call => call.init.headers.Authorization === 'Bearer fixture-oa-key'))
  assert.equal(run.providerRun.status, 'complete')
  assert.equal(run.providerRun.requestCount, 8)
  assert.equal(run.providerRun.adapterVersion, 'input-induced-v2')
  assert.equal(run.providerRun.chunks.length, 1)
  assert.equal(run.providerRun.chunks[0].attemptCount, 1)
  assert.equal(run.providerRun.chunks[0].status, 'succeeded')
  assert.equal(run.providerRun.chunks[0].resolvedCount, 2)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts.length, 1)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].attemptCount, 7)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].status, 'succeeded')
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].retryAfterMs, 0)
  assert.equal(run.providerRun.chunks[0].retryAfterMs, 0)
  assert.ok(run.providerRun.chunks[0].identityResolutionReceipts[0].finalRequestUrlLength <= 7500)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].requestDescriptor.path, '/works/https%3A%2F%2Fdoi.org%2F10.1000%2Fa')
  assert.equal(run.records.map(record => record.providerId).sort().join(','), 'W2,W3')

  const built = InducedNetwork.buildInputInducedGraph(model, run.records)
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    API: 'OpenAlex',
    source: { id: null, references: model.includedDois, citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.seedArticles,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: Object.assign({}, run.providerRun, { scopeMode: 'input-induced' })
  }
  assert.equal(built.statusSummary.identityCollision, 0)
  assert.deepEqual(InducedNetwork.validateInputInducedGraph(graph), { valid: true, errors: [] })
  assert.equal(JSON.stringify(InducedNetwork.migrateGraph(graph)).includes('fixture-oa-key'), false)

  const wrongParent = structuredClone(graph)
  const firstParent = wrongParent.providerRun.chunks[0]
  const secondParent = structuredClone(firstParent)
  secondParent.chunkId = 'oa-2'
  secondParent.inputStart = 2
  secondParent.inputEnd = 2
  secondParent.inputPositions = [2]
  secondParent.itemCount = 1
  secondParent.resolvedCount = 1
  secondParent.warningCodes = []
  secondParent.requestDescriptor.itemCount = 1
  delete secondParent.identityResolutionReceipts
  firstParent.inputEnd = 1
  firstParent.inputPositions = [1]
  firstParent.itemCount = 1
  firstParent.resolvedCount = 1
  firstParent.requestDescriptor.itemCount = 1
  const misplacedChild = firstParent.identityResolutionReceipts[0]
  misplacedChild.inputStart = 2
  misplacedChild.inputEnd = 2
  misplacedChild.inputPositions = [2]
  misplacedChild.requestDescriptor.path = '/works/https%3A%2F%2Fdoi.org%2F10.1000%2Fb'
  wrongParent.providerRun.chunks.push(secondParent)
  wrongParent.providerRun.requestCount = InducedNetwork.countRequestAttempts(wrongParent.providerRun.chunks)
  assert.ok(InducedNetwork.validateInputInducedGraph(wrongParent).errors.includes('identity resolution receipt must map to one parent input position'))

  const duplicateChild = structuredClone(graph)
  const duplicateReceipt = structuredClone(duplicateChild.providerRun.chunks[0].identityResolutionReceipts[0])
  duplicateReceipt.chunkId += '-duplicate'
  duplicateChild.providerRun.chunks[0].identityResolutionReceipts.push(duplicateReceipt)
  duplicateChild.providerRun.requestCount = InducedNetwork.countRequestAttempts(duplicateChild.providerRun.chunks)
  assert.ok(InducedNetwork.validateInputInducedGraph(duplicateChild).errors.includes('identity resolution receipt input positions must be unique within a parent'))

  const childLineage = structuredClone(graph)
  const lineageFirst = childLineage.providerRun.chunks[0]
  const lineageSecond = structuredClone(lineageFirst)
  lineageSecond.chunkId = 'oa-2'
  lineageSecond.inputStart = 2
  lineageSecond.inputEnd = 2
  lineageSecond.inputPositions = [2]
  lineageSecond.itemCount = 1
  lineageSecond.resolvedCount = 1
  lineageSecond.warningCodes = []
  lineageSecond.requestDescriptor.itemCount = 1
  lineageSecond.resumedFromChunkIds = [lineageFirst.identityResolutionReceipts[0].chunkId]
  delete lineageSecond.identityResolutionReceipts
  lineageFirst.inputEnd = 1
  lineageFirst.inputPositions = [1]
  lineageFirst.itemCount = 1
  lineageFirst.resolvedCount = 1
  lineageFirst.requestDescriptor.itemCount = 1
  childLineage.providerRun.chunks.push(lineageSecond)
  childLineage.providerRun.requestCount = InducedNetwork.countRequestAttempts(childLineage.providerRun.chunks)
  assert.ok(InducedNetwork.validateInputInducedGraph(childLineage).errors.includes('chunk receipt resumedFromChunkIds must reference unique earlier receipts'))

  const changedFields = structuredClone(graph)
  changedFields.providerRun.chunks[0].identityResolutionReceipts[0].requestDescriptor.fieldNames = ['id']
  assert.ok(InducedNetwork.validateInputInducedGraph(changedFields).errors.includes('identity resolution requestDescriptor fieldNames must match the parent'))

  const invalidRetryAfter = structuredClone(graph)
  invalidRetryAfter.providerRun.chunks[0].identityResolutionReceipts[0].retryAfterMs = -1
  assert.ok(InducedNetwork.validateInputInducedGraph(invalidRetryAfter).errors.includes('identity resolution receipt retryAfterMs must be a non-negative integer or null'))

  const invalidHttpStatus = structuredClone(graph)
  invalidHttpStatus.providerRun.chunks[0].identityResolutionReceipts[0].httpStatus = '200'
  assert.ok(InducedNetwork.validateInputInducedGraph(invalidHttpStatus).errors.includes('identity resolution receipt httpStatus must be an HTTP status integer or null'))
})

test('OpenAlex exact-DOI resolution fails closed when the singleton does not identify exactly one batch candidate', async () => {
  let clock = 0
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async url => {
      if (new URL(url).pathname === '/works') {
        return jsonResponse({
          results: [
            openAlexWork('W1', '10.1000/a'),
            openAlexWork('W2', '10.1000/a')
          ]
        })
      }
      return jsonResponse(openAlexWork('W9', '10.1000/a'))
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.equal(run.providerRun.status, 'partial')
  assert.equal(run.providerRun.requestCount, 2)
  assert.equal(run.providerRun.chunks[0].status, 'partial')
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].status, 'partial')
  assert.equal(run.records.length, 1)
  assert.equal(run.records[0].terminalStatus, 'identity_collision')
  assert.equal(run.records[0].lookupFailureReason, 'openalex_identity_singleton_mismatch')
  const built = InducedNetwork.buildInputInducedGraph(model, run.records)
  assert.equal(built.statusSummary.identityCollision, 1)
})

test('OpenAlex rejects a list record without a DOI instead of silently classifying it as not found', async () => {
  const { getAdapter } = loadAdapterSurface()
  const adapter = getAdapter('OpenAlex', {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async () => jsonResponse({ results: [{ id: 'https://openalex.org/W1' }] })
  })
  await assert.rejects(() => adapter.execute(adapter.buildChunks(nodes(1))[0]), error => {
    assert.equal(error.code, 'openalex_returned_record_without_doi')
    assert.equal(error.retryable, false)
    return true
  })
})

test('OpenAlex fails closed when meta.count shows that a duplicate pushed a requested result beyond the first 100-item page', async () => {
  const { getAdapter } = loadAdapterSurface()
  let adapter
  adapter = getAdapter('OpenAlex', {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async () => {
      const chunk = adapter.buildChunks(nodes(100))[0]
      const results = chunk.items.slice(0, 99).map((doi, index) => openAlexWork('W' + (index + 1), doi))
      results.push(openAlexWork('W-duplicate', chunk.items[0]))
      return jsonResponse({ meta: { count: 101, page: 1, per_page: 100 }, results })
    }
  })
  await assert.rejects(() => adapter.execute(adapter.buildChunks(nodes(100))[0]), error => {
    assert.equal(error.code, 'openalex_results_truncated')
    assert.equal(error.retryable, false)
    return true
  })
})

test('OpenAlex treats repeated rows for one Work ID as one collision candidate', async () => {
  let clock = 0
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async url => {
      if (new URL(url).pathname === '/works') {
        return jsonResponse({
          meta: { count: 2, page: 1, per_page: 100 },
          results: [
            openAlexWork('W1', '10.1000/a'),
            openAlexWork('W1', '10.1000/a')
          ]
        })
      }
      return jsonResponse(openAlexWork('W1', '10.1000/a'))
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.equal(run.providerRun.status, 'complete')
  assert.equal(run.providerRun.requestCount, 2)
  assert.equal(run.records.length, 1)
  assert.equal(run.records[0].providerId, 'W1')
})

test('OpenAlex cancellation during exact-DOI resolution is reflected by both the nested and primary receipts', async () => {
  const controller = new AbortController()
  let clock = 0
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    signal: controller.signal,
    fetchImpl: async url => {
      if (new URL(url).pathname === '/works') {
        return jsonResponse({
          results: [
            openAlexWork('W1', '10.1000/a'),
            openAlexWork('W2', '10.1000/a')
          ]
        })
      }
      controller.abort()
      throw Object.assign(new Error('cancelled fixture request'), { code: 'cancelled' })
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.equal(run.providerRun.status, 'cancelled')
  assert.equal(run.providerRun.requestCount, 2)
  assert.equal(run.providerRun.cancelledChunkIds.join(','), 'oa-1')
  assert.equal(run.providerRun.chunks[0].status, 'cancelled')
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].status, 'cancelled')
  assert.equal(run.records[0].lookupFailureReason, 'cancelled')
})

test('OpenAlex can cancel during pre-resolution pacing without inventing a singleton attempt', async () => {
  const controller = new AbortController()
  let clock = 0
  let fetchCalls = 0
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    signal: controller.signal,
    fetchImpl: async () => {
      fetchCalls++
      return jsonResponse({
        results: [
          openAlexWork('W1', '10.1000/a'),
          openAlexWork('W2', '10.1000/a')
        ]
      })
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => {
        clock += milliseconds
        controller.abort()
      }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.equal(fetchCalls, 1)
  assert.equal(run.providerRun.status, 'cancelled')
  assert.equal(run.providerRun.requestCount, 1)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].attemptCount, 0)
  assert.equal(run.providerRun.chunks[0].identityResolutionReceipts[0].status, 'cancelled')
  const built = InducedNetwork.buildInputInducedGraph(model, run.records)
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    API: 'OpenAlex',
    source: { id: null, references: model.includedDois, citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.seedArticles,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: Object.assign({}, run.providerRun, { scopeMode: 'input-induced' })
  }
  assert.deepEqual(InducedNetwork.validateInputInducedGraph(graph), { valid: true, errors: [] })
  assert.equal(InducedNetwork.migrateGraph(graph).providerRun.chunks[0].identityResolutionReceipts[0].attemptCount, 0)
})

test('input-induced API credentials are session-only and required for S2/OpenAlex requests', () => {
  const { inputInducedPreflightReason, saveState, localStorage } = loadAdapterSurface()
  const app = {
    autosaveResults: true,
    graphs: [],
    API: 'OpenAlex',
    retrieveCitedArticles: 10,
    retrieveCitingArticles: 10,
    semanticScholarAPIKey: 'legacy-s2-key',
    inputInducedSemanticScholarAPIKey: 'fixture-s2-key',
    openAlexAPIKey: 'fixture-oa-key',
    customListScopeMode: 'input-induced',
    errorMessage: message => { throw new Error(message) }
  }
  saveState.call(app, false, true)
  assert.equal(localStorage.semanticScholarAPIKey, 'legacy-s2-key')
  assert.equal(localStorage.inputInducedSemanticScholarAPIKey, undefined)
  assert.equal(localStorage.openAlexAPIKey, undefined)
  assert.equal(inputInducedPreflightReason.call({ inputInducedSemanticScholarAPIKey: '', openAlexAPIKey: '', crossrefPreflightReason: () => null }, 'Semantic Scholar'), 'semantic_scholar_api_key_missing')
  assert.equal(inputInducedPreflightReason.call({ inputInducedSemanticScholarAPIKey: '', openAlexAPIKey: '', crossrefPreflightReason: () => null }, 'OpenAlex'), 'openalex_api_key_missing')
  assert.equal(inputInducedPreflightReason.call({ inputInducedSemanticScholarAPIKey: 'fixture-s2-key', openAlexAPIKey: 'fixture-oa-key', crossrefPreflightReason: () => null }, 'OpenAlex'), null)
})

test('canonical 804 DOI plan uses provider-specific bounds without loss', () => {
  const canonicalDois = fs.readFileSync(path.join(__dirname, '..', 'data', 'induced-citation-network', 'input', 'doi_set.txt'), 'utf8').trim().split(/\r?\n/)
  assert.equal(canonicalDois.length, 804)
  const model = InducedNetwork.buildInputLedger(canonicalDois)
  const { getAdapter } = loadAdapterSurface()
  const s2 = getAdapter('Semantic Scholar', {})
  const openAlex = getAdapter('OpenAlex', {})
  const crossref = getAdapter('Crossref', {})
  const s2Chunks = s2.buildChunks(model.nodes)
  const openAlexChunks = openAlex.buildChunks(model.nodes)
  const crossrefChunks = crossref.buildChunks(model.nodes)
  assert.deepEqual(s2Chunks.map(chunk => chunk.items.length), [500, 304])
  assert.equal(openAlexChunks.length, 9)
  assert.equal(openAlexChunks.reduce((sum, chunk) => sum + chunk.items.length, 0), 804)
  assert.ok(openAlexChunks.every(chunk => chunk.items.length <= 100 && !chunk.blocked && chunk.finalRequestUrlLength <= 7500))
  assert.equal(crossrefChunks.length, 804)
  assert.ok(crossrefChunks.every(chunk => chunk.items.length === 1))
  assert.equal(s2.minIntervalMs, 1000)
  assert.equal(openAlex.minIntervalMs, 1000)
  assert.equal(crossref.minIntervalMs, 1000)
})

test('canonical 804 OpenAlex fixture resolves the observed oa-3 duplicate with nine primary receipts and one exact-DOI child', async () => {
  const canonicalDois = fs.readFileSync(path.join(__dirname, '..', 'data', 'induced-citation-network', 'input', 'doi_set.txt'), 'utf8').trim().split(/\r?\n/)
  const targetDoi = '10.3233/ssw200037'
  const targetIndex = canonicalDois.indexOf(targetDoi)
  assert.ok(targetIndex >= 200 && targetIndex < 300)
  let clock = 0
  const calls = []
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async (url, init) => {
      const parsed = new URL(url)
      calls.push({
        host: parsed.host,
        pathname: parsed.pathname,
        filter: parsed.searchParams.get('filter'),
        startedAt: clock,
        authorization: init.headers.Authorization
      })
      if (parsed.pathname !== '/works') return jsonResponse(openAlexWork('W3014089773', targetDoi, 'Canonical collision work'))
      const chunkDois = parsed.searchParams.get('filter').slice('doi:'.length).split('|')
      const omissions = chunkDois.includes(targetDoi)
        ? chunkDois.filter(doi => doi !== targetDoi).slice(0, 2)
        : []
      const omissionSet = new Set(omissions)
      const results = []
      chunkDois.forEach(function (doi) {
        if (omissionSet.has(doi)) return
        if (doi === targetDoi) {
          results.push(openAlexWork('W3158794813', doi, 'Duplicate collision work'))
          results.push(openAlexWork('W3014089773', doi, 'Canonical collision work'))
          return
        }
        results.push(openAlexWork('W' + (canonicalDois.indexOf(doi) + 1000000), doi))
      })
      return jsonResponse({ meta: { count: results.length, page: 1, per_page: 100 }, results })
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(canonicalDois)
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  const identityReceipts = run.providerRun.chunks.flatMap(chunk => chunk.identityResolutionReceipts || [])
  assert.equal(run.providerRun.status, 'complete')
  assert.equal(run.providerRun.chunks.length, 9)
  assert.equal(identityReceipts.length, 1)
  assert.ok(identityReceipts[0].finalRequestUrlLength <= 7500)
  assert.equal(run.providerRun.requestCount, 10)
  assert.deepEqual(run.providerRun.chunks.map(chunk => chunk.itemCount), [100, 100, 100, 100, 100, 100, 100, 100, 4])
  assert.deepEqual(calls.map(call => call.startedAt), [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000])
  assert.ok(calls.every(call => call.host === 'api.openalex.org' && call.authorization === 'Bearer fixture-oa-key'))
  assert.equal(calls.filter(call => call.pathname === '/works' && call.filter?.startsWith('doi:')).length, 9)
  assert.equal(calls.filter(call => call.pathname.startsWith('/works/') && call.filter === null).length, 1)
  assert.ok(calls.every(call => !String(call.filter).includes('cites:')))

  const built = InducedNetwork.buildInputInducedGraph(model, run.records)
  assert.equal(built.seedArticles.length, 804)
  assert.equal(built.statusSummary.resolved, 802)
  assert.equal(built.statusSummary.notFound, 2)
  assert.equal(built.statusSummary.identityCollision, 0)
  assert.equal(built.statusSummary.retryExhausted, 0)
  assert.equal(built.edges.length, 0)
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    API: 'OpenAlex',
    source: { id: null, references: model.includedDois, citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.seedArticles,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: Object.assign({}, run.providerRun, { scopeMode: 'input-induced' })
  }
  assert.deepEqual(InducedNetwork.validateInputInducedGraph(graph), { valid: true, errors: [] })
  const restored = InducedNetwork.migrateGraph(JSON.parse(JSON.stringify(graph)))
  assert.equal(restored.seedArticles.length, 804)
  assert.equal(restored.providerRun.requestCount, 10)
  assert.equal(restored.providerRun.chunks.flatMap(chunk => chunk.identityResolutionReceipts || []).length, 1)
})

test('S2 adapter follows Retry-After and completes without provider fallback', async () => {
  let calls = 0
  let clock = 0
  const runtime = {
    semanticScholarAPIKey: 'fixture-s2-key',
    fetchImpl: async () => {
      calls++
      if (calls === 1) return jsonResponse({}, 429, '2')
      return jsonResponse([{
        paperId: 'A',
        externalIds: { DOI: '10.1000/a' },
        title: 'A',
        authors: [],
        year: 2020,
        referenceCount: 0,
        references: []
      }])
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const run = await runAdapter(getAdapter('Semantic Scholar', runtime), model, runtime)
  assert.equal(calls, 2)
  assert.equal(clock, 2000)
  assert.equal(run.providerRun.status, 'complete')
  assert.equal(run.providerRun.chunks[0].attemptCount, 2)
  assert.equal(run.providerRun.chunks[0].retryAfterMs, 2000)
  assert.equal(run.records[0].provider, 'Semantic Scholar')
})

test('S2 full-run scheduler spaces the 500 and 304 chunk starts', async () => {
  let clock = 0
  const starts = []
  const runtime = {
    semanticScholarAPIKey: 'fixture-s2-key',
    fetchImpl: async (url, init) => {
      starts.push(clock)
      return jsonResponse(JSON.parse(init.body).ids.map(() => null))
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(Array.from({ length: 804 }, (_, index) => `10.1234/paced-${index + 1}`))
  const run = await runAdapter(getAdapter('Semantic Scholar', runtime), model, runtime)
  assert.deepEqual(starts, [0, 1000])
  assert.equal(run.providerRun.status, 'complete')
  assert.deepEqual(run.providerRun.chunks.map(chunk => chunk.itemCount), [500, 304])
})

test('OpenAlex full-run scheduler spaces every chunk start', async () => {
  let clock = 0
  const starts = []
  const runtime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async () => {
      starts.push(clock)
      return jsonResponse({ results: [] })
    },
    schedulerOptions: {
      now: () => clock,
      random: () => 0,
      sleep: async milliseconds => { clock += milliseconds }
    }
  }
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(Array.from({ length: 201 }, (_, index) => `10.1234/oa-paced-${index + 1}`))
  const run = await runAdapter(getAdapter('OpenAlex', runtime), model, runtime)
  assert.deepEqual(starts, [0, 1000, 2000])
  assert.equal(run.providerRun.status, 'complete')
  assert.deepEqual(run.providerRun.chunks.map(chunk => chunk.itemCount), [100, 100, 1])
})

test('legacy S2 storage survives when the input-induced flag is off', () => {
  const { mounted, localStorage } = loadAdapterSurface({
    enableInputInduced: false,
    localStorage: { semanticScholarAPIKey: 'legacy-s2-key' }
  })
  const app = {
    autosaveResults: false,
    API: 'OpenAlex',
    retrieveCitedArticles: 10,
    retrieveCitingArticles: 10,
    semanticScholarAPIKey: '',
    inputInducedSemanticScholarAPIKey: '',
    enableInputInduced: false,
    customListScopeMode: 'legacy-expanded',
    graphs: [],
    isLoading: false,
    editListOfIds: false,
    errorMessage: message => { throw new Error(message) },
    addGraphs: () => {}
  }
  mounted.call(app)
  assert.equal(app.semanticScholarAPIKey, 'legacy-s2-key')
  assert.equal(localStorage.semanticScholarAPIKey, 'legacy-s2-key')
})

test('missing session credentials block S2/OpenAlex starts and retries before fetch', async () => {
  for (const API of ['Semantic Scholar', 'OpenAlex']) {
    let fetchCalls = 0
    const { applyInputInducedBuild, createInputInducedNetwork, retryFailedInputInducedChunks, inputInducedPreflightReason } = loadAdapterSurface({
      fetchImpl: async () => {
        fetchCalls++
        throw new Error('Unexpected provider request')
      }
    })
    const app = {
      API,
      semanticScholarAPIKey: '',
      inputInducedSemanticScholarAPIKey: '',
      openAlexAPIKey: '',
      crossrefMailto: '',
      listName: undefined,
      bookmarkletURL: undefined,
      isLoading: false,
      isLoadingIndex: 0,
      isLoadingTotal: 0,
      graphs: [],
      currentGraph: null,
      $set: (target, key, value) => { target[key] = value },
      pushGraph: function (graph) { this.graphs.push(graph); this.currentGraph = graph },
      init: () => {},
      saveState: () => {},
      errorMessage: function (message) { this.lastError = message },
      crossrefPreflightReason: () => null,
      inputInducedPreflightReason: function (provider) { return inputInducedPreflightReason.call(this, provider) },
      applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
    }
    const started = await createInputInducedNetwork.call(app, ['10.1000/a'], API)
    assert.equal(started, false)
    assert.equal(fetchCalls, 0)
    assert.equal(app.currentGraph.providerRun.status, 'blocked_authorization')

    const model = InducedNetwork.buildInputLedger(['10.1000/a'])
    const built = InducedNetwork.buildInputInducedGraph(model, [{ doi: '10.1000/a', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_500' }])
    const retryGraph = {
      scopeMode: 'input-induced', API, inputLedger: model.inputLedger,
      seedArticles: built.seedArticles, edges: built.edges, statusSummary: built.statusSummary,
      citedArticles: [], citingArticles: [],
      providerRun: {
        provider: API, scopeMode: 'input-induced', status: 'partial', requestCount: 1,
        chunks: [{ chunkId: 'retryable', inputStart: 1, inputEnd: 1, itemCount: 1, status: 'retry_exhausted' }],
        failedChunkIds: ['retryable'], cancelledChunkIds: []
      }
    }
    Object.defineProperty(retryGraph, '_inducedRecords', {
      value: [{ doi: '10.1000/a', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_500' }], configurable: true
    })
    app.currentGraph = retryGraph
    const retried = await retryFailedInputInducedChunks.call(app)
    assert.equal(retried, false)
    assert.equal(fetchCalls, 0)
  }
})

test('createInputInducedNetwork returns false when a provider chunk fails', async () => {
  let fetchCalls = 0
  const { applyInputInducedBuild, createInputInducedNetwork, inputInducedPreflightReason } = loadAdapterSurface({
    fetchImpl: async () => {
      fetchCalls++
      return jsonResponse({}, 400)
    }
  })
  const app = {
    API: 'Semantic Scholar',
    inputInducedSemanticScholarAPIKey: 'fixture-s2-key',
    openAlexAPIKey: '',
    crossrefMailto: '',
    listName: undefined,
    bookmarkletURL: undefined,
    isLoading: false,
    isLoadingIndex: 0,
    isLoadingTotal: 0,
    graphs: [],
    currentGraph: null,
    $set: (target, key, value) => { target[key] = value },
    pushGraph: function (graph) { this.graphs.push(graph); this.currentGraph = graph },
    init: () => {},
    saveState: () => {},
    errorMessage: function (message) { this.lastError = message },
    crossrefPreflightReason: () => null,
    inputInducedPreflightReason: function (provider) { return inputInducedPreflightReason.call(this, provider) },
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const passed = await createInputInducedNetwork.call(app, ['10.1000/a'], 'Semantic Scholar')
  assert.equal(passed, false)
  assert.equal(fetchCalls, 1)
  assert.equal(app.currentGraph.providerRun.status, 'failed')
  assert.deepEqual(app.currentGraph.providerRun.failedChunkIds, ['s2-1'])
})

test('createInputInducedNetwork returns false and marks receipts partial on identity collision', async () => {
  const { applyInputInducedBuild, createInputInducedNetwork, inputInducedPreflightReason } = loadAdapterSurface({
    fetchImpl: async () => jsonResponse([
      {
        paperId: 'SAME', externalIds: { DOI: '10.1000/a' }, title: 'A', authors: [], year: 2020,
        referenceCount: 0, references: []
      },
      {
        paperId: 'SAME', externalIds: { DOI: '10.1000/b' }, title: 'B', authors: [], year: 2021,
        referenceCount: 0, references: []
      }
    ])
  })
  const app = {
    API: 'Semantic Scholar',
    inputInducedSemanticScholarAPIKey: 'fixture-s2-key',
    openAlexAPIKey: '',
    crossrefMailto: '',
    listName: undefined,
    bookmarkletURL: undefined,
    isLoading: false,
    isLoadingIndex: 0,
    isLoadingTotal: 0,
    graphs: [],
    currentGraph: null,
    $set: (target, key, value) => { target[key] = value },
    pushGraph: function (graph) { this.graphs.push(graph); this.currentGraph = graph },
    init: () => {},
    saveState: () => {},
    errorMessage: function (message) { this.lastError = message },
    inputInducedPreflightReason: function (provider) { return inputInducedPreflightReason.call(this, provider) },
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const passed = await createInputInducedNetwork.call(app, ['10.1000/a', '10.1000/b'], 'Semantic Scholar')
  assert.equal(passed, false)
  assert.equal(app.currentGraph.providerRun.status, 'partial')
  assert.equal(app.currentGraph.providerRun.chunks[0].status, 'partial')
  assert.ok(app.currentGraph.providerRun.chunks[0].warningCodes.includes('reconciliation_identity_collision'))
  assert.equal(app.currentGraph.statusSummary.identityCollision, 2)
})

test('createInputInducedNetwork returns false when the user cancels in flight', async () => {
  let app
  const { applyInputInducedBuild, createInputInducedNetwork, inputInducedPreflightReason } = loadAdapterSurface({
    fetchImpl: async () => {
      app.inputInducedAbortController.abort()
      throw new Error('cancelled fixture request')
    }
  })
  app = {
    API: 'Semantic Scholar',
    inputInducedSemanticScholarAPIKey: 'fixture-s2-key',
    openAlexAPIKey: '',
    crossrefMailto: '',
    listName: undefined,
    bookmarkletURL: undefined,
    isLoading: false,
    isLoadingIndex: 0,
    isLoadingTotal: 0,
    graphs: [],
    currentGraph: null,
    $set: (target, key, value) => { target[key] = value },
    pushGraph: function (graph) { this.graphs.push(graph); this.currentGraph = graph },
    init: () => {},
    saveState: () => {},
    errorMessage: function (message) { this.lastError = message },
    inputInducedPreflightReason: function (provider) { return inputInducedPreflightReason.call(this, provider) },
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const passed = await createInputInducedNetwork.call(app, ['10.1000/a'], 'Semantic Scholar')
  assert.equal(passed, false)
  assert.equal(app.currentGraph.providerRun.status, 'cancelled')
  assert.deepEqual(app.currentGraph.providerRun.cancelledChunkIds, ['s2-1'])
})

test('Crossref induced adapter is singleton list-filter only and keeps mailto out of the descriptor', async () => {
  const { getAdapter } = loadAdapterSurface()
  const calls = []
  const controller = new AbortController()
  const adapter = getAdapter('Crossref', {
    crossrefMailto: 'test@example.org',
    signal: controller.signal,
    fetchImpl: async (url, init) => {
      calls.push(new URL(url))
      assert.equal(init.signal, controller.signal)
      return jsonResponse({ message: { items: [] } })
    }
  })
  const chunks = adapter.buildChunks(nodes(2))
  assert.equal(chunks.length, 2)
  assert.equal(chunks[0].items.length, 1)
  assert.equal(JSON.stringify(chunks).includes('test@example.org'), false)
  const result = await adapter.execute(chunks[0])
  assert.equal(result.notFoundCount, 1)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].pathname, '/works')
  assert.equal(calls[0].searchParams.get('filter'), 'doi:10.1234/item-1')
  assert.equal(calls[0].searchParams.get('select'), 'DOI,title,author,issued,container-title,reference,is-referenced-by-count,type')
  assert.equal(calls[0].searchParams.get('select').includes('abstract'), false)
})

test('Crossref treats malformed list responses as protocol failures and collisions as closed partial results', async () => {
  const malformed = getInputInducedAdapterForResponse({ message: {} })
  await assert.rejects(() => malformed.execute(malformed.buildChunks(nodes(1))[0]), error => {
    assert.equal(error.code, 'crossref_protocol_malformed_items')
    assert.equal(error.retryable, false)
    return true
  })

  const multiple = getInputInducedAdapterForResponse({ message: { items: [{ DOI: '10.1234/item-1' }, { DOI: '10.1234/item-1' }] } })
  const multipleResult = await multiple.execute(multiple.buildChunks(nodes(1))[0])
  assert.equal(multipleResult.partial, true)
  assert.equal(multipleResult.records[0].terminalStatus, 'identity_collision')

  const mismatch = getInputInducedAdapterForResponse({ message: { items: [{ DOI: '10.1234/other' }] } })
  const mismatchResult = await mismatch.execute(mismatch.buildChunks(nodes(1))[0])
  assert.equal(mismatchResult.partial, true)
  assert.equal(mismatchResult.records[0].lookupFailureReason, 'crossref_doi_mismatch')
})

function getInputInducedAdapterForResponse (body) {
  const { getAdapter } = loadAdapterSurface()
  return getAdapter('Crossref', {
    crossrefMailto: 'test@example.org',
    fetchImpl: async () => jsonResponse(body)
  })
}

test('the input-induced file route exactly preserves the frozen DOI-only file', () => {
  const { inputFileDois } = loadAdapterSurface()
  const inputPath = path.join(__dirname, '..', 'data', 'induced-citation-network', 'input', 'doi_set.txt')
  const raw = fs.readFileSync(inputPath, 'utf8')
  assert.deepEqual(inputFileDois(raw, 'input-induced'), raw.trim().split(/\r?\n/))
  assert.deepEqual(inputFileDois('10.1000/a\n10.1000/a\n', 'input-induced'), ['10.1000/a', '10.1000/a'])
})

test('induced share URLs encode DOI values and stay within the final URL limit', () => {
  const { linkToShareAppendix } = loadAdapterSurface()
  const legacySici = '10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6'
  const appendix = linkToShareAppendix.call({
    currentGraph: {
      scopeMode: 'input-induced',
      API: 'OpenAlex',
      tabLabel: 'A & B',
      source: { id: null, references: ['10.1000/a&source=bad', legacySici] }
    }
  })
  assert.ok(appendix.includes('%26source%3Dbad'))
  const params = new URLSearchParams(appendix)
  assert.equal(params.get('scopeMode'), 'input-induced')
  assert.deepEqual(params.get('listOfIds').split(','), ['10.1000/a&source=bad', legacySici])
  const tooLong = linkToShareAppendix.call({
    currentGraph: {
      scopeMode: 'input-induced', API: 'OpenAlex', tabLabel: 'long',
      source: { id: null, references: ['10.1000/' + 'x'.repeat(8000)] }
    }
  })
  assert.equal(tooLong, '')
})

test('Vue error reporting never logs session-only Crossref identity values', () => {
  const calls = []
  const consoleImpl = { error: (...args) => calls.push(args), log: (...args) => calls.push(args) }
  const { vueErrorHandler } = loadAdapterSurface({ consoleImpl })
  vueErrorHandler(new Error('test@example.org'), { crossrefMailto: 'test@example.org', crossrefApprovedMailto: 'test@example.org' }, 'render')
  assert.equal(JSON.stringify(calls).includes('test@example.org'), false)
  assert.deepEqual(calls, [['Vue rendering error']])
})

test('Crossref 404 is a terminal request failure rather than a not-found work record', async () => {
  const { getAdapter } = loadAdapterSurface()
  const adapter = getAdapter('Crossref', {
    crossrefMailto: 'test@example.org',
    fetchImpl: async () => jsonResponse({}, 404)
  })
  await assert.rejects(() => adapter.execute(adapter.buildChunks(nodes(1))[0]), error => {
    assert.equal(error.status, 404)
    assert.equal(error.retryable, false)
    return true
  })
})

test('adapter cancellation passes AbortSignal to an in-flight request and reaches terminal cancellation', async () => {
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const controller = new AbortController()
  let receivedSignal = false
  const runtime = {
    signal: controller.signal,
    fetchImpl: async (url, init) => {
      receivedSignal = init.signal === controller.signal
      return new Promise((resolve, reject) => {
        init.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true })
      })
    }
  }
  const adapter = getAdapter('OpenAlex', runtime)
  const pending = runAdapter(adapter, InducedNetwork.buildInputLedger(['10.1000/a']), runtime)
  await new Promise(resolve => setImmediate(resolve))
  controller.abort()
  const run = await pending
  assert.equal(receivedSignal, true)
  assert.equal(run.providerRun.status, 'cancelled')
  assert.equal(run.records.length, 1)
  assert.equal(run.records[0].doi, '10.1000/a')
  assert.equal(run.records[0].terminalStatus, 'retry_exhausted')
  assert.equal(run.records[0].lookupFailureReason, 'cancelled')
})

test('unstarted cancelled S2 chunks become retryable terminal records rather than not-found nodes', async () => {
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const controller = new AbortController()
  let calls = 0
  const runtime = {
    signal: controller.signal,
    fetchImpl: async (url, init) => {
      calls++
      controller.abort()
      return jsonResponse(Array(JSON.parse(init.body).ids.length).fill(null))
    }
  }
  const model = InducedNetwork.buildInputLedger(Array.from({ length: 501 }, (_, index) => `10.1234/cancel-${index + 1}`))
  const run = await runAdapter(getAdapter('Semantic Scholar', runtime), model, runtime)
  assert.equal(calls, 1)
  assert.equal(run.providerRun.status, 'cancelled')
  assert.equal(run.providerRun.cancelledChunkIds.join(','), 's2-2')
  const cancelledRecord = run.records.find(record => record.doi === '10.1234/cancel-501')
  assert.equal(cancelledRecord.terminalStatus, 'retry_exhausted')
  assert.equal(cancelledRecord.lookupFailureReason, 'cancelled')
  const graph = InducedNetwork.buildInputInducedGraph(model, run.records)
  assert.equal(graph.nodes.at(-1).lookupStatus, 'retry_exhausted')
})

test('adapter scheduler turns terminal fixture failures into retained node records without provider mixing', async () => {
  const { getAdapter, runAdapter } = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a', '10.1000/b'])
  const adapter = getAdapter('Semantic Scholar', {
    fetchImpl: async () => jsonResponse([], 400)
  })
  const run = await runAdapter(adapter, model, { fetchImpl: async () => jsonResponse([], 400) })
  assert.equal(run.providerRun.status, 'failed')
  assert.equal(run.records.length, 2)
  assert.ok(run.records.every(record => record.terminalStatus === 'retry_exhausted'))
  const graph = InducedNetwork.buildInputInducedGraph(model, run.records)
  assert.equal(graph.nodes.length, 2)
  assert.ok(graph.nodes.every(node => node.lookupStatus === 'retry_exhausted'))
})

test('retry resumes only failed items, preserves resolved records, and appends receipts', async () => {
  const fetchCalls = []
  const { applyInputInducedBuild, retryFailedInputInducedChunks, hasRetryableInputInducedChunks } = loadAdapterSurface({
    fetchImpl: async (url, init) => {
      fetchCalls.push({ url, init })
      return jsonResponse([{
        paperId: 'B', externalIds: { DOI: '10.1000/b' }, title: 'B', authors: [], year: 2020,
        referenceCount: 0, references: []
      }])
    }
  })
  const model = InducedNetwork.buildInputLedger(['10.1000/a', '10.1000/b'])
  const resolvedA = {
    doi: '10.1000/a', provider: 'Semantic Scholar', providerId: 'A', title: 'A', authors: [], year: 2020,
    referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
  }
  const failedB = { doi: '10.1000/b', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_500' }
  const built = InducedNetwork.buildInputInducedGraph(model, [resolvedA, failedB])
  const graph = {
    scopeMode: 'input-induced', API: 'Semantic Scholar', inputLedger: model.inputLedger,
    seedArticles: built.seedArticles, edges: built.edges, statusSummary: built.statusSummary,
    citedArticles: [], citingArticles: [],
    providerRun: {
      provider: 'Semantic Scholar', scopeMode: 'input-induced', status: 'partial', requestCount: 1,
      chunks: [{ chunkId: 's2-1', inputStart: 2, inputEnd: 2, itemCount: 1, status: 'retry_exhausted', nextEligibleAt: null }],
      failedChunkIds: ['s2-1'],
      cancelledChunkIds: []
    }
  }
  Object.defineProperty(graph, '_inducedRecords', { value: [resolvedA, failedB], writable: true, configurable: true })
  const app = {
    currentGraph: graph,
    $set: (target, key, value) => { target[key] = value },
    init: () => {},
    saveState: () => {},
    errorMessage: message => { throw new Error(message) },
    inputInducedPreflightReason: () => null,
    crossrefPreflightReason: () => null,
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  assert.equal(hasRetryableInputInducedChunks.call(app), true)
  const retried = await retryFailedInputInducedChunks.call(app)
  assert.equal(retried, true)
  assert.equal(fetchCalls.length, 1)
  assert.equal(graph.seedArticles[0].providerId, 'A')
  assert.equal(graph.seedArticles[1].providerId, 'B')
  assert.equal(graph.providerRun.chunks.length, 2)
  assert.equal(graph.providerRun.requestCount, 2)
  assert.equal(graph.providerRun.chunks[1].chunkId, 's2-1-retry-1')
  assert.equal(graph.providerRun.chunks[1].resumedFromChunkIds.join(','), 's2-1')
  assert.equal(graph.providerRun.resumeAttemptCount, 1)
  assert.equal(hasRetryableInputInducedChunks.call(app), false)
  assert.deepEqual(InducedNetwork.activeChunkIdsForStatuses(graph.providerRun.chunks, new Set(['retry_exhausted'])), [])
  assert.equal(await retryFailedInputInducedChunks.call(app), false)
  assert.equal(fetchCalls.length, 1)
})

test('OpenAlex singleton 5xx exhaustion marks the parent retryable and UI retry replays the whole primary chunk', async () => {
  let firstClock = 0
  let primaryAttempts = 0
  let singletonAttempts = 0
  const firstRuntime = {
    openAlexAPIKey: 'fixture-oa-key',
    fetchImpl: async url => {
      if (new URL(url).pathname === '/works') {
        primaryAttempts++
        return jsonResponse({
          meta: { count: 2, page: 1, per_page: 100 },
          results: [
            openAlexWork('W1', '10.1000/a'),
            openAlexWork('W2', '10.1000/a')
          ]
        })
      }
      singletonAttempts++
      return jsonResponse({}, 503)
    },
    schedulerOptions: {
      now: () => firstClock,
      random: () => 0,
      sleep: async milliseconds => { firstClock += milliseconds }
    }
  }
  const firstSurface = loadAdapterSurface()
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const firstRun = await firstSurface.runAdapter(firstSurface.getAdapter('OpenAlex', firstRuntime), model, firstRuntime)
  assert.equal(primaryAttempts, 1)
  assert.equal(singletonAttempts, 5)
  assert.equal(firstRun.providerRun.status, 'failed')
  assert.equal(firstRun.providerRun.requestCount, 6)
  assert.equal(firstRun.providerRun.chunks[0].status, 'retry_exhausted')
  assert.equal(firstRun.providerRun.chunks[0].identityResolutionReceipts[0].attemptCount, 5)

  const built = InducedNetwork.buildInputInducedGraph(model, firstRun.records)
  const graph = {
    schemaVersion: 2,
    scopeMode: 'input-induced',
    API: 'OpenAlex',
    source: { id: null, references: model.includedDois, citations: [] },
    inputLedger: built.inputLedger,
    seedArticles: built.seedArticles,
    citedArticles: [],
    citingArticles: [],
    edges: built.edges,
    statusSummary: built.statusSummary,
    providerRun: Object.assign({}, firstRun.providerRun, { scopeMode: 'input-induced' })
  }
  Object.defineProperty(graph, '_inducedRecords', { value: firstRun.records, writable: true, configurable: true })

  const retryCalls = []
  const retrySurface = loadAdapterSurface({
    setTimeoutImpl: callback => {
      callback()
      return 1
    },
    clearTimeoutImpl: () => {},
    fetchImpl: async url => {
      const parsed = new URL(url)
      retryCalls.push(parsed)
      if (parsed.pathname === '/works') {
        return jsonResponse({
          meta: { count: 2, page: 1, per_page: 100 },
          results: [
            openAlexWork('W1', '10.1000/a'),
            openAlexWork('W2', '10.1000/a')
          ]
        })
      }
      return jsonResponse(openAlexWork('W2', '10.1000/a'))
    }
  })
  const app = {
    currentGraph: graph,
    openAlexAPIKey: 'fixture-oa-key',
    isLoading: false,
    inputInducedAbortController: undefined,
    $set: (target, key, value) => { target[key] = value },
    init: () => {},
    saveState: () => {},
    errorMessage: message => { throw new Error(message) },
    inputInducedPreflightReason: () => null,
    applyInputInducedBuild: function (...args) { return retrySurface.applyInputInducedBuild.call(this, ...args) }
  }
  const retried = await retrySurface.retryFailedInputInducedChunks.call(app)
  assert.equal(retried, true)
  assert.equal(retryCalls.length, 2)
  assert.ok(retryCalls[0].searchParams.get('filter').startsWith('doi:'))
  assert.equal(retryCalls[1].searchParams.get('filter'), null)
  assert.equal(graph.providerRun.status, 'complete')
  assert.equal(graph.providerRun.requestCount, 8)
  assert.equal(graph.providerRun.chunks.length, 2)
  assert.equal(graph.providerRun.chunks[1].resumedFromChunkIds.join(','), 'oa-1')
  assert.equal(graph.providerRun.chunks[1].identityResolutionReceipts.length, 1)
  assert.equal(graph.providerRun.chunks[1].identityResolutionReceipts[0].status, 'succeeded')
  assert.equal(graph.providerRun.failedChunkIds.length, 0)
  assert.equal(graph.statusSummary.identityCollision, 0)
  assert.equal(graph.statusSummary.retryExhausted, 0)
  assert.deepEqual(InducedNetwork.validateInputInducedGraph(graph), { valid: true, errors: [] })
})

test('manual retry keeps cancellation reachable while the prior receipt-derived status is failed', async () => {
  let app
  let fetchCalls = 0
  const {
    applyInputInducedBuild,
    cancelInputInducedRun,
    hasActiveInputInducedRequest,
    retryFailedInputInducedChunks
  } = loadAdapterSurface({
    fetchImpl: async () => {
      fetchCalls++
      assert.equal(app.currentGraph.providerRun.status, 'failed')
      assert.equal(hasActiveInputInducedRequest.call(app), true)
      cancelInputInducedRun.call(app)
      return jsonResponse({}, 429, '0')
    }
  })
  const model = InducedNetwork.buildInputLedger(['10.1000/a'])
  const records = [{ doi: '10.1000/a', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_503' }]
  const built = InducedNetwork.buildInputInducedGraph(model, records)
  const graph = {
    scopeMode: 'input-induced', API: 'Semantic Scholar', inputLedger: model.inputLedger,
    seedArticles: built.seedArticles, edges: built.edges, statusSummary: built.statusSummary,
    citedArticles: [], citingArticles: [],
    providerRun: {
      provider: 'Semantic Scholar', scopeMode: 'input-induced', status: 'failed', requestCount: 1,
      chunks: [{
        chunkId: 's2-1', inputStart: 1, inputEnd: 1, inputPositions: [1], itemCount: 1,
        attemptCount: 1, status: 'retry_exhausted', nextEligibleAt: null
      }],
      failedChunkIds: ['s2-1'],
      cancelledChunkIds: []
    }
  }
  Object.defineProperty(graph, '_inducedRecords', { value: records, writable: true, configurable: true })
  app = {
    currentGraph: graph,
    inputInducedSemanticScholarAPIKey: 'fixture-s2-key',
    isLoading: false,
    inputInducedAbortController: undefined,
    $set: (target, key, value) => { target[key] = value },
    init: () => {},
    saveState: () => {},
    errorMessage: message => { throw new Error(message) },
    inputInducedPreflightReason: () => null,
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const retried = await retryFailedInputInducedChunks.call(app)
  assert.equal(retried, false)
  assert.equal(fetchCalls, 1)
  assert.equal(graph.providerRun.status, 'cancelled')
  assert.equal(hasActiveInputInducedRequest.call(app), false)
})

test('retry failed chunks does not restart user-cancelled chunks', async () => {
  const { retryFailedInputInducedChunks } = loadAdapterSurface()
  const graph = {
    scopeMode: 'input-induced',
    API: 'Semantic Scholar',
    providerRun: {
      provider: 'Semantic Scholar',
      status: 'cancelled',
      chunks: [{ chunkId: 'cancelled', status: 'cancelled' }],
      failedChunkIds: [],
      cancelledChunkIds: ['cancelled']
    }
  }
  const retried = await retryFailedInputInducedChunks.call({ currentGraph: graph })
  assert.equal(retried, false)
})

test('retry failed chunks never resends a terminal provider failure', async () => {
  let fetchCalls = 0
  const { retryFailedInputInducedChunks } = loadAdapterSurface({
    fetchImpl: async () => {
      fetchCalls++
      throw new Error('Unexpected provider request')
    }
  })
  const graph = {
    scopeMode: 'input-induced',
    API: 'Semantic Scholar',
    providerRun: {
      provider: 'Semantic Scholar',
      status: 'failed',
      chunks: [{ chunkId: 'terminal', status: 'failed_terminal' }],
      failedChunkIds: ['terminal'],
      cancelledChunkIds: []
    }
  }
  const retried = await retryFailedInputInducedChunks.call({ currentGraph: graph })
  assert.equal(retried, false)
  assert.equal(fetchCalls, 0)
})

test('retry merge retains active terminal and cancelled identities and cannot report complete', async () => {
  const fetchCalls = []
  const { applyInputInducedBuild, retryFailedInputInducedChunks } = loadAdapterSurface({
    fetchImpl: async (url, init) => {
      fetchCalls.push({ url, init })
      return jsonResponse([{
        paperId: 'B', externalIds: { DOI: '10.1000/b' }, title: 'B', authors: [], year: 2020,
        referenceCount: 0, references: []
      }])
    }
  })
  const model = InducedNetwork.buildInputLedger(['10.1000/a', '10.1000/b', '10.1000/c'])
  const records = [
    { doi: '10.1000/a', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_400' },
    { doi: '10.1000/b', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_503' },
    { doi: '10.1000/c', terminalStatus: 'retry_exhausted', lookupFailureReason: 'cancelled' }
  ]
  const built = InducedNetwork.buildInputInducedGraph(model, records)
  const graph = {
    scopeMode: 'input-induced', API: 'Semantic Scholar', inputLedger: model.inputLedger,
    seedArticles: built.seedArticles, edges: built.edges, statusSummary: built.statusSummary,
    citedArticles: [], citingArticles: [],
    providerRun: {
      provider: 'Semantic Scholar', scopeMode: 'input-induced', status: 'cancelled', requestCount: 3,
      chunks: [
        { chunkId: 'terminal', inputStart: 1, inputEnd: 1, inputPositions: [1], itemCount: 1, attemptCount: 1, status: 'failed_terminal' },
        { chunkId: 'exhausted', inputStart: 2, inputEnd: 2, inputPositions: [2], itemCount: 1, attemptCount: 1, status: 'retry_exhausted' },
        { chunkId: 'cancelled', inputStart: 3, inputEnd: 3, inputPositions: [3], itemCount: 1, attemptCount: 1, status: 'cancelled' }
      ],
      failedChunkIds: ['terminal', 'exhausted'],
      cancelledChunkIds: ['cancelled']
    }
  }
  Object.defineProperty(graph, '_inducedRecords', { value: records, writable: true, configurable: true })
  const app = {
    currentGraph: graph,
    $set: (target, key, value) => { target[key] = value },
    init: () => {},
    saveState: () => {},
    errorMessage: message => { throw new Error(message) },
    inputInducedPreflightReason: () => null,
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const retried = await retryFailedInputInducedChunks.call(app)
  assert.equal(retried, false)
  assert.equal(fetchCalls.length, 1)
  assert.equal(graph.providerRun.status, 'cancelled')
  assert.deepEqual(graph.providerRun.failedChunkIds, ['terminal'])
  assert.deepEqual(graph.providerRun.cancelledChunkIds, ['cancelled'])
  assert.deepEqual(InducedNetwork.activeChunkIdsForStatuses(graph.providerRun.chunks, new Set(['retry_exhausted'])), [])
})

test('retry failed chunks refuses to send before nextEligibleAt', async () => {
  let fetchCalls = 0
  const { retryFailedInputInducedChunks } = loadAdapterSurface({
    fetchImpl: async () => {
      fetchCalls++
      throw new Error('Unexpected provider request')
    }
  })
  const graph = {
    scopeMode: 'input-induced',
    API: 'Semantic Scholar',
    providerRun: {
      provider: 'Semantic Scholar',
      status: 'failed',
      chunks: [{
        chunkId: 'rate-limited',
        status: 'retry_exhausted',
        inputPositions: [1],
        nextEligibleAt: new Date(Date.now() + 60000).toISOString()
      }],
      failedChunkIds: ['rate-limited'],
      cancelledChunkIds: []
    }
  }
  Object.defineProperty(graph, '_inducedRecords', {
    value: [{ doi: '10.1000/a', terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_429' }],
    configurable: true
  })
  const app = {
    currentGraph: graph,
    inputInducedPreflightReason: () => null,
    errorMessage: function (message) { this.lastError = message }
  }
  const retried = await retryFailedInputInducedChunks.call(app)
  assert.equal(retried, false)
  assert.equal(fetchCalls, 0)
  assert.match(app.lastError, /next eligible time/)
})

test('retry uses exact receipt positions for non-contiguous OpenAlex chunks', async () => {
  const requested = []
  const { applyInputInducedBuild, retryFailedInputInducedChunks } = loadAdapterSurface({
    fetchImpl: async url => {
      const filter = new URL(url).searchParams.get('filter')
      requested.push(filter.slice('doi:'.length).split('|'))
      return jsonResponse({ results: [] })
    }
  })
  const model = InducedNetwork.buildInputLedger(Array.from({ length: 150 }, (_, index) => `10.1234/noncontiguous-${index + 1}`))
  const activePositions = Array.from({ length: 50 }, (_, index) => index + 1).concat(Array.from({ length: 50 }, (_, index) => index + 101))
  const activePositionSet = new Set(activePositions)
  const records = model.nodes.map(node => activePositionSet.has(node.inputOrder)
    ? { doi: node.doi, terminalStatus: 'retry_exhausted', lookupFailureReason: 'http_500' }
    : {
        doi: node.doi, provider: 'OpenAlex', providerId: 'W' + node.inputOrder, title: node.doi, authors: [], year: 2020,
        referenceFieldPresent: true, outboundReferences: [], referenceCounts: { providerReported: 0 }
      })
  const built = InducedNetwork.buildInputInducedGraph(model, records)
  const graph = {
    scopeMode: 'input-induced', API: 'OpenAlex', inputLedger: model.inputLedger,
    seedArticles: built.seedArticles, edges: built.edges, statusSummary: built.statusSummary,
    citedArticles: [], citingArticles: [],
    providerRun: {
      provider: 'OpenAlex', scopeMode: 'input-induced', status: 'partial', requestCount: 1,
      chunks: [{
        chunkId: 'oa-coalesced', inputStart: 1, inputEnd: 150, inputPositions: activePositions,
        itemCount: 100, status: 'retry_exhausted'
      }],
      failedChunkIds: ['oa-coalesced'], cancelledChunkIds: []
    }
  }
  Object.defineProperty(graph, '_inducedRecords', { value: records, writable: true, configurable: true })
  const app = {
    currentGraph: graph,
    openAlexAPIKey: 'fixture-oa-key',
    $set: (target, key, value) => { target[key] = value },
    init: () => {}, saveState: () => {},
    errorMessage: message => { throw new Error(message) },
    inputInducedPreflightReason: () => null,
    crossrefPreflightReason: () => null,
    applyInputInducedBuild: function (...args) { return applyInputInducedBuild.call(this, ...args) }
  }
  const retried = await retryFailedInputInducedChunks.call(app)
  assert.equal(retried, true)
  assert.equal(requested.length, 1)
  assert.deepEqual(requested[0], activePositions.map(position => `10.1234/noncontiguous-${position}`))
  assert.equal(graph.seedArticles[50].providerId, 'W51')
  assert.equal(graph.providerRun.chunks[1].inputPositions.join(','), activePositions.join(','))
})
