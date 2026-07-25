/* Input-induced DOI citation network helpers. Browser + CommonJS, no dependencies. */
(function (root, factory) {
  const api = factory()
  if (typeof module !== 'undefined' && module.exports) module.exports = api
  root.InducedNetwork = api
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict'

  const DOI_RE = /^10\.\d{4,9}\/\S+$/i
  const TERMINAL_CHUNK_STATUSES = new Set(['succeeded', 'partial', 'failed_terminal', 'retry_exhausted', 'cancelled'])
  const CHUNK_STATUSES = new Set(['pending', 'in_flight', 'succeeded', 'partial', 'failed_terminal', 'retry_exhausted', 'cancelled'])
  const LOOKUP_STATUSES = new Set(['pending', 'resolved', 'not_found', 'retry_exhausted', 'identity_collision', 'blocked_authorization'])
  const REFERENCE_STATUSES = new Set(['pending', 'available', 'empty', 'partial', 'missing', 'unavailable'])
  const PROVIDER_RUN_STATUSES = new Set(['idle', 'running', 'partial', 'complete', 'cancelled', 'failed', 'blocked_authorization'])
  const PROVIDER_RUN_KEYS = new Set(['runId', 'provider', 'scopeMode', 'status', 'requestCount', 'startedAt', 'finishedAt', 'adapterVersion', 'chunkSize', 'chunks', 'failedChunkIds', 'cancelledChunkIds', 'crossrefIdentityApproval', 'resumeAttemptCount'])
  const CHUNK_RECEIPT_KEYS = new Set(['chunkId', 'inputStart', 'inputEnd', 'inputPositions', 'itemCount', 'attemptCount', 'status', 'httpStatus', 'retryAfterMs', 'nextEligibleAt', 'splitReason', 'finalRequestUrlLength', 'resumedFromChunkIds', 'resolvedCount', 'notFoundCount', 'warningCodes', 'requestDescriptor', 'identityResolutionReceipts', 'referenceRecoveryReceipts', 'recoveryStage', 'recoveryOffset'])
  const REQUEST_DESCRIPTOR_KEYS = new Set(['host', 'path', 'method', 'fieldNames', 'itemCount'])
  const PROVIDER_REQUEST_RULES = {
    'Semantic Scholar': {
      host: 'api.semanticscholar.org',
      path: '/graph/v1/paper/batch',
      method: 'POST',
      maxItems: 500,
      fieldNames: ['paperId', 'externalIds', 'title', 'year', 'authors', 'referenceCount', 'references.paperId']
    },
    OpenAlex: {
      host: 'api.openalex.org',
      path: '/works',
      method: 'GET',
      maxItems: 100,
      fieldNames: ['id', 'doi', 'title', 'publication_year', 'authorships', 'primary_location', 'type', 'publication_date', 'referenced_works', 'referenced_works_count']
    },
    Crossref: {
      host: 'api.crossref.org',
      path: '/works',
      method: 'GET',
      maxItems: 1,
      fieldNames: ['DOI', 'title', 'author', 'issued', 'container-title', 'reference', 'is-referenced-by-count', 'type']
    }
  }
  const EMAIL_VALUE_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
  const MAX_DATE_MS = 8640000000000000
  const MAX_TIMER_DELAY_MS = 2147483647

  function own (object, key) {
    return Object.prototype.hasOwnProperty.call(object || {}, key)
  }

  function asNullableString (value) {
    if (value === undefined || value === null || value === '') return null
    return String(value)
  }

  function normalizeDoi (value) {
    if (value === undefined || value === null) return null
    let doi = String(value).trim()
    doi = doi.replace(/^doi:\s*/i, '')
    doi = doi.replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '')
    doi = doi.trim().toLowerCase()
    return doi || null
  }

  function isValidDoi (doi) {
    return typeof doi === 'string' && DOI_RE.test(doi)
  }

  function defaultScopeMode (enabled) {
    return enabled ? 'input-induced' : 'legacy-expanded'
  }

  function parseDoiList (value) {
    if (Array.isArray(value)) return value.map(function (item, index) {
      if (item && typeof item === 'object') return Object.assign({ inputPosition: index + 1 }, item)
      return { inputPosition: index + 1, rawDoi: item === undefined || item === null ? '' : String(item) }
    })
    return String(value === undefined || value === null ? '' : value).split(/\r?\n/).map(function (rawDoi, index) {
      return { inputPosition: index + 1, rawDoi }
    })
  }

  function extractDoiOccurrences (value) {
    const text = String(value === undefined || value === null ? '' : value)
    const nonBlankLines = text.split(/\r?\n/).map(function (line) { return line.trim() }).filter(Boolean)
    // DOI-list files are the provenance-bearing route. Parse each nonblank line before
    // applying a broad fallback scanner so legacy SICI angle brackets stay intact.
    if (nonBlankLines.length && nonBlankLines.every(function (line) { return isValidDoi(normalizeDoi(line)) })) {
      return nonBlankLines.map(normalizeDoi)
    }
    const matches = text.match(/(?:doi:\s*|https?:\/\/(?:dx\.)?doi\.org\/)?10\.\d{4,9}\/(?:(?!["'`{}\[\]])\S)+/gi) || []
    return matches.map(function (match) { return normalizeDoi(trimDoiDelimiters(match)) }).filter(isValidDoi)
  }

  function trimDoiDelimiters (value) {
    let doi = String(value || '').replace(/<\/[a-z][^>]*>$/i, '')
    doi = doi.replace(/[.,!?]+$/, '')
    while (doi.endsWith(')') && countCharacter(doi, ')') > countCharacter(doi, '(')) doi = doi.slice(0, -1)
    while (doi.endsWith('>') && countCharacter(doi, '>') > countCharacter(doi, '<')) doi = doi.slice(0, -1)
    return doi
  }

  function countCharacter (value, character) {
    return String(value).split(character).length - 1
  }

  function buildInputLedger (input) {
    const parsed = parseDoiList(input)
    const firstPositionByDoi = new Map()
    const nodeByDoi = new Map()
    const inputLedger = parsed.map(function (entry, arrayIndex) {
      const rawDoi = entry.rawDoi === undefined || entry.rawDoi === null ? '' : String(entry.rawDoi)
      const normalizedDoi = normalizeDoi(rawDoi)
      const inputPosition = Number.isInteger(entry.inputPosition) && entry.inputPosition > 0 ? entry.inputPosition : arrayIndex + 1
      const sourceRow = Number.isInteger(entry.sourceRow) ? entry.sourceRow : null
      const workId = entry.workId === undefined || entry.workId === null ? null : String(entry.workId)
      let syntaxStatus = 'valid_standard'
      let include = true
      let exclusionReason = null
      let duplicateOfPosition = null

      if (!normalizedDoi) {
        syntaxStatus = 'missing'
        include = false
        exclusionReason = 'missing_doi'
      } else if (!isValidDoi(normalizedDoi)) {
        syntaxStatus = 'invalid'
        include = false
        exclusionReason = 'invalid_doi'
      } else if (normalizedDoi.includes('<') || normalizedDoi.includes('>')) {
        syntaxStatus = 'review_legacy_sici'
      }

      const ledgerEntry = {
        inputPosition,
        sourceRow,
        workId,
        rawDoi,
        normalizedDoi,
        canonicalNodeId: include ? 'doi:' + normalizedDoi : null,
        syntaxStatus,
        include,
        duplicateOfPosition,
        exclusionReason
      }

      if (include) {
        if (firstPositionByDoi.has(normalizedDoi)) {
          ledgerEntry.duplicateOfPosition = firstPositionByDoi.get(normalizedDoi)
        } else {
          firstPositionByDoi.set(normalizedDoi, inputPosition)
          nodeByDoi.set(normalizedDoi, {
            doi: normalizedDoi,
            id: ledgerEntry.canonicalNodeId,
            inputOrder: nodeByDoi.size + 1,
            inputPositions: [],
            sourceRows: []
          })
        }
        const node = nodeByDoi.get(normalizedDoi)
        node.inputPositions.push(inputPosition)
        if (sourceRow !== null) node.sourceRows.push(sourceRow)
      }
      return ledgerEntry
    })

    const nodes = Array.from(nodeByDoi.values())
    return {
      inputLedger,
      nodes,
      includedDois: nodes.map(function (node) { return node.doi }),
      inputRows: inputLedger.length,
      uniqueIncludedDoiCount: nodes.length,
      excludedCount: inputLedger.filter(function (entry) { return !entry.include }).length
    }
  }

  function chunkByLimit (items, limit) {
    if (!Number.isInteger(limit) || limit < 1) throw new Error('chunk limit must be a positive integer')
    const chunks = []
    for (let start = 0; start < items.length; start += limit) chunks.push(items.slice(start, start + limit))
    return chunks
  }

  function splitByEncodedUrlLength (items, buildUrl, maxRequestUrlLength) {
    const maximum = maxRequestUrlLength === undefined ? 7500 : maxRequestUrlLength
    const output = []
    function add (chunk, splitContext) {
      const url = String(buildUrl(chunk))
      if (url.length <= maximum) {
        output.push({
          items: chunk,
          splitReason: splitContext ? 'encoded_url_length' : null,
          preSplitUrlLength: splitContext ? splitContext.preSplitUrlLength : null,
          finalRequestUrlLength: url.length,
          blocked: false
        })
        return
      }
      if (chunk.length === 1) {
        output.push({
          items: chunk,
          splitReason: 'encoded_url_length',
          preSplitUrlLength: url.length,
          finalRequestUrlLength: url.length,
          blocked: true
        })
        return
      }
      const middle = Math.floor(chunk.length / 2)
      const context = { preSplitUrlLength: url.length }
      add(chunk.slice(0, middle), context)
      add(chunk.slice(middle), context)
    }
    if (items.length) add(items.slice(), null)
    return output
  }

  function splitName (value) {
    const displayName = String(value || '').trim()
    if (!displayName) return { FN: '', LN: '' }
    const comma = displayName.indexOf(',')
    if (comma >= 0) return { LN: displayName.slice(0, comma).trim(), FN: displayName.slice(comma + 1).trim() }
    const space = displayName.lastIndexOf(' ')
    if (space > 0) return { FN: displayName.slice(0, space).trim(), LN: displayName.slice(space + 1).trim() }
    return { FN: '', LN: displayName }
  }

  function normalizeAuthor (rawAuthor, provider) {
    const raw = rawAuthor || {}
    if (!provider && (own(raw, 'FN') || own(raw, 'LN'))) {
      return {
        id: asNullableString(raw.id),
        FN: String(raw.FN || ''),
        LN: String(raw.LN || ''),
        orcid: asNullableString(raw.orcid || raw.ORCID),
        url: asNullableString(raw.url),
        affil: asNullableString(raw.affil || raw.affiliation)
      }
    }
    let name = ''
    let id = null
    let orcid = null
    let url = null
    let affil = null
    if (provider === 'Semantic Scholar') {
      name = raw.name || ''
      id = asNullableString(raw.authorId)
      orcid = asNullableString(raw.externalIds && raw.externalIds.ORCID)
      url = asNullableString(raw.url)
      affil = Array.isArray(raw.affiliations) ? raw.affiliations.filter(Boolean).join(', ') || null : asNullableString(raw.affiliations)
    } else if (provider === 'OpenAlex') {
      const author = raw.author || raw
      name = author.display_name || raw.display_name || ''
      id = asNullableString(author.id || raw.id)
      if (id) id = id.replace(/^https:\/\/openalex\.org\//i, '')
      orcid = asNullableString(author.orcid || raw.orcid)
      if (orcid) orcid = orcid.replace(/^https:\/\/orcid\.org\//i, '')
      const institutions = raw.institutions || author.institutions || []
      affil = Array.isArray(institutions)
        ? institutions.map(function (institution) {
          if (!institution) return null
          const label = institution.display_name || institution.name || ''
          return label ? label + (institution.country_code ? ' (' + institution.country_code + ')' : '') : null
        }).filter(Boolean).join(', ') || null
        : asNullableString(institutions)
    } else if (provider === 'Crossref') {
      name = raw.name || [raw.family, raw.given].filter(Boolean).join(', ')
      orcid = asNullableString(raw.ORCID || raw.orcid)
      if (orcid) orcid = orcid.replace(/^https:\/\/orcid\.org\//i, '')
      const affiliations = raw.affiliation
      affil = Array.isArray(affiliations)
        ? affiliations.map(function (entry) { return typeof entry === 'string' ? entry : entry && entry.name }).filter(Boolean).join(', ') || null
        : asNullableString(affiliations)
    } else {
      name = raw.name || raw.display_name || [raw.family, raw.given].filter(Boolean).join(', ')
      id = asNullableString(raw.id)
      orcid = asNullableString(raw.orcid || raw.ORCID)
      url = asNullableString(raw.url)
      affil = asNullableString(raw.affil || raw.affiliation)
    }
    const nameParts = (provider === 'Crossref' && (raw.family || raw.given))
      ? { FN: String(raw.given || ''), LN: String(raw.family || raw.name || '') }
      : splitName(name)
    return { id, FN: nameParts.FN, LN: nameParts.LN, orcid, url, affil }
  }

  function normalizeAuthors (authors, provider) {
    return Array.isArray(authors) ? authors.map(function (author) { return normalizeAuthor(author, provider) }) : []
  }

  function emptyReferenceCounts () {
    return {
      providerReported: null,
      entriesReturned: null,
      usable: null,
      internal: null,
      externalDropped: null,
      nullOrUnusableDropped: null,
      duplicateDropped: 0,
      selfLoopDropped: 0
    }
  }

  function numberOrNull (value) {
    return Number.isFinite(value) ? Number(value) : null
  }

  function compatibilityAliases (node) {
    const counts = node.referenceCounts || emptyReferenceCounts()
    node.referencesCount = counts.providerReported !== null ? counts.providerReported : counts.entriesReturned
    node.citationsCount = node.citationsCount === undefined ? null : node.citationsCount
    return node
  }

  function getLedgerModel (ledgerOrModel) {
    if (ledgerOrModel && Array.isArray(ledgerOrModel.inputLedger) && Array.isArray(ledgerOrModel.nodes)) return ledgerOrModel
    if (Array.isArray(ledgerOrModel)) return buildInputLedger(ledgerOrModel)
    if (ledgerOrModel && Array.isArray(ledgerOrModel.inputLedger)) return buildInputLedger(ledgerOrModel.inputLedger)
    return buildInputLedger([])
  }

  function reconcileProviderRecords (ledgerOrModel, providerRecords) {
    const model = getLedgerModel(ledgerOrModel)
    const inputDoiSet = new Set(model.includedDois)
    const claims = new Map()
    const lookupByDoi = {}
    const failureReasons = {}
    const warnings = []
    const records = Array.isArray(providerRecords) ? providerRecords : []
    model.includedDois.forEach(function (doi) { lookupByDoi[doi] = 'not_found' })

    records.filter(Boolean).forEach(function (record) {
      const doi = normalizeDoi(record.doi)
      if (!doi || !inputDoiSet.has(doi)) {
        warnings.push('unmatched_returned_doi')
        return
      }
      if (record.terminalStatus && record.terminalStatus !== 'resolved') {
        lookupByDoi[doi] = record.terminalStatus
        failureReasons[doi] = record.lookupFailureReason || null
        return
      }
      if (record.lookupStatus && record.lookupStatus !== 'resolved') {
        lookupByDoi[doi] = record.lookupStatus
        failureReasons[doi] = record.lookupFailureReason || null
        return
      }
      if (record.notFound) {
        lookupByDoi[doi] = 'not_found'
        return
      }
      if (!claims.has(doi)) claims.set(doi, [])
      claims.get(doi).push(Object.assign({}, record, { doi }))
    })

    const recordsByDoi = {}
    claims.forEach(function (claimRecords, doi) {
      if (claimRecords.length !== 1) {
        lookupByDoi[doi] = 'identity_collision'
        failureReasons[doi] = 'duplicate_returned_doi'
      } else {
        lookupByDoi[doi] = 'resolved'
        recordsByDoi[doi] = claimRecords[0]
      }
    })

    const doIsByProviderId = new Map()
    Object.keys(recordsByDoi).forEach(function (doi) {
      providerIdentifiers(recordsByDoi[doi]).forEach(function (providerId) {
        if (!doIsByProviderId.has(providerId)) doIsByProviderId.set(providerId, [])
        doIsByProviderId.get(providerId).push(doi)
      })
    })
    doIsByProviderId.forEach(function (dois, providerId) {
      if (dois.length < 2) return
      dois.forEach(function (doi) {
        lookupByDoi[doi] = 'identity_collision'
        failureReasons[doi] = 'provider_id_collision'
        delete recordsByDoi[doi]
      })
      warnings.push('provider_id_collision:' + providerId)
    })

    return { model, recordsByDoi, lookupByDoi, failureReasons, warnings }
  }

  function providerIdentifiers (record) {
    const identifiers = [asNullableString(record && record.providerId)]
      .concat(Array.isArray(record && record.providerIdAliases) ? record.providerIdAliases.map(asNullableString) : [])
      .filter(Boolean)
    return Array.from(new Set(identifiers))
  }

  function buildProviderIdMap (reconciled) {
    const providerIdToNodeId = new Map()
    const collisions = []
    Object.keys(reconciled.recordsByDoi || {}).forEach(function (doi) {
      if (reconciled.lookupByDoi[doi] !== 'resolved') return
      const node = reconciled.model.nodes.find(function (candidate) { return candidate.doi === doi })
      providerIdentifiers(reconciled.recordsByDoi[doi]).forEach(function (providerId) {
        if (providerIdToNodeId.has(providerId) && providerIdToNodeId.get(providerId) !== node.id) {
          collisions.push(providerId)
          providerIdToNodeId.delete(providerId)
        } else if (!collisions.includes(providerId)) {
          providerIdToNodeId.set(providerId, node.id)
        }
      })
    })
    return { providerIdToNodeId, collisions }
  }

  function makePlaceholderNode (nodeDescriptor) {
    return compatibilityAliases({
      id: nodeDescriptor.id,
      doi: nodeDescriptor.doi,
      providerId: null,
      inputOrder: nodeDescriptor.inputOrder,
      numberInSourceReferences: nodeDescriptor.inputOrder,
      inputPositions: nodeDescriptor.inputPositions.slice(),
      sourceRows: nodeDescriptor.sourceRows.slice(),
      title: '[Unresolved] ' + nodeDescriptor.doi,
      authors: [],
      type: null,
      year: null,
      date: null,
      journal: '',
      volume: null,
      issue: null,
      firstPage: null,
      lastPage: null,
      lookupStatus: 'pending',
      lookupFailureReason: null,
      referencesStatus: 'pending',
      referenceCounts: emptyReferenceCounts(),
      referencesCount: null,
      citationsCount: null,
      references: [],
      providerMetadata: {}
    })
  }

  function applyProviderRecord (node, record) {
    node.providerId = asNullableString(record.providerId)
    node.title = asNullableString(record.title) || node.title
    node.authors = normalizeAuthors(record.authors, record.provider)
    node.type = record.type === undefined ? null : record.type
    node.year = numberOrNull(record.year)
    node.date = asNullableString(record.date)
    node.journal = asNullableString(record.journal) || ''
    node.volume = asNullableString(record.volume)
    node.issue = asNullableString(record.issue)
    node.firstPage = asNullableString(record.firstPage)
    node.lastPage = asNullableString(record.lastPage)
    node.citationsCount = numberOrNull(record.citationsCount)
    node.providerMetadata = record.providerMetadata && typeof record.providerMetadata === 'object' ? JSON.parse(JSON.stringify(record.providerMetadata)) : {}
    return node
  }

  function rawReferenceValue (reference, referenceKind, provider) {
    if (reference === undefined || reference === null) return null
    if (referenceKind === 'doi') {
      if (typeof reference === 'string') return reference.trim() || null
      if (typeof reference !== 'object' || Array.isArray(reference)) return null
      const doi = reference.doi ?? reference.DOI
      return typeof doi === 'string' ? (doi.trim() || null) : null
    }
    if (typeof reference === 'string') return reference.trim() || null
    if (typeof reference !== 'object' || Array.isArray(reference)) return null
    const providerId = provider === 'Semantic Scholar'
      ? reference.paperId
      : (reference.paperId ?? reference.id ?? reference.workId)
    return typeof providerId === 'string' ? (providerId.trim() || null) : null
  }

  function classifyReferencesStatus (node) {
    if (node.lookupStatus !== 'resolved') return 'unavailable'
    const counts = node.referenceCounts
    if (counts.entriesReturned === null) return 'missing'
    if (counts.providerReported === null) return 'partial'
    if (counts.entriesReturned === 0) return counts.providerReported === 0 ? 'empty' : 'partial'
    if ((counts.nullOrUnusableDropped || 0) > 0) return 'partial'
    if (counts.providerReported !== null && counts.usable !== null && counts.providerReported !== counts.usable) return 'partial'
    return 'available'
  }

  function summarizeGraph (inputLedger, nodes, edges) {
    const summary = {
      inputRows: inputLedger.length,
      uniqueIncludedDoi: nodes.length,
      excludedNoDoi: inputLedger.filter(function (entry) { return !entry.include }).length,
      resolved: 0,
      notFound: 0,
      retryExhausted: 0,
      identityCollision: 0,
      authorizationBlocked: 0,
      referencesAvailable: 0,
      referencesEmpty: 0,
      referencesPartial: 0,
      referencesMissing: 0,
      referencesUnavailable: 0,
      internalEdges: edges.length,
      externalDropped: 0,
      nullOrUnusableDropped: 0,
      duplicateDropped: 0,
      selfLoopDropped: 0
    }
    nodes.forEach(function (node) {
      if (node.lookupStatus === 'resolved') summary.resolved++
      if (node.lookupStatus === 'not_found') summary.notFound++
      if (node.lookupStatus === 'retry_exhausted') summary.retryExhausted++
      if (node.lookupStatus === 'identity_collision') summary.identityCollision++
      if (node.lookupStatus === 'blocked_authorization') summary.authorizationBlocked++
      if (node.referencesStatus === 'available') summary.referencesAvailable++
      if (node.referencesStatus === 'empty') summary.referencesEmpty++
      if (node.referencesStatus === 'partial') summary.referencesPartial++
      if (node.referencesStatus === 'missing') summary.referencesMissing++
      if (node.referencesStatus === 'unavailable') summary.referencesUnavailable++
      const counts = node.referenceCounts || {}
      summary.externalDropped += counts.externalDropped || 0
      summary.nullOrUnusableDropped += counts.nullOrUnusableDropped || 0
      summary.duplicateDropped += counts.duplicateDropped || 0
      summary.selfLoopDropped += counts.selfLoopDropped || 0
    })
    return summary
  }

  function buildInputInducedGraph (ledgerOrModel, providerRecords, options) {
    const settings = options || {}
    const model = getLedgerModel(ledgerOrModel)
    const reconciled = reconcileProviderRecords(model, providerRecords)
    const providerMap = buildProviderIdMap(reconciled).providerIdToNodeId
    const nodes = model.nodes.map(makePlaceholderNode)
    const nodeByDoi = new Map(nodes.map(function (node) { return [node.doi, node] }))
    const inputOrderById = new Map(nodes.map(function (node) { return [node.id, node.inputOrder] }))
    const edgeSet = new Set()
    const edges = []

    if (settings.blockedAuthorizationReason) {
      nodes.forEach(function (node) {
        node.lookupStatus = 'blocked_authorization'
        node.lookupFailureReason = settings.blockedAuthorizationReason
        node.referencesStatus = 'unavailable'
        node.referenceCounts = emptyReferenceCounts()
        compatibilityAliases(node)
      })
      return {
        inputLedger: model.inputLedger,
        nodes,
        seedArticles: nodes,
        edges,
        statusSummary: summarizeGraph(model.inputLedger, nodes, edges),
        reconciliationWarnings: reconciled.warnings
      }
    }

    nodes.forEach(function (node) {
      const status = reconciled.lookupByDoi[node.doi] || 'not_found'
      node.lookupStatus = LOOKUP_STATUSES.has(status) ? status : 'retry_exhausted'
      node.lookupFailureReason = reconciled.failureReasons[node.doi] || null
      const record = reconciled.recordsByDoi[node.doi]
      if (node.lookupStatus !== 'resolved' || !record) {
        node.referencesStatus = 'unavailable'
        node.referenceCounts = emptyReferenceCounts()
        compatibilityAliases(node)
        return
      }

      applyProviderRecord(node, record)
      const referenceFieldPresent = record.referenceFieldPresent === true || Array.isArray(record.outboundReferences)
      if (!referenceFieldPresent) {
        const missingCounts = emptyReferenceCounts()
        missingCounts.providerReported = numberOrNull(record.referenceCounts && record.referenceCounts.providerReported)
        node.referenceCounts = missingCounts
        node.referencesStatus = 'missing'
        compatibilityAliases(node)
        return
      }

      const outboundReferences = Array.isArray(record.outboundReferences) ? record.outboundReferences : []
      const counts = emptyReferenceCounts()
      counts.providerReported = numberOrNull(record.referenceCounts && record.referenceCounts.providerReported)
      counts.entriesReturned = outboundReferences.length
      counts.usable = 0
      counts.internal = 0
      counts.externalDropped = 0
      counts.nullOrUnusableDropped = 0
      const seenInternalTargets = new Set()
      const referenceKind = record.referenceIdentityKind || settings.referenceIdentityKind || 'provider-id'
      outboundReferences.forEach(function (rawReference) {
        const value = rawReferenceValue(rawReference, referenceKind, record.provider)
        if (!value) {
          counts.nullOrUnusableDropped++
          return
        }
        counts.usable++
        let targetId = null
        if (referenceKind === 'doi') {
          const targetDoi = normalizeDoi(value)
          targetId = targetDoi && nodeByDoi.has(targetDoi) ? nodeByDoi.get(targetDoi).id : null
        } else {
          targetId = providerMap.get(value) || null
        }
        if (!targetId) {
          counts.externalDropped++
          return
        }
        if (targetId === node.id) {
          counts.selfLoopDropped++
          return
        }
        if (seenInternalTargets.has(targetId)) {
          counts.duplicateDropped++
          return
        }
        seenInternalTargets.add(targetId)
        counts.internal++
        node.references.push(targetId)
      })
      node.references.sort(function (left, right) { return inputOrderById.get(left) - inputOrderById.get(right) })
      node.referenceCounts = counts
      node.referencesStatus = classifyReferencesStatus(node)
      compatibilityAliases(node)
      node.references.forEach(function (target) {
        const edgeKey = node.id + '->' + target
        if (!edgeSet.has(edgeKey)) {
          edgeSet.add(edgeKey)
          edges.push({ source: node.id, target })
        }
      })
    })

    edges.sort(function (left, right) {
      return inputOrderById.get(left.source) - inputOrderById.get(right.source) || inputOrderById.get(left.target) - inputOrderById.get(right.target)
    })
    return {
      inputLedger: model.inputLedger,
      nodes,
      seedArticles: nodes,
      edges,
      statusSummary: summarizeGraph(model.inputLedger, nodes, edges),
      reconciliationWarnings: reconciled.warnings
    }
  }

  function parseRetryAfter (value, now) {
    if (value === undefined || value === null || value === '') return null
    const maxDelayMs = Math.max(0, MAX_DATE_MS - now)
    const seconds = Number(value)
    if (Number.isFinite(seconds) && seconds >= 0) {
      const milliseconds = seconds * 1000
      return Math.min(maxDelayMs, Number.isFinite(milliseconds) ? Math.round(milliseconds) : maxDelayMs)
    }
    const date = Date.parse(value)
    if (!Number.isNaN(date)) return Math.max(0, date - now)
    return null
  }

  function computeRetryDelay (attempt, options) {
    const settings = options || {}
    const now = settings.now === undefined ? Date.now() : settings.now
    const retryAfterMs = parseRetryAfter(settings.retryAfter, now)
    const baseDelayMs = settings.baseDelayMs === undefined ? 1000 : settings.baseDelayMs
    const maxComputedBackoffMs = settings.maxComputedBackoffMs === undefined ? 60000 : settings.maxComputedBackoffMs
    const jitterRatio = settings.jitterRatio === undefined ? 0.20 : settings.jitterRatio
    const minDelayMs = settings.minDelayMs === undefined ? 0 : Math.max(0, settings.minDelayMs)
    const random = settings.random || Math.random
    const maxDelayMs = Math.max(0, MAX_DATE_MS - now)
    const computed = Math.min(maxDelayMs, maxComputedBackoffMs, baseDelayMs * Math.pow(2, Math.max(0, attempt - 1)))
    const required = Math.min(maxDelayMs, Math.max(minDelayMs, retryAfterMs === null ? computed : retryAfterMs))
    const jitterMs = Math.max(0, Math.floor(required * jitterRatio * random()))
    const delayMs = Math.min(maxDelayMs, required + jitterMs)
    return {
      delayMs,
      retryAfterMs,
      nextEligibleAt: new Date(Math.min(MAX_DATE_MS, now + delayMs)).toISOString()
    }
  }

  function retryEligibilityDelay (receipts, now) {
    const currentTime = now === undefined ? Date.now() : now
    return (Array.isArray(receipts) ? receipts : []).reduce(function (longestDelay, receipt) {
      const nextEligibleAt = receipt && receipt.nextEligibleAt
      if (nextEligibleAt === undefined || nextEligibleAt === null) return longestDelay
      const eligibleAt = Date.parse(nextEligibleAt)
      if (Number.isNaN(eligibleAt)) return Infinity
      return Math.max(longestDelay, eligibleAt - currentTime)
    }, 0)
  }

  function retryableError (error) {
    const status = Number(error && (error.status || error.httpStatus))
    if (status === 429) return true
    if (error && error.retryable === false) return false
    return !status || status === 408 || status === 425 || status === 429 || (status >= 500 && status <= 599)
  }

  function newChunkReceipt (item, index) {
    const descriptor = item && typeof item === 'object' ? item : { items: [item] }
    const itemCount = Array.isArray(descriptor.items) ? descriptor.items.length : 1
    const receipt = {
      chunkId: descriptor.chunkId || 'chunk-' + (index + 1),
      inputStart: descriptor.inputStart === undefined ? null : descriptor.inputStart,
      inputEnd: descriptor.inputEnd === undefined ? null : descriptor.inputEnd,
      inputPositions: Array.isArray(descriptor.inputPositions) ? descriptor.inputPositions.slice() : [],
      itemCount,
      attemptCount: 0,
      status: 'pending',
      httpStatus: null,
      retryAfterMs: null,
      nextEligibleAt: null,
      splitReason: descriptor.splitReason || null,
      finalRequestUrlLength: descriptor.finalRequestUrlLength === undefined ? null : descriptor.finalRequestUrlLength,
      resumedFromChunkIds: Array.isArray(descriptor.resumedFromChunkIds) ? descriptor.resumedFromChunkIds.slice() : [],
      resolvedCount: 0,
      notFoundCount: 0,
      warningCodes: Array.isArray(descriptor.warningCodes) ? descriptor.warningCodes.slice() : [],
      requestDescriptor: descriptor.requestDescriptor || null
    }
    if (descriptor.recoveryStage !== undefined) receipt.recoveryStage = descriptor.recoveryStage
    if (descriptor.recoveryOffset !== undefined) receipt.recoveryOffset = descriptor.recoveryOffset
    return receipt
  }

  async function runBoundedScheduler (items, execute, options) {
    const settings = options || {}
    const maxAttempts = settings.maxAttempts === undefined ? 5 : settings.maxAttempts
    const initialDelayMs = Math.max(0, Number(settings.initialDelayMs) || 0)
    const sleep = typeof settings.sleep === 'function' ? settings.sleep : null
    const setTimer = settings.setTimeout || setTimeout
    const clearTimer = settings.clearTimeout || clearTimeout
    const now = settings.now || Date.now
    const signal = settings.signal || null
    const minIntervalMs = settings.minIntervalMs || 0
    const receipts = []
    const results = []
    let lastStartedAt = null
    let initialDelayPending = initialDelayMs > 0

    function waitSliceWithAbort (milliseconds) {
      if (!signal) {
        if (sleep) return Promise.resolve(sleep(milliseconds)).then(function () { return true })
        return new Promise(function (resolve) { setTimer(resolve, milliseconds) }).then(function () { return true })
      }
      if (signal.aborted) return Promise.resolve(false)
      if (!sleep) {
        return new Promise(function (resolve) {
          let settled = false
          let timerId = null
          const finish = function (completed) {
            if (settled) return
            settled = true
            signal.removeEventListener('abort', onAbort)
            resolve(completed)
          }
          const onAbort = function () {
            if (timerId !== null) clearTimer(timerId)
            finish(false)
          }
          signal.addEventListener('abort', onAbort, { once: true })
          timerId = setTimer(function () { finish(true) }, milliseconds)
          if (settled && timerId !== null) clearTimer(timerId)
        })
      }
      return new Promise(function (resolve, reject) {
        let settled = false
        const finish = function (completed) {
          if (settled) return
          settled = true
          signal.removeEventListener('abort', onAbort)
          resolve(completed)
        }
        const onAbort = function () { finish(false) }
        signal.addEventListener('abort', onAbort, { once: true })
        Promise.resolve(sleep(milliseconds)).then(function () { finish(true) }, function (error) {
          if (settled) return
          settled = true
          signal.removeEventListener('abort', onAbort)
          reject(error)
        })
      })
    }

    async function waitWithAbort (milliseconds) {
      let remaining = Math.min(MAX_DATE_MS, Math.max(0, Number(milliseconds) || 0))
      while (remaining > 0) {
        const slice = Math.min(remaining, MAX_TIMER_DELAY_MS)
        const completed = await waitSliceWithAbort(slice)
        if (!completed || (signal && signal.aborted)) return false
        remaining -= slice
      }
      return !(signal && signal.aborted)
    }

    for (let index = 0; index < items.length; index++) {
      const item = items[index]
      const receipt = newChunkReceipt(item, index)
      receipts.push(receipt)
      if (item && item.blocked) {
        receipt.status = 'failed_terminal'
        receipt.warningCodes.push('request_url_too_long')
        results.push({ item, receipt, error: { status: null, code: 'request_url_too_long' } })
        continue
      }
      while (!TERMINAL_CHUNK_STATUSES.has(receipt.status)) {
        if (signal && signal.aborted) {
          receipt.status = 'cancelled'
          results.push({ item, receipt, error: { code: 'cancelled' } })
          break
        }
        if (initialDelayPending) {
          initialDelayPending = false
          const completed = await waitWithAbort(initialDelayMs)
          if (!completed || (signal && signal.aborted)) {
            receipt.status = 'cancelled'
            results.push({ item, receipt, error: { code: 'cancelled' } })
            break
          }
        }
        const startedAt = now()
        if (lastStartedAt !== null && startedAt - lastStartedAt < minIntervalMs) {
          const completed = await waitWithAbort(minIntervalMs - (startedAt - lastStartedAt))
          if (!completed || (signal && signal.aborted)) {
            receipt.status = 'cancelled'
            results.push({ item, receipt, error: { code: 'cancelled' } })
            break
          }
        }
        receipt.status = 'in_flight'
        receipt.attemptCount++
        lastStartedAt = now()
        try {
          const result = await execute(item, receipt, signal)
          receipt.httpStatus = numberOrNull(result && (result.httpStatus === undefined ? result.status : result.httpStatus))
          receipt.resolvedCount = numberOrNull(result && result.resolvedCount) || 0
          receipt.notFoundCount = numberOrNull(result && result.notFoundCount) || 0
          if (result && result.partial) receipt.status = 'partial'
          else receipt.status = 'succeeded'
          results.push({ item, receipt, result })
        } catch (error) {
          receipt.httpStatus = numberOrNull(error && (error.status || error.httpStatus))
          if (signal && signal.aborted) {
            receipt.status = 'cancelled'
            results.push({ item, receipt, error })
            break
          }
          const retryable = retryableError(error)
          const rateLimited = Number(error && (error.status || error.httpStatus)) === 429
          if (retryable) {
            const delay = computeRetryDelay(receipt.attemptCount, {
              now: now(),
              retryAfter: error && error.retryAfter,
              baseDelayMs: settings.baseDelayMs,
              maxComputedBackoffMs: settings.maxComputedBackoffMs,
              minDelayMs: Math.max(1000, minIntervalMs),
              jitterRatio: settings.jitterRatio,
              random: settings.random
            })
            receipt.retryAfterMs = delay.retryAfterMs
            receipt.nextEligibleAt = delay.nextEligibleAt
            if (rateLimited || receipt.attemptCount < maxAttempts) {
              const completed = await waitWithAbort(delay.delayMs)
              if (!completed || (signal && signal.aborted)) {
                receipt.status = 'cancelled'
                results.push({ item, receipt, error: { code: 'cancelled' } })
              }
              continue
            }
          }
          if (retryable) {
            receipt.status = 'retry_exhausted'
            results.push({ item, receipt, error })
          } else {
            receipt.status = 'failed_terminal'
            results.push({ item, receipt, error })
          }
        }
      }
    }
    const terminal = receipts.every(function (receipt) { return TERMINAL_CHUNK_STATUSES.has(receipt.status) })
    const failedChunkIds = receipts.filter(function (receipt) { return ['failed_terminal', 'retry_exhausted'].includes(receipt.status) }).map(function (receipt) { return receipt.chunkId })
    const cancelledChunkIds = receipts.filter(function (receipt) { return receipt.status === 'cancelled' }).map(function (receipt) { return receipt.chunkId })
    return {
      receipts,
      results,
      failedChunkIds,
      cancelledChunkIds,
      terminal,
      status: deriveProviderRunStatus(receipts)
    }
  }

  function sanitizeGraphValue (value) {
    if (Array.isArray(value)) return value.map(sanitizeGraphValue)
    if (value && typeof value === 'object') {
      const clean = {}
      Object.keys(value).forEach(function (key) {
        if (value[key] !== undefined) clean[key] = sanitizeGraphValue(value[key])
      })
      return clean
    }
    return value
  }

  function sanitizeRequestDescriptor (descriptor) {
    if (!descriptor || typeof descriptor !== 'object' || Array.isArray(descriptor)) return descriptor
    const clean = {}
    Object.keys(descriptor).forEach(function (key) {
      if (REQUEST_DESCRIPTOR_KEYS.has(key) && descriptor[key] !== undefined) clean[key] = sanitizeGraphValue(descriptor[key])
    })
    return clean
  }

  function sanitizeChunkReceipt (receipt) {
    if (!receipt || typeof receipt !== 'object' || Array.isArray(receipt)) return receipt
    const clean = {}
    Object.keys(receipt).forEach(function (key) {
      if (!CHUNK_RECEIPT_KEYS.has(key) || receipt[key] === undefined) return
      if (key === 'requestDescriptor') clean[key] = sanitizeRequestDescriptor(receipt[key])
      else if ((key === 'identityResolutionReceipts' || key === 'referenceRecoveryReceipts') && Array.isArray(receipt[key])) clean[key] = receipt[key].map(sanitizeChunkReceipt)
      else clean[key] = sanitizeGraphValue(receipt[key])
    })
    return clean
  }

  function countRequestAttempts (receipts) {
    return (Array.isArray(receipts) ? receipts : []).reduce(function (sum, receipt) {
      const ownAttempts = Number.isInteger(receipt && receipt.attemptCount) && receipt.attemptCount >= 0 ? receipt.attemptCount : 0
      return sum + ownAttempts +
        countRequestAttempts(receipt && receipt.identityResolutionReceipts) +
        countRequestAttempts(receipt && receipt.referenceRecoveryReceipts)
    }, 0)
  }

  function sanitizeProviderRun (providerRun) {
    if (!providerRun || typeof providerRun !== 'object' || Array.isArray(providerRun)) return providerRun
    const clean = {}
    Object.keys(providerRun).forEach(function (key) {
      if (!PROVIDER_RUN_KEYS.has(key) || providerRun[key] === undefined) return
      clean[key] = key === 'chunks' && Array.isArray(providerRun[key])
        ? providerRun[key].map(sanitizeChunkReceipt)
        : sanitizeGraphValue(providerRun[key])
    })
    return clean
  }

  function sanitizeInputInducedGraph (graph) {
    function stripSensitiveIdentityFields (value) {
      if (Array.isArray(value)) return value.map(stripSensitiveIdentityFields)
      if (value && typeof value === 'object') {
        const clean = {}
        Object.keys(value).forEach(function (key) {
          if (isSensitiveIdentityKey(key) || value[key] === undefined) return
          clean[key] = stripSensitiveIdentityFields(value[key])
        })
        return clean
      }
      return value
    }
    const clean = stripSensitiveIdentityFields(graph)
    if (clean && typeof clean === 'object') {
      clean.providerRun = sanitizeProviderRun(clean.providerRun)
      if (Array.isArray(clean.seedArticles)) {
        clean.seedArticles.forEach(function (node) {
          if (node && typeof node === 'object' && !Array.isArray(node)) delete node.providerIdAliases
        })
      }
    }
    return clean
  }

  function hasOnlyAllowedKeys (value, allowedKeys) {
    return !!value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).every(function (key) { return allowedKeys.has(key) })
  }

  function isSensitiveIdentityKey (key) {
    const normalized = String(key).replace(/[_-]/g, '').toLowerCase()
    return normalized === 'authorization' || normalized === 'useragent' || normalized === 'email' || normalized.endsWith('email') || normalized === 'mailto' || normalized.endsWith('mailto') || normalized === 'apikey' || normalized.endsWith('apikey')
  }

  function hasSensitiveIdentityField (value) {
    if (Array.isArray(value)) return value.some(hasSensitiveIdentityField)
    if (value && typeof value === 'object') {
      return Object.keys(value).some(function (key) {
        return isSensitiveIdentityKey(key) || hasSensitiveIdentityField(value[key])
      })
    }
    return false
  }

  function hasSensitiveReceiptData (value) {
    if (typeof value === 'string') return EMAIL_VALUE_RE.test(value) || /(?:^|[?&])mailto=/i.test(value)
    if (Array.isArray(value)) return value.some(hasSensitiveReceiptData)
    if (value && typeof value === 'object') {
      return Object.keys(value).some(function (key) {
        return isSensitiveIdentityKey(key) || hasSensitiveReceiptData(value[key])
      })
    }
    return false
  }

  function activeChunkReceipts (chunks) {
    const superseded = new Set()
    chunks.forEach(function (chunk) {
      if (Array.isArray(chunk && chunk.resumedFromChunkIds)) chunk.resumedFromChunkIds.forEach(function (chunkId) { superseded.add(chunkId) })
    })
    return chunks.filter(function (chunk) { return chunk && !superseded.has(chunk.chunkId) })
  }

  function activeChunkIdsForStatuses (chunks, statuses) {
    return activeChunkReceipts(chunks).filter(function (chunk) {
      return statuses.has(chunk.status)
    }).map(function (chunk) { return chunk.chunkId })
  }

  function deriveProviderRunStatus (chunks) {
    const active = activeChunkReceipts(Array.isArray(chunks) ? chunks : [])
    if (!active.length) return 'idle'
    if (active.some(function (receipt) { return ['pending', 'in_flight'].includes(receipt.status) })) return 'running'
    if (active.some(function (receipt) { return receipt.status === 'cancelled' })) return 'cancelled'
    const failed = active.some(function (receipt) { return ['failed_terminal', 'retry_exhausted'].includes(receipt.status) })
    const usable = active.some(function (receipt) { return ['succeeded', 'partial'].includes(receipt.status) })
    if (failed) return usable ? 'partial' : 'failed'
    if (active.some(function (receipt) { return receipt.status === 'partial' })) return 'partial'
    return 'complete'
  }

  function validateProviderRun (providerRun, model, errors) {
    if (!providerRun || typeof providerRun !== 'object' || Array.isArray(providerRun)) return
    if (!hasOnlyAllowedKeys(providerRun, PROVIDER_RUN_KEYS)) errors.push('providerRun contains unsupported or sensitive fields')
    if (hasSensitiveReceiptData(providerRun)) errors.push('providerRun must not contain identity or API key data')
    if (!['Semantic Scholar', 'OpenAlex', 'Crossref'].includes(providerRun.provider)) errors.push('providerRun provider is invalid')
    if (providerRun.scopeMode !== 'input-induced') errors.push('providerRun scopeMode must be input-induced')
    if (!PROVIDER_RUN_STATUSES.has(providerRun.status)) errors.push('providerRun status is invalid')
    if (!Array.isArray(providerRun.chunks)) errors.push('providerRun chunks must be an array')
    if (!Array.isArray(providerRun.failedChunkIds)) errors.push('providerRun failedChunkIds must be an array')
    if (!Array.isArray(providerRun.cancelledChunkIds)) errors.push('providerRun cancelledChunkIds must be an array')
    if (!Number.isInteger(providerRun.requestCount) || providerRun.requestCount < 0) errors.push('providerRun requestCount must be a non-negative integer')
    if (providerRun.chunkSize !== undefined && providerRun.chunkSize !== null && (!Number.isInteger(providerRun.chunkSize) || providerRun.chunkSize < 1)) errors.push('providerRun chunkSize must be a positive integer or null')
    if (providerRun.crossrefIdentityApproval !== undefined && providerRun.crossrefIdentityApproval !== null && typeof providerRun.crossrefIdentityApproval !== 'boolean') errors.push('providerRun crossrefIdentityApproval must be boolean or null')

    const chunks = Array.isArray(providerRun.chunks) ? providerRun.chunks : []
    const providerRule = PROVIDER_REQUEST_RULES[providerRun.provider]
    const terminalRun = PROVIDER_RUN_STATUSES.has(providerRun.status) && !['idle', 'running'].includes(providerRun.status)
    const allowedPositions = new Set((model && model.nodes ? model.nodes : []).map(function (node) { return node.inputOrder }))
    const chunkIds = new Set()
    const primaryChunkIds = new Set()
    let allAttemptCountsValid = true

    function validateReferenceRecoveryReceipts (receipt) {
      const recoveryReceipts = receipt.referenceRecoveryReceipts
      if (recoveryReceipts === undefined) return
      if (!Array.isArray(recoveryReceipts)) {
        errors.push('referenceRecoveryReceipts must be an array')
        return
      }
      if (providerRun.provider !== 'Semantic Scholar') errors.push('referenceRecoveryReceipts are only valid for Semantic Scholar')
      if (recoveryReceipts.length && (!Array.isArray(receipt.warningCodes) || !receipt.warningCodes.includes('s2_reference_recovery'))) {
        errors.push('Semantic Scholar recovery parent requires the recovery warning')
      }
      const parentPositions = new Set(Array.isArray(receipt.inputPositions) ? receipt.inputPositions : [])
      const recoveryStateByPosition = new Map()
      recoveryReceipts.forEach(function (recoveryReceipt) {
        if (!recoveryReceipt || typeof recoveryReceipt !== 'object' || Array.isArray(recoveryReceipt)) {
          errors.push('reference recovery receipt must be an object')
          return
        }
        if (!hasOnlyAllowedKeys(recoveryReceipt, CHUNK_RECEIPT_KEYS)) errors.push('reference recovery receipt contains unsupported or sensitive fields')
        if (recoveryReceipt.identityResolutionReceipts !== undefined || recoveryReceipt.referenceRecoveryReceipts !== undefined) errors.push('reference recovery receipts cannot be nested')
        if (typeof recoveryReceipt.chunkId !== 'string' || !recoveryReceipt.chunkId) errors.push('reference recovery receipt chunkId must be a non-empty string')
        else if (chunkIds.has(recoveryReceipt.chunkId)) errors.push('chunk receipt chunkId must be unique')
        else chunkIds.add(recoveryReceipt.chunkId)
        if (!TERMINAL_CHUNK_STATUSES.has(recoveryReceipt.status)) errors.push('reference recovery receipt must be terminal')
        if (!Number.isInteger(recoveryReceipt.attemptCount) || recoveryReceipt.attemptCount < 0) {
          allAttemptCountsValid = false
          errors.push('reference recovery receipt attemptCount must be a non-negative integer')
        }
        if (recoveryReceipt.status !== 'cancelled' && recoveryReceipt.attemptCount < 1) errors.push('non-cancelled reference recovery receipts require at least one attempt')
        if (recoveryReceipt.httpStatus !== undefined && recoveryReceipt.httpStatus !== null && (!Number.isInteger(recoveryReceipt.httpStatus) || recoveryReceipt.httpStatus < 100 || recoveryReceipt.httpStatus > 599)) errors.push('reference recovery receipt httpStatus must be an HTTP status integer or null')
        if (['succeeded', 'partial'].includes(recoveryReceipt.status) && !(Number.isInteger(recoveryReceipt.httpStatus) && recoveryReceipt.httpStatus >= 200 && recoveryReceipt.httpStatus <= 299)) errors.push('succeeded or partial reference recovery receipts require HTTP 2xx')
        if (recoveryReceipt.retryAfterMs !== undefined && recoveryReceipt.retryAfterMs !== null && (!Number.isInteger(recoveryReceipt.retryAfterMs) || recoveryReceipt.retryAfterMs < 0)) errors.push('reference recovery receipt retryAfterMs must be a non-negative integer or null')
        if (recoveryReceipt.nextEligibleAt !== undefined && recoveryReceipt.nextEligibleAt !== null) {
          const eligibleAt = typeof recoveryReceipt.nextEligibleAt === 'string' ? Date.parse(recoveryReceipt.nextEligibleAt) : NaN
          if (Number.isNaN(eligibleAt) || new Date(eligibleAt).toISOString() !== recoveryReceipt.nextEligibleAt) errors.push('reference recovery receipt nextEligibleAt must be a canonical ISO timestamp or null')
        }
        if (!Number.isInteger(recoveryReceipt.resolvedCount) || recoveryReceipt.resolvedCount < 0) errors.push('reference recovery receipt resolvedCount must be a non-negative integer')
        if (!Number.isInteger(recoveryReceipt.notFoundCount) || recoveryReceipt.notFoundCount < 0) errors.push('reference recovery receipt notFoundCount must be a non-negative integer')
        if (Number.isInteger(recoveryReceipt.resolvedCount) && Number.isInteger(recoveryReceipt.notFoundCount) && Number.isInteger(recoveryReceipt.itemCount) && recoveryReceipt.resolvedCount + recoveryReceipt.notFoundCount > recoveryReceipt.itemCount) errors.push('reference recovery receipt result counts cannot exceed itemCount')
        if (!Array.isArray(recoveryReceipt.warningCodes) || recoveryReceipt.warningCodes.some(function (warningCode) { return typeof warningCode !== 'string' || !warningCode })) errors.push('reference recovery receipt warningCodes must be an array of non-empty strings')
        else if (new Set(recoveryReceipt.warningCodes).size !== recoveryReceipt.warningCodes.length) errors.push('reference recovery receipt warningCodes must be unique')
        if (recoveryReceipt.splitReason !== undefined && recoveryReceipt.splitReason !== null) errors.push('reference recovery receipt splitReason must be null')
        if (recoveryReceipt.finalRequestUrlLength !== undefined && recoveryReceipt.finalRequestUrlLength !== null && (!Number.isInteger(recoveryReceipt.finalRequestUrlLength) || recoveryReceipt.finalRequestUrlLength < 0)) errors.push('reference recovery receipt finalRequestUrlLength must be a non-negative integer or null')
        if (!Array.isArray(recoveryReceipt.resumedFromChunkIds) || recoveryReceipt.resumedFromChunkIds.length) errors.push('reference recovery receipt cannot supersede a primary receipt')

        const recoveryPositions = recoveryReceipt.inputPositions
        let positionsValid = Array.isArray(recoveryPositions) && recoveryPositions.length > 0
        let previousPosition = 0
        ;(Array.isArray(recoveryPositions) ? recoveryPositions : []).forEach(function (position) {
          if (!Number.isInteger(position) || !parentPositions.has(position) || position <= previousPosition) positionsValid = false
          previousPosition = position
        })
        if (!positionsValid) errors.push('reference recovery receipt inputPositions must be ordered, unique, and within the parent')
        if (!Number.isInteger(recoveryReceipt.itemCount) || recoveryReceipt.itemCount !== recoveryPositions?.length) errors.push('reference recovery receipt itemCount must match inputPositions')
        if (recoveryPositions?.length && (recoveryReceipt.inputStart !== recoveryPositions[0] || recoveryReceipt.inputEnd !== recoveryPositions[recoveryPositions.length - 1])) errors.push('reference recovery receipt bounds must match inputPositions')

        const stage = recoveryReceipt.recoveryStage
        if (!['batch', 'singleton_batch', 'references_page'].includes(stage)) errors.push('reference recovery receipt stage is invalid')
        const recoveryDescriptor = recoveryReceipt.requestDescriptor
        if (!recoveryDescriptor || typeof recoveryDescriptor !== 'object' || Array.isArray(recoveryDescriptor)) {
          errors.push('reference recovery receipt requestDescriptor must be an object')
          return
        }
        if (!hasOnlyAllowedKeys(recoveryDescriptor, REQUEST_DESCRIPTOR_KEYS)) errors.push('reference recovery requestDescriptor contains unsupported or sensitive fields')
        if (recoveryDescriptor.host !== 'api.semanticscholar.org') errors.push('reference recovery requestDescriptor host must be Semantic Scholar')
        if (!Array.isArray(recoveryDescriptor.fieldNames) || recoveryDescriptor.fieldNames.some(function (fieldName) { return typeof fieldName !== 'string' })) errors.push('reference recovery requestDescriptor fieldNames must be a string array')
        if (recoveryDescriptor.itemCount !== recoveryReceipt.itemCount) errors.push('reference recovery requestDescriptor itemCount must match receipt')
        if (stage === 'batch' || stage === 'singleton_batch') {
          if (recoveryDescriptor.path !== '/graph/v1/paper/batch' || recoveryDescriptor.method !== 'POST') errors.push('reference recovery batch endpoint is invalid')
          if (!sameArray(recoveryDescriptor.fieldNames, PROVIDER_REQUEST_RULES['Semantic Scholar'].fieldNames)) errors.push('reference recovery batch fields must exactly match Semantic Scholar fields')
          if (recoveryReceipt.itemCount > 500 || (stage === 'batch' && recoveryReceipt.itemCount < 2) || (stage === 'singleton_batch' && recoveryReceipt.itemCount !== 1)) errors.push('reference recovery batch size is invalid')
          if (recoveryReceipt.recoveryOffset !== undefined && recoveryReceipt.recoveryOffset !== null) errors.push('reference recovery batch offset must be null')
        }
        if (stage === 'references_page') {
          if (recoveryDescriptor.method !== 'GET' || !/^\/graph\/v1\/paper\/[^/]+\/references$/.test(recoveryDescriptor.path)) errors.push('reference recovery page endpoint is invalid')
          if (!sameArray(recoveryDescriptor.fieldNames, ['paperId'])) errors.push('reference recovery page fields must be paperId')
          if (recoveryReceipt.itemCount !== 1) errors.push('reference recovery page must map to one input')
          if (!Number.isInteger(recoveryReceipt.recoveryOffset) || recoveryReceipt.recoveryOffset < 0) errors.push('reference recovery page offset must be a non-negative integer')
        }

        if (positionsValid && ['batch', 'singleton_batch', 'references_page'].includes(stage)) {
          recoveryPositions.forEach(function (position) {
            const state = recoveryStateByPosition.get(position) || {
              batchSeen: false,
              singletonSeen: false,
              pageOffsets: []
            }
            if (stage === 'batch') {
              if (state.batchSeen) errors.push('reference recovery batch input positions must be unique within a parent')
              if (state.singletonSeen || state.pageOffsets.length) errors.push('reference recovery stages must be ordered per input position')
              state.batchSeen = true
            } else if (stage === 'singleton_batch') {
              if (state.singletonSeen) errors.push('reference recovery singleton input positions must be unique within a parent')
              if (state.pageOffsets.length) errors.push('reference recovery stages must be ordered per input position')
              state.singletonSeen = true
            } else {
              if (!state.singletonSeen) errors.push('reference recovery page requires an earlier singleton batch for the same input position')
              if (Number.isInteger(recoveryReceipt.recoveryOffset) && recoveryReceipt.recoveryOffset >= 0) {
                const priorOffset = state.pageOffsets[state.pageOffsets.length - 1]
                if ((!state.pageOffsets.length && recoveryReceipt.recoveryOffset !== 0) ||
                    (state.pageOffsets.length && recoveryReceipt.recoveryOffset <= priorOffset)) {
                  errors.push('reference recovery page offsets must start at zero and increase uniquely per input position')
                }
                state.pageOffsets.push(recoveryReceipt.recoveryOffset)
              }
            }
            recoveryStateByPosition.set(position, state)
          })
        }
      })
      if (recoveryReceipts.length) {
        let expectedParentStatus = 'succeeded'
        if (recoveryReceipts.some(function (child) { return child && child.status === 'cancelled' })) expectedParentStatus = 'cancelled'
        else if (recoveryReceipts.some(function (child) { return child && child.status === 'failed_terminal' })) expectedParentStatus = 'failed_terminal'
        else if (recoveryReceipts.some(function (child) { return child && child.status === 'retry_exhausted' })) expectedParentStatus = 'retry_exhausted'
        else if (recoveryReceipts.some(function (child) { return child && child.status === 'partial' }) || (Array.isArray(receipt.warningCodes) && receipt.warningCodes.includes('s2_reference_recovery_incomplete'))) expectedParentStatus = 'partial'
        if (receipt.status !== expectedParentStatus) errors.push('primary chunk status must reflect reference recovery receipts')
      }
    }

    chunks.forEach(function (receipt) {
      if (!receipt || typeof receipt !== 'object' || Array.isArray(receipt)) {
        errors.push('chunk receipt must be an object')
        return
      }
      if (!hasOnlyAllowedKeys(receipt, CHUNK_RECEIPT_KEYS)) errors.push('chunk receipt contains unsupported or sensitive fields')
      const priorPrimaryChunkIds = new Set(primaryChunkIds)
      if (typeof receipt.chunkId !== 'string' || !receipt.chunkId) errors.push('chunk receipt chunkId must be a non-empty string')
      else if (chunkIds.has(receipt.chunkId)) errors.push('chunk receipt chunkId must be unique')
      else {
        chunkIds.add(receipt.chunkId)
        primaryChunkIds.add(receipt.chunkId)
      }
      if (!CHUNK_STATUSES.has(receipt.status)) errors.push('chunk receipt status is invalid')
      if (receipt.recoveryStage !== undefined || receipt.recoveryOffset !== undefined) errors.push('primary chunk receipt cannot declare a recovery stage or offset')
      if (terminalRun && !TERMINAL_CHUNK_STATUSES.has(receipt.status)) errors.push('terminal providerRun cannot contain pending or in-flight chunks')
      if (receipt.httpStatus !== undefined && receipt.httpStatus !== null && (!Number.isInteger(receipt.httpStatus) || receipt.httpStatus < 100 || receipt.httpStatus > 599)) errors.push('chunk receipt httpStatus must be an HTTP status integer or null')
      if (['succeeded', 'partial'].includes(receipt.status) && !(Number.isInteger(receipt.httpStatus) && receipt.httpStatus >= 200 && receipt.httpStatus <= 299)) errors.push('succeeded or partial chunk receipts require HTTP 2xx')
      if (!Number.isInteger(receipt.attemptCount) || receipt.attemptCount < 0) {
        allAttemptCountsValid = false
        errors.push('chunk receipt attemptCount must be a non-negative integer')
      }
      if (['succeeded', 'partial'].includes(receipt.status) && receipt.attemptCount < 1) errors.push('succeeded or partial chunk receipts require at least one attempt')
      if (receipt.retryAfterMs !== undefined && receipt.retryAfterMs !== null && (!Number.isInteger(receipt.retryAfterMs) || receipt.retryAfterMs < 0)) {
        errors.push('chunk receipt retryAfterMs must be a non-negative integer or null')
      }
      if (receipt.nextEligibleAt !== undefined && receipt.nextEligibleAt !== null) {
        const eligibleAt = typeof receipt.nextEligibleAt === 'string' ? Date.parse(receipt.nextEligibleAt) : NaN
        if (Number.isNaN(eligibleAt) || new Date(eligibleAt).toISOString() !== receipt.nextEligibleAt) errors.push('chunk receipt nextEligibleAt must be a canonical ISO timestamp or null')
      }
      if (!Number.isInteger(receipt.resolvedCount) || receipt.resolvedCount < 0) errors.push('chunk receipt resolvedCount must be a non-negative integer')
      if (!Number.isInteger(receipt.notFoundCount) || receipt.notFoundCount < 0) errors.push('chunk receipt notFoundCount must be a non-negative integer')
      if (Number.isInteger(receipt.resolvedCount) && Number.isInteger(receipt.notFoundCount) && Number.isInteger(receipt.itemCount) && receipt.resolvedCount + receipt.notFoundCount > receipt.itemCount) errors.push('chunk receipt result counts cannot exceed itemCount')
      if (!Array.isArray(receipt.warningCodes) || receipt.warningCodes.some(function (warningCode) { return typeof warningCode !== 'string' || !warningCode })) errors.push('chunk receipt warningCodes must be an array of non-empty strings')
      else if (new Set(receipt.warningCodes).size !== receipt.warningCodes.length) errors.push('chunk receipt warningCodes must be unique')
      if (receipt.splitReason !== undefined && receipt.splitReason !== null && !['encoded_url_length', 'openalex_results_truncated'].includes(receipt.splitReason)) errors.push('chunk receipt splitReason is invalid')
      if (receipt.finalRequestUrlLength !== undefined && receipt.finalRequestUrlLength !== null && (!Number.isInteger(receipt.finalRequestUrlLength) || receipt.finalRequestUrlLength < 0)) errors.push('chunk receipt finalRequestUrlLength must be a non-negative integer or null')
      if (providerRun.provider === 'OpenAlex' && (!Number.isInteger(receipt.finalRequestUrlLength) || receipt.finalRequestUrlLength < 0)) errors.push('OpenAlex chunk receipts require finalRequestUrlLength')
      if (providerRun.provider === 'OpenAlex' && receipt.attemptCount > 0 && receipt.finalRequestUrlLength > 7500) errors.push('attempted OpenAlex chunk receipt exceeds the URL length limit')
      const blockedBeforeAttempt = receipt.status === 'failed_terminal' &&
        receipt.attemptCount === 0 &&
        Array.isArray(receipt.warningCodes) &&
        receipt.warningCodes.includes('request_url_too_long') &&
        Number.isInteger(receipt.finalRequestUrlLength) &&
        receipt.finalRequestUrlLength > 7500
      if (receipt.status !== 'cancelled' && receipt.attemptCount < 1 && !blockedBeforeAttempt) errors.push('non-cancelled chunk receipts require at least one attempt')

      const inputPositions = receipt.inputPositions
      let positionsValid = Array.isArray(inputPositions)
      if (!positionsValid) {
        errors.push('chunk receipt inputPositions must be an array')
      } else {
        let previousPosition = 0
        inputPositions.forEach(function (inputPosition) {
          if (!Number.isInteger(inputPosition) || !allowedPositions.has(inputPosition) || inputPosition <= previousPosition) positionsValid = false
          previousPosition = inputPosition
        })
        if (!inputPositions.length) positionsValid = false
        if (!positionsValid) errors.push('chunk receipt inputPositions must be ordered, unique, and within the input universe')
        if (!Number.isInteger(receipt.itemCount) || receipt.itemCount !== inputPositions.length) errors.push('chunk receipt itemCount must match inputPositions')
        if (inputPositions.length && (receipt.inputStart !== inputPositions[0] || receipt.inputEnd !== inputPositions[inputPositions.length - 1])) errors.push('chunk receipt inputStart/inputEnd must bound exact inputPositions')
      }
      if (!Array.isArray(receipt.resumedFromChunkIds) || receipt.resumedFromChunkIds.some(function (chunkId) { return typeof chunkId !== 'string' || !chunkId })) {
        errors.push('chunk receipt resumedFromChunkIds must be a string array')
      } else if (new Set(receipt.resumedFromChunkIds).size !== receipt.resumedFromChunkIds.length || receipt.resumedFromChunkIds.some(function (chunkId) { return !priorPrimaryChunkIds.has(chunkId) })) {
        errors.push('chunk receipt resumedFromChunkIds must reference unique earlier receipts')
      }

      const descriptor = receipt.requestDescriptor
      if (!descriptor || typeof descriptor !== 'object' || Array.isArray(descriptor)) {
        errors.push('chunk receipt requestDescriptor must be an object')
      } else {
        if (!hasOnlyAllowedKeys(descriptor, REQUEST_DESCRIPTOR_KEYS)) errors.push('requestDescriptor contains unsupported or sensitive fields')
        if (typeof descriptor.host !== 'string' || typeof descriptor.path !== 'string' || typeof descriptor.method !== 'string') errors.push('requestDescriptor host, path, and method are required')
        if (!Array.isArray(descriptor.fieldNames) || descriptor.fieldNames.some(function (fieldName) { return typeof fieldName !== 'string' })) errors.push('requestDescriptor fieldNames must be a string array')
        if (descriptor.itemCount !== receipt.itemCount) errors.push('requestDescriptor itemCount must match chunk receipt')
        if (providerRule && (descriptor.host !== providerRule.host || descriptor.path !== providerRule.path || descriptor.method !== providerRule.method)) errors.push('requestDescriptor endpoint must match provider')
        if (providerRule && receipt.itemCount > providerRule.maxItems) errors.push('chunk receipt itemCount exceeds provider batch limit')
        if (Number.isInteger(providerRun.chunkSize) && receipt.itemCount > providerRun.chunkSize) errors.push('chunk receipt itemCount exceeds providerRun chunkSize')
        if (providerRule && Array.isArray(descriptor.fieldNames) && !sameArray(descriptor.fieldNames, providerRule.fieldNames)) errors.push('requestDescriptor fieldNames must exactly match provider fields')
      }

      const identityReceipts = receipt.identityResolutionReceipts
      if (identityReceipts !== undefined && !Array.isArray(identityReceipts)) {
        errors.push('identityResolutionReceipts must be an array')
      } else if (Array.isArray(identityReceipts)) {
        if (providerRun.provider !== 'OpenAlex') errors.push('identityResolutionReceipts are only valid for OpenAlex')
        const parentPositions = new Set(Array.isArray(receipt.inputPositions) ? receipt.inputPositions : [])
        const identityPositions = new Set()
        identityReceipts.forEach(function (identityReceipt) {
          if (!identityReceipt || typeof identityReceipt !== 'object' || Array.isArray(identityReceipt)) {
            errors.push('identity resolution receipt must be an object')
            return
          }
          if (!hasOnlyAllowedKeys(identityReceipt, CHUNK_RECEIPT_KEYS)) errors.push('identity resolution receipt contains unsupported or sensitive fields')
          if (identityReceipt.identityResolutionReceipts !== undefined && (!Array.isArray(identityReceipt.identityResolutionReceipts) || identityReceipt.identityResolutionReceipts.length)) errors.push('identity resolution receipts cannot be nested')
          if (identityReceipt.referenceRecoveryReceipts !== undefined) errors.push('identity resolution receipts cannot contain reference recovery receipts')
          if (identityReceipt.recoveryStage !== undefined || identityReceipt.recoveryOffset !== undefined) errors.push('identity resolution receipt cannot declare a recovery stage or offset')
          if (typeof identityReceipt.chunkId !== 'string' || !identityReceipt.chunkId) errors.push('identity resolution receipt chunkId must be a non-empty string')
          else if (chunkIds.has(identityReceipt.chunkId)) errors.push('chunk receipt chunkId must be unique')
          else chunkIds.add(identityReceipt.chunkId)
          if (!TERMINAL_CHUNK_STATUSES.has(identityReceipt.status)) errors.push('identity resolution receipt must be terminal')
          if (!Number.isInteger(identityReceipt.attemptCount) || identityReceipt.attemptCount < 0) {
            allAttemptCountsValid = false
            errors.push('identity resolution receipt attemptCount must be a non-negative integer')
          }
          const blockedBeforeAttempt = identityReceipt.status === 'failed_terminal' &&
            identityReceipt.attemptCount === 0 &&
            Array.isArray(identityReceipt.warningCodes) &&
            identityReceipt.warningCodes.includes('request_url_too_long') &&
            Number.isInteger(identityReceipt.finalRequestUrlLength) &&
            identityReceipt.finalRequestUrlLength > 7500
          if (identityReceipt.status !== 'cancelled' && identityReceipt.attemptCount < 1 && !blockedBeforeAttempt) errors.push('non-cancelled identity resolution receipts require at least one attempt')
          if (identityReceipt.httpStatus !== undefined && identityReceipt.httpStatus !== null && (!Number.isInteger(identityReceipt.httpStatus) || identityReceipt.httpStatus < 100 || identityReceipt.httpStatus > 599)) errors.push('identity resolution receipt httpStatus must be an HTTP status integer or null')
          if (['succeeded', 'partial'].includes(identityReceipt.status) && !(Number.isInteger(identityReceipt.httpStatus) && identityReceipt.httpStatus >= 200 && identityReceipt.httpStatus <= 299)) errors.push('succeeded or partial identity resolution receipts require HTTP 2xx')
          if (identityReceipt.retryAfterMs !== undefined && identityReceipt.retryAfterMs !== null && (!Number.isInteger(identityReceipt.retryAfterMs) || identityReceipt.retryAfterMs < 0)) errors.push('identity resolution receipt retryAfterMs must be a non-negative integer or null')
          if (!Number.isInteger(identityReceipt.resolvedCount) || identityReceipt.resolvedCount < 0) errors.push('identity resolution receipt resolvedCount must be a non-negative integer')
          if (!Number.isInteger(identityReceipt.notFoundCount) || identityReceipt.notFoundCount < 0) errors.push('identity resolution receipt notFoundCount must be a non-negative integer')
          if (Number.isInteger(identityReceipt.resolvedCount) && Number.isInteger(identityReceipt.notFoundCount) && identityReceipt.resolvedCount + identityReceipt.notFoundCount > 1) errors.push('identity resolution receipt result counts cannot exceed one')
          if (!Array.isArray(identityReceipt.warningCodes) || identityReceipt.warningCodes.some(function (warningCode) { return typeof warningCode !== 'string' || !warningCode })) errors.push('identity resolution receipt warningCodes must be an array of non-empty strings')
          else if (new Set(identityReceipt.warningCodes).size !== identityReceipt.warningCodes.length) errors.push('identity resolution receipt warningCodes must be unique')
          if (identityReceipt.splitReason !== undefined && identityReceipt.splitReason !== null) errors.push('identity resolution receipt splitReason must be null')
          if (!Number.isInteger(identityReceipt.finalRequestUrlLength) || identityReceipt.finalRequestUrlLength < 0) errors.push('identity resolution receipt finalRequestUrlLength must be a non-negative integer')
          if (identityReceipt.attemptCount > 0 && identityReceipt.finalRequestUrlLength > 7500) errors.push('attempted identity resolution receipt exceeds the URL length limit')
          if (identityReceipt.nextEligibleAt !== undefined && identityReceipt.nextEligibleAt !== null) {
            const eligibleAt = typeof identityReceipt.nextEligibleAt === 'string' ? Date.parse(identityReceipt.nextEligibleAt) : NaN
            if (Number.isNaN(eligibleAt) || new Date(eligibleAt).toISOString() !== identityReceipt.nextEligibleAt) errors.push('identity resolution receipt nextEligibleAt must be a canonical ISO timestamp or null')
          }
          const identityPosition = Array.isArray(identityReceipt.inputPositions) && identityReceipt.inputPositions.length === 1 ? identityReceipt.inputPositions[0] : null
          if (!Number.isInteger(identityPosition) || !allowedPositions.has(identityPosition) || !parentPositions.has(identityPosition)) errors.push('identity resolution receipt must map to one parent input position')
          else if (identityPositions.has(identityPosition)) errors.push('identity resolution receipt input positions must be unique within a parent')
          else identityPositions.add(identityPosition)
          if (identityReceipt.itemCount !== 1 || identityReceipt.inputStart !== identityReceipt.inputPositions?.[0] || identityReceipt.inputEnd !== identityReceipt.inputPositions?.[0]) errors.push('identity resolution receipt bounds must match its input position')
          if (!Array.isArray(identityReceipt.resumedFromChunkIds) || identityReceipt.resumedFromChunkIds.length) errors.push('identity resolution receipt cannot supersede a primary receipt')
          const identityDescriptor = identityReceipt.requestDescriptor
          const inputNode = (model && model.nodes ? model.nodes : []).find(function (node) { return node.inputOrder === identityReceipt.inputPositions?.[0] })
          const expectedPath = inputNode ? new URL('https://api.openalex.org/works/' + encodeURIComponent('https://doi.org/' + inputNode.doi)).pathname : null
          if (!identityDescriptor || typeof identityDescriptor !== 'object' || Array.isArray(identityDescriptor)) {
            errors.push('identity resolution receipt requestDescriptor must be an object')
          } else {
            if (!hasOnlyAllowedKeys(identityDescriptor, REQUEST_DESCRIPTOR_KEYS)) errors.push('identity resolution requestDescriptor contains unsupported or sensitive fields')
            if (identityDescriptor.host !== 'api.openalex.org' || identityDescriptor.method !== 'GET' || identityDescriptor.path !== expectedPath) errors.push('identity resolution requestDescriptor must match the exact OpenAlex DOI endpoint')
            if (!Array.isArray(identityDescriptor.fieldNames) || identityDescriptor.fieldNames.some(function (fieldName) { return typeof fieldName !== 'string' })) errors.push('identity resolution requestDescriptor fieldNames must be a string array')
            else if (!sameArray(identityDescriptor.fieldNames, descriptor?.fieldNames)) errors.push('identity resolution requestDescriptor fieldNames must match the parent')
            else if (!sameArray(identityDescriptor.fieldNames, PROVIDER_REQUEST_RULES.OpenAlex.fieldNames)) errors.push('identity resolution requestDescriptor fieldNames must exactly match OpenAlex fields')
            if (identityDescriptor.itemCount !== 1) errors.push('identity resolution requestDescriptor itemCount must be one')
          }
        })
        if (identityReceipts.length) {
          let expectedParentStatus = 'succeeded'
          if (identityReceipts.some(function (child) { return child && child.status === 'cancelled' })) expectedParentStatus = 'cancelled'
          else if (identityReceipts.some(function (child) { return child && child.status === 'failed_terminal' })) expectedParentStatus = 'failed_terminal'
          else if (identityReceipts.some(function (child) { return child && child.status === 'retry_exhausted' })) expectedParentStatus = 'retry_exhausted'
          else if (identityReceipts.some(function (child) { return child && child.status === 'partial' })) expectedParentStatus = 'partial'
          if (receipt.status !== expectedParentStatus) errors.push('primary chunk status must reflect identity resolution receipts')
        }
      }
      validateReferenceRecoveryReceipts(receipt)
    })

    const receiptById = new Map(chunks.filter(function (receipt) {
      return receipt && typeof receipt.chunkId === 'string'
    }).map(function (receipt) {
      return [receipt.chunkId, receipt]
    }))
    const truncationChildrenByParent = new Map()
    chunks.forEach(function (receipt) {
      if (!receipt || receipt.splitReason !== 'openalex_results_truncated') return
      if (providerRun.provider !== 'OpenAlex') errors.push('response-truncation splits are only valid for OpenAlex')
      if (!Array.isArray(receipt.resumedFromChunkIds) || receipt.resumedFromChunkIds.length !== 1) {
        errors.push('response-truncation split receipt must reference exactly one parent')
        return
      }
      const parentId = receipt.resumedFromChunkIds[0]
      const parent = receiptById.get(parentId)
      if (!parent) return
      if (parent.status !== 'partial' || !(Number.isInteger(parent.httpStatus) && parent.httpStatus >= 200 && parent.httpStatus <= 299) || !Array.isArray(parent.warningCodes) || !parent.warningCodes.includes('openalex_results_truncated')) {
        errors.push('response-truncation split parent must be an HTTP 2xx partial receipt with the truncation warning')
      }
      if (parent.resolvedCount !== 0 || parent.notFoundCount !== 0) errors.push('response-truncation split parent must not claim resolved or not-found results')
      const parentPositions = Array.isArray(parent.inputPositions) ? parent.inputPositions : []
      const childPositions = Array.isArray(receipt.inputPositions) ? receipt.inputPositions : []
      if (!childPositions.length || childPositions.length >= parentPositions.length || childPositions.some(function (position) { return !parentPositions.includes(position) })) {
        errors.push('response-truncation split positions must be a strict subset of the parent')
      }
      if (!sameArray(receipt.requestDescriptor?.fieldNames, parent.requestDescriptor?.fieldNames) || receipt.requestDescriptor?.host !== parent.requestDescriptor?.host || receipt.requestDescriptor?.path !== parent.requestDescriptor?.path || receipt.requestDescriptor?.method !== parent.requestDescriptor?.method) {
        errors.push('response-truncation split requestDescriptor must match the parent')
      }
      if (!truncationChildrenByParent.has(parentId)) truncationChildrenByParent.set(parentId, [])
      truncationChildrenByParent.get(parentId).push(receipt)
    })
    chunks.forEach(function (receipt) {
      if (!receipt || !Array.isArray(receipt.warningCodes) || !receipt.warningCodes.includes('openalex_results_truncated')) return
      const children = truncationChildrenByParent.get(receipt.chunkId) || []
      if (Array.isArray(receipt.identityResolutionReceipts) && receipt.identityResolutionReceipts.length) {
        errors.push('OpenAlex truncation parent cannot contain identity resolution receipts')
      }
      if (providerRun.provider !== 'OpenAlex' || receipt.status !== 'partial' || children.length !== 2) {
        errors.push('OpenAlex truncation warning requires exactly two direct split receipts')
        return
      }
      const parentPositions = (receipt.inputPositions || []).slice()
      const middle = Math.floor(parentPositions.length / 2)
      const expectedHalves = [parentPositions.slice(0, middle), parentPositions.slice(middle)]
      if (!sameArray(children[0].inputPositions || [], expectedHalves[0]) || !sameArray(children[1].inputPositions || [], expectedHalves[1])) {
        errors.push('response-truncation split receipts must be the exact ordered halves of the parent positions')
      }
    })

    if (Array.isArray(providerRun.failedChunkIds) && Array.isArray(providerRun.cancelledChunkIds)) {
      const expectedFailedChunkIds = activeChunkIdsForStatuses(chunks, new Set(['failed_terminal', 'retry_exhausted']))
      const expectedCancelledChunkIds = activeChunkIdsForStatuses(chunks, new Set(['cancelled']))
      if (!sameArray(providerRun.failedChunkIds, expectedFailedChunkIds)) errors.push('providerRun failedChunkIds must match active failed terminal receipts')
      if (!sameArray(providerRun.cancelledChunkIds, expectedCancelledChunkIds)) errors.push('providerRun cancelledChunkIds must match active cancelled receipts')
    }
    if (chunks.length || ['idle', 'running'].includes(providerRun.status)) {
      const expectedStatus = deriveProviderRunStatus(chunks)
      if (providerRun.status !== expectedStatus) errors.push('providerRun status must match active chunk receipts')
    }
    if (terminalRun && providerRun.status !== 'blocked_authorization') {
      if (!chunks.length) {
        if (providerRun.status !== 'failed') errors.push('terminal providerRun without receipts must be a run-level failure')
      } else {
        const activePositions = activeChunkReceipts(chunks).flatMap(function (receipt) { return receipt.inputPositions || [] }).sort(function (left, right) { return left - right })
        const expectedPositions = Array.from(allowedPositions).sort(function (left, right) { return left - right })
        if (!sameArray(activePositions, expectedPositions)) errors.push('active chunk receipts must cover every input position exactly once')
      }
    }
    if (allAttemptCountsValid && Number.isInteger(providerRun.requestCount) && providerRun.requestCount !== countRequestAttempts(chunks)) errors.push('providerRun requestCount must equal all request attempt counts')
    if (providerRun.status === 'blocked_authorization' && (chunks.length || providerRun.requestCount || (providerRun.failedChunkIds || []).length || (providerRun.cancelledChunkIds || []).length)) errors.push('blocked authorization runs must have zero requests and chunks')
  }

  function sameArray (left, right) {
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length && left.every(function (value, index) { return value === right[index] })
  }

  function hasUndefinedLiteral (value) {
    if (value === 'undefined') return true
    if (Array.isArray(value)) return value.some(hasUndefinedLiteral)
    if (value && typeof value === 'object') return Object.keys(value).some(function (key) { return hasUndefinedLiteral(value[key]) })
    return false
  }

  function validateInputInducedGraph (graph) {
    const errors = []
    if (!graph || typeof graph !== 'object') return { valid: false, errors: ['graph must be an object'] }
    if (graph.scopeMode !== 'input-induced') errors.push('scopeMode must be input-induced')
    if (graph.schemaVersion !== 2) errors.push('schemaVersion must be 2')
    if (!graph.source || graph.source.id !== null) errors.push('source.id must be null for input-induced graphs')
    if (!Array.isArray(graph.inputLedger)) errors.push('inputLedger must be an array')
    if (!Array.isArray(graph.seedArticles)) errors.push('seedArticles must be an array')
    if (!Array.isArray(graph.citedArticles) || graph.citedArticles.length) errors.push('citedArticles must be an empty array')
    if (!Array.isArray(graph.citingArticles) || graph.citingArticles.length) errors.push('citingArticles must be an empty array')
    if (!graph.providerRun || typeof graph.providerRun !== 'object') errors.push('providerRun must be an object')
    if (!['Semantic Scholar', 'OpenAlex', 'Crossref'].includes(graph.API)) errors.push('graph API is invalid')
    if (graph.providerRun && graph.API !== graph.providerRun.provider) errors.push('graph API must match providerRun provider')
    if (!graph.statusSummary || typeof graph.statusSummary !== 'object') errors.push('statusSummary must be an object')
    if (hasUndefinedLiteral(graph)) errors.push('graph must not contain the literal string undefined')
    if (hasSensitiveIdentityField(graph)) errors.push('input-induced graph must not persist identity or API key fields')

    const model = Array.isArray(graph.inputLedger) ? buildInputLedger(graph.inputLedger) : null
    if (model && graph.source && !sameArray(graph.source.references, model.includedDois)) errors.push('source.references must match ordered included ledger DOIs')
    if (graph.source && !Array.isArray(graph.source.citations)) errors.push('source.citations must be an empty array')
    if (graph.source && Array.isArray(graph.source.citations) && graph.source.citations.length) errors.push('source.citations must be an empty array')

    const nodes = Array.isArray(graph.seedArticles) ? graph.seedArticles : []
    if (model && nodes.length !== model.nodes.length) errors.push('seedArticles must match unique included ledger DOI count')
    const ids = new Set()
    const inputOrderById = new Map(nodes.map(function (node) { return [node && node.id, node && node.inputOrder] }))
    nodes.forEach(function (node, index) {
      const expected = model && model.nodes[index]
      if (node && own(node, 'providerIdAliases')) errors.push('providerIdAliases must not be persisted on graph nodes')
      if (!node || node.id !== 'doi:' + node.doi) errors.push('node has invalid canonical DOI identity')
      if (ids.has(node && node.id)) errors.push('duplicate node identity')
      ids.add(node && node.id)
      if (!Number.isInteger(node && node.inputOrder) || node.inputOrder < 1) errors.push('node inputOrder must be 1-based')
      if (node && node.numberInSourceReferences !== node.inputOrder) errors.push('numberInSourceReferences must equal inputOrder')
      if (expected && (!node || node.id !== expected.id || node.doi !== expected.doi || node.inputOrder !== expected.inputOrder)) errors.push('seedArticles must match ordered ledger node identities')
      if (expected && (!sameArray(node && node.inputPositions, expected.inputPositions) || !sameArray(node && node.sourceRows, expected.sourceRows))) errors.push('seedArticles must preserve ledger provenance')
      if (!LOOKUP_STATUSES.has(node && node.lookupStatus)) errors.push('invalid lookupStatus')
      if (!REFERENCE_STATUSES.has(node && node.referencesStatus)) errors.push('invalid referencesStatus')
      if (!Array.isArray(node && node.references)) errors.push('node references must be an array')
      if (node && Array.isArray(node.references) && new Set(node.references).size !== node.references.length) errors.push('node references must not contain duplicates')
      if (node && Array.isArray(node.references)) node.references.forEach(function (target) {
        if (!ids.has(target) && !nodes.some(function (candidate) { return candidate.id === target })) errors.push('reference points outside input universe')
        if (target === node.id) errors.push('self-loop reference')
      })
      if (node && Array.isArray(node.references) && !sameArray(node.references, node.references.slice().sort(function (left, right) { return inputOrderById.get(left) - inputOrderById.get(right) }))) errors.push('node references must be ordered by target inputOrder')
    })
    const derivedEdges = nodes.flatMap(function (node) {
      return Array.isArray(node && node.references) ? node.references.map(function (target) { return { source: node.id, target } }) : []
    }).sort(function (left, right) {
      return inputOrderById.get(left.source) - inputOrderById.get(right.source) || inputOrderById.get(left.target) - inputOrderById.get(right.target)
    })
    if (graph.edges !== undefined && !Array.isArray(graph.edges)) errors.push('edges must be an array when present')
    if (Array.isArray(graph.edges)) graph.edges.forEach(function (edge) {
      if (!ids.has(edge.source) || !ids.has(edge.target)) errors.push('edge endpoint outside input universe')
      if (edge.source === edge.target) errors.push('self-loop edge')
    })
    if (Array.isArray(graph.edges) && (graph.edges.length !== derivedEdges.length || graph.edges.some(function (edge, index) { return edge.source !== derivedEdges[index].source || edge.target !== derivedEdges[index].target }))) errors.push('edges must exactly match canonical node references')
    if (graph.providerRun && typeof graph.providerRun === 'object') validateProviderRun(graph.providerRun, model, errors)
    if (graph.statusSummary && typeof graph.statusSummary === 'object') {
      const derivedSummary = model ? summarizeGraph(model.inputLedger, nodes, derivedEdges) : null
      const lookupKeys = ['resolved', 'notFound', 'retryExhausted', 'identityCollision', 'authorizationBlocked']
      const referenceKeys = ['referencesAvailable', 'referencesEmpty', 'referencesPartial', 'referencesMissing', 'referencesUnavailable']
      lookupKeys.concat(referenceKeys).forEach(function (key) {
        if (!Number.isInteger(graph.statusSummary[key]) || graph.statusSummary[key] < 0) errors.push('statusSummary ' + key + ' must be a non-negative integer')
      })
      const terminalRun = graph.providerRun && !['idle', 'running'].includes(graph.providerRun.status)
      if (terminalRun && lookupKeys.every(function (key) { return Number.isInteger(graph.statusSummary[key]) }) && lookupKeys.reduce(function (sum, key) { return sum + graph.statusSummary[key] }, 0) !== nodes.length) errors.push('terminal lookup status totals must equal node count')
      if (terminalRun && referenceKeys.every(function (key) { return Number.isInteger(graph.statusSummary[key]) }) && referenceKeys.reduce(function (sum, key) { return sum + graph.statusSummary[key] }, 0) !== nodes.length) errors.push('terminal references status totals must equal node count')
      if (derivedSummary && Object.keys(derivedSummary).some(function (key) { return graph.statusSummary[key] !== derivedSummary[key] })) errors.push('statusSummary must match canonical node state')
      if (graph.providerRun && graph.providerRun.status === 'complete' && (graph.statusSummary.retryExhausted || graph.statusSummary.identityCollision || graph.statusSummary.authorizationBlocked)) errors.push('complete providerRun requires zero terminal lookup failures or collisions')
    }
    return { valid: errors.length === 0, errors: Array.from(new Set(errors)) }
  }

  function migrateGraph (graph) {
    let migrated = sanitizeGraphValue(JSON.parse(JSON.stringify(graph)))
    if (!migrated.scopeMode) {
      migrated.scopeMode = 'legacy-expanded'
      if (!migrated.schemaVersion) migrated.schemaVersion = 1
      return migrated
    }
    if (!['legacy-expanded', 'input-induced'].includes(migrated.scopeMode)) throw new Error('Invalid scopeMode: ' + migrated.scopeMode)
    if (migrated.scopeMode === 'legacy-expanded') {
      if (!migrated.schemaVersion) migrated.schemaVersion = 1
      return migrated
    }
    if (migrated.schemaVersion !== 2) throw new Error('input-induced graphs require schemaVersion 2')
    migrated = sanitizeInputInducedGraph(migrated)
    migrated.seedArticles = Array.isArray(migrated.seedArticles) ? migrated.seedArticles.map(function (node) {
      node.referenceCounts = Object.assign(emptyReferenceCounts(), node.referenceCounts || {})
      node.authors = normalizeAuthors(node.authors)
      node.references = Array.isArray(node.references) ? node.references.slice() : node.references
      node.citationsCount = numberOrNull(node.citationsCount)
      return compatibilityAliases(node)
    }) : []
    const validation = validateInputInducedGraph(migrated)
    if (!validation.valid) throw new Error('Invalid input-induced graph: ' + validation.errors.join('; '))
    return migrated
  }

  return {
    normalizeDoi,
    isValidDoi,
    defaultScopeMode,
    parseDoiList,
    extractDoiOccurrences,
    buildInputLedger,
    chunkByLimit,
    splitByEncodedUrlLength,
    normalizeAuthor,
    normalizeAuthors,
    emptyReferenceCounts,
    compatibilityAliases,
    classifyReferencesStatus,
    reconcileProviderRecords,
    buildProviderIdMap,
    buildInputInducedGraph,
    computeRetryDelay,
    retryEligibilityDelay,
    countRequestAttempts,
    activeChunkIdsForStatuses,
    deriveProviderRunStatus,
    runBoundedScheduler,
    migrateGraph,
    validateInputInducedGraph,
    sanitizeGraphValue,
    hasUndefinedLiteral
  }
})
