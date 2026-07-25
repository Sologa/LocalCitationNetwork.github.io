/* Local Citation Network (GPL-3) */
/* by Tim Woelfle */
/* https://LocalCitationNetwork.github.io */

/* global fetch, localStorage, Blob, vis, Vue, Buefy, InducedNetwork */

'use strict'

const localCitationNetworkVersion = 1.32
// Rollback switch for new source-free DOI lists. Saved schema v2 graphs still load.
const ENABLE_INPUT_INDUCED = true

const arrSum = arr => arr.reduce((a, b) => a + b, 0)
const arrAvg = arr => arrSum(arr) / arr.length

function inputFileDois (text, scopeMode) {
  if (scopeMode === 'input-induced') return InducedNetwork.extractDoiOccurrences(text)
  // Preserve legacy-expanded scanning and de-duplication unchanged for rollback compatibility.
  return Array.from(new Set(text.match(/10\.\d{4,9}\/[-._;()/:A-Z0-9]+[-_()/:A-Z0-9]+/gi) || [])).map(doi => doi.toUpperCase())
}

// https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Object/freeze#examples
function deepSeal (object) {
  if (typeof object !== 'object') return object

  for (const name of Reflect.ownKeys(object)) {
    const value = object[name]

    if ((value && typeof value === 'object') || typeof value === 'function') {
      deepSeal(value)
    }
  }

  return Object.seal(object)
}

function deepMerge (target, source) {
  // Create deep copies of target and source
  const targetCopy = JSON.parse(JSON.stringify(target))
  const sourceCopy = JSON.parse(JSON.stringify(source))

  function merge (target, source) {
    for (const key in source) {
      if (source.hasOwnProperty(key)) {
        if (source[key] instanceof Object && !Array.isArray(source[key])) {
          if (!target[key]) Object.assign(target, { [key]: {} })
          merge(target[key], source[key])
        } else {
          Object.assign(target, { [key]: source[key] })
        }
      }
    }
    return target
  }

  return merge(targetCopy, sourceCopy)
}

/* Semantic Scholar API */
// https://api.semanticscholar.org/api-docs/graph#tag/paper

async function semanticScholarWrapper (ids, responseFunction, phase, retrieveCitedArticles = 0, retrieveCitingArticles = 0, getReferenceContexts = false) {
  const retrieveAllCited = retrieveCitedArticles === Infinity
  const retrieveAllCiting = retrieveCitingArticles === Infinity

  const retrieveTopCiting = retrieveCitingArticles && !retrieveAllCiting

  let responses = []

  ids = ids.map(id => {
    if (!id) return undefined
    else if (!isNaN(id)) return 'pmid:' + id
    else return id
  })

  let selectFields = 'title,venue,year,externalIds,abstract,referenceCount,citationCount,publicationTypes,publicationDate,journal'

  // Use "references" / "citations" API endpoints instead of a a single query for each reference / citation for "Retrieve references / citations: All" (faster)
  if ((phase === 'references' && retrieveAllCited) || (phase === 'citations' && retrieveAllCiting)) {
    let offset, response

    // Cannot get author affiliations and external IDs (e.g. ORCID) on references / citations endpoints
    selectFields += ',authors'

    ids = ids.filter(Boolean)
    vm.isLoadingTotal = ids.length
    for (const i of Array(ids.length).keys()) {
      const id = ids[i]
      response = undefined
      vm.isLoadingIndex = i
      offset = 0
      while (offset !== undefined) {
        response = await semanticScholarPaper(id + '/' + phase + '?limit=1000&offset=' + offset + '&fields=' + selectFields, { headers: { 'x-api-key': vm.semanticScholarAPIKey } })
        offset = response.next
        response = response.data.map(x => x.citedPaper || x.citingPaper) // citedPaper for references, citingPaper for citations
        // Semantic Scholar doesn't provide references & citations lists for citations & references endpoint
        // That's why for S2: All Citing (i.e. citations) always only have one reference and All Cited (i.e. references) only have one citation (the one that called them), which are merged in responseToArray during de-duplication
        // response can be null in case of placeholders in id-list
        if (phase === 'citations' && response) {
          response = response.map(x => { x.references = [{ paperId: id }]; return x })
        }
        // This is not needed, as computed.referencedCiting only relies on references arrays
        /* else { // must be (phase === 'references')
          response = response.map(x => { x.citations = [{ paperId: id }]; return x })
        } */
        responses = responses.concat(response)
      }
    }
    // For phase 'input' and Top Citing (i.e. retrieveCitingArticles > 0 but not retrieveAllCiting) load seed articles one by one in order to retrieve proper citations fields to calculate Top Citing ids
    // With batch endpoint (below), there is a maximum of 9999 citations in total, which leads to incorrect Top Citing (compare https://github.com/allenai/s2-folks/issues/199)
    // However, single API calls are currently always blocked by 429 responses, even with 15s waits, which is why this part is commented out
  /* } else if (phase === 'input' && retrieveTopCiting) {
    let response

    // These fields cannot be retrieved on references / citations endpoints
    selectFields += ',authors.externalIds,authors.name,authors.affiliations,references.paperId,tldr,citations.paperId'

    vm.isLoadingTotal = ids.length
    for (const i of Array(ids.length).keys()) {
      await new Promise(resolve => setTimeout(resolve, 15000)) // Wait a bit to be nice to server
      response = undefined
      vm.isLoadingIndex = i
      if (ids[i]) {
        // Careful: Citation results are incomplete when a paper is cited by >1000 (current upper-limit of S2), use "API options => Retrieve citations => All" for completeness
        response = await semanticScholarPaper(ids[i] + '?fields=' + selectFields)
      }
      responses = responses.concat(response)
    }
    vm.isLoadingTotal = 0 */
  // Phase 'source' / 'input' && retrieveAllCiting / 'references' && !retrieveAllCited (i.e. Top Cited only) / 'citations' && !retrieveAllCiting (i.e. Top Citing only)
  // Use batch endpoint (https://api.semanticscholar.org/api-docs/graph#tag/Paper-Data/operation/post_graph_get_papers)
  } else {
    // These fields cannot be retrieved on references / citations endpoints
    selectFields += ',authors.externalIds,authors.name,authors.affiliations,references.paperId,tldr'
    // Get citations ids for seed articles for Top Citing
    if (['source', 'input'].includes(phase) && retrieveTopCiting) selectFields += ',citations.paperId'

    // Batch endpoint allows max. 500 ids and 9999 citations at the same time
    responses = await semanticScholarPaper('batch?fields=' + selectFields, { method: 'POST', headers: { 'x-api-key': vm.semanticScholarAPIKey }, body: JSON.stringify({ ids: ids.filter(Boolean) }) })
    // Get referenceContexts for source
    if (phase === 'source' && getReferenceContexts) {
      const referenceContexts = await semanticScholarPaper(ids[0] + '/references?limit=1000&fields=paperId,contexts')
      if (referenceContexts) responses[0].referenceContexts = referenceContexts
    }
    // Add placeholders for missing items from batch response
    // ?. because empty batch API call (e.g. "Retrieve references: None") doesn't return array
    responses = responses?.map((e, i) => (e === null) ? { title: 'Missing: ' + ids[i] + ' (id not found in S2)', placeholderForId: ids[i] } : e)
  }

  // Some S2 responses don't have S2 ids, remove them for now (except placeholders)
  responses = responses.filter(response => response.paperId || response.placeholderForId)

  vm.isLoadingTotal = 0
  responseFunction(responses)
}

function semanticScholarPaper (suffix, init = undefined) {
  return fetch('https://api.semanticscholar.org/graph/v1/paper/' + suffix, init).then(response => {
    if (!response.ok) throw (response)
    return response.json()
  }).catch(async function (response) {
    // "Too Many Requests" errors (status 429) are unfortunately sometimes sent with wrong CORS header and thus cannot be distinguished from generic network errors
    if (response.status === 429 || typeof response.statusText !== 'string') {
      if (response.status === 429) vm.errorMessage('Semantic Scholar (S2) reports too rapid requests. Waiting 2 minutes...')
      else vm.errorMessage('Semantic Scholar (S2) not reachable, probably too rapid requests. Waiting 2 minutes...')
      await new Promise(resolve => setTimeout(resolve, 120000))
      return semanticScholarPaper(suffix, init)
    }
    const id = suffix.replace(/\?.*/, '')
    vm.errorMessage('Error while processing data through Semantic Scholar API for ' + id + ': ' + response.statusText + ' (' + response.status + ')')
    // Add placeholders for missing items with reason
    return { title: 'Missing: ' + id + ' (' + response.statusText + ', ' + response.status + ')', placeholderForId: id }
  })
}

function semanticScholarResponseToArticleArray (data) {
  return data.filter(Boolean).map(article => {
    const doi = article.externalIds?.DOI?.toUpperCase()

    return {
      id: article.paperId,
      numberInSourceReferences: data.indexOf(article) + 1,
      doi,
      type: article.publicationTypes,
      title: (article.title || '').replace(/\s+|<br>/g, ' ').trim(),
      authors: (article.authors || []).map(author => {
        const cutPoint = (author.name.lastIndexOf(',') !== -1) ? author.name.lastIndexOf(',') : author.name.lastIndexOf(' ')
        return {
          id: author.authorId,
          orcid: author.externalIds?.ORCID,
          url: author.url,
          LN: author.name.substr(cutPoint + 1),
          FN: author.name.substr(0, cutPoint),
          affil: (author.affiliations || []).join(', ') || undefined
        }
      }),
      year: article.year,
      date: article.publicationDate,
      journal: article.journal?.name || article.venue,
      volume: article.journal?.volume?.trim(),
      firstPage: article.journal?.pages?.split('-')?.[0]?.trim(),
      lastPage: article.journal?.pages?.split('-')?.[1]?.trim(),
      references: article.references?.map(x => x.paperId),
      referencesCount: article.referenceCount,
      citations: article.citations?.map(x => x.paperId).filter(Boolean),
      citationsCount: article.citationCount,
      abstract: article.abstract,
      tldr: article.tldr?.text,
      referenceContexts: article.referenceContexts && Object.fromEntries(article.referenceContexts.data.filter(x => x.citedPaper.paperId).map(x => [x.citedPaper.paperId, x.contexts]))
    }
  })
}

/* OpenAlex API */
// https://docs.openalex.org/about-the-data/work#the-work-object

async function openAlexWrapper (ids, responseFunction, phase, retrieveCitedArticles = 0, retrieveCitingArticles = 0) {
  const retrieveAllCited = retrieveCitedArticles === Infinity
  const retrieveAllCiting = retrieveCitingArticles === Infinity

  let responses = []
  ids = ids.map(id => {
    if (!id) return undefined
    // OpenAlex usually formats ids as URLs (e.g. https://openalex.org/W2741809807 / https://doi.org/10.7717/peerj.4375 / https://pubmed.ncbi.nlm.nih.gov/29456894)
    // Supported ids: https://docs.openalex.org/api-entities/works/work-object#id
    else if (id.includes('https://')) return id
    else if (id.toLowerCase().match(/doi:|mag:|openalex:|pmid:|pmcid:/)) return id.toLowerCase()
    else if (id.includes('/')) return 'doi:' + id
    else if (!isNaN(id)) return 'pmid:' + id
    else return 'openalex:' + id
  })

  const selectFields = 'id,doi,title,authorships,publication_year,primary_location,biblio,referenced_works,cited_by_count,abstract_inverted_index,is_retracted,type,publication_date'

  let id, cursor, response

  // Use "filter" API endpoint instead of a a single query for each reference / citation for "Retrieve references / citations: All" (faster)
  if ((phase === 'references' && retrieveAllCited) || (phase === 'citations' && retrieveAllCiting)) {
    // OpenAlex API allows OR combination of up to 50 IDs: https://docs.openalex.org/how-to-use-the-api/get-lists-of-entities/filter-entity-lists
    const max = Math.ceil(ids.filter(Boolean).length / 50)
    let idsString
    vm.isLoadingTotal = max
    for (const i of Array(max).keys()) {
      idsString = ids.filter(Boolean).slice(i * 50, (i + 1) * 50).map(x => x.replace('openalex:', '')).join('|')
      response = undefined
      vm.isLoadingIndex = i

      // Cursor paging allows getting all records (up to 200 per API call): https://docs.openalex.org/how-to-use-the-api/get-lists-of-entities/paging
      cursor = '*'
      while (cursor) {
        response = await openAlexWorks('?select=' + selectFields + '&per-page=200&sort=referenced_works_count:desc&filter=' + ((phase === 'references') ? 'cited_by' : 'cites') + ':' + idsString + '&cursor=' + cursor)
        cursor = response.meta.next_cursor
        if (response.results?.length) responses = responses.concat(response.results)
      }
    }
  // Phase 'source' / 'input' / 'references' && !retrieveAllCited (i.e. Top Cited only) / 'citations' && !retrieveAllCiting (i.e. Top Citing only)
  } else {
    vm.isLoadingTotal = ids.length
    for (const i of Array(ids.length).keys()) {
      id = ids[i]
      response = undefined
      vm.isLoadingIndex = i
      if (id) {
        response = await openAlexWorks('/' + id.replace('openalex:', '') + '?select=' + selectFields)
        // Get citations ids for seed articles (if not All Citing (i.e. citations) are retrieved anyway)
        if (['source', 'input'].includes(phase) && response.id && !retrieveAllCiting) {
          // Careful: Citation results are incomplete when a paper is cited by >200 (current per-page upper-limit of OA), use "API options => Retrieve citations => All" for completeness
          const citations = await openAlexWorks('?select=id&per-page=200&sort=referenced_works_count:desc&filter=cites:' + response.id.replace('https://openalex.org/', ''))
          if (citations) { response.citations = citations }
        }
      }
      responses.push(response)
    }
  }
  vm.isLoadingTotal = 0
  responseFunction(responses)
}

function openAlexWorks (suffix) {
  return fetch('https://api.openalex.org/works' + suffix + '&mailto=local-citation-network@timwoelfle.de').then(response => {
    if (!response.ok) throw (response)
    return response.json()
  }).catch(async function (response) {
    if (response.status === 429 || typeof response.statusText !== 'string') {
      if (response.status === 429) vm.errorMessage('OpenAlex (OA) reports too rapid requests. Waiting 2 minutes...')
      else vm.errorMessage('OpenAlex (OA) not reachable. Waiting 2 minutes...')
      await new Promise(resolve => setTimeout(resolve, 120000))
      return openAlexWorks(suffix)
    }
    const id = suffix.substr(1).replace(/\?.*/, '')
    vm.errorMessage('Error while processing data through OpenAlex API for ' + id + ': ' + response.statusText + ' (' + response.status + ')')
    // Add placeholders for missing items with reason
    return { title: 'Missing: ' + id + ' (' + response.statusText + ', ' + response.status + ')', placeholderForId: id }
  })
}

function openAlexResponseToArticleArray (data) {
  return data.filter(Boolean).map(article => {
    const doi = (article.doi) ? article.doi.replace('https://doi.org/', '').toUpperCase() : undefined

    let journal = article.primary_location?.source?.display_name
    if (article.primary_location?.source?.host_organization_name && !article.primary_location?.source?.title?.includes(article.primary_location.source?.host_organization_name)) { journal += ' (' + article.primary_location?.source?.host_organization_name + ')' }

    return {
      id: article.id?.replace('https://openalex.org/', ''),
      numberInSourceReferences: data.indexOf(article) + 1,
      doi,
      type: article.type,
      title: (article.title || '').replace(/\s+|<br>/g, ' ').trim(),
      authors: (article.authorships || []).map(authorship => {
        const display_name = authorship.author.display_name || ''
        const cutPoint = (display_name.lastIndexOf(',') !== -1) ? display_name.lastIndexOf(',') : display_name.lastIndexOf(' ')
        return {
          id: authorship.author.id?.replace('https://openalex.org/', ''),
          orcid: authorship.author.orcid?.replace('https://orcid.org/', ''),
          LN: display_name.substr(cutPoint + 1),
          FN: display_name.substr(0, cutPoint),
          affil: (authorship.institutions || []).map(institution => institution.display_name + (institution.country_code ? ' (' + institution.country_code + ')' : '')).join(', ') || undefined
        }
      }),
      year: article.publication_year,
      date: article.publication_date,
      journal,
      volume: article.biblio?.volume,
      issue: article.biblio?.issue,
      firstPage: article.biblio?.first_page,
      lastPage: article.biblio?.last_page,
      references: article.referenced_works?.map(x => x.replace('https://openalex.org/', '')),
      referencesCount: article.referenced_works?.length,
      citations: article.citations?.results.map(x => x.id.replace('https://openalex.org/', '')),
      citationsCount: article.cited_by_count,
      abstract: (article.abstract_inverted_index) ? revertAbstractFromInvertedIndex(article.abstract_inverted_index) : undefined,
      isRetracted: article.is_retracted
    }
  })
}

function revertAbstractFromInvertedIndex (abstract_inverted_index) {
  const abstract = []
  Object.keys(abstract_inverted_index).forEach(word => abstract_inverted_index[word].forEach(i => { abstract[i] = word }))
  return abstract.join(' ').replaceAll('  ', ' ').trim()
}

/* Experimental Co*Citation Network API (University of Basel internal) */

async function coCitationNetworkAPI (ids) {
  return fetch('https://openalex-query-api.scicore.unibas.ch/queries', {
    method: "POST",
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ dois: ids, seed_set_title: vm.listName, rics_rank_cutoff: vm.ricsRankCutoff })
  }).then(async response => {
    if (!response.ok) throw(response)
		const data = await response.json()
    vm.$buefy.dialog.alert({
      title: 'Co*Citation Network job submitted',
      message: 'Save and check these links periodically: <a href="https://openalex-query-api.scicore.unibas.ch/queries/' + data?.job_id + '" target="_blank">status link</a> / <a href="https://openalex-query-api.scicore.unibas.ch/queries/' + data?.job_id + '/result" target="_blank">result link</a> (when finished, open resulting JSON file with button Load on the top right)'
    })
    vm.isLoading = false
  }).catch(async response => {
    const data = await response.json()
    vm.errorMessage('Error while processing data through Co*Citation Network API: ' + JSON.stringify(data.detail))
  })
}

function coCitationNetworkResponseToArticleArray (data) {
  return Object.keys(data).map(articleId => {
    /* const input = data[articleId].linked_seeds || {}
    const linkedSeeds = Object.keys(input).reduce((acc, key) => {
        input[key].forEach(type => (acc[type] = (acc[type] || [])).push(key));
        return acc;
    }, { "cited_direct": [], "citing_direct": [], "cocited_indirect": [], "cociting_indirect": [] }) */
    const linkedSeeds = data[articleId].linked_seeds

    const article = data[articleId].meta
    const doi = (article.doi) ? article.doi.replace('https://doi.org/', '').toUpperCase() : undefined

    const journal = article.biblio?.title

    let abstract
    if (article.abstract_inverted_index && (article.abstract_inverted_index !== 'null')) {
      try {
        abstract = revertAbstractFromInvertedIndex(JSON.parse(article.abstract_inverted_index))
      } catch (error) {
        console.error('Error while parsing abstract_inverted_index for ' + articleId + ': ' + error)
      }
    }

    return {
      id: articleId,
      numberInSourceReferences: Object.keys(data).indexOf(articleId) + 1,
      doi,
      type: article.type,
      title: (article.title || '').replace(/\s+|<br>/g, ' ').trim(),
      authors: Object.keys((article.authors || {})).map(authorId => {
        const author = article.authors[authorId]
        const display_name = author.display_name || ''
        const cutPoint = (display_name.lastIndexOf(',') !== -1) ? display_name.lastIndexOf(',') : display_name.lastIndexOf(' ')
        return {
          id: author.id?.replace('https://openalex.org/', ''),
          orcid: author.orcid?.replace('https://orcid.org/', ''),
          LN: display_name.substr(cutPoint + 1),
          FN: display_name.substr(0, cutPoint)
        }
      }),
      year: article.publication_year,
      date: article.publication_date,
      journal,
      volume: article.biblio?.volume,
      issue: article.biblio?.issue,
      firstPage: article.biblio?.first_page,
      lastPage: article.biblio?.last_page,
      references: linkedSeeds.citing_direct,
      referencesCount: article.referenced_works_count,
      citations: linkedSeeds.cited_direct,
      citationsCount: article.cited_by_count,
      coCited: linkedSeeds.cocited_indirect,
      coCiting: linkedSeeds.cociting_indirect,
      abstract,
      isRetracted: article.is_retracted
    }
  })
}

/* Crossref API */
// https://github.com/CrossRef/rest-api-doc#api-overview

async function crossrefWrapper (ids, responseFunction, phase) {
  const responses = []
  vm.isLoadingTotal = ids.length
  for (const i of Array(ids.length).keys()) {
    let response
    vm.isLoadingIndex = i
    if (ids[i]) response = await crossrefWorks(ids[i])
    responses.push(response)
  }
  vm.isLoadingTotal = 0
  responseFunction(responses)
}

function crossrefWorks (id) {
  return fetch('https://api.crossref.org/works?filter=doi:' + id + '&select=DOI,title,author,issued,container-title,reference,is-referenced-by-count,abstract,type,&mailto=local-citation-network@timwoelfle.de').then(response => {
    if (!response.ok) throw (response)
    return response.json()
  }).then(data => {
    if (typeof data !== 'object' || !data.message || !data.message.items || !data.message.items[0]) throw ({ statusText: 'Empty response', status: 200 })
    return data.message.items[0]
  }).catch(async function (response) {
    if (response.status === 429 || typeof response.statusText !== 'string') {
      if (response.status === 429) vm.errorMessage('Crossref reports too rapid requests. Waiting 2 minutes...')
      else vm.errorMessage('Crossref not reachable. Waiting 2 minutes...')
      await new Promise(resolve => setTimeout(resolve, 120000))
      return crossrefWorks(id)
    }
    vm.errorMessage('Error while processing data through Crossref API for ' + id + ': ' + response.statusText + ' (' + response.status + ')')
    // Add placeholders for missing items with reason
    return { title: 'Missing: ' + id + ' (' + response.statusText + ', ' + response.status + ')', placeholderForId: id }
  })
}

function crossrefResponseToArticleArray (data) {
  return data.filter(Boolean).map(article => {
    const doi = article.DOI?.toUpperCase()

    function formatDate (year, month, day) {
      // Create a new Date object with the provided year, month, and day
      const date = new Date(year, month - 1, day)

      // Get the individual components of the date
      const formattedYear = date.getFullYear()
      const formattedMonth = String(date.getMonth() + 1).padStart(2, '0')
      const formattedDay = String(date.getDate()).padStart(2, '0')

      // Return the formatted date in the YYYY-MM-DD format
      return `${formattedYear}-${formattedMonth}-${formattedDay}`
    }

    return {
      id: doi,
      numberInSourceReferences: data.indexOf(article) + 1,
      doi,
      type: article.type,
      title: String(article.title).replace(/\s+|<br>/g, ' ').trim(), // most of the time title is an array with length=1, but I've also seen pure strings
      authors: (article.author?.length)
        ? article.author.map(x => ({
          orcid: x.ORCID,
          LN: x.family || x.name,
          FN: x.given,
          affil: (x.affiliation?.length) ? x.affiliation.map(aff => aff.name).join(', ') : (typeof (x.affiliation) === 'string' ? x.affiliation : undefined)
        }))
        : [{ LN: article.author || undefined }],
      year: article.issued?.['date-parts']?.[0]?.[0],
      date: (article.issued?.['date-parts']?.[0]?.[0]) ? formatDate(article.issued['date-parts'][0][0], article.issued['date-parts'][0][1], article.issued['date-parts'][0][2]) : undefined,
      journal: String(article['container-title']),
      // Crossref "references" array contains null positions for references it doesn't have DOIs for, thus preserving the original number of references
      references: article.reference?.map(x => x.DOI?.toUpperCase()),
      referencesCount: article.reference?.length,
      citationsCount: article['is-referenced-by-count'],
      abstract: article.abstract
    }
  })
}

/* Input-induced provider adapters. Legacy wrappers above remain untouched. */

function inducedHttpError (response, code) {
  const error = new Error(code)
  error.status = response?.status ?? null
  error.retryAfter = response?.headers?.get?.('Retry-After') ?? null
  error.code = code
  error.retryable = !(error.status >= 400 && error.status < 500 && ![408, 425, 429].includes(error.status))
  return error
}

function inducedProtocolError (code, httpStatus = 200) {
  const error = new Error(code)
  error.status = httpStatus
  error.code = code
  error.retryable = false
  return error
}

function inducedTitle (value) {
  if (Array.isArray(value)) value = value[0]
  return String(value || '').replace(/\s+|<br>/g, ' ').trim()
}

function inducedCrossrefDate (issued) {
  const parts = issued?.['date-parts']?.[0]
  if (!Array.isArray(parts) || !parts[0]) return { year: null, date: null }
  const year = Number(parts[0]) || null
  if (!year || !parts[1] || !parts[2]) return { year, date: null }
  return { year, date: String(year) + '-' + String(parts[1]).padStart(2, '0') + '-' + String(parts[2]).padStart(2, '0') }
}

function inducedS2Record (article, requestedDoi = undefined) {
  if (!article) return null
  const canonicalDoi = InducedNetwork.normalizeDoi(requestedDoi || article.externalIds?.DOI)
  if (!canonicalDoi) return null
  return {
    doi: canonicalDoi,
    provider: 'Semantic Scholar',
    providerId: article.paperId || null,
    title: inducedTitle(article.title),
    authors: article.authors || [],
    year: article.year ?? null,
    date: null,
    journal: '',
    type: null,
    citationsCount: null,
    referenceIdentityKind: 'provider-id',
    referenceFieldPresent: Array.isArray(article.references),
    outboundReferences: Array.isArray(article.references) ? article.references : [],
    referenceCounts: { providerReported: Number.isFinite(article.referenceCount) ? article.referenceCount : null },
    providerMetadata: {
      providerId: article.paperId || null,
      returnedDoi: InducedNetwork.normalizeDoi(article.externalIds?.DOI)
    }
  }
}

function inducedOpenAlexRecord (article) {
  if (!article || !article.doi) return null
  const location = article.primary_location || {}
  const source = location.source || {}
  return {
    doi: InducedNetwork.normalizeDoi(article.doi),
    provider: 'OpenAlex',
    providerId: article.id ? String(article.id).replace(/^https:\/\/openalex\.org\//i, '') : null,
    title: inducedTitle(article.title),
    authors: article.authorships || [],
    year: Number.isFinite(article.publication_year) ? article.publication_year : null,
    date: article.publication_date || null,
    journal: source.display_name || '',
    type: article.type || null,
    citationsCount: null,
    referenceIdentityKind: 'provider-id',
    referenceFieldPresent: Array.isArray(article.referenced_works),
    outboundReferences: Array.isArray(article.referenced_works) ? article.referenced_works.map(workId => String(workId).replace(/^https:\/\/openalex\.org\//i, '')) : [],
    referenceCounts: { providerReported: Number.isFinite(article.referenced_works_count) ? article.referenced_works_count : null },
    providerMetadata: { providerId: article.id ? String(article.id).replace(/^https:\/\/openalex\.org\//i, '') : null }
  }
}

function inducedCrossrefRecord (article) {
  if (!article || !article.DOI) return null
  const issued = inducedCrossrefDate(article.issued)
  return {
    doi: InducedNetwork.normalizeDoi(article.DOI),
    provider: 'Crossref',
    providerId: InducedNetwork.normalizeDoi(article.DOI),
    title: inducedTitle(article.title),
    authors: article.author || [],
    year: issued.year,
    date: issued.date,
    journal: inducedTitle(article['container-title']),
    type: article.type || null,
    citationsCount: Number.isFinite(article['is-referenced-by-count']) ? article['is-referenced-by-count'] : null,
    referenceIdentityKind: 'doi',
    referenceFieldPresent: Array.isArray(article.reference),
    outboundReferences: Array.isArray(article.reference) ? article.reference : [],
    referenceCounts: { providerReported: Array.isArray(article.reference) ? article.reference.length : null },
    providerMetadata: { providerId: InducedNetwork.normalizeDoi(article.DOI) }
  }
}

function inducedChunkDescriptor (prefix, nodes, index, requestDescriptor, extra) {
  return Object.assign({
    chunkId: prefix + '-' + (index + 1),
    items: nodes.map(node => node.doi),
    inputPositions: nodes.map(node => node.inputOrder),
    inputStart: nodes[0]?.inputOrder ?? null,
    inputEnd: nodes[nodes.length - 1]?.inputOrder ?? null,
    requestDescriptor
  }, extra || {})
}

function s2RecordCitationComplete (record) {
  const reported = record?.referenceCounts?.providerReported
  const references = record?.outboundReferences
  return record?.referenceFieldPresent === true &&
    Number.isInteger(reported) &&
    reported >= 0 &&
    Array.isArray(references) &&
    references.length === reported &&
    references.every(reference => typeof reference?.paperId === 'string' && reference.paperId)
}

function s2RecordNeedsRecovery (record) {
  const reported = record?.referenceCounts?.providerReported
  const references = record?.outboundReferences
  if (!Number.isInteger(reported) || reported < 0) return false
  if (record?.referenceFieldPresent !== true || !Array.isArray(references)) return true
  return references.length !== reported
}

function s2ReferenceQuality (record) {
  const references = Array.isArray(record?.outboundReferences) ? record.outboundReferences : []
  return {
    complete: s2RecordCitationComplete(record) ? 1 : 0,
    usable: references.filter(reference => typeof reference?.paperId === 'string' && reference.paperId).length,
    returned: references.length
  }
}

function s2BetterRecord (current, candidate) {
  if (!candidate?.provider) return current
  if (!current?.provider) return candidate
  const currentQuality = s2ReferenceQuality(current)
  const candidateQuality = s2ReferenceQuality(candidate)
  if (candidateQuality.complete !== currentQuality.complete) return candidateQuality.complete ? candidate : current
  if (candidateQuality.usable !== currentQuality.usable) return candidateQuality.usable > currentQuality.usable ? candidate : current
  if (candidate.referenceFieldPresent !== current.referenceFieldPresent) return candidate.referenceFieldPresent ? candidate : current
  return candidateQuality.returned > currentQuality.returned ? candidate : current
}

function s2RecoveryGroups (entries, referenceBudget = 8000) {
  const groups = []
  let current = []
  let currentBudget = 0
  entries.forEach(function (entry) {
    const reported = entry.record?.referenceCounts?.providerReported
    const weight = Number.isInteger(reported) && reported > 0 ? reported : 1
    if (current.length && (current.length >= 500 || currentBudget + weight > referenceBudget)) {
      groups.push(current)
      current = []
      currentBudget = 0
    }
    current.push(entry)
    currentBudget += weight
  })
  if (current.length) groups.push(current)
  return groups
}

function semanticScholarInducedAdapter (runtime) {
  const fields = ['paperId', 'externalIds', 'title', 'year', 'authors', 'referenceCount', 'references.paperId']
  const minIntervalMs = 1200
  const batchUrl = function () {
    const url = new URL('https://api.semanticscholar.org/graph/v1/paper/batch')
    url.searchParams.set('fields', fields.join(','))
    return url
  }
  const schedulerOptions = function () {
    const effectiveMinIntervalMs = Math.max(minIntervalMs, Number(runtime.schedulerOptions?.minIntervalMs) || 0)
    return Object.assign({
      maxAttempts: 5,
      baseDelayMs: 1000,
      maxComputedBackoffMs: 60000,
      jitterRatio: 0.20,
      minIntervalMs,
      signal: runtime.signal
    }, runtime.schedulerOptions || {}, {
      initialDelayMs: effectiveMinIntervalMs,
      minIntervalMs: effectiveMinIntervalMs
    })
  }
  const executeBatch = async function (chunk) {
    const headers = { 'Content-Type': 'application/json' }
    if (runtime.semanticScholarAPIKey) headers['x-api-key'] = runtime.semanticScholarAPIKey
    const response = await runtime.fetchImpl(chunk.url, { method: 'POST', headers, body: JSON.stringify({ ids: chunk.items.map(doi => 'DOI:' + doi) }), signal: runtime.signal })
    if (!response.ok) throw inducedHttpError(response, 'http_' + response.status)
    const data = await response.json()
    if (!Array.isArray(data)) throw inducedProtocolError('semantic_scholar_batch_not_array', response.status)
    if (data.length !== chunk.items.length) throw inducedProtocolError('semantic_scholar_batch_length_mismatch', response.status)
    const records = data.map(function (article, index) {
      const requestedDoi = InducedNetwork.normalizeDoi(chunk.items[index])
      const returnedDoi = InducedNetwork.normalizeDoi(article?.externalIds?.DOI)
      if (returnedDoi && returnedDoi !== requestedDoi) throw inducedProtocolError('semantic_scholar_batch_positional_doi_mismatch', response.status)
      return article === null
        ? { doi: requestedDoi, notFound: true }
        : inducedS2Record(article, requestedDoi)
    })
    if (records.some(record => !record || (record.provider && !record.providerId))) throw inducedProtocolError('semantic_scholar_batch_record_malformed', response.status)
    return {
      httpStatus: response.status,
      records,
      resolvedCount: records.filter(record => record.provider).length,
      notFoundCount: records.filter(record => record.notFound).length
    }
  }
  return {
    name: 'Semantic Scholar',
    maxChunkSize: 500,
    minIntervalMs,
    adapterVersion: 'input-induced-v2',
    buildChunks: function (nodes) {
      return InducedNetwork.chunkByLimit(nodes, 500).map((chunk, index) => {
        const url = batchUrl()
        return inducedChunkDescriptor('s2', chunk, index, {
          host: url.host,
          path: url.pathname,
          method: 'POST',
          fieldNames: fields,
          itemCount: chunk.length
        }, { url: url.href })
      })
    },
    execute: executeBatch,
    resolveReferenceIncompleteness: async function (scheduler, baseRecords) {
      const recordByDoi = new Map(baseRecords.map(record => [InducedNetwork.normalizeDoi(record.doi), record]))
      const blockedPositions = new Set()
      const singletonAttemptedPositions = new Set()
      const parentEntries = scheduler.results.map(function (result) {
        return {
          result,
          receipt: result.receipt,
          entries: (result.item?.items || []).map(function (doi, index) {
            const normalizedDoi = InducedNetwork.normalizeDoi(doi)
            return {
              doi: normalizedDoi,
              inputPosition: result.item.inputPositions[index],
              record: recordByDoi.get(normalizedDoi)
            }
          }).filter(entry => entry.record?.provider && s2RecordNeedsRecovery(entry.record))
        }
      }).filter(parent => parent.entries.length)
      if (!parentEntries.length) return { records: baseRecords }

      parentEntries.forEach(function (parent) {
        parent.receipt.referenceRecoveryReceipts = []
        if (!parent.receipt.warningCodes.includes('s2_reference_recovery')) parent.receipt.warningCodes.push('s2_reference_recovery')
      })

      const runRecoveryChunks = async function (chunks) {
        if (!chunks.length) return
        const recoveryScheduler = await InducedNetwork.runBoundedScheduler(chunks, executeBatch, schedulerOptions())
        recoveryScheduler.results.forEach(function (result, index) {
          const chunk = chunks[index]
          const parent = chunk.parentEntry
          const receipt = recoveryScheduler.receipts[index]
          parent.receipt.referenceRecoveryReceipts.push(receipt)
          if (!result.result?.records) {
            chunk.inputPositions.forEach(position => blockedPositions.add(position))
            return
          }
          result.result.records.forEach(function (candidate) {
            const doi = InducedNetwork.normalizeDoi(candidate.doi)
            const current = recordByDoi.get(doi)
            if (current?.provider && candidate?.provider && current.providerId !== candidate.providerId) {
              const itemIndex = chunk.items.map(InducedNetwork.normalizeDoi).indexOf(doi)
              if (itemIndex >= 0) blockedPositions.add(chunk.inputPositions[itemIndex])
              recordByDoi.set(doi, {
                doi,
                terminalStatus: 'identity_collision',
                lookupFailureReason: 'semantic_scholar_provider_id_changed_during_recovery'
              })
              receipt.status = 'partial'
              if (!receipt.warningCodes.includes('s2_provider_id_conflict')) receipt.warningCodes.push('s2_provider_id_conflict')
              return
            }
            recordByDoi.set(doi, s2BetterRecord(current, candidate))
          })
          if (chunk.items.some(doi => s2RecordNeedsRecovery(recordByDoi.get(InducedNetwork.normalizeDoi(doi))))) {
            receipt.warningCodes.push('s2_references_incomplete')
          }
        })
      }

      const budgetedChunks = []
      parentEntries.forEach(function (parent) {
        s2RecoveryGroups(parent.entries).forEach(function (group, index) {
          const url = batchUrl()
          const recoveryStage = group.length === 1 ? 'singleton_batch' : 'batch'
          if (recoveryStage === 'singleton_batch') singletonAttemptedPositions.add(group[0].inputPosition)
          budgetedChunks.push({
            chunkId: parent.receipt.chunkId + '-references-batch-' + (index + 1),
            items: group.map(entry => entry.doi),
            inputPositions: group.map(entry => entry.inputPosition),
            inputStart: group[0].inputPosition,
            inputEnd: group[group.length - 1].inputPosition,
            requestDescriptor: {
              host: url.host,
              path: url.pathname,
              method: 'POST',
              fieldNames: fields,
              itemCount: group.length
            },
            url: url.href,
            recoveryStage,
            parentEntry: parent
          })
        })
      })
      await runRecoveryChunks(budgetedChunks)

      const singletonChunks = []
      parentEntries.forEach(function (parent) {
        parent.entries.forEach(function (entry) {
          entry.record = recordByDoi.get(entry.doi)
          if (blockedPositions.has(entry.inputPosition) || singletonAttemptedPositions.has(entry.inputPosition) || !s2RecordNeedsRecovery(entry.record)) return
          const url = batchUrl()
          singletonChunks.push({
            chunkId: parent.receipt.chunkId + '-references-singleton-' + entry.inputPosition,
            items: [entry.doi],
            inputPositions: [entry.inputPosition],
            inputStart: entry.inputPosition,
            inputEnd: entry.inputPosition,
            requestDescriptor: {
              host: url.host,
              path: url.pathname,
              method: 'POST',
              fieldNames: fields,
              itemCount: 1
            },
            url: url.href,
            recoveryStage: 'singleton_batch',
            parentEntry: parent
          })
        })
      })
      await runRecoveryChunks(singletonChunks)

      for (const parent of parentEntries) {
        for (const entry of parent.entries) {
          let current = recordByDoi.get(entry.doi)
          if (blockedPositions.has(entry.inputPosition) || !s2RecordNeedsRecovery(current) || !current?.providerId) continue
          const recoveredReferences = []
          const seenOffsets = new Set()
          let offset = 0
          let pageIndex = 0
          let paginationFailed = false
          while (!seenOffsets.has(offset)) {
            seenOffsets.add(offset)
            pageIndex++
            const url = new URL('https://api.semanticscholar.org/graph/v1/paper/' + encodeURIComponent(current.providerId) + '/references')
            url.searchParams.set('fields', 'paperId')
            url.searchParams.set('limit', '1000')
            url.searchParams.set('offset', String(offset))
            const chunk = {
              chunkId: parent.receipt.chunkId + '-references-' + entry.inputPosition + '-page-' + pageIndex,
              items: [entry.doi],
              inputPositions: [entry.inputPosition],
              inputStart: entry.inputPosition,
              inputEnd: entry.inputPosition,
              requestDescriptor: {
                host: url.host,
                path: url.pathname,
                method: 'GET',
                fieldNames: ['paperId'],
                itemCount: 1
              },
              url: url.href,
              recoveryStage: 'references_page',
              recoveryOffset: offset
            }
            const pageScheduler = await InducedNetwork.runBoundedScheduler([chunk], async function (pageChunk) {
              const headers = {}
              if (runtime.semanticScholarAPIKey) headers['x-api-key'] = runtime.semanticScholarAPIKey
              const response = await runtime.fetchImpl(pageChunk.url, { headers, signal: runtime.signal })
              if (!response.ok) throw inducedHttpError(response, 'http_' + response.status)
              const data = await response.json()
              const referenceData = data?.data === null ? [] : data?.data
              if (!Array.isArray(referenceData)) throw inducedProtocolError('semantic_scholar_references_data_not_array', response.status)
              if (data.next !== undefined && data.next !== null && (!Number.isInteger(data.next) || data.next < 0)) throw inducedProtocolError('semantic_scholar_references_next_invalid', response.status)
              return {
                httpStatus: response.status,
                references: referenceData.map(reference => ({ paperId: reference?.citedPaper?.paperId || null })),
                next: data.next ?? null,
                resolvedCount: 1,
                notFoundCount: 0
              }
            }, schedulerOptions())
            const pageReceipt = pageScheduler.receipts[0]
            parent.receipt.referenceRecoveryReceipts.push(pageReceipt)
            const pageResult = pageScheduler.results[0]
            if (!pageResult.result) {
              blockedPositions.add(entry.inputPosition)
              paginationFailed = true
              break
            }
            recoveredReferences.push(...pageResult.result.references)
            if (pageResult.result.next === null) break
            if (seenOffsets.has(pageResult.result.next)) {
              if (!pageReceipt.warningCodes.includes('s2_references_repeated_offset')) pageReceipt.warningCodes.push('s2_references_repeated_offset')
              paginationFailed = true
              break
            }
            offset = pageResult.result.next
          }
          const paginatedRecord = Object.assign({}, current, {
            referenceFieldPresent: true,
            outboundReferences: recoveredReferences
          })
          current = s2BetterRecord(current, paginatedRecord)
          recordByDoi.set(entry.doi, current)
          if (paginationFailed || s2RecordNeedsRecovery(current)) {
            const finalReceipt = parent.receipt.referenceRecoveryReceipts[parent.receipt.referenceRecoveryReceipts.length - 1]
            if (finalReceipt && !finalReceipt.warningCodes.includes('s2_references_incomplete')) finalReceipt.warningCodes.push('s2_references_incomplete')
          }
          if (runtime.signal?.aborted) break
        }
        if (runtime.signal?.aborted) break
      }

      parentEntries.forEach(function (parent) {
        const childReceipts = parent.receipt.referenceRecoveryReceipts
        if (childReceipts.some(receipt => receipt.status === 'cancelled')) parent.receipt.status = 'cancelled'
        else if (childReceipts.some(receipt => receipt.status === 'failed_terminal')) parent.receipt.status = 'failed_terminal'
        else if (childReceipts.some(receipt => receipt.status === 'retry_exhausted')) parent.receipt.status = 'retry_exhausted'
        else if (childReceipts.some(receipt => receipt.status === 'partial')) parent.receipt.status = 'partial'
        else if (parent.entries.some(entry => s2RecordNeedsRecovery(recordByDoi.get(entry.doi)))) {
          parent.receipt.status = 'partial'
          if (!parent.receipt.warningCodes.includes('s2_reference_recovery_incomplete')) parent.receipt.warningCodes.push('s2_reference_recovery_incomplete')
        } else {
          parent.receipt.status = 'succeeded'
        }
        const retryAfterValues = childReceipts.map(receipt => receipt.retryAfterMs).filter(Number.isInteger).sort((left, right) => right - left)
        parent.receipt.retryAfterMs = Number.isInteger(retryAfterValues[0]) ? retryAfterValues[0] : parent.receipt.retryAfterMs
        const eligibleTimes = childReceipts.map(receipt => receipt.nextEligibleAt).filter(Boolean).sort()
        parent.receipt.nextEligibleAt = eligibleTimes[eligibleTimes.length - 1] || parent.receipt.nextEligibleAt
      })

      return {
        records: baseRecords.map(function (record) {
          return recordByDoi.get(InducedNetwork.normalizeDoi(record.doi)) || record
        })
      }
    }
  }
}

function openAlexInducedFields () {
  return ['id', 'doi', 'title', 'publication_year', 'authorships', 'primary_location', 'type', 'publication_date', 'referenced_works', 'referenced_works_count']
}

function openAlexInducedUrl (dois) {
  const fields = openAlexInducedFields()
  const url = new URL('https://api.openalex.org/works')
  url.searchParams.set('select', fields.join(','))
  url.searchParams.set('filter', 'doi:' + dois.join('|'))
  url.searchParams.set('per-page', '100')
  return { url, fields }
}

function openAlexInducedIdentityUrl (doi) {
  const fields = openAlexInducedFields()
  const identifier = encodeURIComponent('https://doi.org/' + InducedNetwork.normalizeDoi(doi))
  const url = new URL('https://api.openalex.org/works/' + identifier)
  url.searchParams.set('select', fields.join(','))
  return { url, fields }
}

function openAlexIdentityFailureRecord (doi, reason) {
  return {
    doi,
    terminalStatus: reason === 'openalex_identity_singleton_mismatch' ? 'identity_collision' : 'retry_exhausted',
    lookupFailureReason: reason || 'openalex_identity_resolution_failed'
  }
}

function openAlexIdentityParentStatus (receipts) {
  if (receipts.some(receipt => receipt.status === 'cancelled')) return 'cancelled'
  if (receipts.some(receipt => receipt.status === 'failed_terminal')) return 'failed_terminal'
  if (receipts.some(receipt => receipt.status === 'retry_exhausted')) return 'retry_exhausted'
  if (receipts.some(receipt => receipt.status === 'partial')) return 'partial'
  return 'succeeded'
}

function openAlexInducedAdapter (runtime) {
  return {
    name: 'OpenAlex',
    maxChunkSize: 100,
    minIntervalMs: 1000,
    adapterVersion: 'input-induced-v3',
    buildChunks: function (nodes) {
      const chunks = []
      InducedNetwork.chunkByLimit(nodes, 100).forEach(function (nominalChunk) {
        const splitChunks = InducedNetwork.splitByEncodedUrlLength(nominalChunk, function (items) {
          return openAlexInducedUrl(items.map(item => item.doi)).url.href
        }, 7500)
        splitChunks.forEach(function (part) {
          const built = openAlexInducedUrl(part.items.map(item => item.doi))
          chunks.push(inducedChunkDescriptor('oa', part.items, chunks.length, {
            host: built.url.host,
            path: built.url.pathname,
            method: 'GET',
            fieldNames: built.fields,
            itemCount: part.items.length
          }, {
            url: built.url.href,
            splitReason: part.splitReason,
            finalRequestUrlLength: part.finalRequestUrlLength,
            blocked: part.blocked,
            warningCodes: part.blocked ? ['request_url_too_long'] : []
          }))
        })
      })
      return chunks
    },
    execute: async function (chunk) {
      const headers = runtime.openAlexAPIKey ? { Authorization: 'Bearer ' + runtime.openAlexAPIKey } : undefined
      const response = await runtime.fetchImpl(chunk.url, { headers, signal: runtime.signal })
      if (!response.ok) throw inducedHttpError(response, 'http_' + response.status)
      const data = await response.json()
      if (!Array.isArray(data?.results)) throw inducedProtocolError('openalex_results_not_array', response.status)
      if (Number.isFinite(data.meta?.count) && data.meta.count > data.results.length) {
        if (chunk.items.length < 2) throw inducedProtocolError('openalex_singleton_results_truncated', response.status)
        return {
          httpStatus: response.status,
          records: [],
          duplicateDois: [],
          resolvedCount: 0,
          notFoundCount: 0,
          partial: true,
          splitRequired: true
        }
      }
      if (Number.isFinite(data.meta?.count) && data.meta.count < data.results.length) throw inducedProtocolError('openalex_meta_count_mismatch', response.status)
      if (data.results.some(article => !article?.doi)) throw inducedProtocolError('openalex_returned_record_without_doi', response.status)
      if (data.results.some(article => typeof article?.id !== 'string' || !article.id.trim())) throw inducedProtocolError('openalex_returned_record_without_id', response.status)
      const records = data.results.map(inducedOpenAlexRecord).filter(Boolean)
      const requested = new Set(chunk.items.map(InducedNetwork.normalizeDoi))
      if (records.some(record => !requested.has(record.doi))) throw inducedProtocolError('openalex_returned_unrequested_doi', response.status)
      const returnedDois = new Set(records.map(record => record.doi))
      const duplicateDois = Array.from(returnedDois).filter(doi => records.filter(record => record.doi === doi).length > 1)
      return {
        httpStatus: response.status,
        records,
        duplicateDois,
        resolvedCount: returnedDois.size - duplicateDois.length,
        notFoundCount: chunk.items.filter(doi => !returnedDois.has(InducedNetwork.normalizeDoi(doi))).length
      }
    },
    resolveResponseTruncations: async function (scheduler) {
      let pending = scheduler.results.filter(result => result.result?.splitRequired)
      while (pending.length) {
        const splitChunks = []
        pending.forEach(function (parentResult) {
          const parentReceipt = parentResult.receipt
          if (!parentReceipt.warningCodes.includes('openalex_results_truncated')) parentReceipt.warningCodes.push('openalex_results_truncated')
          const middle = Math.floor(parentResult.item.items.length / 2)
          ;[[0, middle], [middle, parentResult.item.items.length]].forEach(function (bounds, index) {
            const items = parentResult.item.items.slice(bounds[0], bounds[1])
            const inputPositions = parentResult.item.inputPositions.slice(bounds[0], bounds[1])
            const built = openAlexInducedUrl(items)
            const finalRequestUrlLength = built.url.href.length
            splitChunks.push({
              chunkId: parentReceipt.chunkId + '-truncation-' + (index + 1),
              items,
              inputPositions,
              inputStart: inputPositions[0],
              inputEnd: inputPositions[inputPositions.length - 1],
              requestDescriptor: {
                host: built.url.host,
                path: built.url.pathname,
                method: 'GET',
                fieldNames: built.fields,
                itemCount: items.length
              },
              url: built.url.href,
              splitReason: 'openalex_results_truncated',
              finalRequestUrlLength,
              blocked: finalRequestUrlLength > 7500,
              warningCodes: finalRequestUrlLength > 7500 ? ['request_url_too_long'] : [],
              resumedFromChunkIds: [parentReceipt.chunkId]
            })
          })
        })
        const splitScheduler = await InducedNetwork.runBoundedScheduler(
          splitChunks,
          this.execute,
          Object.assign({
            maxAttempts: 5,
            baseDelayMs: 1000,
            maxComputedBackoffMs: 60000,
            jitterRatio: 0.20,
            minIntervalMs: 1000,
            signal: runtime.signal
          }, runtime.schedulerOptions || {}, {
            initialDelayMs: 1000,
            minIntervalMs: Math.max(1000, Number(runtime.schedulerOptions?.minIntervalMs) || 0)
          })
        )
        scheduler.receipts.push(...splitScheduler.receipts)
        scheduler.results.push(...splitScheduler.results)
        pending = splitScheduler.results.filter(result => result.result?.splitRequired)
      }
      return scheduler
    },
    resolveIdentityCollisions: async function (scheduler, baseRecords) {
      const collisions = []
      scheduler.results.forEach(function (primaryResult) {
        const duplicateDois = primaryResult.result?.duplicateDois || []
        duplicateDois.forEach(function (doi, collisionIndex) {
          const itemIndex = primaryResult.item.items.map(InducedNetwork.normalizeDoi).indexOf(doi)
          if (itemIndex < 0) return
          const built = openAlexInducedIdentityUrl(doi)
          const candidates = primaryResult.result.records.filter(record => record.doi === doi)
          const inputPosition = primaryResult.item.inputPositions[itemIndex]
          const finalRequestUrlLength = built.url.href.length
          collisions.push({
            doi,
            parentResult: primaryResult,
            candidates,
            chunk: {
              chunkId: primaryResult.receipt.chunkId + '-identity-' + (collisionIndex + 1),
              items: [doi],
              inputPositions: [inputPosition],
              inputStart: inputPosition,
              inputEnd: inputPosition,
              requestDescriptor: {
                host: built.url.host,
                path: built.url.pathname,
                method: 'GET',
                fieldNames: built.fields,
                itemCount: 1
              },
              url: built.url.href,
              finalRequestUrlLength,
              blocked: finalRequestUrlLength > 7500,
              warningCodes: finalRequestUrlLength > 7500 ? ['request_url_too_long'] : [],
              candidateProviderIds: Array.from(new Set(candidates.map(record => record.providerId).filter(Boolean))).sort()
            }
          })
        })
      })
      if (!collisions.length) return { records: baseRecords }

      const resolutionScheduler = await InducedNetwork.runBoundedScheduler(
        collisions.map(collision => collision.chunk),
        async function (chunk) {
          const headers = runtime.openAlexAPIKey ? { Authorization: 'Bearer ' + runtime.openAlexAPIKey } : undefined
          const response = await runtime.fetchImpl(chunk.url, { headers, signal: runtime.signal })
          if (!response.ok) throw inducedHttpError(response, 'http_' + response.status)
          const article = await response.json()
          const record = inducedOpenAlexRecord(article)
          const requestedDoi = InducedNetwork.normalizeDoi(chunk.items[0])
          const matchingCandidates = record
            ? chunk.candidateProviderIds.filter(providerId => providerId === record.providerId)
            : []
          if (!record || record.doi !== requestedDoi || matchingCandidates.length !== 1) {
            return {
              httpStatus: response.status,
              partial: true,
              records: [openAlexIdentityFailureRecord(requestedDoi, 'openalex_identity_singleton_mismatch')],
              resolvedCount: 0,
              notFoundCount: 0
            }
          }
          record.providerIdAliases = chunk.candidateProviderIds.filter(providerId => providerId !== record.providerId)
          return { httpStatus: response.status, records: [record], resolvedCount: 1, notFoundCount: 0 }
        },
        Object.assign({
          maxAttempts: 5,
          baseDelayMs: 1000,
          maxComputedBackoffMs: 60000,
          jitterRatio: 0.20,
          minIntervalMs: 1000,
          signal: runtime.signal
        }, runtime.schedulerOptions || {}, {
          initialDelayMs: 1000,
          minIntervalMs: Math.max(1000, Number(runtime.schedulerOptions?.minIntervalMs) || 0)
        })
      )

      const replacementByDoi = new Map()
      collisions.forEach(function (collision, index) {
        const resolutionResult = resolutionScheduler.results[index]
        const identityReceipt = resolutionScheduler.receipts[index]
        const parentReceipt = collision.parentResult.receipt
        if (!Array.isArray(parentReceipt.identityResolutionReceipts)) parentReceipt.identityResolutionReceipts = []
        parentReceipt.identityResolutionReceipts.push(identityReceipt)
        if (!parentReceipt.warningCodes.includes('openalex_identity_resolution')) parentReceipt.warningCodes.push('openalex_identity_resolution')
        if (resolutionResult?.result?.records) replacementByDoi.set(collision.doi, resolutionResult.result.records)
        else {
          const reason = resolutionResult?.error?.code || (identityReceipt.status === 'cancelled' ? 'cancelled' : 'openalex_identity_resolution_failed')
          replacementByDoi.set(collision.doi, [openAlexIdentityFailureRecord(collision.doi, reason)])
        }
      })

      scheduler.receipts.forEach(function (parentReceipt) {
        const identityReceipts = parentReceipt.identityResolutionReceipts || []
        if (!identityReceipts.length) return
        parentReceipt.status = openAlexIdentityParentStatus(identityReceipts)
        const eligibleTimes = identityReceipts.map(receipt => receipt.nextEligibleAt).filter(Boolean).sort()
        const latestEligibility = eligibleTimes[eligibleTimes.length - 1]
        parentReceipt.nextEligibleAt = latestEligibility || null
        const retryAfterValues = identityReceipts.map(receipt => receipt.retryAfterMs).filter(Number.isInteger).sort((left, right) => right - left)
        parentReceipt.retryAfterMs = Number.isInteger(retryAfterValues[0]) ? retryAfterValues[0] : null
        const parentDois = new Set(scheduler.results.find(result => result.receipt === parentReceipt)?.item?.items.map(InducedNetwork.normalizeDoi) || [])
        const parentRecords = baseRecords.filter(record => parentDois.has(InducedNetwork.normalizeDoi(record.doi)) && !replacementByDoi.has(InducedNetwork.normalizeDoi(record.doi)))
        replacementByDoi.forEach(function (replacement, doi) {
          if (parentDois.has(doi)) parentRecords.push(...replacement)
        })
        parentReceipt.resolvedCount = new Set(parentRecords.filter(record => record.provider).map(record => InducedNetwork.normalizeDoi(record.doi))).size
      })

      const collisionDois = new Set(collisions.map(collision => collision.doi))
      const records = baseRecords.filter(record => !collisionDois.has(InducedNetwork.normalizeDoi(record.doi)))
      replacementByDoi.forEach(replacement => records.push(...replacement))
      return { records }
    }
  }
}

function crossrefInducedAdapter (runtime) {
  const fields = ['DOI', 'title', 'author', 'issued', 'container-title', 'reference', 'is-referenced-by-count', 'type']
  return {
    name: 'Crossref',
    maxChunkSize: 1,
    minIntervalMs: 1000,
    adapterVersion: 'input-induced-v1',
    buildChunks: function (nodes) {
      return nodes.map((node, index) => inducedChunkDescriptor('crossref', [node], index, {
        host: 'api.crossref.org',
        path: '/works',
        method: 'GET',
        fieldNames: fields,
        itemCount: 1
      }))
    },
    execute: async function (chunk) {
      const requestedDoi = chunk.items[0]
      const url = new URL('https://api.crossref.org/works')
      url.searchParams.set('filter', 'doi:' + requestedDoi)
      url.searchParams.set('select', fields.join(','))
      // crossrefMailto is session-only runtime state and intentionally never copied into the receipt.
      url.searchParams.set('mailto', runtime.crossrefMailto)
      const response = await runtime.fetchImpl(url.href, { signal: runtime.signal })
      if (!response.ok) throw inducedHttpError(response, 'http_' + response.status)
      const data = await response.json()
      if (!data?.message || !Array.isArray(data.message.items)) throw inducedProtocolError('crossref_protocol_malformed_items', response.status)
      if (data.message.items.length === 0) return { httpStatus: response.status, records: [{ doi: requestedDoi, notFound: true }], resolvedCount: 0, notFoundCount: 1 }
      if (data.message.items.length !== 1) {
        return { httpStatus: response.status, partial: true, records: [{ doi: requestedDoi, terminalStatus: 'identity_collision', lookupFailureReason: 'crossref_multiple_items' }], resolvedCount: 0, notFoundCount: 0 }
      }
      const record = inducedCrossrefRecord(data.message.items[0])
      if (!record || record.doi !== InducedNetwork.normalizeDoi(requestedDoi)) {
        return { httpStatus: response.status, partial: true, records: [{ doi: requestedDoi, terminalStatus: 'identity_collision', lookupFailureReason: 'crossref_doi_mismatch' }], resolvedCount: 0, notFoundCount: 0 }
      }
      return { httpStatus: response.status, records: [record], resolvedCount: 1, notFoundCount: 0 }
    }
  }
}

function getInputInducedAdapter (API, runtime) {
  if (API === 'Semantic Scholar') return semanticScholarInducedAdapter(runtime)
  if (API === 'OpenAlex') return openAlexInducedAdapter(runtime)
  if (API === 'Crossref') return crossrefInducedAdapter(runtime)
  throw new Error('Input-induced mode supports Semantic Scholar, OpenAlex, or Crossref only.')
}

async function runInputInducedAdapter (adapter, model, runtime, onlyDois = undefined, resumeContext = undefined) {
  const nodes = onlyDois ? model.nodes.filter(node => onlyDois.includes(node.doi)) : model.nodes
  const chunks = adapter.buildChunks(nodes)
  if (resumeContext) {
    chunks.forEach(function (chunk) {
      chunk.chunkId = chunk.chunkId + '-' + resumeContext.receiptSuffix
      chunk.resumedFromChunkIds = resumeContext.resumedFromChunkIds.slice()
    })
  }
  const scheduler = await InducedNetwork.runBoundedScheduler(chunks, adapter.execute, Object.assign({
    maxAttempts: 5,
    baseDelayMs: 1000,
    maxComputedBackoffMs: 60000,
    jitterRatio: 0.20,
    minIntervalMs: adapter.minIntervalMs || 0,
    signal: runtime.signal
  }, runtime.schedulerOptions || {}))
  if (typeof adapter.resolveResponseTruncations === 'function') await adapter.resolveResponseTruncations(scheduler)
  let records = []
  scheduler.results.forEach(function (result) {
    if (result.result?.records) {
      records.push(...result.result.records)
      return
    }
    const reason = result.error?.code || (result.receipt.status === 'cancelled' ? 'cancelled' : 'request_failed')
    ;(result.item?.items || []).forEach(function (doi) {
      records.push({ doi, terminalStatus: 'retry_exhausted', lookupFailureReason: reason })
    })
  })
  if (typeof adapter.resolveReferenceIncompleteness === 'function') {
    const referenceResolution = await adapter.resolveReferenceIncompleteness(scheduler, records)
    records = referenceResolution.records
  }
  if (typeof adapter.resolveIdentityCollisions === 'function') {
    const identityResolution = await adapter.resolveIdentityCollisions(scheduler, records)
    records = identityResolution.records
  }
  scheduler.failedChunkIds = InducedNetwork.activeChunkIdsForStatuses(scheduler.receipts, new Set(['failed_terminal', 'retry_exhausted']))
  scheduler.cancelledChunkIds = InducedNetwork.activeChunkIdsForStatuses(scheduler.receipts, new Set(['cancelled']))
  scheduler.status = InducedNetwork.deriveProviderRunStatus(scheduler.receipts)
  return {
    records,
    providerRun: {
      provider: adapter.name,
      adapterVersion: adapter.adapterVersion,
      chunkSize: adapter.maxChunkSize,
      chunks: scheduler.receipts,
      failedChunkIds: scheduler.failedChunkIds,
      cancelledChunkIds: scheduler.cancelledChunkIds,
      requestCount: InducedNetwork.countRequestAttempts(scheduler.receipts),
      status: scheduler.status
    }
  }
}

function inducedStatusSummary (built, providerRun) {
  const chunks = providerRun?.chunks || []
  return Object.assign({}, built.statusSummary, {
    chunkSucceeded: chunks.filter(chunk => chunk.status === 'succeeded').length,
    chunkPartial: chunks.filter(chunk => chunk.status === 'partial').length,
    chunkFailed: chunks.filter(chunk => ['failed_terminal', 'retry_exhausted', 'cancelled'].includes(chunk.status)).length,
    requestAttempts: providerRun?.requestCount || 0,
    requestCount: providerRun?.requestCount || 0
  })
}

function applyInducedReconciliationOutcome (providerRun, built) {
  const identityCollision = built.statusSummary?.identityCollision || 0
  const reconciliationWarnings = built.reconciliationWarnings || []
  if (!identityCollision && !reconciliationWarnings.length) return providerRun
  const warningCode = identityCollision ? 'reconciliation_identity_collision' : 'reconciliation_warning'
  const activeUsableChunkIds = new Set(InducedNetwork.activeChunkIdsForStatuses(providerRun.chunks || [], new Set(['succeeded', 'partial'])))
  ;(providerRun.chunks || []).forEach(function (chunk) {
    if (!activeUsableChunkIds.has(chunk.chunkId)) return
    if (chunk.status === 'succeeded') chunk.status = 'partial'
    if (!Array.isArray(chunk.warningCodes)) chunk.warningCodes = []
    if (!chunk.warningCodes.includes(warningCode)) chunk.warningCodes.push(warningCode)
  })
  providerRun.status = InducedNetwork.deriveProviderRunStatus(providerRun.chunks || [])
  return providerRun
}

/* OpenCitations API */
// https://opencitations.net/index/api/v1#/metadata/{dois} // seems discontinued - even example does not work?!

async function openCitationsWrapper (ids, responseFunction, phase) {
  const responses = []
  vm.isLoadingTotal = ids.length
  for (const i of Array(ids.length).keys()) {
    let response
    vm.isLoadingIndex = i
    if (ids[i]) response = (await openCitationsMetadata(ids[i]))[0]
    responses.push(response)
  }
  vm.isLoadingTotal = 0
  responseFunction(responses)
}

function openCitationsMetadata (id) {
  return fetch('https://opencitations.net/index/api/v1/metadata/' + id + '?mailto=local-citation-network@timwoelfle.de').then(response => {
    if (!response.ok) throw (response)
    return response.json()
  }).then(data => {
    if (typeof data !== 'object' || !data.length) throw ({ statusText: 'Empty response', status: 200 })
    return data
  }).catch(async function (response) {
    if ((response.status === 429 || typeof response.statusText !== 'string') && response.status !== 404) {
      if (response.status === 429) vm.errorMessage('OpenCitations (OC) reports too rapid requests. Waiting 2 minutes...')
      else vm.errorMessage('OpenCitations (OC) not reachable. Waiting 2 minutes...')
      await new Promise(resolve => setTimeout(resolve, 120000))
      return openCitationsMetadata(id)
    }
    vm.errorMessage('Error while processing data through OpenCitations API for ' + id + ': ' + response.statusText + ' (' + response.status + ')')
    // Add placeholders for missing items with reason (OC always returns an array, which is why (await openCitationsMetadata(ids[i]))[0] is selected above)
    return [{ title: 'Missing: ' + id + ' (' + response.statusText + ', ' + response.status + ')', placeholderForId: id }]
  })
}

function openCitationsResponseToArticleArray (data) {
  return data.filter(Boolean).map(article => {
    const doi = article.doi?.toUpperCase()

    return {
      id: doi,
      numberInSourceReferences: data.indexOf(article) + 1,
      doi,
      title: String(article.title).replace(/\s+|<br>/g, ' ').trim(), // most of the time title is an array with length=1, but I've also seen pure strings
      authors: article.author?.split('; ').map(x => ({ LN: x.split(', ')[0], FN: x.split(', ')[1] })) ?? [],
      year: Number(article.year?.substr(0, 4)) || undefined,
      date: article.year, // is apparerently sometimes date not only year
      journal: article.source_title,
      volume: article.volume,
      issue: article.issue,
      firstPage: article.page?.split('-')?.[0],
      lastPage: article.page?.split('-')?.[1],
      references: article.reference?.split('; ').map(x => x.toUpperCase()),
      referencesCount: article.reference?.split('; ').length,
      citations: article.citation?.split('; ').map(x => x.toUpperCase()),
      citationsCount: Number(article.citation_count) || undefined
    }
  })
}

/* vis.js Reference graph */

// I've tried keeping citationNetwork in Vue's data, but it slowed things down a lot -- better keep it as global variable as network is not rendered through Vue anyway
let citationNetwork, authorNetwork

function htmlTitle (html) {
  const container = document.createElement('div')
  container.innerHTML = vm.formatTags(html)
  return container
}

function initInputInducedCitationNetwork (app) {
  const container = document.getElementById('citationNetwork')
  const articles = app.seedArticles.slice().sort((left, right) => left.inputOrder - right.inputOrder)
  const knownYears = Array.from(new Set(articles.map(article => article.year).filter(year => Number.isFinite(year)))).sort((left, right) => left - right)
  const unknownYearLevel = knownYears.length
  const nodes = articles.map(article => ({
    id: article.id,
    title: htmlTitle(app.authorStringShort(article.authors) + '. <a><em>' + article.title + '</em></a>. ' + article.journal + '. ' + (article.year ?? 'Unknown year') + '.<br>DOI: ' + article.doi + '<br>Lookup: ' + article.lookupStatus + '; references: ' + article.referencesStatus),
    level: Number.isFinite(article.year) ? knownYears.indexOf(article.year) : unknownYearLevel,
    group: article.lookupStatus,
    value: Math.max(1, article.referenceCounts?.internal ?? 0),
    shape: 'dot',
    label: (article.authors[0]?.LN || article.doi) + '\n' + (article.year ?? 'Unknown year')
  }))
  const edges = (app.currentGraph.edges || articles.flatMap(article => article.references.map(target => ({ source: article.id, target })))).map(edge => ({ from: edge.source, to: edge.target }))
  const options = {
    layout: { hierarchical: { direction: app.currentGraph.citationNetworkTurned ? 'LR' : 'DU', levelSeparation: 40, nodeSpacing: 10 } },
    nodes: { font: { strokeWidth: 3, strokeColor: '#eeeeee' }, scaling: { min: 3, max: 20, label: { enabled: true, min: 10, max: 20, maxVisible: 804, drawThreshold: 10 } } },
    edges: { color: { color: 'rgba(0,0,0,0.12)', highlight: 'rgba(0,0,0,0.8)' }, arrows: { to: { enabled: true, scaleFactor: 0.4 } }, width: 0.8, smooth: false },
    interaction: { hideEdgesOnDrag: true, hideEdgesOnZoom: true, keyboard: { enabled: true, bindToWindow: false, autoFocus: false } },
    physics: { enabled: true, hierarchicalRepulsion: { nodeDistance: 80 } },
    configure: { enabled: true, filter: 'layout,physics,nodes,edges', container: document.getElementById('citationNetworkConfigure'), showButton: false }
  }
  citationNetwork = new vis.Network(container, { nodes, edges }, options)
  citationNetwork.setOptions(app.currentGraph.customConfigCitationNetwork)
  citationNetwork.on('click', function (params) {
    if (params.nodes.length) app.selectId(params.nodes[0])
    else {
      app.selectedArticle = undefined
      citationNetwork.setSelection({ nodes: [], edges: [] })
    }
  })
  citationNetwork.on('doubleClick', function (params) {
    if (params.nodes.length) {
      const article = app.seedArticles.find(candidate => candidate.id === params.nodes[0])
      const link = article && app.articleLink(article)
      if (link) window.open(link, '_blank')
    } else citationNetwork.fit()
  })
  citationNetwork.on('beforeDrawing', function (ctx) {
    ctx.save()
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height)
    ctx.restore()
  })
  citationNetwork.on('configChange', function (config) {
    vm.currentGraph.customConfigCitationNetwork = deepSeal(deepMerge(vm.currentGraph.customConfigCitationNetwork ?? {}, config))
  })
  if (!nodes.length) {
    app.citationNetworkIsLoading = false
    return
  }
  citationNetwork.stabilize(Math.min(nodes.length * 20, 20000))
  citationNetwork.on('stabilizationIterationsDone', function () {
    app.citationNetworkIsLoading = false
    citationNetwork.setOptions({ physics: false })
    citationNetwork.fit()
  })
}

function initCitationNetwork (app, minDegreeCitedArticles = 1, minDegreeCitingArticles = 1) {
  // This line is necessary because of v-if="currentTabIndex !== undefined" in the main columns div, which apparently is evaluated after watch:currentTabIndex is called
  if (!document.getElementById('citationNetwork')) return setTimeout(function () { app.init() }, 1)

  // Only init network if it doesn't exist yet (or was previously reset == destroyed)
  if (document.getElementById('citationNetwork').innerHTML !== '') return false

  app.citationNetworkIsLoading = true

  if (app.currentGraph.scopeMode === 'input-induced') return initInputInducedCitationNetwork(app)

  // Filter articles according to settings
  // Articles must have year for hierarchical layout
  const sourceId = app.currentGraph.source.id
  const seedArticles = app.seedArticles
    .filter(article => article.year)
    .filter(article => (app.citationNetworkShowSource ? true : !article.isSource))
  const citedArticles = app.citedArticlesDeDuplicated
    .filter(article => article.year)
    .filter(article => app.citedCount(article.id) + app.citingCount(article.id) >= minDegreeCitedArticles)
    .toSorted((a, b) => vm.sortCitedWrapper(a, b, false))
    .slice(0, app.maxCitedArticles)
  const citingArticles = app.citingArticlesDeDuplicated
    .filter(article => article.year)
    .filter(article => app.citedCount(article.id) + app.citingCount(article.id) >= minDegreeCitingArticles)
    .toSorted((a, b) => vm.sortCitingWrapper(a, b, false))
    .slice(0, app.maxCitingArticles)
  // TODO At the moment I'm reusing maxCitedArticles and maxCitingArticles numbers from settings to determine max. numbers of co-cited and co-citing articles; find better solution
  const coCitedArticles = app.coCitedArticlesDeDuplicated
    .filter(article => article.year)
    .toSorted((a, b) => vm.sortCoCitedWrapper(a, b, false))
    .slice(0, app.maxCitedArticles)
  const coCitingArticles = app.coCitingArticlesDeDuplicated
    .filter(article => article.year)
    .toSorted((a, b) => vm.sortCoCitingWrapper(a, b, false))
    .slice(0, app.maxCitingArticles)

  // Only keep connected articles (no singletons)
  let articles = new Set()

  // Create an array with edges
  // Edges from seedArticles
  let edges = seedArticles.concat(citedArticles).concat(citingArticles).map(article => app.referencedCiting.referenced[article.id]?.map(fromId => {
    // Some seed articles have been removed above (e.g. those without year, so double check here)
    if (seedArticles.map(x => x.id).includes(fromId)) {
      if (app.citationNetworkShowSource || fromId != sourceId) {
        articles.add(article)
        articles.add(seedArticles[seedArticles.map(x => x.id).indexOf(fromId)])
        return { from: fromId, to: article.id }
      }
    }
  }))
  // Edges from citedArticles and citingArticles to seedArticles
  edges = edges.concat(citedArticles.concat(citingArticles).map(article => app.referencedCiting.citing[article.id]?.map(toId => {
    // Some seed articles have been removed above (e.g. those without year, so double check here)
    if (seedArticles.map(x => x.id).includes(toId)) {
      if (app.citationNetworkShowSource || toId != sourceId) {
        articles.add(article)
        articles.add(seedArticles[seedArticles.map(x => x.id).indexOf(toId)])
        return { from: article.id, to: toId }
      }
    }
  })))
  // Dashed edges for coCited (middle double-arrowhead)
  edges = edges.concat(seedArticles.concat(citedArticles).concat(citingArticles).concat(coCitedArticles).concat(coCitingArticles).map(article => article.coCited?.map(fromId => {
    // Some seed articles have been removed above (e.g. those without year, so double check here)
    if (seedArticles.map(x => x.id).includes(fromId)) {
      articles.add(article)
      articles.add(seedArticles[seedArticles.map(x => x.id).indexOf(fromId)])
      return { from: fromId, to: article.id, arrows: { to: { enabled: false }, middle: { enabled: true, type: 'diamond' } }, dashes: true }
    }
  })))
  // Dashed edges between seedArticles & coCitingArticles (middle double-arrowhead)
  edges = edges.concat(seedArticles.concat(citedArticles).concat(citingArticles).concat(coCitedArticles).concat(coCitingArticles).map(article => article.coCiting?.map(toId => {
    // Some seed articles have been removed above (e.g. those without year, so double check here)
    if (seedArticles.map(x => x.id).includes(toId)) {
      articles.add(article)
      articles.add(seedArticles[seedArticles.map(x => x.id).indexOf(toId)])
      return { from: article.id, to: toId, arrows: { to: { enabled: false }, middle: { enabled: true, type: 'diamond' } }, dashes: true }
    }
  })))

  edges = edges.flat().filter(Boolean)

  articles = Array.from(articles)

  if (!articles.length) {
    app.citationNetworkIsLoading = false
  }

  // Sort hierarchical levels by rank of year
  const years = Array.from(new Set(articles.map(article => article?.year).sort()))

  const nodes = articles.map(article => ({
    id: article.id,
    title: htmlTitle(app.authorStringShort(article.authors) + '. <a><em>' + article.title + '</em></a>. ' + article.journal + '. ' + article.year + '.<br>(Double click opens article: <a>' + String(app.articleLink(article)).substr(0, 28) + '...</a>)'),
    level: years.indexOf(article.year),
    group: article[app.citationNetworkNodeColor],
    value: app.rankNumber(article.id),
    shape: (sourceId === article.id) ? 'diamond' : (app.seedArticlesIds.includes(article.id) ? 'dot' : (app.citedArticlesIds.includes(article.id) ? 'triangle' : (app.citingArticlesIds.includes(article.id) ? 'triangleDown' : 'hexagon'))), // TODO maybe differentiate shape between co-cited and co-citing?
    label: article.authors[0]?.LN + '\n' + article.year
  }))

  // Create network
  const options = {
    layout: {
      hierarchical: {
        direction: (app.currentGraph.citationNetworkTurned) ? 'LR' : 'DU',
        levelSeparation: 40,
        nodeSpacing: 10
      }
    },
    nodes: {
      font: {
        strokeWidth: 3,
        strokeColor: '#eeeeee'
      },
      scaling: {
        min: 3,
        max: 30,
        label: {
          enabled: true,
          min: 10,
          max: 30,
          maxVisible: 300,
          drawThreshold: 10
        }
      }
    },
    edges: {
      color: {
        color: 'rgba(0,0,0,0.05)',
        highlight: 'rgba(0,0,0,0.8)'
      },
      arrows: {
        to: {
          enabled: true,
          scaleFactor: 0.4
        },
        middle: {
          enabled: false,
          scaleFactor: 0.4
        }
      },
      width: 0.8,
      selectionWidth: 0.8,
      smooth: false
    },
    interaction: {
      hideEdgesOnDrag: true,
      hideEdgesOnZoom: true,
      keyboard: {
        enabled: true,
        bindToWindow: false,
        autoFocus: false
      }
    },
    physics: {
      enabled: true,
      hierarchicalRepulsion: {
        nodeDistance: 80
      }
    },
    configure: {
      enabled: true,
      filter: 'layout,physics,nodes,edges',
      container: document.getElementById('citationNetworkConfigure'),
      showButton: false
    }
  }

  citationNetwork = new vis.Network(document.getElementById('citationNetwork'), { nodes, edges }, options)
  citationNetwork.setOptions(vm.currentGraph.customConfigCitationNetwork)
  citationNetwork.on('click', networkOnClick)
  citationNetwork.on('doubleClick', networkOnDoubleClick)

  citationNetwork.stabilize(citationNetwork.body.nodeIndices.length * 100)
  citationNetwork.on('stabilizationIterationsDone', function (params) {
    app.citationNetworkIsLoading = false
    citationNetwork.setOptions({ physics: false })
    citationNetwork.fit()
  })

  // Draw a white background behind canvas so that right-click "Open/Save Image" works properly
  citationNetwork.on('beforeDrawing', function (ctx) {
    // https://github.com/almende/vis/issues/2292#issuecomment-372044181
    // save current translate/zoom
    ctx.save()
    // reset transform to identity
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    // fill background with solid white
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height)
    // restore old transform
    ctx.restore()
  })

  citationNetwork.on('configChange', function (config) {
    // Merge new config changes with previous config changes
    vm.currentGraph.customConfigCitationNetwork = deepSeal(deepMerge(vm.currentGraph.customConfigCitationNetwork ?? {}, config))
  })

  function networkOnClick (params) {
    let selectedNodeId

    // Select corresponding row in table
    if (params.nodes.length > 0) {
      selectedNodeId = params.nodes[0]
      app.selectId(selectedNodeId)
    // Don't select edges
    } else {
      app.selectedArticle = undefined
      citationNetwork.setSelection({
        nodes: [],
        edges: []
      })
    }
  }

  function networkOnDoubleClick (params) {
    // Open article in new tab
    if (params.nodes.length > 0) {
      window.open(app.articleLink(app.selectedArticle), '_blank')
    } else {
      citationNetwork.fit()
    }
  }
}

function initAuthorNetwork (app, minPublications = undefined) {
  if (!document.getElementById('authorNetwork')) return false

  // Only init network if it doesn't exist yet (or was previously reset == destroyed)
  if (document.getElementById('authorNetwork').innerHTML !== '') return false

  app.authorNetworkIsLoading = true

  // Deep copy articles because otherwise sorting (and setting "x.id = ..." later) would overwrite currentGraph's articles
  const articles = JSON.parse(JSON.stringify(app.seedArticles))
  articles.sort((articleA, articleB) => (app.authorNetworkNodeColor === 'firstArticle') ? articleA.year - articleB.year : articleB.year - articleA.year)

  // Used to be "x.id = x.id || x.name" but caused too many duplicates (at least on OA), double check in the future if this has been fixed
  let allAuthors = articles.map(article => article.authors.map(x => { x.name = app.authorString([x]); x.id = x.name; return x }))
  let authorIdGroups = allAuthors.map(authorGroup => authorGroup.map(author => author.id))
  allAuthors = Object.fromEntries(allAuthors.flat().map(author => [author.id, author]))

  // Count publications per author
  const publicationsCount = {}
  authorIdGroups.flat().forEach(authorId => {
    publicationsCount[authorId] = (publicationsCount[authorId] || 0) + 1
  })

  let authorIdsWithMinPubs = []
  const links = {}

  if (!minPublications) {
    // Default minPublications: Increase iteratively until <= 50 authors are shown
    minPublications = 1
    authorIdsWithMinPubs = Object.keys(publicationsCount).filter(authorId => publicationsCount[authorId] >= minPublications)
    while (authorIdsWithMinPubs.length > 50) {
      minPublications++
      authorIdsWithMinPubs = Object.keys(publicationsCount).filter(authorId => publicationsCount[authorId] >= minPublications)
    }
    app.authorNetworkMinPublications = minPublications
  } else {
    authorIdsWithMinPubs = Object.keys(publicationsCount).filter(authorId => publicationsCount[authorId] >= minPublications)
  }

  if (!authorIdsWithMinPubs.length) {
    app.authorNetworkIsLoading = false
  }

  authorIdGroups = authorIdGroups.map(group => group.filter(authorId => authorIdsWithMinPubs.includes(authorId)))

  authorIdGroups.forEach(group => group.forEach(authorId1 => group.forEach(authorId2 => {
    if (authorId1 === authorId2) return false

    // Is there already a link for this pair? If so, make it stronger
    if (links[authorId1]?.[authorId2]) return links[authorId1][authorId2]++
    if (links[authorId2]?.[authorId1]) return links[authorId2][authorId1]++

    // Create new link
    if (!links[authorId1]) links[authorId1] = {}
    links[authorId1][authorId2] = 1
  })))

  const edges = Object.keys(links).map(authorId1 => Object.keys(links[authorId1]).map(authorId2 => {
    return { from: authorId1, to: authorId2, value: links[authorId1][authorId2], title: allAuthors[authorId1].name + ' & ' + allAuthors[authorId2].name + ' (' + links[authorId1][authorId2] / 2 + ' collaboration(s) among seed articles)' }
  })).flat(2)

  const nodes = authorIdsWithMinPubs.map(authorId => {
    const author = allAuthors[authorId]
    const isSourceAuthor = app.authorString(app.currentGraph.source.authors).includes(author.name)
    const seedArticlesAuthoredCount = app.seedArticles.filter(article => app.authorString(article.authors).includes(author.name)).length
    const authorIdGroupIndex = authorIdGroups.map(group => group.includes(author.id)).indexOf(true)
    return {
      id: author.id,
      title: htmlTitle(author.name + ': author of ' + seedArticlesAuthoredCount + ' seed articles' + (isSourceAuthor ? ' (including source)' : '') + '.<br>' + (author.affil ? 'Affiliation(s): ' + author.affil + '<br>' : '') + ' Color by ' + ((app.authorNetworkNodeColor === 'firstArticle') ? 'first' : 'last') + ' article: ' + articles[authorIdGroupIndex].title + ' <br>(Double click opens author: <a>' + app.authorLink(author).substr(0, 28) + '...</a>)'),
      group: authorIdGroupIndex,
      label: ((app.authorNetworkFirstNames) ? (author.FN + ' ') : '') + author.LN,
      value: publicationsCount[author.id],
      mass: publicationsCount[author.id],
      shape: (isSourceAuthor) ? 'diamond' : 'dot'
    }
  })

  // create a network
  const options = {
    nodes: {
      font: {
        strokeWidth: 3,
        strokeColor: '#eeeeee'
      },
      scaling: {
        min: 10,
        max: 30,
        label: {
          enabled: true,
          min: 14,
          max: 30,
          maxVisible: 30,
          drawThreshold: 8
        }
      }
    },
    edges: {
      color: {
        inherit: 'both'
      },
      smooth: false
    },
    physics: {
      solver: 'barnesHut'
    },
    interaction: {
      multiselect: true,
      hideEdgesOnDrag: true,
      hideEdgesOnZoom: true,
      keyboard: {
        enabled: true,
        bindToWindow: false,
        autoFocus: false
      }
    },
    configure: {
      enabled: true,
      filter: 'layout,physics,nodes,edges',
      container: document.getElementById('authorNetworkConfigure'),
      showButton: false
    }
  }
  authorNetwork = new vis.Network(document.getElementById('authorNetwork'), { nodes, edges }, options)
  authorNetwork.setOptions(vm.currentGraph.customConfigAuthorNetwork)
  authorNetwork.on('click', networkOnClick)
  authorNetwork.on('doubleClick', networkOnDoubleClick)

  authorNetwork.stabilize(100)
  authorNetwork.on('stabilizationIterationsDone', function (params) {
    app.authorNetworkIsLoading = false
    authorNetwork.setOptions({ physics: false })
    authorNetwork.fit()
  })

  authorNetwork.on('beforeDrawing', function (ctx) {
    // https://github.com/almende/vis/issues/2292#issuecomment-372044181
    // save current translate/zoom
    ctx.save()
    // reset transform to identity
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    // fill background with solid white
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height)
    // restore old transform
    ctx.restore()
  })

  authorNetwork.on('configChange', function (config) {
    // Merge new config changes with previous config changes
    vm.currentGraph.customConfigAuthorNetwork = deepMerge(vm.currentGraph.customConfigAuthorNetwork ?? {}, config)
  })

  function networkOnClick (params) {
    // If no node is clicked...
    if (!params.nodes.length) {
      // If an edge is selected, perform "boolean and" in regular expression through lookaheads, which means order isn't important (see https://www.ocpsoft.org/tutorials/regular-expressions/and-in-regex/)
      if (params.edges.length) {
        const edge = authorNetwork.body.data.edges.get(params.edges[0])
        params.nodes = [edge.from, edge.to]
        app.filterAuthors = '(?=.*' + allAuthors[edge.from].name + ')(?=.*' + allAuthors[edge.to].name + ')'
        // Otherwise reset uiFilterId
      } else {
        app.selectedArticle = undefined
        app.filterAuthors = ''
      }
    // If just one node is selected perform simple filter for that author
    } else if (params.nodes.length === 1) {
      app.filterAuthors = allAuthors[params.nodes[0]].name
      // If more than one node are selected, perform "boolean or" in regular expression
    } else {
      app.filterAuthors = params.nodes.map(x => allAuthors[x].name).join('|')
    }

    app.highlightNodes(params.nodes)
  }

  function networkOnDoubleClick (params) {
    // Open author in new tab
    if (params.nodes.length > 0) {
      window.open(app.authorLink(allAuthors[params.nodes[0]]), '_blank')
    } else {
      authorNetwork.fit()
    }
  }
}

/* App logic */

Vue.use(Buefy)

Vue.config.errorHandler = function (error, vm, info) {
  // Do not log Vue instances or error payloads: they may contain session-only identity fields.
  console.error('Vue rendering error')
}

const vm = new Vue({
  el: '#app',
  data: {
    // Settings
    API: 'OpenAlex', // Options: 'OpenAlex', 'Semantic Scholar', 'OpenCitations', 'Crossref'
    // Preserve this legacy S2 setting for legacy-expanded rollback compatibility.
    semanticScholarAPIKey: '',
    // Input-induced provider keys are session-only and never exported, serialized, or saved.
    inputInducedSemanticScholarAPIKey: '',
    openAlexAPIKey: '',
    retrieveCitedArticles: 10,
    retrieveCitingArticles: 10,
    enableInputInduced: ENABLE_INPUT_INDUCED,
    customListScopeMode: InducedNetwork.defaultScopeMode(ENABLE_INPUT_INDUCED),
    // These Crossref values are deliberately session-only: never save/export/log them.
    crossrefMailto: '',
    crossrefIdentityApproved: false,
    crossrefApprovedMailto: '',
    inputInducedAbortController: undefined,
    maxTabs: 5,
    autosaveResults: false,

    // Data
    graphs: [],
    newSourceId: undefined,
    file: undefined,
    listOfIds: undefined,
    listName: undefined,
    ricsRankCutoff: undefined,
    bookmarkletURL: undefined,

    // UI
    fullscreenTable: false,
    fullscreenNetwork: false,
    showColumns: ['numberInSourceReferences', 'title', 'author', 'year', 'totalCitedCount', 'totalCitingCount', 'citedCount', 'citingCount', 'coCitedCount', 'coCitingCount', 'rank', 'lookupStatus', 'referencesStatus'],
    uiFilterType: '',
    uiFilterId: '',
    filterTitleAbstract: '',
    filterAuthors: '',
    filterYearMin: undefined,
    filterYearMax: undefined,
    filterJournal: '',
    selectedArticle: undefined,
    articlesPerPage: 20,
    seedArticlesTabTablePage: 1,
    citedArticlesTabTablePage: 1,
    citingArticlesTabTablePage: 1,
    coCitedArticlesTabTablePage: 1,
    coCitingArticlesTabTablePage: 1,
    currentTabIndex: undefined,
    showArticlesTab: 'seedArticlesTab',
    showAuthorNetwork: 0,
    isLoading: false,
    isLoadingIndex: 0,
    isLoadingTotal: 0,
    citationNetworkIsLoading: undefined,
    authorNetworkIsLoading: undefined,
    showFAQ: false,
    indexFAQ: 'about',
    editListOfIds: false,
    showCitationNetworkSettings: false,
    showAuthorNetworkSettings: false,
    showOptionsAPI: false,
    showOptionsExportArticles: false,
    exportArticlesFiltered: false,
    exportArticles: ['seedArticles', 'citedArticles', 'citingArticles', 'coCitedArticles', 'coCitingArticles']
  },
  computed: {
    editedListOfIds: {
      get: function () { return (this.listOfIds || []).join('\n') },
      set: function (x) { this.listOfIds = x.split('\n').map(x => x.replaceAll(/\s/g, '')) }
    },
    currentGraph: function () {
      if (this.currentTabIndex === undefined) return {}
      return this.graphs[this.currentTabIndex]
    },
    seedArticles: function () {
      return this.currentGraph.seedArticles ?? []
    },
    citedArticles: function () {
      if (this.currentGraph.deDuplicate) return this.citedArticlesDeDuplicated
      else return this.currentGraph.citedArticles ?? []
    },
    citingArticles: function () {
      if (this.currentGraph.deDuplicate) return this.citingArticlesDeDuplicated
      else return this.currentGraph.citingArticles ?? []
    },
    coCitedArticles: function () {
      if (this.currentGraph.deDuplicate) return this.coCitedArticlesDeDuplicated
      else return this.currentGraph.coCitedArticles ?? []
    },
    coCitingArticles: function () {
      if (this.currentGraph.deDuplicate) return this.coCitingArticlesDeDuplicated
      return this.currentGraph.coCitingArticles ?? []
    },
    citedArticlesDeDuplicated: function () {
      return (this.currentGraph.citedArticles ?? []).filter(x => !this.seedArticlesIds.includes(x.id))
    },
    citingArticlesDeDuplicated: function () {
      return (this.currentGraph.citingArticles ?? []).filter(x => !(this.seedArticlesIds.includes(x.id) || this.citedArticlesIds.includes(x.id)))
    },
    coCitedArticlesDeDuplicated: function () {
      return (this.currentGraph.coCitedArticles ?? []).filter(x => !(this.seedArticlesIds.includes(x.id) || this.citedArticlesIds.includes(x.id) || this.citingArticlesIds.includes(x.id)))
    },
    coCitingArticlesDeDuplicated: function () {
      return (this.currentGraph.coCitingArticles ?? []).filter(x => !(this.seedArticlesIds.includes(x.id) || this.citedArticlesIds.includes(x.id) || this.citingArticlesIds.includes(x.id) || this.coCitedArticlesIds.includes(x.id)))
    },
    seedArticlesIds: function () {
      return this.seedArticles.map(article => article.id)
    },
    citedArticlesIds: function () {
      return this.citedArticles.map(article => article.id)
    },
    citingArticlesIds: function () {
      return this.citingArticles.map(article => article.id)
    },
    coCitedArticlesIds: function () {
      return (this.coCitedArticles ?? []).map(article => article.id)
    },
    coCitingArticlesIds: function () {
      return (this.coCitingArticles ?? []).map(article => article.id)
    },
    seedArticlesFiltered: function () {
      return this.filterArticles(this.seedArticles)
    },
    citedArticlesFiltered: function () {
      return this.filterArticles(this.citedArticles)
    },
    citingArticlesFiltered: function () {
      return this.filterArticles(this.citingArticles)
    },
    coCitedArticlesFiltered: function () {
      return this.filterArticles(this.coCitedArticles)
    },
    coCitingArticlesFiltered: function () {
      return this.filterArticles(this.coCitingArticles)
    },
    referencedCiting: function () {
      const articles = this.seedArticles.concat(this.citedArticles || []).concat(this.citingArticles || [])
      const referencedCiting = this.computeSeedArticlesRelationships(articles, this.seedArticlesIds)
      let referenced = referencedCiting.seedArticlesA
      const citing = referencedCiting.seedArticlesB
      // Reduce referenced Object to items with key in articles.id
      referenced = articles.map(x => x.id).filter(x => Object.keys(referenced).includes(x)).reduce((reducedReferenced, id) => { reducedReferenced[id] = referenced[id]; return reducedReferenced }, {})
      return { referenced, citing }
    },
    linkToShareAppendix: function () {
      if (this.currentGraph.scopeMode === 'input-induced') {
        const params = new URLSearchParams()
        params.set('API', this.currentGraph.API)
        params.set('name', this.currentGraph.tabLabel)
        params.set('scopeMode', 'input-induced')
        if (this.currentGraph.source.id) params.set('source', this.currentGraph.source.doi ? this.currentGraph.source.doi : this.currentGraph.source.id)
        if (this.currentGraph.bookmarkletURL) params.set('bookmarkletURL', this.currentGraph.bookmarkletURL)
        const listOfIds = this.currentGraph.source.customListOfReferences ? this.currentGraph.source.customListOfReferences : this.currentGraph.source.references
        params.set('listOfIds', listOfIds.join(','))
        const appendix = '?' + params.toString()
        const base = (window.location?.origin && window.location?.pathname) ? window.location.origin + window.location.pathname : ''
        return (base.length + appendix.length <= 7500) ? appendix : ''
      }
      let appendix = '?API=' + encodeURIComponent(this.currentGraph.API)
      appendix += '&name=' + encodeURIComponent(this.currentGraph.tabLabel)
      if (this.currentGraph.scopeMode === 'input-induced') appendix += '&scopeMode=input-induced'
      if (this.currentGraph.source.id) {
        appendix += '&source=' + (this.currentGraph.source.doi ? this.currentGraph.source.doi : this.currentGraph.source.id)
      }
      if (this.currentGraph.bookmarkletURL) {
        appendix += '&bookmarkletURL=' + this.currentGraph.bookmarkletURL
      }
      appendix += '&listOfIds=' + (this.currentGraph.source.customListOfReferences ? this.currentGraph.source.customListOfReferences : this.currentGraph.source.references).join(',')
      // Browser URLs are not the canonical carrier for an 804 DOI run. Use JSON when unsafe.
      return (appendix.length <= 7500) ? appendix : ''
    },
    isInputInducedGraph: function () {
      return this.currentGraph.scopeMode === 'input-induced'
    },
    hasActiveInputInducedRequest: function () {
      return this.isLoading && !!this.inputInducedAbortController
    },
    hasRetryableInputInducedChunks: function () {
      const chunks = this.currentGraph.providerRun?.chunks || []
      return InducedNetwork.activeChunkIdsForStatuses(chunks, new Set(['retry_exhausted'])).length > 0
    },
    showNumberInSourceReferences: function () {
      return this.currentGraph.API === 'Crossref' || (this.currentGraph.source.customListOfReferences !== undefined) || !this.currentGraph.source.id
    },
    exportArticlesArray: function () {
      return this.exportArticles.map(x => this[x + ((this.exportArticlesFiltered) ? 'Filtered' : '')]).flat()
    },
    yearRangeDefault: function () {
      const years = this.seedArticles.concat(this.citedArticles).concat(this.citingArticles).map(article => article.year).filter(year => Number.isFinite(year))
      return years.length ? [Math.min(...years), Math.max(...years)] : [0, 0]
    },
    filterYearRange: {
      get: function () {
        return [this.filterYearMin ?? this.yearRangeDefault[0], this.filterYearMax ?? this.yearRangeDefault[1]]
      },
      set: function (x) {
        if (x[0] !== this.yearRangeDefault[0] || this.filterYearMin) this.filterYearMin = x[0]
        if (x[1] !== this.yearRangeDefault[1] || this.filterYearMax) this.filterYearMax = x[1]
      }
    },
    // The following are settings and their default values
    maxCitedArticles: {
      get: function () { return this.currentGraph.maxCitedArticles ?? Math.min(10, this.citedArticles?.length) },
      set: function (x) { if (x >= 0 && x <= this.citedArticles?.length) this.$set(this.currentGraph, 'maxCitedArticles', Number(x)) }
    },
    maxCitingArticles: {
      get: function () { return this.currentGraph.maxCitingArticles ?? Math.min(10, this.citingArticles?.length) },
      set: function (x) { if (x >= 0 && x <= this.citingArticles?.length) this.$set(this.currentGraph, 'maxCitingArticles', Number(x)) }
    },
    minDegreeCitedArticles: {
      get: function () { return this.currentGraph.minDegreeCitedArticles ?? 1 },
      set: function (x) { this.$set(this.currentGraph, 'minDegreeCitedArticles', Number(x)) }
    },
    minDegreeCitingArticles: {
      get: function () { return this.currentGraph.minDegreeCitingArticles ?? 1 },
      set: function (x) { this.$set(this.currentGraph, 'minDegreeCitingArticles', Number(x)) }
    },
    citationNetworkNodeColor: {
      // Options: 'year', 'journal'
      get: function () { return this.currentGraph.citationNetworkNodeColor ?? 'year' },
      set: function (x) { this.$set(this.currentGraph, 'citationNetworkNodeColor', x) }
    },
    citationNetworkShowSource: {
      get: function () { return this.currentGraph.citationNetworkShowSource ?? true },
      set: function (x) { this.$set(this.currentGraph, 'citationNetworkShowSource', x) }
    },
    authorNetworkNodeColor: {
      // Options: 'firstArticle', 'lastArticle'
      get: function () { return this.currentGraph.authorNetworkNodeColor ?? 'firstArticle' },
      set: function (x) { this.$set(this.currentGraph, 'authorNetworkNodeColor', x) }
    },
    authorNetworkFirstNames: {
      get: function () { return this.currentGraph.authorNetworkFirstNames ?? false },
      set: function (x) { this.$set(this.currentGraph, 'authorNetworkFirstNames', x) }
    },
    authorNetworkMinPublications: {
      get: function () { return this.currentGraph.authorNetworkMinPublications },
      set: function (x) { this.$set(this.currentGraph, 'authorNetworkMinPublications', x) }
    },
    // The following are for the estimation of the completeness of the data
    completenessOriginalReferencesCount: function () {
      return (this.currentGraph.source.customListOfReferences || this.currentGraph.source.references).length
    },
    completenessSeedArticlesWithoutSource: function () {
      // Removes placeholders for missing articles (without id) and source article from Seed Articles list
      return this.seedArticles.filter(article => article.id && !article.isSource)
    },
    completenessOriginalReferencesFraction: function () {
      return this.completenessSeedArticlesWithoutSource.length / this.completenessOriginalReferencesCount
    },
    completenessInputHasReferences: function () {
      return arrSum(this.completenessSeedArticlesWithoutSource.map(x => (x.references?.length ?? 0) !== 0))
    },
    completenessInputReferencesFraction: function () {
      return arrAvg(this.completenessSeedArticlesWithoutSource.filter(x => (x.references?.length ?? 0) !== 0).map(x => x.references.filter(Boolean).length / x.references.length))
    },
    completenessLabel: function () {
      let label = ''
      // Show number of "original references" for source-based-graphs when available from API and for all listOfIds (i.e. file / bookmarklet) graphs
      if (['Semantic Scholar', 'Crossref', 'OpenCitations'].includes(this.currentGraph.API) || this.currentGraph.source.customListOfReferences || !this.currentGraph.source.id) {
        if (this.currentGraph.source.id) {
          label += 'Source and '
        }
        label += `${this.completenessSeedArticlesWithoutSource.length} of originally ${this.completenessOriginalReferencesCount} (${Math.round(this.completenessOriginalReferencesFraction * 100)}%) references were found in ${this.currentGraph.API}, ${this.completenessInputHasReferences} of which have reference-lists themselves (${Math.round(this.completenessInputHasReferences / this.completenessSeedArticlesWithoutSource.length * 100)}%).`
      } else {
        label = `${this.completenessInputHasReferences} of ${this.completenessSeedArticlesWithoutSource.length} seed articles ${this.currentGraph.source.id ? '(excluding source) ' : ''}have reference-lists themselves in ${this.currentGraph.API} (${Math.round(this.completenessInputHasReferences / this.completenessSeedArticlesWithoutSource.length * 100)}%).`
      }

      if (['Semantic Scholar', 'Crossref'].includes(this.currentGraph.API)) label += ` Their respective average reference completeness is ${Math.round(this.completenessInputReferencesFraction * 100)}%.`
      return label
    },
    completenessPercent: function () {
      return Math.round(this.completenessOriginalReferencesFraction * (this.completenessInputHasReferences / this.completenessSeedArticlesWithoutSource.length) * this.completenessInputReferencesFraction * 100)
    }
  },
  watch: {
    // User provided a new DOI or other id for source article
    newSourceId: function () {
      if (!this.newSourceId || !this.newSourceId.replaceAll(/\s/g, '')) return false

      this.newSourceId = this.newSourceId.replaceAll(/\s/g, '').replace(/DOI:|https:\/\/doi.org\//i, '')

      // OpenCitations and Crossref only allow DOIs as ids
      if (['OpenCitations', 'Crossref'].includes(this.API)) {
        if (this.newSourceId.match(/10\.\d{4,9}\/\S+/)) {
          this.newSourceId = this.newSourceId.match(/10\.\d{4,9}\/\S+/)[0]
        } else {
          this.errorMessage(this.newSourceId + ' is not a valid DOI, which must be in the form: 10.prefix/suffix where prefix is 4 or more digits and suffix is a string.')
          this.newSourceId = undefined
          return false
        }
      }

      if (!this.editListOfIds && !this.isLoading) this.setNewSource(this.newSourceId)
    },
    // User provided a file...
    file: function () {
      if (!this.file || !this.file.name) return false
      this.isLoading = true
      this.file.text().then(text => {
        this.isLoading = false
        // ... which is either a stored network file (JSON), which can be loaded directly
        if (this.file.type === 'application/json') {
          const graphs = JSON.parse(text)
          // However, not all JSONs loaded are necessarily from this tool
          if (Array.isArray(graphs) && graphs.every(graph => graph.localCitationNetworkVersion)) {
            this.addGraphs(graphs)
            this.file = undefined
            return true
          }
          // Also handle Co*Citation Network JSON files
          if ((typeof graphs === 'object') && Object.keys(graphs).includes('snapshot_date') && Object.keys(graphs).includes('seeds') && Object.keys(graphs).includes('works')) {
            try {
              // Sanity checks
              Object.keys(graphs.works).forEach(id => {
                const x = graphs.works[id]
                if (!Object.keys(x.linked_seeds).includes('cited_direct')) throw new Error(id + ' cited_direct missing')
                if (!Object.keys(x.linked_seeds).includes('citing_direct')) throw new Error(id + ' citing_direct missing')
                if (!Object.keys(x.linked_seeds).includes('cocited_indirect')) throw new Error(id + ' cocited_indirect missing')
                if (!Object.keys(x.linked_seeds).includes('cociting_indirect')) throw new Error(id + ' cociting_indirect missing')
                x.linked_seeds.cited_direct.map(y => { if (!graphs.seeds.includes(y)) throw new Error(id + ' cited_direct ' + y + ' not in seeds') })
                x.linked_seeds.citing_direct.map(y => { if (!graphs.seeds.includes(y)) throw new Error(id + ' citing_direct ' + y + ' not in seeds') })
                x.linked_seeds.cocited_indirect.map(y => { if (!graphs.seeds.includes(y)) throw new Error(id + ' cocited_indirect ' + y + ' not in seeds') })
                x.linked_seeds.cociting_indirect.map(y => { if (!graphs.seeds.includes(y)) throw new Error(id + ' cociting_indirect ' + y + ' not in seeds') })
                const sum = ((x.linked_seeds.cited_direct?.length ?? 0) + (x.linked_seeds.citing_direct?.length ?? 0) + (x.linked_seeds.cocited_indirect?.length ?? 0) + (x.linked_seeds.cociting_indirect?.length ?? 0))
                if (x.rank != sum) throw new Error(id + ' wrong rank ' + x.rank + ' (should be ' + sum + ')')
              })
              graphs.seeds.concat(graphs.udcs).concat(graphs.rics).forEach(id => {
                if (!Object.keys(graphs.works).includes(id)) throw new Error(id + ' not in works')
              })

              const seedArticles = coCitationNetworkResponseToArticleArray(graphs.seeds.reduce((o, key) => ({ ...o, [key]: graphs.works[key] }), {}))
              const udcs = coCitationNetworkResponseToArticleArray(graphs.udcs.reduce((o, key) => ({ ...o, [key]: graphs.works[key] }), {}))
              const rics = coCitationNetworkResponseToArticleArray(graphs.rics.reduce((o, key) => ({ ...o, [key]: graphs.works[key] }), {}))
              // Add references to seed articles
              const seedArticlesIds = seedArticles.map(x => x.id)
              udcs.filter(article => article.citations.length).forEach(article => {
                article.citations.forEach(citationId => {
                  seedArticles[seedArticlesIds.indexOf(citationId)].references.push(article.id)
                })
              })

              const timestamp = new Date(graphs.snapshot_date.replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3')).getTime()

              this.addGraphs([{
                // graphs: graphs, // keep original CCN JSON for debugging reasons
                source: { references: graphs.seeds },
                seedArticles,
                citedArticles: udcs.filter(article => article.citations.length),
                citingArticles: udcs.filter(article => article.references.length),
                tabLabel: this.file.name.replace('.json', '') + ' UDCS',
                tabTitle: this.file.name.replace('.json', '') + '\nUnranked Direct Citation Searching (UDCS)',
                allCited: true,
                allCiting: true,
                API: 'Co*Citation Network via OpenAlex',
                timestamp: timestamp,
                localCitationNetworkVersion
              }])

              this.addGraphs([{
                // graphs: graphs, // keep original CCN JSON for debugging reasons
                source: { references: graphs.seeds },
                seedArticles,
                citedArticles: rics.filter(article => article.citations.length),
                citingArticles: rics.filter(article => article.references.length),
                coCitedArticles: rics.filter(article => article.coCited.length),
                coCitingArticles: rics.filter(article => article.coCiting.length),
                tabLabel: this.file.name.replace('.json', '') + ' RICS',
                tabTitle: this.file.name.replace('.json', '') + '\nRanked (In)Direct Citation Searching (RICS)',
                API: 'Co*Citation Network via OpenAlex',
                ricsRankCutoff: graphs.rics_rank_cutoff,
                ricsRankCutoffAnalysis: deepSeal(graphs.rics_rank_cutoff_analysis),
                timestamp: timestamp,
                localCitationNetworkVersion
              }])
            } catch (e) {
              this.errorMessage('Could not load exploratory Co*Citation Network file: ' + e)
            }
            this.file = undefined
            return true
          }
        }
        // Input-induced DOI lists retain every nonblank DOI line and unusual valid characters.
        const DOIs = inputFileDois(text, this.customListScopeMode)
        if (!DOIs.length) throw new Error('No DOIs found in file.')
        this.listOfIds = DOIs
        this.listName = this.file.name
        this.editListOfIds = true
        this.file = undefined
      }).catch(e => {
        this.isLoading = false
        this.errorMessage('Error with file handling: ' + e)
        // Reset input variables so that watchers fire again even if same input is given
        this.file = undefined
      })
    },
    // A different node in the network or a different article in a table has been selected
    selectedArticle: function () {
      this.highlightNodes()
    },
    showAuthorNetwork: function () {
      this.initCurrentNetwork()
    },
    crossrefMailto: function () {
      this.crossrefIdentityApproved = false
      this.crossrefApprovedMailto = ''
    },
    enableInputInduced: function (enabled) {
      if (!enabled) this.customListScopeMode = 'legacy-expanded'
    },
    customListScopeMode: function (scopeMode) {
      if (!['input-induced', 'legacy-expanded'].includes(scopeMode)) this.customListScopeMode = 'legacy-expanded'
      else if (this.autosaveResults) localStorage.customListScopeMode = scopeMode
    }
  },
  methods: {
    // Initialize graph when new tab is opened / tab is changed
    setCurrentTabIndex: function (index) {
      // Reset UI elements when tab is changed
      this.showArticlesTab = 'seedArticlesTab'
      this.uiFilterId = ''
      this.filterTitleAbstract = ''
      this.filterAuthors = ''
      this.filterYearMin = undefined
      this.filterYearMax = undefined
      this.filterJournal = ''
      this.selectedArticle = undefined

      // Reset table paging
      this.seedArticlesTabTablePage = 1
      this.citedArticlesTabTablePage = 1
      this.citingArticlesTabTablePage = 1
      this.coCitedArticlesTabTablePage = 1
      this.coCitingArticlesTabTablePage = 1

      this.currentTabIndex = index
      if (index !== undefined) this.init()
    },
    computeSeedArticlesRelationships: function (aArticles, seedArticlesIds, variable = 'references') {
      // Replaces former populateReferencedCiting
      // Removes duplicates (e.g. https://api.crossref.org/works/10.7717/PEERJ.3544 has 5 references to DOI 10.1080/00031305.2016.1154108).
      // @param articles: Array of articles-Objects each containing id and variable
      // @param variable: Either 'references' or 'citations': Arrays of article-ids
      const seedArticlesA = {}; const seedArticlesB = {}
      aArticles.forEach(aArticle => {
        const aId = aArticle.id
        aArticle[variable]?.filter(Boolean).forEach(bId => {
          if (seedArticlesIds.includes(aId)) {
            if (!seedArticlesA[bId]) seedArticlesA[bId] = []
            if (!seedArticlesA[bId].includes(aId)) seedArticlesA[bId].push(aId)
          }
          if (seedArticlesIds.includes(bId)) {
            if (!seedArticlesB[aId]) seedArticlesB[aId] = []
            if (!seedArticlesB[aId].includes(bId)) seedArticlesB[aId].push(bId)
          }
        })
      })
      return { seedArticlesA, seedArticlesB }
    },
    setNewSource: function (id, customListOfReferences = undefined) {
      this.isLoading = true

      // Reset newSourceId (otherwise it cannot be called twice in a row with different APIs)
      this.newSourceId = undefined

      const API = this.API
      this.callAPI([id], data => this.setNewSourceResponse(data, API, customListOfReferences), API, 'source')
    },
    setNewSourceResponse: function (data, API, customListOfReferences) {
      const source = this.responseToArray(data, API)[0]
      source.isSource = true
      source.numberInSourceReferences = 0

      if (source && customListOfReferences) {
        source.references = customListOfReferences
        source.customListOfReferences = customListOfReferences
      }

      // Some papers can be found in the APIs but don't have references themselves in there
      if (!source) {
        this.isLoading = false
        return this.errorMessage(`Empty response from ${this.API} API, maybe source not found. Try other API.`)
      }
      if (!source.references?.length) {
        this.isLoading = false
        return this.errorMessage(`No references found for source in ${this.API} API, try other API.`)
      }

      this.createNewNetwork(source)
    },
    createNewNetwork: function (source) {
      // In case of file scanning, isLoading has not yet been set by setNewSource
      this.isLoading = true

      this.$buefy.toast.open({
        message: 'New query sent to ' + this.API + '.<br>This may take a while, depending on the number of references and API workload.',
        duration: 6000,
        queue: false
      })

      // Get seed articles
      this.callAPI(source.references, data => this.retrievedSeedArticles(data, source, this.API, this.retrieveCitedArticles, this.retrieveCitingArticles), this.API, 'input', this.retrieveCitedArticles, this.retrieveCitingArticles)
    },
    crossrefPreflightReason: function () {
      const mailto = this.crossrefMailto.trim()
      if (!mailto) return 'crossref_mailto_missing'
      const input = document.getElementById('crossrefMailto')
      const browserValid = input ? input.checkValidity() : /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(mailto)
      if (!browserValid) return 'crossref_mailto_invalid'
      if (!this.crossrefIdentityApproved || this.crossrefApprovedMailto !== mailto) return 'crossref_identity_declined'
      return null
    },
    inputInducedPreflightReason: function (API) {
      if (API === 'Semantic Scholar' && !String(this.inputInducedSemanticScholarAPIKey || '').trim()) return 'semantic_scholar_api_key_missing'
      if (API === 'OpenAlex' && !this.openAlexAPIKey.trim()) return 'openalex_api_key_missing'
      if (API === 'Crossref') return this.crossrefPreflightReason()
      return null
    },
    approveCrossrefIdentity: function () {
      const reason = this.crossrefPreflightReason()
      if (reason === 'crossref_mailto_missing' || reason === 'crossref_mailto_invalid') {
        this.errorMessage('Enter a valid Crossref email before granting session-only approval.')
        return false
      }
      this.crossrefApprovedMailto = this.crossrefMailto.trim()
      this.crossrefIdentityApproved = true
      return true
    },
    applyInputInducedBuild: function (graph, built, providerRun) {
      this.$set(graph, 'seedArticles', built.seedArticles)
      this.$set(graph, 'edges', built.edges)
      this.$set(graph, 'statusSummary', inducedStatusSummary(built, providerRun))
      this.$set(graph, 'citedArticles', [])
      this.$set(graph, 'citingArticles', [])
      this.$set(graph, 'providerRun', providerRun)
      if (this.currentGraph === graph) this.init()
    },
    createInputInducedNetwork: async function (listOfDois, API = this.API) {
      const model = InducedNetwork.buildInputLedger(listOfDois)
      if (!model.nodes.length) {
        this.errorMessage('Input-induced mode requires at least one valid DOI.')
        return false
      }
      if (!['Semantic Scholar', 'OpenAlex', 'Crossref'].includes(API)) {
        this.errorMessage('Input-induced mode supports Semantic Scholar, OpenAlex, or Crossref only.')
        return false
      }

      const runId = (globalThis.crypto?.randomUUID) ? globalThis.crypto.randomUUID() : 'run-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2)
      const initial = InducedNetwork.buildInputInducedGraph(model, [])
      initial.seedArticles.forEach(article => {
        article.lookupStatus = 'pending'
        article.referencesStatus = 'pending'
      })
      initial.statusSummary.notFound = 0
      initial.statusSummary.referencesUnavailable = 0
      const providerRun = {
        runId,
        provider: API,
        scopeMode: 'input-induced',
        status: 'running',
        requestCount: 0,
        startedAt: new Date().toISOString(),
        finishedAt: null,
        adapterVersion: 'input-induced-v1',
        chunkSize: null,
        chunks: [],
        failedChunkIds: [],
        cancelledChunkIds: [],
        crossrefIdentityApproval: API === 'Crossref' ? false : null
      }
      const graph = {
        schemaVersion: 2,
        scopeMode: 'input-induced',
        source: { id: null, references: model.includedDois, citations: [] },
        inputLedger: model.inputLedger,
        providerRun,
        statusSummary: inducedStatusSummary(initial, providerRun),
        API,
        seedArticles: initial.seedArticles,
        citedArticles: [],
        citingArticles: [],
        edges: [],
        tabLabel: this.listName || 'Input-induced DOI network',
        tabTitle: this.listName || 'Input-induced DOI network',
        timestamp: Date.now(),
        localCitationNetworkVersion
      }
      this.pushGraph(graph)
      this.listName = undefined
      this.bookmarkletURL = undefined
      this.isLoading = true
      this.isLoadingIndex = 0
      this.isLoadingTotal = 0

      const blockedReason = this.inputInducedPreflightReason(API)
      if (blockedReason) {
        const blocked = InducedNetwork.buildInputInducedGraph(model, [], { blockedAuthorizationReason: blockedReason })
        providerRun.status = 'blocked_authorization'
        providerRun.finishedAt = new Date().toISOString()
        providerRun.crossrefIdentityApproval = API === 'Crossref' ? false : null
        this.applyInputInducedBuild(graph, blocked, providerRun)
        this.isLoading = false
        this.isLoadingTotal = 0
        this.saveState(true, false)
        return false
      }

      const abortController = new AbortController()
      this.inputInducedAbortController = abortController
      let completed = false
      try {
        const runtime = {
          fetchImpl: fetch,
          semanticScholarAPIKey: API === 'Semantic Scholar' ? String(this.inputInducedSemanticScholarAPIKey || '').trim() : null,
          openAlexAPIKey: API === 'OpenAlex' ? this.openAlexAPIKey.trim() : null,
          crossrefMailto: API === 'Crossref' ? this.crossrefMailto.trim() : null,
          signal: abortController.signal
        }
        const adapter = getInputInducedAdapter(API, runtime)
        const adapterRun = await runInputInducedAdapter(adapter, model, runtime)
        const built = InducedNetwork.buildInputInducedGraph(model, adapterRun.records)
        Object.assign(providerRun, adapterRun.providerRun, {
          runId,
          scopeMode: 'input-induced',
          startedAt: providerRun.startedAt,
          finishedAt: new Date().toISOString(),
          crossrefIdentityApproval: API === 'Crossref' ? true : null
        })
        applyInducedReconciliationOutcome(providerRun, built)
        // Keep only normalized session data in memory for retry; it is non-enumerable and never exported.
        Object.defineProperty(graph, '_inducedRecords', { value: adapterRun.records, configurable: true, writable: true, enumerable: false })
        this.applyInputInducedBuild(graph, built, providerRun)
        this.saveState(true, false)
        completed = providerRun.status === 'complete'
      } catch (error) {
        const failures = model.includedDois.map(doi => ({ doi, terminalStatus: 'retry_exhausted', lookupFailureReason: 'input_induced_runtime_error' }))
        const failed = InducedNetwork.buildInputInducedGraph(model, failures)
        providerRun.status = 'failed'
        providerRun.finishedAt = new Date().toISOString()
        this.applyInputInducedBuild(graph, failed, providerRun)
        this.errorMessage('Input-induced run ended before provider results could be processed.')
      } finally {
        this.inputInducedAbortController = undefined
        this.isLoading = false
        this.isLoadingTotal = 0
      }
      return completed
    },
    cancelInputInducedRun: function () {
      if (this.inputInducedAbortController) this.inputInducedAbortController.abort()
    },
    retryFailedInputInducedChunks: async function () {
      const graph = this.currentGraph
      if (graph.scopeMode !== 'input-induced' || graph.providerRun?.status === 'blocked_authorization') return false
      const provider = graph.providerRun?.provider
      if (!['Semantic Scholar', 'OpenAlex', 'Crossref'].includes(provider) || graph.API !== provider) {
        this.errorMessage('Saved run provider metadata is inconsistent. Start a new run instead of retrying.')
        return false
      }
      const chunks = graph.providerRun?.chunks || []
      const retryableChunkIds = new Set(InducedNetwork.activeChunkIdsForStatuses(chunks, new Set(['retry_exhausted'])))
      const latestRetryableChunks = new Map()
      chunks.forEach(chunk => {
        if (retryableChunkIds.has(chunk.chunkId)) latestRetryableChunks.set(chunk.chunkId, chunk)
      })
      const retryableChunks = Array.from(latestRetryableChunks.values())
      if (!retryableChunks.length) return false
      const eligibilityDelayMs = InducedNetwork.retryEligibilityDelay(retryableChunks)
      if (eligibilityDelayMs > 0) {
        this.errorMessage('Failed chunks are rate-limited until their recorded next eligible time. Retry after that time.')
        return false
      }
      if (!graph._inducedRecords) {
        this.errorMessage('This saved run can be inspected and exported, but retry requires an in-session run receipt. Start a new run to retry.')
        return false
      }
      if (this.inputInducedPreflightReason(provider)) {
        this.errorMessage('A current session API authorization is required before retrying failed chunks.')
        return false
      }
      const model = InducedNetwork.buildInputLedger(graph.inputLedger)
      const retryPositions = new Set(retryableChunks.flatMap(chunk => {
        if (Array.isArray(chunk.inputPositions) && chunk.inputPositions.length) return chunk.inputPositions
        const start = Math.max(0, (chunk.inputStart || 1) - 1)
        const end = chunk.inputEnd || start + chunk.itemCount
        return model.nodes.slice(start, end).map(node => node.inputOrder)
      }))
      const retryDois = model.nodes.filter(node => retryPositions.has(node.inputOrder)).map(node => node.doi)
      const abortController = new AbortController()
      this.inputInducedAbortController = abortController
      this.isLoading = true
      let completed = false
      try {
        const runtime = {
          fetchImpl: fetch,
          semanticScholarAPIKey: provider === 'Semantic Scholar' ? String(this.inputInducedSemanticScholarAPIKey || '').trim() : null,
          openAlexAPIKey: provider === 'OpenAlex' ? this.openAlexAPIKey.trim() : null,
          crossrefMailto: provider === 'Crossref' ? this.crossrefMailto.trim() : null,
          signal: abortController.signal
        }
        const adapter = getInputInducedAdapter(provider, runtime)
        const resumeAttemptCount = (graph.providerRun.resumeAttemptCount || 0) + 1
        const retry = await runInputInducedAdapter(adapter, model, runtime, retryDois, {
          receiptSuffix: 'retry-' + resumeAttemptCount,
          resumedFromChunkIds: retryableChunks.map(chunk => chunk.chunkId)
        })
        const retained = graph._inducedRecords.filter(record => !retryDois.includes(InducedNetwork.normalizeDoi(record.doi)))
        const records = retained.concat(retry.records)
        const built = InducedNetwork.buildInputInducedGraph(model, records)
        graph._inducedRecords = records
        const priorChunks = graph.providerRun.chunks.slice()
        const mergedChunks = priorChunks.concat(retry.providerRun.chunks)
        const failedChunkIds = InducedNetwork.activeChunkIdsForStatuses(mergedChunks, new Set(['failed_terminal', 'retry_exhausted']))
        const cancelledChunkIds = InducedNetwork.activeChunkIdsForStatuses(mergedChunks, new Set(['cancelled']))
        const status = InducedNetwork.deriveProviderRunStatus(mergedChunks)
        const providerRun = Object.assign({}, graph.providerRun, retry.providerRun, {
          requestCount: graph.providerRun.requestCount + retry.providerRun.requestCount,
          chunks: mergedChunks,
          failedChunkIds,
          cancelledChunkIds,
          status,
          resumeAttemptCount,
          finishedAt: new Date().toISOString(),
          crossrefIdentityApproval: provider === 'Crossref' ? true : null
        })
        applyInducedReconciliationOutcome(providerRun, built)
        this.applyInputInducedBuild(graph, built, providerRun)
        this.saveState(true, false)
        completed = providerRun.status === 'complete'
      } catch (error) {
        this.errorMessage('Retry ended before provider results could be processed.')
      } finally {
        this.inputInducedAbortController = undefined
        this.isLoading = false
        this.isLoadingTotal = 0
      }
      return completed
    },
    retrievedSeedArticles: function (data, source, API, retrieveCitedArticles, retrieveCitingArticles) {
      let seedArticles = this.responseToArray(data, API)

      // If source has customListOfReferences its references must be updated to match id format of API (otherwise citedCount and citingCount and network don't work correctly)
      // Original list was kept in source.customListOfReferences
      if (source.customListOfReferences) {
        source.references = seedArticles.map(article => article.id)
      }

      // Don't put source in seedArticles when a list without source was loaded
      const seedArticlesIdsWithoutSource = seedArticles.map(article => article.id)
      if (source.id) seedArticles = seedArticles.concat(source)
      const seedArticlesIds = seedArticles.map(article => article.id)

      // Temporary scope variables needed (without having been reduced like in computed.referencedCiting!) for getting id lists for Top Cited / Top Citing
      let referenced, citing
      if (!(retrieveCitedArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API))) {
        referenced = this.computeSeedArticlesRelationships(seedArticles, seedArticlesIds).seedArticlesA
      }
      if (!(retrieveCitingArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API))) {
        citing = this.computeSeedArticlesRelationships(seedArticles, seedArticlesIds, 'citations').seedArticlesA
      }

      // Delete citations arrays in articles to save space, they were only needed for calculating citing (above) for "Top Citing"
      seedArticles = seedArticles.map(article => { delete article.citations; return article })

      // Add new tab
      const newGraph = {
        source,
        seedArticles,
        citedArticles: (retrieveCitedArticles) ? undefined : [], // undefined leads to loading indicator, empty array means no references
        citingArticles: (retrieveCitingArticles && API !== 'Crossref') ? undefined : [], // undefined leads to loading indicator, empty array means no citations
        tabLabel: source.id ? ((source.authors[0] && source.authors[0].LN) + ' ' + source.year) : this.listName,
        tabTitle: source.id ? source.title : this.listName,
        bookmarkletURL: this.bookmarkletURL,
        API,
        allCited: retrieveCitedArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API),
        allCiting: retrieveCitingArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API),
        timestamp: Date.now(),
        localCitationNetworkVersion
      }
      this.pushGraph(newGraph)
      vm.saveState(true, false)
      this.isLoading = false
      this.listName = undefined
      this.bookmarkletURL = undefined

      /* Perform API call for All / Top Cited (formerly References / Incoming suggestions) */
      // OA & S2: If All Cited (i.e. references) are supposed to be retrieved get multiple references at once based on seedArticlesIds (faster)
      // Otherwise use ids derived from references
      let citedArticlesIds
      if (!(retrieveCitedArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API))) {
        citedArticlesIds = Object.keys(referenced)
          // De-duplicate vs seedArticles in case only Top Cited are retrieved
          .filter(x => !seedArticlesIds.includes(x))
          // Sort and slice for Top Cited
          .sort((a, b) => referenced[b].length - referenced[a].length).slice(0, retrieveCitedArticles)
      }
      this.callAPI((retrieveCitedArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API)) ? seedArticlesIdsWithoutSource : citedArticlesIds, data => this.retrievedCitedArticles(data, API, newGraph, retrieveCitingArticles, citing, seedArticlesIds), API, 'references', retrieveCitedArticles, 0)
    },
    retrievedCitedArticles: function (data, API, newGraph, retrieveCitingArticles, citing, seedArticlesIds) {
      let citedArticles = this.responseToArray(data, API)
      // OpenCitations always has citations properties, delete to save space
      citedArticles = citedArticles.map(article => { delete article.citations; return article })

      // Careful: Array/object item setting can't be picked up by Vue (https://vuejs.org/v2/guide/list.html#Caveats)
      deepSeal(citedArticles)
      this.$set(newGraph, 'citedArticles', citedArticles)
      this.saveState(true, false)
      if (this.currentGraph === newGraph) this.init()

      /* Perform API call for All / Top Citing (formerly Citations / Outgoing suggestions) */
      // Only works with OpenAlex, Semantic Scholar and OpenCitations
      // OA & S2: If All Citing (i.e. citations) are supposed to be retrieved get multiple citations at once based on seedArticlesIds (faster)
      // Otherwise use ids derived from citations
      if (this.retrieveCitingArticles && ['OpenAlex', 'Semantic Scholar', 'OpenCitations'].includes(API)) {
        let citingArticlesIds
        if (!(retrieveCitingArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API))) {
          citingArticlesIds = Object.keys(citing)
            // De-duplicate vs seedArticles & citedArticles in case only Top Citing are retrieved
            .filter(x => !seedArticlesIds.includes(x) && !citedArticles.map(x => x.id).includes(x))
            // Sort and slice for Top Citing
            .sort((a, b) => citing[b].length - citing[a].length).slice(0, retrieveCitingArticles)
        }
        this.callAPI((retrieveCitingArticles === Infinity && ['OpenAlex', 'Semantic Scholar'].includes(API)) ? seedArticlesIds : citingArticlesIds, data => this.retrievedCitingArticles(data, API, newGraph), API, 'citations', 0, retrieveCitingArticles)
      }
    },
    retrievedCitingArticles: function (data, API, newGraph) {
      let citingArticles = this.responseToArray(data, API)
      // OpenCitations always has citations properties, delete to save space
      citingArticles = citingArticles.map(article => { delete article.citations; return article })

      // Careful: Array/object item setting can't be picked up by Vue (https://vuejs.org/v2/guide/list.html#Caveats)
      deepSeal(citingArticles)
      this.$set(newGraph, 'citingArticles', citingArticles)
      this.saveState(true, false)

      if (this.currentGraph === newGraph) this.init()
    },
    pushGraph: function (newGraph) {
      // Freeze these large objects for performance (happens on the first call of init, is ignored afterwards)
      // An induced run keeps its bounded scheduler receipt mutable until terminal state.
      if (newGraph.scopeMode !== 'input-induced') {
        deepSeal(newGraph.source)
        deepSeal(newGraph.seedArticles)
        deepSeal(newGraph.citedArticles)
        deepSeal(newGraph.citingArticles)
        deepSeal(newGraph.coCitedArticles)
        deepSeal(newGraph.coCitingArticles)
        deepSeal(newGraph.customConfigCitationNetwork)
      }
      this.graphs.push(newGraph)

      // Don't keep more articles in tab-bar than maxTabs
      if (this.graphs.length > this.maxTabs) this.graphs = this.graphs.slice(1)

      // Let user explore seed articles while suggestions are still loading
      this.setCurrentTabIndex(this.graphs.length - 1)
    },
    clickOpenReferences: function (article) {
      const id = article.id
      const graphSourceIds = this.graphs.map(graph => graph.source.id)

      // If reference is already open in a different tab: change tabs only
      if (graphSourceIds.includes(id)) {
        this.setCurrentTabIndex(graphSourceIds.indexOf(id))
      // Load new source through API when source used different API than currently active
      } else {
        this.newSourceId = String(article.doi)
      }
    },
    clickAddNewSource: function () {
      let message = (this.API === 'OpenAlex')
        ? 'Enter <a href="https://docs.openalex.org/api-entities/works/work-object#ids" target="_blank">DOI / PMID / other ID</a> of new source article'
        : ((this.API === 'Semantic Scholar')
            ? 'Enter <a href="https://api.semanticscholar.org/graph/v1#operation/get_graph_get_paper_references" target="_blank">DOI / PMID / ARXIV / other ID</a> of new source article'
            : 'Enter <a href="https://en.wikipedia.org/wiki/Digital_object_identifier" target="_blank">DOI</a> of new source article')
      if (!this.editListOfIds) message += ' and use its references as seed articles. <a onclick="vm.editListOfIds=true; document.querySelector(`footer.modal-card-foot:last-child button`).click()">Enter custom list of IDs instead.</a>'
      this.$buefy.dialog.prompt({
        message,
        inputAttrs: {
          placeholder: 'doi:10.1126/SCIENCE.AAC4716',
          maxlength: 50,
          value: this.newSourceId,
          required: null
        },
        onConfirm: value => { this.newSourceId = value }
      })
    },
    clickCloseTab: function (index) {
      // Close tab
      this.graphs.splice(index, 1)
      // If a tab is closed before the selected one or the last tab is selected and closed: update currentTabIndex
      if (this.currentTabIndex > index || this.currentTabIndex > this.graphs.length - 1) {
        if (this.currentTabIndex === 0) this.setCurrentTabIndex(undefined)
        else this.setCurrentTabIndex(this.currentTabIndex - 1)
      }
      this.saveState(true, false)
    },
    clickCloseAllTabs: function () {
      this.$buefy.dialog.confirm({
        message: 'Do you want to close all network tabs?',
        type: 'is-danger',
        confirmText: 'Close All',
        onConfirm: () => {
          this.setCurrentTabIndex(undefined)
          this.graphs = []
          this.saveState(true, false)
          this.resetBothNetworks()
        }
      })
    },
    highlightNodes: function (selectedAuthorNodeIds = undefined) {
      const network = (this.showAuthorNetwork) ? authorNetwork : citationNetwork

      if (!network) return false

      let selectedNodeIds

      // Co-authorship network
      if (this.showAuthorNetwork) {
        if (selectedAuthorNodeIds) {
          selectedNodeIds = selectedAuthorNodeIds
        // If no nodes are clicked they depend on table selection
        } else if (this.selectedArticle) {
          selectedNodeIds = []
          // authorString converts author to full name, as currently used as node id in authorNetwork
          this.selectedArticle.authors.map(x => this.authorString([x])).forEach(author => {
            if (network.body.data.nodes.getIds().includes(author)) {
              selectedNodeIds.push(author)
            }
          })
        } else {
          selectedNodeIds = []
        }
      // Citation network
      } else {
        if (this.selectedArticle && network.body.data.nodes.getIds().includes(this.selectedArticle.id)) {
          selectedNodeIds = [this.selectedArticle.id]
        } else {
          selectedNodeIds = []
        }
      }

      network.selectNodes(selectedNodeIds)
      // Only highlight connected nodes in citationNetwork
      const connectedNodes = (!this.showAuthorNetwork) ? network.getConnectedNodes(selectedNodeIds) : []

      // Code loosely adapted from: https://github.com/visjs/vis-network/blob/master/examples/network/exampleApplications/neighbourhoodHighlight.html
      const updatedNodes = network.body.data.nodes.get().map(node => {
        // In citation network the currently selected node should be temporarily maximized for visiblity
        if (!this.showAuthorNetwork) {
          if (selectedNodeIds.includes(node.id)) {
            if (node.cachedValue === undefined) {
              node.cachedValue = node.value
              // Temporarily give selected (and thus highlighted) node the maximum value to match with largest node
              node.value = Math.max.apply(null, citationNetwork.body.data.nodes.get().map(x => x.value))
            }
          } else {
            if (node.cachedValue !== undefined) {
              node.value = node.cachedValue
              node.cachedValue = undefined
            }
          }
        }
        // Show color and label for either highlighted nodes or all nodes if none are highlighted
        if (selectedNodeIds.includes(node.id) || connectedNodes.includes(node.id) || (!selectedNodeIds.length && !this.selectedArticle)) {
          node.color = undefined
          if (node.hiddenLabel !== undefined) {
            node.label = node.hiddenLabel
            node.hiddenLabel = undefined
          }
        } else {
          node.color = 'rgba(200,200,200,0.3)'
          if (node.hiddenLabel === undefined) {
            node.hiddenLabel = node.label
            node.label = undefined
          }
        }
        return node
      })

      network.body.data.nodes.update(updatedNodes)
    },
    selectId: function (id) {
      // Seed article node was clicked (circle)
      if (this.seedArticlesIds.includes(id)) {
        this.showArticlesTab = 'seedArticlesTab'
        this.selectedArticle = this.seedArticles[this.seedArticlesIds.indexOf(id)]
        this.seedArticlesTabTablePage = Math.ceil((this.$refs.seedArticlesTabTable.newData.indexOf(this.selectedArticle) + 1) / vm.articlesPerPage)
      // Cited article node was clicked (up-pointing triangle)
      } else if (this.citedArticlesIds.includes(id)) {
        this.showArticlesTab = 'citedArticlesTab'
        this.selectedArticle = this.citedArticles[this.citedArticlesIds.indexOf(id)]
        this.citedArticlesTabTablePage = Math.ceil((this.$refs.citedArticlesTabTable.newData.indexOf(this.selectedArticle) + 1) / vm.articlesPerPage)
      // Citing article node was clicked (down-pointing triangle)
      } else if (this.citingArticlesIds.includes(id)) {
        this.showArticlesTab = 'citingArticlesTab'
        this.selectedArticle = this.citingArticles[this.citingArticlesIds.indexOf(id)]
        this.citingArticlesTabTablePage = Math.ceil((this.$refs.citingArticlesTabTable.newData.indexOf(this.selectedArticle) + 1) / vm.articlesPerPage)
      // Co-Cited article node was clicked (diamond)
      } else if (this.coCitedArticlesIds.includes(id)) {
        this.showArticlesTab = 'coCitedArticlesTab'
        this.selectedArticle = this.coCitedArticles[this.coCitedArticlesIds.indexOf(id)]
        this.coCitedArticlesTabTablePage = Math.ceil((this.$refs.coCitedArticlesTabTable.newData.indexOf(this.selectedArticle) + 1) / vm.articlesPerPage)
      // Co-Citing article node was clicked (diamond)
      } else if (this.coCitingArticlesIds.includes(id)) {
        this.showArticlesTab = 'coCitingArticlesTab'
        this.selectedArticle = this.coCitingArticles[this.coCitingArticlesIds.indexOf(id)]
        this.coCitingArticlesTabTablePage = Math.ceil((this.$refs.coCitingArticlesTabTable.newData.indexOf(this.selectedArticle) + 1) / vm.articlesPerPage)
      // This should not occur
      } else {
        this.errorMessage('Error: Undefined node was clicked')
      }
      if (document.getElementById(this.selectedArticle.id)) document.getElementById(this.selectedArticle.id).scrollIntoView({ behavior: 'smooth', block: 'center' })
    },
    init: function () {
      this.resetBothNetworks()
      this.initCurrentNetwork()
    },
    resetBothNetworks: function () {
      this.resetCitationNetwork()
      this.resetAuthorNetwork()
    },
    resetCurrentNetwork: function () {
      if (this.showAuthorNetwork) this.resetAuthorNetwork()
      else this.resetCitationNetwork()
    },
    resetCitationNetwork: function () {
      if (citationNetwork) citationNetwork.destroy()
      citationNetwork = undefined
      // Prevent multiple configurators to be added one after another
      document.getElementById('citationNetworkConfigure').innerHTML = ''
    },
    resetAuthorNetwork: function () {
      if (authorNetwork) authorNetwork.destroy()
      authorNetwork = undefined
      // Prevent multiple configurators to be added one after another
      document.getElementById('authorNetworkConfigure').innerHTML = ''
    },
    initCurrentNetwork: function () {
      // Networks are handled by vis.js outside of Vue through these two global init function
      if (this.showAuthorNetwork) initAuthorNetwork(this, this.authorNetworkMinPublications)
      else initCitationNetwork(this, this.currentGraph.minDegreeCitedArticles, this.currentGraph.minDegreeCitingArticles)
      this.highlightNodes()
    },
    citedCount: function (id) {
      if (id === undefined) return undefined
      return (this.referencedCiting.referenced[id]?.length || 0)
    },
    citingCount: function (id) {
      if (id === undefined) return undefined
      return (this.referencedCiting.citing[id]?.length || 0)
    },
    articleIdToObject: function (id) {
      // This order is important and must be consistent throughout the app because this is the order by which articles are de-duplicated
      if (this.seedArticlesIds.includes(id)) return this.seedArticles[this.seedArticlesIds.indexOf(id)]
      if (this.citedArticlesIds.includes(id)) return this.citedArticles[this.citedArticlesIds.indexOf(id)]
      if (this.citingArticlesIds.includes(id)) return this.citingArticles[this.citingArticlesIds.indexOf(id)]
      if (this.coCitedArticlesIds.includes(id)) return this.coCitedArticles[this.coCitedArticlesIds.indexOf(id)]
      if (this.coCitingArticlesIds.includes(id)) return this.coCitingArticles[this.coCitingArticlesIds.indexOf(id)]
    },
    coCitedCount: function (id) {
      return this.articleIdToObject(id).coCited?.length ?? 0
    },
    coCitingCount: function (id) {
      return this.articleIdToObject(id).coCiting?.length ?? 0
    },
    rankNumber: function (id) {
      return this.citedCount(id) + this.citingCount(id) + this.coCitedCount(id) + this.coCitingCount(id)
    },
    // Wrapper for Buefy tables with third argument "ascending"
    sortAuthorsWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => x.authors[0]?.LN, x => x.title)
    },
    sortReferencesWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => x.referencesCount ?? x.references?.length, x => x.title)
    },
    sortCitedWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => this.citedCount(x.id), x => x.title)
    },
    sortCitingWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => this.citingCount(x.id), x => x.title)
    },
    sortCoCitedWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => x.coCited?.length, x => x.title)
    },
    sortCoCitingWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => x.coCiting?.length, x => x.title)
    },
    sortRankWrapper: function (a, b, ascending) {
      return this.sortWrapper(a, b, ascending, x => this.citedCount(x.id) + this.citingCount(x.id) + (x.coCited?.length) + (x.coCiting?.length), x => x.title)
    },
    sortWrapper: function (a, b, ascending, firstSortColumn, secondSortColumn) {
      // compareFunction for array.sort(), in this case descending by default (https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array/sort)
      function compare (articleA, articleB) {
        // Sort by firstSortColumn
        let a = firstSortColumn(articleA)
        let b = firstSortColumn(articleB)
        // In case of a tie sort by secondSortColumn
        if (a === b && secondSortColumn) {
          a = secondSortColumn(articleA)
          b = secondSortColumn(articleB)
        }
        if (typeof(a) === 'string' || typeof(b) === 'string') return (a ?? '').localeCompare(b ?? '')
        return (a ?? -1) - (b ?? -1)
      }
      return (ascending) ? compare(a, b) : compare(b, a)
    },
    callAPI: function (ids, responseFunction, API, phase, retrieveCitedArticles = 0, retrieveCitingArticles = 0) {
      if (API === 'OpenAlex') {
        return openAlexWrapper(ids, responseFunction, phase, retrieveCitedArticles, retrieveCitingArticles)
      } else if (API === 'Semantic Scholar') {
        return semanticScholarWrapper(ids, responseFunction, phase, retrieveCitedArticles, retrieveCitingArticles)
      } else if (API === 'OpenCitations') {
        return openCitationsWrapper(ids, responseFunction, phase)
      } else if (API === 'Crossref') {
        return crossrefWrapper(ids, responseFunction, phase)
      } else if (API === 'Co*Citation Network via OpenAlex') {
        return coCitationNetworkAPI(ids)
      } else {
        return this.errorMessage("Undefined API '" + API + "'. Must be one of 'OpenAlex', 'Semantic Scholar', 'OpenCitations', 'Crossref', 'Co*Citation Network via OpenAlex'.")
      }
    },
    responseToArray: function (data, API) {
      let articles
      if (API === 'Semantic Scholar') {
        articles = semanticScholarResponseToArticleArray(data)
      } else if (API === 'OpenAlex') {
        articles = openAlexResponseToArticleArray(data)
      } else if (API === 'OpenCitations') {
        articles = openCitationsResponseToArticleArray(data)
      } else if (API === 'Crossref') {
        articles = crossrefResponseToArticleArray(data)
      }
      // Remove duplicates - important for de-duplication of All Cited (i.e. references) / All Citing (i.e. citations) (in the sense of proper duplicates within one category (not in the sense of "de-duplicated against Seed Articles and Cited"), can be duplicated mostly with S2 but also to lesser extent with OA), rarely also needed for other calls, e.g. for S2 in references of 10.1111/J.1461-0248.2009.01285.X, eebf363bc78ca7bc16a32fa339004d0ad43aa618 came up twice
      articles = articles.reduce((articlesKeep, article) => {
        const articlesKeepIds = articlesKeep.map(x => x.id)
        // Keep placeholders (id undefined) and non-duplicates
        if (article.id === undefined || !articlesKeepIds.includes(article.id)) {
          articlesKeep.push(article)
        } else {
          // S2: All Cited (i.e. references) and All Citing (i.e. citations) always only have one reference (the one that called them) - merge them on de-duplication
          if (article.references?.length === 1) {
            // This should only occur for All Citing (i.e. citations) for S2
            if (!articlesKeep[articlesKeepIds.indexOf(article.id)].references.includes(article.references[0])) articlesKeep[articlesKeepIds.indexOf(article.id)].references.push(article.references[0])
          } else if (article.citations?.length === 1) {
            // This should only occur for All Cited (i.e. references) for S2
            if (!articlesKeep[articlesKeepIds.indexOf(article.id)].citations.includes(article.citations[0])) articlesKeep[articlesKeepIds.indexOf(article.id)].citations.push(article.citations[0])
          }
        }
        return articlesKeep
      }, [])
      // Sort article arrays by years, number of references, number of global citations (fairly arbitrary but this order is never visible except RIS & CSV export)
      articles.sort((a, b) => a.year - b.year || a.references?.length - b.references?.length || a.referencesCount - b.referencesCount || a.citationsCount - b.citationsCount)
      return articles
    },
    errorMessage: function (message) {
      this.$buefy.toast.open({
        message: String(message),
        type: 'is-danger',
        duration: 20000,
        queue: false,
        pauseOnHover: true
      })
    },
    saveState: function (saveGraphs = true, saveSettings = true) {
      if (this.autosaveResults) {
        if (saveGraphs) {
          const copiedGraphs = JSON.parse(JSON.stringify(this.graphs)).map(graph => {
            // Don't save Cited / Citing still in loading phase (undefined), otherwise they the loading wheel would be shown eternally on reload
            if (graph.citedArticles === undefined) graph.citedArticles = []
            if (graph.citingArticles === undefined) graph.citingArticles = []

            return graph
          })
          try {
            localStorage.graphs = JSON.stringify(copiedGraphs)
          } catch(e) {
            this.errorMessage('Could not cache networks in browser local storage, likely due to space constraints. Use \'download full network as JSON\' instead. Error message: ' + e)
          }
        }
        if (saveSettings) {
          localStorage.autosaveResults = true
          localStorage.API = this.API
          localStorage.retrieveCitedArticles = this.retrieveCitedArticles
          localStorage.retrieveCitingArticles = this.retrieveCitingArticles
          localStorage.semanticScholarAPIKey = this.semanticScholarAPIKey
          localStorage.customListScopeMode = this.customListScopeMode
        }
      } else {
        // Do not clear unrelated application storage because this app's cache was disabled.
        ['graphs', 'autosaveResults', 'API', 'retrieveCitedArticles', 'retrieveCitingArticles', 'semanticScholarAPIKey', 'customListScopeMode'].forEach(key => localStorage.removeItem(key))
      }
    },
    filterArticles: function (articles) {
      // UI-defined filters
      if (this.uiFilterType && this.uiFilterId) {
        let ids
        switch (this.uiFilterType) {
          case 'citedById':
            ids = this.referencedCiting.citing[this.uiFilterId]
            articles = articles.filter(article => ids?.includes(article.id))
            break
          case 'citingId':
            ids = this.referencedCiting.referenced[this.uiFilterId]
            articles = articles.filter(article => ids?.includes(article.id))
            break
          case 'citedBySeedArticleId':
            articles = this.citedBySeedArticleId(articles, this.uiFilterId)
            break
          case 'citingSeedArticleId':
            articles = this.citingSeedArticleId(articles, this.uiFilterId)
            break
        }
      }
      
      // User-defined filters
      const reTitleAbstract = new RegExp(this.filterTitleAbstract.trim(), 'i')
      const reAuthors = new RegExp(this.filterAuthors.trim(), 'i')
      const reJournal = new RegExp(this.filterJournal.trim(), 'i')

      return articles.filter(article =>
        (!this.filterTitleAbstract || (
          reTitleAbstract.test(article.id) ||
          reTitleAbstract.test(article.doi) ||
          reTitleAbstract.test(article.title) ||
          reTitleAbstract.test(article.abstract)
        )) && (!this.filterAuthors || (
          (
            reAuthors.test(this.authorString(article.authors)) ||
            article.authors.map(author => reAuthors.test(author.affil)).some(Boolean)
          ) ?? true
        )) && ((this.filterYearRange[0] === this.yearRangeDefault[0] && this.filterYearRange[1] === this.yearRangeDefault[1]) || (
          (
            (article.year && article.year >= this.filterYearRange[0]) &&
            (article.year && article.year <= this.filterYearRange[1])
          ) ?? true
        )) && (!this.filterJournal || (
          reJournal.test(article.journal) ?? true
        ))
      )
    },
    citedBySeedArticleId: function (articles, seedArticleId) {
      const ids = this.seedArticles[this.seedArticlesIds.indexOf(seedArticleId)]?.references
      return articles.filter(article => ids?.includes(article.id))
    },
    citingSeedArticleId: function (articles, seedArticleId) {
      return articles.filter(article => article.references?.includes(seedArticleId))
    },
    authorString: function (authors) {
      return (authors?.length) ? authors.map(x => ((x.FN) ? (x.FN) + ' ' : '') + x.LN).join(', ') : ((this.currentGraph.scopeMode === 'input-induced') ? 'Unknown author' : '')
    },
    authorStringShort: function (authors) {
      return (authors?.length > 5) ? this.authorString(authors.slice(0, 5).concat({ LN: '(' + (authors.length - 5) + ' more)' })) : this.authorString(authors)
    },
    clickToggleAutosave: function () {
      this.autosaveResults = !this.autosaveResults
      this.saveState()
      this.$buefy.toast.open({
        message: (this.autosaveResults) ? 'Local cache on' : 'Local cache off',
        type: (this.autosaveResults) ? 'is-success' : 'is-danger',
        queue: false
      })
    },
    addGraphs: function (graphs) {
      const graphTabLabels = this.graphs.map(x => x.tabLabel)
      for (let graph of graphs) {
        try {
          graph = InducedNetwork.migrateGraph(graph)
        } catch (error) {
          this.errorMessage('Could not load graph: ' + error.message)
          continue
        }
        if (!graphTabLabels.includes(graph.tabLabel)) {
          // Prior to v1.23 referenced and citing were cached in the graph object
          delete graph.referenced
          delete graph.citing
          // Prior to v1.26 seedArticles array was called input, citedArticles array was called incomingSuggestions, and citingArticles array was called outgoingSuggestions
          if (!graph.seedArticles) {
            graph.seedArticles = graph.input
            graph.citedArticles = graph.incomingSuggestions
            graph.citingArticles = graph.outgoingSuggestions
            graph.allCited = graph.allReferences
            graph.allCiting = graph.allCitations
            graph.maxCitedArticles = graph.maxIncomingSuggestions
            graph.maxCitingArticles = graph.maxOutgoingSuggestions
            delete graph.input
            delete graph.incomingSuggestions
            delete graph.outgoingSuggestions
            delete graph.allReferences
            delete graph.allCitations
            delete graph.maxIncomingSuggestions
            delete graph.maxOutgoingSuggestions
          }
          this.pushGraph(graph)
        } else {
          this.errorMessage("Tab with name '" + graph.tabLabel + "' already exists!")
        }
      }
      this.saveState(true, false)
    },
    loadGraphsFromJSON: function (path) {
      this.isLoading = true
      // If path is neither "examples.json" nor a URL, check hardcoded path for "cache"
      if (path !== 'examples.json' && !(path.startsWith('https://') || path.startsWith('http://'))) {
        path = 'https://raw.githubusercontent.com/LocalCitationNetwork/cache/main/' + path
      }
      fetch(path).then(data => data.json()).then(graphs => {
        this.addGraphs(graphs)
        this.isLoading = false
      }).catch(e => {
        this.isLoading = false
        this.errorMessage('Could not load cached networks from ' + path + ': ' + e)
      })
    },
    toggleArticle: function () {
      // Same condition as in :has-detailed-visible
      if (this.selectedArticle.authors.length || this.selectedArticle.abstract || this.selectedArticle.tldr) {
        this.$refs[this.showArticlesTab + 'Table'].toggleDetails(this.selectedArticle)
      }
    },
    tableArrowUpChangePage: function () {
      if (this[this.showArticlesTab + 'TablePage'] > 1 && (this.$refs[this.showArticlesTab + 'Table'].newData.indexOf(this.selectedArticle) + 1) % vm.articlesPerPage === 1) {
        this[this.showArticlesTab + 'TablePage'] -= 1
      }
    },
    tableArrowDownChangePage: function () {
      const maxPage = Math.ceil(this.$refs[this.showArticlesTab + 'Table'].newData.length / vm.articlesPerPage)
      if (this[this.showArticlesTab + 'TablePage'] < maxPage && (this.$refs[this.showArticlesTab + 'Table'].newData.indexOf(this.selectedArticle) + 1) % vm.articlesPerPage === 0) {
        this[this.showArticlesTab + 'TablePage'] += 1
      }
    },
    formatTags: function (text) {
      // 'a' tags only without attributes for blue color in network tooltips!
      const tags = ['a', 'b', 'br', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'i', 'p', 'subtitle', 'sub', 'sup', 'u']
      text = text.replaceAll('<', '&lt;').replaceAll('>', '&gt;')
      tags.forEach(tag => {
        text = text.replaceAll(new RegExp('&lt;' + tag + '&gt;', 'gi'), '<' + tag + '>')
        text = text.replaceAll(new RegExp('&lt;/' + tag + '&gt;', 'gi'), '</' + tag + '>')
      })
      text = text.replaceAll('\n', '<br>')
      return text
    },
    importList: function () {
      const inputInduced = !this.newSourceId && this.enableInputInduced && this.customListScopeMode === 'input-induced'
      if (inputInduced) {
        const ledger = InducedNetwork.buildInputLedger(this.listOfIds || [])
        const invalid = ledger.inputLedger.filter(entry => entry.syntaxStatus === 'invalid')
        if (invalid.length) return this.errorMessage('Input-induced mode accepts DOI values only. Remove invalid rows before importing.')
        const listOfDois = JSON.parse(JSON.stringify(this.listOfIds || []))
        this.listOfIds = undefined
        this.editListOfIds = false
        return this.createInputInducedNetwork(listOfDois, this.API)
      }
      if (['OpenCitations', 'Crossref', 'Co*Citation Network via OpenAlex'].includes(this.API)) {
        if (!this.listOfIds.filter(Boolean).every(x => x.match(/10\.\d{4,9}\/\S+/))) return this.errorMessage('For ' + this.API + ', all IDs must be valid DOIs, try other API.')
        this.listOfIds = this.listOfIds.map(x => x ? x.match(/10\.\d{4,9}\/\S+/)[0] : undefined)
      }
      // Remove observer attributes from listOfIds and deepSeal
      const listOfIds = deepSeal(JSON.parse(JSON.stringify(this.listOfIds)))
      if (this.newSourceId) {
        this.setNewSource(this.newSourceId, listOfIds)
      } else {
        this.createNewNetwork({ references: listOfIds, citations: [] })
      }
      this.listOfIds = undefined
      this.editListOfIds = false
    },
    abbreviateAPI: function (API) {
      switch (API) {
        case 'OpenAlex': return 'OA'
        case 'Semantic Scholar': return 'S2'
        case 'OpenCitations': return 'OC'
        case 'Crossref': return 'CR'
        case 'Co*Citation Network via OpenAlex': return 'CCN'
      }
    },
    articleLink: function (article) {
      if (article.doi) return 'https://doi.org/' + ((this.currentGraph.scopeMode === 'input-induced') ? encodeURIComponent(article.doi) : article.doi)
      else if (['OpenAlex', 'Co*Citation Network via OpenAlex'].includes(this.currentGraph.API) && article.id) return 'https://openalex.org/' + article.id
      else if (this.currentGraph.API === 'Semantic Scholar' && article.id) return 'https://semanticscholar.org/paper/' + article.id
      else return false
    },
    referencesLink: function (article) {
      if (this.currentGraph.scopeMode === 'input-induced') return false
      if (['OpenAlex', 'Co*Citation Network via OpenAlex'].includes(this.currentGraph.API) && article.id) return 'https://openalex.org/works?page=1&filter=cited_by:' + article.id
      else if (this.currentGraph.API === 'Semantic Scholar' && article.id) return 'https://semanticscholar.org/paper/' + article.id + '#cited-papers'
      else return false
    },
    citationsLink: function (article) {
      if (this.currentGraph.scopeMode === 'input-induced') return false
      if (['OpenAlex', 'Co*Citation Network via OpenAlex'].includes(this.currentGraph.API) && article.id) return 'https://openalex.org/works?page=1&filter=cites:' + article.id
      else if (this.currentGraph.API === 'Semantic Scholar' && article.id) return 'https://semanticscholar.org/paper/' + article.id + '#citing-papers'
      else return false
    },
    authorLink: function (author) {
      if (author.orcid) return 'https://orcid.org/' + author.orcid
      else if (author.id && Number(author.id.substr(1)) && this.currentGraph.API === 'OpenAlex') return 'https://openalex.org/' + author.id
      else if (author.id && Number(author.id) && this.currentGraph.API === 'Semantic Scholar') return 'https://semanticscholar.org/author/' + author.id
      else return 'https://scholar.google.com/scholar?q=' + author.name
    },
    changeCurrentNetworkSettings: function () {
      if (this.fullscreenTable) return false
      this.resetCurrentNetwork()
      this.initCurrentNetwork()
      this.saveState(false, true)
    },
    downloadCSVData: function (articlesArray, filenameSuffix = '') {
      function prepareCell (text) {
        if (!text) return ''
        if (typeof (text) === 'object') text = text.join(', ')
        else text = String(text)
        while (text[0] === '=') text = text.substring(1)
        // Use double-quotes to escape quotes: https://stackoverflow.com/questions/17808511/how-to-properly-escape-a-double-quote-in-csv
        return text.replaceAll('"', '""')
      }

      const inputInduced = this.currentGraph.scopeMode === 'input-induced'
      let csv = 'sep=;\n'
      csv += '"# https://LocalCitationNetwork.github.io/' + this.linkToShareAppendix + '"\n'
      csv += '"# Data retrieved through ' + this.currentGraph.API + ' (' + this.abbreviateAPI(this.currentGraph.API) + ') on ' + new Date(this.currentGraph.timestamp).toLocaleString(undefined, { day: 'numeric', month: 'long', year: 'numeric' }) + '"\n'
      csv += '"id";"doi";"#";"type";"title";"authors";"journal";"year";"date";"volume";"issue";"firstPage";"lastPage";"abstract";"globalCitationsCount";"referencesCount";"citedCount";"citingCount";"coCitedCount";"coCitingCount";"referencesIds";"citedIds";"citingIds";"coCitedIds";"coCitingIds"\n'
      if (inputInduced) csv = csv.replace('"coCitingIds"\n', '"coCitingIds";"lookupStatus";"referencesStatus";"providerId";"providerReported";"usable";"internal";"externalDropped"\n')
      csv += articlesArray.map(row => {
        let arr = [row.id, row.doi, row.numberInSourceReferences, row.type, row.title, this.authorString(row.authors), row.journal, row.year, row.date, row.volume, row.issue, row.firstPage, row.lastPage, row.abstract, row.citationsCount, inputInduced ? row.referencesCount : (row.referencesCount || row.references?.length), this.citedCount(row.id), this.citingCount(row.id), this.coCitedCount(row.id), this.coCitingCount(row.id), row.references, this.referencedCiting.referenced[row.id], this.referencedCiting.citing[row.id], this.coCited, this.coCiting]
        if (inputInduced) arr = arr.concat([row.lookupStatus, row.referencesStatus, row.providerId, row.referenceCounts?.providerReported, row.referenceCounts?.usable, row.referenceCounts?.internal, row.referenceCounts?.externalDropped])
        arr = arr.filter(x => x !== false).map(x => prepareCell(x))
        return '"' + arr.join('";"') + '"'
      }).join('\n')

      return this.downloadFile(csv, 'text/csv', `${vm.currentGraph.tabLabel}${filenameSuffix}.csv`)
    },
    downloadRISData: function (articlesArray, filenameSuffix = '') {
      // TODO consider mapping types to RIS types instead of always using "TY  - JOUR" (journal article)
      // OpenAlex types: https://api.openalex.org/works?group_by=type
      // RIS Types: https://en.wikipedia.org/wiki/RIS_(file_format)#Type_of_reference
      let ris = ''
      articlesArray.forEach(row => {
        ris += 'TY  - JOUR\n'
        if (row.id) ris += 'ID  - ' + row.id + '\n'
        if (row.doi)ris += 'DO  - ' + row.doi + '\n'
        ris += 'TI  - ' + row.title + '\n'
        for (const author of row.authors) {
          ris += 'AU  - ' + author.LN + ', ' + author.FN + '\n'
        }
        if (row.journal)  ris += 'JO  - ' + row.journal + '\n'
        if (row.year)     ris += 'PY  - ' + row.year + '\n'
        if (row.volume)   ris += 'VL  - ' + row.volume + '\n'
        if (row.issue)    ris += 'IS  - ' + row.issue + '\n'
        if (row.firstPage)ris += 'SP  - ' + row.firstPage + '\n'
        if (row.lastPage) ris += 'EP  - ' + row.lastPage + '\n'
        if (row.abstract) ris += 'AB  - ' + row.abstract + '\n'
        // N1 is Notes field
        if (row.id) ris += 'N1  - ' + (this.seedArticlesIds.includes(row.id) ? 'Seed Article\n' : '') + 'Total Citations: ' + row.citationsCount + '\nTotal References: ' + (row.referencesCount || row.references?.length) + '\nCited: ' + this.citedCount(row.id) + '\nCiting: ' + this.citingCount(row.id) + ((this.currentGraph.API === 'Co*Citation Network via OpenAlex') ? ('\nCo-Cited: ' + this.coCitedCount(row.id) + '\nCo-Citing: ' + this.coCitingCount(row.id) + '\nRank: ' + this.rankNumber(row.id)) : '') + '\n'
        ris += 'ER  - \n\n'
      })

      return this.downloadFile(ris, 'application/x-research-info-systems', `${vm.currentGraph.tabLabel}${filenameSuffix}.ris`)
    },
    downloadJSON: function () {
      return this.downloadFile(JSON.stringify([vm.currentGraph]), 'application/json', `${vm.currentGraph.tabLabel}.json`)
    },
    downloadFile: function (content, type, filename) {
      const blob = new Blob([content], { type })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      anchor.click()
      anchor.remove()
    },
    showCountsByRankCutoff: function () {
      const rows = vm?.currentGraph?.ricsRankCutoffAnalysis.counts_by_cutoff || []
      const table = '<table class="table is-striped is-fullwidth"><thead><tr><th>Rank Cutoff</th><th>RICS count</th></tr></thead><tbody>' +
        rows.map(row => '<tr><td>' + row.cutoff + ((vm?.currentGraph?.ricsRankCutoffAnalysis.empirical_cutoff == row.cutoff) ? ' (empirical)' : '') + ((vm?.currentGraph?.ricsRankCutoffAnalysis.selected_cutoff == row.cutoff) ? ' (selected)' : '') + '</td><td>' + row.rics_count + '</td></tr>').join('') +
        '</tbody></table>'

      this.$buefy.dialog.alert({message: table, canCancel: true})
    }
  },
  mounted: function () {
    const urlParams = new URLSearchParams(window.location.search)
    const possibleAPIs = ['OpenAlex', 'Semantic Scholar', 'OpenCitations', 'Crossref', 'Co*Citation Network via OpenAlex']
    const requestedScopeMode = urlParams.has('scopeMode') ? urlParams.get('scopeMode') : 'legacy-expanded'

    // Load locally saved networks / settings from localStorage
    try {
      if (localStorage.autosaveResults) this.autosaveResults = localStorage.autosaveResults === 'true'
      if (localStorage.API && possibleAPIs.includes(localStorage.API)) this.API = localStorage.API
      if (!isNaN(Number(localStorage.retrieveCitedArticles))) this.retrieveCitedArticles = Number(localStorage.retrieveCitedArticles)
      if (!isNaN(Number(localStorage.retrieveCitingArticles))) this.retrieveCitingArticles = Number(localStorage.retrieveCitingArticles)
      if (localStorage.semanticScholarAPIKey) this.semanticScholarAPIKey = localStorage.semanticScholarAPIKey
      if (this.enableInputInduced && ['input-induced', 'legacy-expanded'].includes(localStorage.customListScopeMode)) this.customListScopeMode = localStorage.customListScopeMode

      if (localStorage.graphs) this.addGraphs(JSON.parse(localStorage.graphs))
    } catch (e) {
      ['graphs', 'autosaveResults', 'API', 'retrieveCitedArticles', 'retrieveCitingArticles', 'semanticScholarAPIKey', 'customListScopeMode'].forEach(key => localStorage.removeItem(key))
      this.errorMessage('Could not load locally saved networks / settings: ' + e)
    }

    // Set API according to link
    if (urlParams.has('API') && possibleAPIs.includes(urlParams.get('API'))) {
      this.API = urlParams.get('API')
    }

    if (!['input-induced', 'legacy-expanded'].includes(requestedScopeMode)) {
      this.errorMessage('Invalid scopeMode in URL.')
      return
    }

    // Open editListOfIds modal from link / bookmarklet
    if (urlParams.has('listOfIds')) {
      if (requestedScopeMode === 'input-induced' && urlParams.has('source') && urlParams.get('source').trim()) {
        this.errorMessage('Input-induced URL import accepts a DOI set without a source article.')
        return
      }
      if (requestedScopeMode === 'input-induced' && (!this.enableInputInduced || window.location.href.length > 7500)) {
        this.errorMessage('This input-induced URL cannot be created safely here. Use JSON or a DOI file instead.')
        return
      }
      const inputLimit = requestedScopeMode === 'input-induced' ? 1000 : 500
      const DOIs = urlParams.get('listOfIds').split(',')
        .slice(0, inputLimit)
        .map(id => (id.match(/10\.\d{4,9}\/\S+/)) ? id.match(/10\.\d{4,9}\/\S+/)[0].toUpperCase() : id)

      this.listOfIds = DOIs
      this.listName = urlParams.has('name') ? urlParams.get('name') : 'Custom'
      this.bookmarkletURL = urlParams.has('bookmarkletURL') ? urlParams.get('bookmarkletURL') : undefined
      this.customListScopeMode = requestedScopeMode
      if (requestedScopeMode !== 'input-induced' && urlParams.has('source')) this.newSourceId = urlParams.get('source')
      this.editListOfIds = true
    // Load new source from link
    } else if (urlParams.has('source')) {
      const id = urlParams.get('source')
      const graphSourceIds = this.graphs.map(graph => graph.source.id)
      const graphSourceDOIs = this.graphs.map(graph => graph.source.doi)

      // Only if reference is not already open in a different tab with same API (setting to correct tab via this.currentTabIndex = X doesn't work because it is initialized to default afterwards)
      if (
        !(graphSourceIds.includes(id) && this.graphs[graphSourceIds.indexOf(id)].API === this.API) &&
        !(graphSourceDOIs.includes(id.toUpperCase()) && this.graphs[graphSourceDOIs.indexOf(id.toUpperCase())].API === this.API)
      ) {
        this.newSourceId = id
      }
    // Linked to a JSON file cached somewhere?
    } else if (urlParams.has('fromJSON')) {
      this.loadGraphsFromJSON(urlParams.get('fromJSON'))
    // Linked to examples? Only load when no other graphs are opened
    } else if (!this.isLoading && !this.editListOfIds && this.graphs.length === 0 && urlParams.has('examples')) {
      this.loadGraphsFromJSON('examples.json')
    }

    // Linked to FAQ?
    if (window.location.hash.length) {
      this.showFAQ = true
      this.indexFAQ = window.location.hash.substr(1)
    }
  }
})
