# DPI observation service

Read-only Mainnet USDC -> Uniswap V3 -> Sushi V2 -> USDC observer. No signing,
transaction sending, or autonomous control of the existing keeper. V3 fees and
V2 fees/price impact are included in quotes and are never deducted twice.

## Run

From the repository root:

```sh
python -m venv .venv
.venv/bin/pip install -r backend/requirements.lock
# Merge backend/.env.example values into .env, supply RPC and a random API token.
# Use a writable persistent DPI_DB_PATH (for local use: ./dpi.sqlite3).
.venv/bin/uvicorn backend.app:app --host 0.0.0.0 --port 8000 --workers 1
```

Alternatively build `docker build -f backend/Dockerfile -t scanflash-dpi .` and
mount a persistent volume at `/data`. Deploy behind HTTPS. Exactly one worker
owns collection and SQLite. Do not horizontally replicate this service; move
state and worker ownership to a shared transactional store before doing so.

Vercel project root remains `web`, build `npm run build`, output `dist`.
Set `AGENT_API_BASE_URL` and `AGENT_API_TOKEN` as server runtime variables.
`web/api/agent.js` proxies read-only dashboard data without exposing credentials.
Vite's local dev server does not emulate Vercel Functions; use `vercel dev` to
exercise the gateway locally. Operational metrics exposed by this GET route are
public like the existing console; protect the deployment if these are private.
Pause/resume are backend-only authenticated POST routes and are not proxied.

## What the dashboard means

The agent observes three loan sizes independently: 100%, 75%, and 50%.
History is namespaced by configuration and loan size. Only consecutive,
parent-linked blocks contribute to one-block losses. Skipped blocks are not
silently backfilled or mislabeled. Reorgs reset the affected calibration window.
The current observation is evaluated using prior observations only: 31 prior
snapshots provide 30 losses; the next snapshot can receive a calibrated POC DPI.
The empirical nearest-rank 95th percentile is a POC estimator, not production
statistical validation. A smaller size must independently warm its own history.

Network fees use feeHistory's next-base-fee estimate plus median recent 75th
percentile priority fees. Gas consumption is the larger of the configured
budget and exact-call gas estimate, when available. Chainlink ETH/USD and
USDC/USD references convert gas into USDC, rejecting stale/invalid answers.
This is a forecast: public priority fees do not reveal builder clearing bids.

Without a configured deployed executor/operator/adapters, a profitable DPI is
`SIMULATION_REQUIRED`, never `GO`. Exact executor calls are read-only; even GO
does not submit a transaction or guarantee inclusion/profit. The dashboard is
independent from the original wallet workbench and JS keeper; those existing
execution paths do not acquire DPI protections through this addition.

Recovery is limited to evaluating smaller-size observations. No bid escalation,
route switching, live signing, drift retraining, or insurance claims are implied.
RPC errors are recorded by class only so credential-bearing URLs cannot leak.
Pausing persists across restarts. A single-process SQLite store is not an
immutable audit archive. Event retention/archival is a production follow-up.

## Verify

```sh
.venv/bin/python -m pytest backend/tests -q
cd web
npm ci
npm run build
```

The 100-transition test is explicitly SYNTHETIC and checks causal math and
reconciliation. It is not the requested historical-data replay and provides no
market-performance evidence. Live RPC collection requires supplied credentials;
historical replay additionally requires an archive-capable provider and chosen
block range. Neither is fabricated from mock data.
