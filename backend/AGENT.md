# Agent lifecycle and deployment

The service now runs StrategyManager -> PolicyEngine -> ExecutorAdapter, with
ModelHealth checkpoints and durable execution intents. Default mode is `shadow`.
It never signs/broadcasts in shadow mode. The original JS keeper remains a
separate execution path; never share its signing account with this worker.

## Routes

Set DPI_ROUTES_PATH to a readable JSON file based on routes.example.json. The
entire file is validated before activation and reloaded each cycle. The current
adapter supports Mainnet V2 and V3 two-leg routes, token decimals read on-chain,
and independent USD conversion feeds. Each route must supply its token/USD feed.
Loan, minimum_profit and maximum_risk are denominated in token_in units, NOT
universally in dollars. max_loan_usd is converted using the independent feed.

The default manifest scans three USDC/WETH venue combinations, each at 10,000,
7,500 and 5,000 USDC. It does not discover every Ethereum pool. Configuring DAI,
USDT, WBTC or another supported reserve requires explicit verified routes,
conversion feed, limits, and compatible deployed adapters. Configuration changes
start separate calibration history. Individual errors/timeouts do not stop other
routes; bounded concurrency protects RPC capacity. One process owns SQLite.

## Executor

Only economically eligible, sufficiently calibrated candidates reach simulation.
The adapter verifies contract bytecode, lender, keeper authorization and live
beneficiary, prepares one atomic executeArbitrage transaction, simulates it,
estimates gas, rebuilds its floor including gas and R, and simulates again.
Every nonce, cost and limit is rechecked. A candidate stale by completion is
rejected. A failed execution simulation permits the next independently calibrated
size to be evaluated. Configuration failures quarantine the route; they do not
increase slippage. A new block causes fresh evaluation rather than unbounded
retries. There is no automatic bid escalation or unimplemented bundle support.

Attempts are persisted before signing, signed bytes before submission, and hashes
before receipt processing. The worker holds one unresolved nonce per operator.
On restart, unsigned intents are closed; uncertain signed broadcasts keep their
nonce and may only rebroadcast their identical signed bytes while fresh. Expired
unknown broadcasts require operator resolution; there is no unsafe nonce reuse.

Manual signing: the UI can retrieve a fresh SHADOW_READY intent, require the
configured operator in MetaMask, recheck nonce/network, simulate again, and ask
for wallet approval. Its hash is reported back; the backend verifies the observed
transaction matches the exact intent before tracking it. Wallet rejection never
falls back to server signing. If reporting fails, retain the hash for reconciliation.

Live signing requires a separately provisioned, funded operator key, authorized
executor/adapters, approved beneficiary, explicit per-day gas/fee/loan limits,
HTTPS submission RPC, DPI_EXECUTION_MODE=live and DPI_ALLOW_PILOT=true. No keys
are generated, funded, or borrowed from the user's MetaMask. The current local
restricted signer is a capped hot-wallet integration, not HSM custody. A production
HSM/remote signer should implement the same sign(tx) policy boundary. Keep the
key only in the backend secrets manager; never in Vercel/browser or repository.
No live mode is enabled by this deployment. Neither simulations nor GO guarantee
profitable inclusion. Calibrate limits and independently review contracts before
an explicitly authorized capitalized pilot.

## Reconciliation and drift

Receipts are checked against canonical block hashes. Confirmed and finalized are
separate states. ProfitSent is matched to executor, beneficiary and loan token;
actual gas is valued using receipt-block feeds. Finalized reverts incur gas and
pause new submissions. Pending reconciliation continues while paused. A pre-finality
reorg retains the nonce reservation and prevents false profit finalization.

Quote forecasts are frozen before the next block; missing/reorged observations
are censored, never labelled wins/losses. Quote coverage and execution-profit
coverage have distinct scope fields. Execution bounds are conditional on success;
reverts/non-inclusion are NOT silently inserted into that distribution. They
remain visible execution outcomes and trigger independent loss controls. The
empirical quote reserve is not a calibrated unconditional P&L model.

At fixed 100-observation windows the service records an exact one-sided binomial
upper-tail diagnostic against 5% breaches, with alpha spending across checkpoints.
A failed checkpoint latches a strategy pause. Serial dependence, multiple strategies,
and selection bias limit interpretation: HEALTHY_DIAGNOSTIC is not permission to
trade and live_validated stays false. The code does not claim to retrain/validate
an ML model automatically. A replacement estimator needs chronological validation
and a new versioned namespace before approval.

API responses omit keys, authenticated RPC URLs and signed raw transactions. The
read gateway publicly exposes operational metrics as before. Manual reporting only
accepts a chain-observed transaction matching an existing exact intent; it cannot
submit transactions or alter agent controls. Pause/resume stay backend-authenticated.
