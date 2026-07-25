# Pinned code audit

- Pinned commit: `6a21efc4b946b3ec098bb29e7d039731848e93a6`
- Current source commit: `d55b8ac57bb72f9ef8279a91981e5788bf8a1249`
- Both point to the same `index.js` blob: `62a24166762f29e78bb2e3f2fcc7607b8edfc112`

## Relevant locators

- S2 batch request is one unchunked call: `index.js:123-140`; declared max 500 at line 130.
- OpenAlex input path loops singleton lookups: `index.js:249-265`.
- OpenAlex input also performs a `cites:` request even when requested citing count is zero: `index.js:257-262`.
- Crossref loops one DOI at a time: `index.js:419-429`.
- Provider response normalization: S2 `index.js:168-203`; OpenAlex `index.js:289-327`; Crossref `index.js:452-492`.
- Closed relationship computation de-duplicates references: `index.js:1384-1403`.
- Generic response conversion re-sorts articles and therefore cannot preserve canonical input order by itself: `index.js:1830-1861`.
- Citation edges use `from = citing paper`, `to = cited paper`: `index.js:605-627`.

## Scope conclusion

Induced mode needs outbound reference IDs only. It must reconstruct probe request order by normalized DOI while preserving canonical_input_index from the 804-item DOI set, map provider IDs only within that canonical probe set, and discard all external edge candidates before graph construction. It must not call citation or `cites:` expansion endpoints.
