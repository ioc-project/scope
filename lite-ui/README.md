# SCOPE Lite UI

A lighter dashboard for SCOPE: a standalone React app (Vite, MUI) that shows applications, their
sessions, quality and performance metrics, cognitive failures and the knowledge graph of a session.
It is separate from [`ui/`](../ui) and talks to the same REST API.

On Cognitive Health, Quality and Performance, click a session in the sessions table to open its
conversation, cost, token usage and duration in a right-side drawer. The expand button opens the full
session details page, whose Back link returns to the originating page.

Originally written by Paul Sterpu ([@psterpu-c](https://github.com/psterpu-c)).

## Run it

Needs Node 20 (see `.nvmrc`) and corepack, which provides the yarn version pinned in `package.json`.

```bash
cd lite-ui
corepack enable
cp .env.sample .env        # then set VITE_REST_API_URL
yarn install
yarn dev                   # http://localhost:3000
```

| Command | What it does |
|---|---|
| `yarn dev` | Dev server on port 3000 |
| `yarn build` | Type-check (`tsc`) and build to `dist/` |
| `yarn preview` | Serve `dist/` locally |
| `yarn lint:check` / `yarn lint` | eslint and prettier: check / fix |
| `yarn test` | Unit tests (vitest) |

`yarn.lock` is authoritative: install with `yarn install --immutable` to check it is in sync.

## Configuration

The API address is read at runtime from `window.restApiUrl`, else from `VITE_REST_API_URL` at build
time. For example, against an API on the same machine:

```
VITE_REST_API_URL=http://localhost:8000/api/v1
```

To serve the built app from the same address as the API, set `window.restApiUrl` (for instance
`/api/v1`) in `index.html` when serving it, as the `ui` image does with nginx. The `VITE_FF_*` variables
in `.env.sample` switch features on or off; blank means the open-source default.

## API routes it calls

All under the API base URL (`/api/v1`):

| Route | Backing store |
|---|---|
| `GET /ui/applications-overview` | Neo4j |
| `GET /applications/{id}/sessions-summary` | Neo4j |
| `GET /applications/{id}/sessions-with-cognition-protocols` | Neo4j |
| `GET /applications/{id}/agent-tools` | Neo4j |
| `GET /applications/{id}/topology` | ClickHouse |
| `GET /sessions/{id}/timeline` | Neo4j |
| `GET /sessions/{id}/execution-graph` | Neo4j |
| `GET /sessions/{id}/conversation` | Neo4j |
| `GET /metrics/sessions/{id}` | Neo4j |
| `GET /metrics/applications/{id}/summary` | Neo4j |
| `GET /metrics/applications/{id}/cognitive-health` | Neo4j |
| `GET /metrics/applications/{id}/cognitive-health/details` | Neo4j |
| `GET /metrics/applications/{id}/protocol-impact` | Neo4j |

Quality, Performance and failure-pattern impacted-session tables use the unpaged
`sessions-summary` list. Impacted-session requests pass `failure_code` to the backend instead
of filtering or truncating the session list locally. Existing detection/risk columns still
use actual failure reports from `sessions-with-cognition-protocols`; session totals and protocol
statuses come from `sessions-summary`.

The application overview's cognitive-health arc and the Cognitive Health page's gauge/pattern list
use the cognitive-health summary and details endpoints respectively. Scores, counts, explanations
and protocol guidance come from the API; pattern titles, summaries, levels and categories stay in
the UI taxonomy. A response with `protocolResponse.protocol: "NONE"` has no guidance card.

Application details' Protocol Impact section calls `/metrics/applications/{id}/protocol-impact`.
Cards display the API's protocol, metric name, percentage and description; no cards are shown when
`metrics` is empty. The UI no longer calls the legacy application-level protocol-impact route.

The backing store column was checked by running the API with only Neo4j reachable: every route but
`topology` answered. Without ClickHouse, the static topology view (`src/components/StaticTopology`) cannot load.

## Source layout

`src/api` holds the REST clients, `src/pages` one folder per page, `src/components` shared components
(graphs, sidebar, formatted content) and `src/utils` formatting and metric helpers. Every source file
carries the Apache-2.0 header.
