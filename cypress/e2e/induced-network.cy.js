const fakeDois = count => Array.from({ length: count }, (_, index) => `10.1234/item-${String(index + 1).padStart(4, '0')}`)

const jsonResponse = (body, status = 200, headers = {}) => ({
  ok: status >= 200 && status < 300,
  status,
  headers: { get: name => headers[name] || headers[name.toLowerCase()] || null },
  json: async () => body
})

describe('Input-induced DOI network (fixture-only)', () => {
  beforeEach(() => {
    cy.visit('./index.html')
  })

  it('uses S2 500 + 304 chunks and retains a zero-edge 804-node universe', () => {
    cy.window().then(win => {
      const calls = []
      win.fetch = async (url, init) => {
        calls.push({ url: String(url), init })
        expect(String(url)).to.include('api.semanticscholar.org/graph/v1/paper/batch')
        const ids = JSON.parse(init.body).ids
        return jsonResponse(Array(ids.length).fill(null))
      }
        const vm = win.app.__vue__
        vm.inputInducedSemanticScholarAPIKey = 'fixture-s2-key'
        return vm.createInputInducedNetwork(fakeDois(804), 'Semantic Scholar').then(() => {
          expect(calls).to.have.length(2)
          expect(calls.map(call => JSON.parse(call.init.body).ids.length)).to.deep.equal([500, 304])
          expect(calls.every(call => call.init.headers['x-api-key'] === 'fixture-s2-key')).to.equal(true)
          expect(calls.some(call => call.url.includes('fixture-s2-key'))).to.equal(false)
          expect(vm.currentGraph.seedArticles).to.have.length(804)
        expect(vm.currentGraph.edges).to.have.length(0)
        expect(vm.currentGraph.statusSummary.notFound).to.equal(804)
        expect(vm.currentGraph.scopeMode).to.equal('input-induced')
      })
    })
  })

  it('reconciles reordered S2 fixtures without network fallback or external nodes', () => {
    cy.fixture('induced-network/semantic-scholar-reordered.json').then(fixture => {
      cy.window().then(win => {
        const calls = []
        win.fetch = async (url, init) => {
          calls.push(String(url))
          if (!String(url).includes('api.semanticscholar.org/graph/v1/paper/batch')) throw new Error('Unexpected provider request: ' + url)
          expect(JSON.parse(init.body).ids).to.deep.equal(['DOI:10.1000/a', 'DOI:10.1000/b', 'DOI:10.1000/c'])
          return jsonResponse(fixture)
      }
      const vm = win.app.__vue__
      vm.inputInducedSemanticScholarAPIKey = 'fixture-s2-key'
      return vm.createInputInducedNetwork(['10.1000/a', '10.1000/b', '10.1000/c'], 'Semantic Scholar').then(() => {
          expect(calls).to.have.length(1)
          expect(vm.currentGraph.seedArticles.map(node => node.id)).to.deep.equal(['doi:10.1000/a', 'doi:10.1000/b', 'doi:10.1000/c'])
          expect(vm.currentGraph.edges).to.deep.equal([{ source: 'doi:10.1000/a', target: 'doi:10.1000/b' }])
          expect(vm.currentGraph.seedArticles[2].lookupStatus).to.equal('not_found')
          expect(vm.referencesLink(vm.currentGraph.seedArticles[0])).to.equal(false)
          expect(vm.citationsLink(vm.currentGraph.seedArticles[0])).to.equal(false)
        })
      })
    })
  })

  it('uses OpenAlex DOI OR requests with encoded SICI data and never cites: expansion', () => {
    cy.fixture('induced-network/openalex-reordered.json').then(fixture => {
      cy.window().then(win => {
        const calls = []
        win.fetch = async url => {
          const parsed = new URL(url)
          calls.push(parsed)
          if (parsed.host !== 'api.openalex.org') throw new Error('Unexpected provider request: ' + url)
          expect(parsed.searchParams.get('filter')).to.not.include('cites:')
          expect(String(url)).to.not.include('cites%3A')
          return jsonResponse(fixture)
      }
      const vm = win.app.__vue__
      vm.openAlexAPIKey = 'fixture-oa-key'
      return vm.createInputInducedNetwork(['10.1000/a', '10.1000/b'], 'OpenAlex').then(() => {
          expect(calls).to.have.length(1)
          expect(calls[0].searchParams.get('filter')).to.equal('doi:10.1000/a|10.1000/b')
          expect(vm.currentGraph.edges).to.deep.equal([{ source: 'doi:10.1000/a', target: 'doi:10.1000/b' }])
          expect(vm.currentGraph.seedArticles[0].year).to.equal(null)
        })
      })
    })
  })

  it('blocks Crossref before authorization with zero requests and no persisted identity', () => {
    cy.window().then(win => {
      let requests = 0
      win.fetch = async url => {
        requests++
        throw new Error('Unexpected provider request: ' + url)
      }
      const vm = win.app.__vue__
      vm.crossrefMailto = ''
      vm.crossrefIdentityApproved = false
      return vm.createInputInducedNetwork(fakeDois(804), 'Crossref').then(() => {
        expect(requests).to.equal(0)
        expect(vm.currentGraph.providerRun.status).to.equal('blocked_authorization')
        expect(vm.currentGraph.providerRun.chunks).to.deep.equal([])
        expect(vm.currentGraph.seedArticles).to.have.length(804)
        expect(vm.currentGraph.statusSummary.authorizationBlocked).to.equal(804)
        expect(JSON.stringify(vm.currentGraph)).to.not.include('example.org')
      })
    })
  })

  it('uses the Crossref singleton list-filter contract only after session approval', () => {
    cy.window().then(win => {
      const requests = []
      win.fetch = async url => {
        const parsed = new URL(url)
        requests.push(parsed)
        if (parsed.host !== 'api.crossref.org') throw new Error('Unexpected provider request: ' + url)
        expect(parsed.pathname).to.equal('/works')
        expect(parsed.searchParams.get('filter')).to.equal('doi:10.1000/a')
        expect(parsed.searchParams.get('select')).to.equal('DOI,title,author,issued,container-title,reference,is-referenced-by-count,type')
        expect(parsed.searchParams.get('select')).to.not.include('abstract')
        return jsonResponse({ message: { items: [] } })
      }
      const vm = win.app.__vue__
      vm.API = 'Crossref'
      vm.crossrefMailto = 'test@example.org'
      return vm.$nextTick().then(() => {
        expect(vm.approveCrossrefIdentity()).to.equal(true)
        return vm.createInputInducedNetwork(['10.1000/a'], 'Crossref')
      }).then(() => {
        expect(requests).to.have.length(1)
        expect(vm.currentGraph.seedArticles[0].lookupStatus).to.equal('not_found')
        expect(JSON.stringify(vm.currentGraph)).to.not.include('test@example.org')
        expect(vm.currentGraph.providerRun.crossrefIdentityApproval).to.equal(true)
      })
    })
  })
})
