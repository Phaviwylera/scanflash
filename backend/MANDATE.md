# Governed execution deployment

This release retains atomic Aave arbitrage. It does not introduce directional
positions, persistent debt, farming, or discretionary investment decisions.
No Mainnet contracts or funded signer are deployed by a service update.

## Fixed ceilings and unresolved activation inputs

Treasury: `0xE4754d8237C9528FC23E81F9BB8F0aEE9B646bF8`, chain 1.
Maximum aggregate pending notional $50,000; maximum leverage 2.5; minimum
collateral buffer 15%; daily flow-adjusted drawdown stop 5%; gas/notional
ceiling 15%. The stricter collateral requirement is max(notional/2.5,
notional*0.15). Thus $50,000 requires $20,000 scoped equity under the explicit
`gross_flash_notional_over_scoped_equity` interpretation. This is a conservative
mandate interpretation, not a collateral requirement of Aave mode-0 flash loans.
The owner must approve that interpretation before setting `approved=true`.

A percentage gas ceiling is not an absolute spending authorization. Configure
absolute daily ETH, per-transaction ETH, maximum gas fee, gas-unit ceiling,
emergency reserve, equity scope, and approved runtime code hashes. All missing
inputs fail closed. The reported $18 balance is not verified or auto-allocated.
The accounting boundary is 00:00 UTC (05:30 Asia/Kolkata).

## Independent signer boundary

`backend.signer_service:create_signer` is a separate process with its own SQLite
DB, immutable mounted manifest, RPC configuration and credentials. The collector
contains no trading key; legacy `DPI_SIGNING_KEY` disables remote signer readiness.
The current signer service uses an isolated environment-provided software key;
HSM/KMS integration and signed immutable archive checkpoints are NOT implemented.
Do not describe this implementation as HSM-backed or independently audited.

Run the signer only on loopback or a private mutually authenticated service
network, never through the public Vercel proxy. Its proposal credential must not
have equity-attestation authority; reject deployment if the two credentials are
identical. Root-owned secret files/secret injection and restrictive data-directory
permissions are required. Treasury/admin keys must be separate from the keeper.

```
SIGNER_MANIFEST=/secrets/mandate.json
SIGNER_DB=/signer-data/signer.sqlite3
SIGNER_PRIVATE_KEY=<secret injection; never in repository or browser>
SIGNER_API_TOKEN=<collector-only proposal credential>
SIGNER_EQUITY_TOKEN=<separate risk-owner/attestation credential>
DPI_RPC_URL=<independently administered Mainnet RPC>
uvicorn backend.signer_service:create_signer --factory --host 127.0.0.1 --port 8001 --workers 1
```

Collector configuration:

```
DPI_MANDATE_PATH=/config/mandate.json
DPI_SIGNER_URL=http://127.0.0.1:8001
DPI_SIGNER_TOKEN=<proposal credential>
DPI_SIGNING_KEY=
DPI_EXECUTION_MODE=shadow
```

No credentials/keys are generated or funded automatically. The example manifest
is intentionally unapproved and has placeholder executor/adapters/code hashes.

## Contract preparation (requires separately authorized gas and wallet signing)

Deploy new `ArbitrageBot` bytecode and adapters; existing deployments cannot gain
these controls through a backend update. Record runtime code hashes in the signer
manifest. Do not silently upgrade or substitute deployments.

1. Set treasury with `setProfitRecipient(treasury)` and authorize the isolated
   operator with `setKeeper(operator,true)`.
2. For each exact path, call `configureRoute(routeKey(params), maxAmountRaw,
   minimumProfitRaw, true)`. Route identity includes tokens, adapters and path
   bytes. Raw maximum must independently respect the token-specific exposure cap.
3. Compute the canonical manifest hash using `load_manifest`; call
   `configurePolicy(version, operator, guardian, maxExpirySeconds)`. This pauses
   the contract and disables the legacy execution path, even for its owner.
4. Verify reads, owner/admin separation, approved code hashes and configuration;
   independently authorize unpause only after testing. Parameter/limit changes
   must be accompanied by a new manifest/version and review.

`executeAuthorized(params,intent,version,signature)` binds chain, executor,
complete parameters, unique intent and configuration. A guardian can pause but
cannot resume, withdraw, change policy or increase limits. On-chain route caps
are independent checks; global USD valuation and gas/drawdown budgets are enforced
by the isolated signer using its own fresh data and durable reservations.

## Equity and reservations

Risk-owned software submits `POST /v1/equity` using only the equity credential:
`{scope,start,current,flows,observed}`. Amounts are USD strings; positive flows
mean net external contributions since the immutable daily start. This is an
attestation interface, NOT an implemented equity aggregator or funding-provenance
verification system. Never accept collector-supplied equity. Baselines cannot
change within a day; snapshots expire after 60 seconds. Missing next-day baseline
blocks new signatures. Updating equity never clears a halt.

The signer reserves total pending notional and maximum gas liability atomically
across DB connections before issuing a transaction signature. Unknown/restarted
signatures retain nonce and budget; one in-flight reservation per operator.
Finalized receipts settle actual costs and release exposure. A signature request
timeout is UNKNOWN, not permission for a new nonce. Manual resolution requires
checking chain state and signed-record history; there is deliberately no automatic
budget-reset or halt-clear HTTP endpoint.

## Settlement and recovery

Verify executor `ArbitrageExecuted`, `ProfitSent` and loan-token ERC20 transfer
logs against the principal and beneficiary. Reconstruct post-premium profit from
swap B; independently observe actual profit transfers; subtract actual gas.
Above 5 bps: hold the affected strategy for human review. Above 20 bps: latch a
portfolio halt. Missing/mismatched transfers halt regardless of bps. Reverts
halt the pilot. Reconciliation continues while admission is paused.

Recovery is bounded to five execution attempts per cycle: classify; refresh the
original only on a new block; evaluate separately calibrated smaller sizes;
evaluate another approved route; abort/quarantine unresolved routes for 24h.
Authorization/integrity failures never trigger relaxed limits or new bids.

## Audit and release limits

Decision, intent, recovery, configuration and settlement events are linked by
IDs and configuration version. The ledger is additive and hash-chained; transaction
hashes are linked when available, never fabricated for rejected candidates.
SQLite is not tamper-proof against host administrators. `export_audit.py` verifies
the chain and creates a deterministic JSONL export and checksum for archival.
External signing/WORM storage and compliance retention rules remain deployment
responsibilities. Do not publish raw signed transactions or credentials in exports.

Before funded activation: independent contract/security review, approved scoped
equity feed, absolute gas budget, deployed contracts/configuration, signer key
custody, incident exercise, and explicit bounded-pilot activation are required.
The public deployment remains shadow-only with live read-only quotes.
