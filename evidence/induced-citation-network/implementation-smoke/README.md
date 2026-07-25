# Induced DOI network implementation smoke

This bounded, separately authorized evidence package is finalized at
`dd20e6527268ff304422271ae99cfe492b606364`. Its guarded live-wrapper smoke
ran at `ce959895d4df6a78f1a97998b33faa01d1e24b93`, followed by a no-egress
final-code session-field revalidation. It is not an 804-DOI run and does not
authorize Stages 2–4 rollout.

The requested DOI order was:

1. `10.7759/cureus.90026`
2. `10.7717/peerj.8871`
3. `10.1002/(sici)1097-4571(1998)49:13<1206::aid-asi7>3.3.co;2-6`

Only outbound references were considered. The JavaScript harness retains every
input node, induces only internal `A -> B` reference edges, and drops external
references without creating external nodes or edges. No Top/All Cited/Citing or
OpenAlex `cites:` expansion is requested; no provider fallback/mixing occurs.

## Skill-to-implementation crosswalk

| Provider | Exact loader and live wrapper | App request contract | Pacing, retry, telemetry |
|---|---|---|---|
| Semantic Scholar | exact-path `load_s2_api_key` (path not persisted); `SemanticScholar(..., retry=False, debug=False).get_papers` | `POST /graph/v1/paper/batch`; `DOI:` identifiers; seven minimal fields; max batch 500; `x-api-key` only in a session header | One lane, concurrency 1, 1 request/s, guard retries 0; redacted host/path/status events only |
| OpenAlex | exact-path `load_openalex_api_key` (path not persisted); PyAlex `filter_or(doi=...).select(...).get(per_page=100)` with `max_retries=0` | `GET /works`; encoded DOI OR list up to 100; root `select`; `per-page=100`; Bearer key only in a session header | One lane, concurrency 1, 1 request/s, guard retries 0; no `cites:` expansion or fallback |
| Crossref | exact-path `load_crossref_config` (path not persisted); public `Crossref(mailto=..., ua_string=...).works(ids=doi)` | App adapter is singleton list-filter only; browser code never attempts to set a forbidden `User-Agent` header | Exact-path loader did not provide `CROSSREF_MAILTO`; no Crossref provider or app request was sent, no Plus token was used |

The wrapper smoke proves live transport and wrapper configuration where a call
was possible. The JavaScript harness then replays bounded live response material
through the real adapter request builder, reconciliation, and induction code
without sending a second app request. This separation prevents extra live
requests while still checking app headers, fields, identifier routes, order-
independent reconciliation, retained nodes, edge direction, and external drops.

After the legacy/session-state compatibility fix, the reproducible fixture-only
Cypress check at `dd20e6527268ff304422271ae99cfe492b606364` exercised the
final `createInputInducedNetwork` path. It made two stubbed S2 batch requests
(500 and 304 inputs), verified that its fixture session credential was sent in
the header but absent from URLs, and retained the 804-node, zero-edge universe.
It did not send a provider request.

## Result and operational gates

- Semantic Scholar sent one authenticated batch request and received HTTP 429;
  its actual terminal status was replayed through the app adapter without a
  second live call. This is provider throttling, not a code result-count gate.
- OpenAlex sent one authenticated DOI-OR request and received HTTP 200 with
  three records. The app harness replayed them in reverse response order and
  retained canonical input order, all three nodes, zero external nodes/edges,
  zero internal edges, and 125 dropped external references.
- Crossref is blocked by missing required exact-path configuration
  (`CROSSREF_MAILTO`). No identity, User-Agent, token, header value, keyed URL,
  or raw provider payload is stored here.

`runs.json` contains bounded counts and code-path outcomes. `guard-events.jsonl`
contains only redacted guard telemetry. `manifest.json` and `receipt.json`
provide file inventory, hashes, source-commit readback, and limitations.
