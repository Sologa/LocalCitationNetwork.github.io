// ***********************************************************
// This example support/e2e.js is processed and
// loaded automatically before your test files.
//
// This is a great place to put global configuration and
// behavior that modifies Cypress.
//
// You can change the location of this file or turn off
// automatically serving support files with the
// 'supportFile' configuration option.
//
// You can read more here:
// https://on.cypress.io/configuration
// ***********************************************************

// Import commands.js using ES2015 syntax:
import './commands'

// Fixture-only suites must never egress to a citation provider. Individual tests
// replace window.fetch with local stubs; any request that reaches Cypress fails.
beforeEach(() => {
  ['api.semanticscholar.org', 'api.openalex.org', 'api.crossref.org'].forEach(hostname => {
    cy.intercept({ hostname }, request => {
      throw new Error('Unexpected live citation-provider request: ' + request.url)
    })
  })
})

// Alternatively you can use CommonJS syntax:
// require('./commands')
