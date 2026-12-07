# ScanFlash DPI agent backend

Persistent single-process FastAPI worker with live quoting, isolated route risk
histories, automatic exact simulation for qualifying candidates, durable execution
intents, bounded recovery, receipt reconciliation, and drift diagnostics.

Default mode is SHADOW: no server-side signing or transaction submission.
See [AGENT.md](AGENT.md) for exact capabilities, limits, signing requirements,
accounting, manual MetaMask integration, and drift interpretation.

## Install and run from the repository root

```sh
python -m venv .venv
.venv/bin/pip install -r backend/requirements.lock
# Merge backend/.env.example into .env and configure RPC, API token, DB path.
.venv/bin/uvicorn backend.app:app --host 0.0.0.0 --port 8000 --workers 1
```

Container:

```sh
docker build -f backend/Dockerfile -t scanflash-dpi .
```

Mount persistent writable storage at /data, owned by UID 10001. Supply environment
secrets at runtime; deploy behind HTTPS. One worker owns the SQLite database and
operator nonce queue. Do not horizontally replicate it without shared transactional
coordination. Existing observation tables are preserved by additive migrations.

DPI_ROUTES_PATH can point to a mounted JSON file based on routes.example.json.
The manifest is reloaded each cycle, with all-or-nothing validation. Default routes
scan USDC/WETH across Uniswap 500/Sushi, Sushi/Uniswap 500, Uniswap 3000/Sushi,
at 10,000/7,500/5,000 USDC. This is a configured scanner, not automatic discovery
of all Ethereum pools. Non-USDC routes require explicit feeds and route config.

## Vercel

Project root: web. Build: npm run build. Output: dist.
Set AGENT_API_BASE_URL and AGENT_API_TOKEN as server-only production variables.
The gateway reads dashboard/prepared intent data and reports matching wallet hashes.
It does not expose pause/resume or RPC credentials. Vite alone does not emulate
Vercel Functions; use vercel dev for the gateway. Operational metrics remain public
like the existing console; protect the deployment if these are private.

## Checks

```sh
.venv/bin/python -m pytest backend/tests -q
cd web
npm test
npm run build
```

Deterministic replay and mocked execution tests are synthetic. They verify lifecycle
invariants and accounting, not historical Mainnet profitability. Live quotes are
real data; successful simulations do not guarantee inclusion or realized profit.
Actual funded signing requires separately provisioned contracts, key and caps.
