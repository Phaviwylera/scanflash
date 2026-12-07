# ScanFlash — Aave V3 Flash-Loan Arbitrage Bot

## DPI agent operational dashboard

The console includes a multi-strategy DPI agent, defaulting to shadow mode,
backed by a separate Python/FastAPI worker. See [agent lifecycle](backend/AGENT.md), [backend setup](backend/README.md)
and `backend/.env.example` / `web/.env.example`. Shadow mode never signs trades;
the original wallet workbench and keeper remain separate execution paths.

A complete, parameterized reference implementation that flash-borrows from
**Aave V3**, buys a token on the cheaper DEX, sells it on the more expensive
DEX, repays the loan plus its actual fee, and sweeps net token profit to the
configured recipient — atomically in one transaction. The Solidity mechanics,
DEX adapters, keeper, deployment script, and tests are included. The code is
not audited; do not deploy with real capital before independent review.

```
Keeper (off-chain) ──quote──▶ executeArbitrage()
                                  │
              Aave V3 Pool ──flash loan──▶ ArbitrageBot
                                  │  executeOperation() callback
                                  ├─▶ Swap tokenIn → tokenOut on Exchange A (buy cheap)
                                  ├─▶ Swap tokenOut → tokenIn on Exchange B (sell dear)
                                  ├─▶ Verify profit ≥ minProfit (else revert)
                                  └─▶ Approve Aave repayment
              Aave pulls principal + premium
                                  │
              Profit ──▶ deploying wallet (profitRecipient)
```

## Repository layout

| Path | What it is |
|---|---|
| `contracts/ArbitrageBot.sol` | The bot (self-contained, no external imports) |
| `contracts/adapters/UniswapV3Adapter.sol` | Uniswap V3 / V3-fork adapter |
| `contracts/adapters/UniswapV2Adapter.sol` | Uniswap V2 / V2-fork adapter |
| `contracts/interfaces/IDexAdapter.sol` | Generic DEX adapter interface |
| `contracts/mocks/` | Mock ERC-20, Aave Pool, DEX for tests |
| `test/ArbitrageBot.t.sol` | Bot / flash-loan tests (11 cases) |
| `test/Adapters.t.sol` | DEX adapter tests (4 cases) |
| `script/Deploy.s.sol` | Foundry deploy script |
| `keeper/arbKeeper.js` | Off-chain quoting + execution bot (ethers.js) |

## How it works (the 6 steps)

1. **Request flash loan** — `executeArbitrage()` calls Aave V3 `Pool.flashLoan()`
   for `amount` of `tokenIn` (mode `0` = must repay in the same tx).
2. **Calculate ratios** — the off-chain keeper quotes both venues
   (Uniswap V3 `QuoterV2` / V2 `getAmountsOut`) and passes
   `minOutA` / `minOutB` / `minProfit` as on-chain slippage floors.
3. **Buy on Exchange A** — `executeOperation()` swaps `tokenIn → tokenOut`
   via the Exchange A adapter.
4. **Sell on Exchange B** — swaps the full `tokenOut` back to `tokenIn`
   via the Exchange B adapter, capturing the spread.
5. **Repay Aave** — the bot uses the exact `premium` returned by the Pool,
   verifies `balance ≥ amount + premium + minProfit`, and approves repayment.
   The keeper reads the Pool's current premium rate; production logic does
   not hard-code it because Aave can change it by market/governance.
6. **Return profit** — after Aave pulls the repayment, the balance growth
   is swept to `profitRecipient` (the deploying wallet by default).

If any step fails or profit < `minProfit`, the whole transaction reverts —
the flash loan unwinds and no principal is lost (the caller still pays gas).

`dexA` and `dexB` in `ArbParams` are deployed **adapter addresses**, not raw
pool addresses. For V3, each route is specified by its packed token/fee path;
for V2, it is an encoded token-address path. The routers resolve the pools
from that route. If a venue has a different router ABI, add a dedicated
`IDexAdapter` implementation rather than passing an arbitrary pool address.

## Key addresses (verify on-chain before use)

| Contract | Ethereum | Polygon |
|---|---|---|
| Aave V3 PoolAddressesProvider | `0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e` | `0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb` |
| Aave V3 Pool | `0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2` | resolve via provider `getPool()` |
| Uniswap V3 SwapRouter | `0xE592427A0AEce92De3Edee1F18E0157C05861564` | `0xE592427A0AEce92De3Edee1F18E0157C05861564` |
| Uniswap V3 QuoterV2 | `0x61fFE014bA17989E743c5F6cB21bF9697530B21e` | `0x61fFE014bA17989E743c5F6cB21bF9697530B21e` |
| Uniswap V2 Router02 | `0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D` | QuickSwap V2 `0xa5e0829caced8ffdd4de3c43696c57f7d7a678ff` |
| WETH | `0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2` | Polygon PoS bridged WETH `0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619` |
| USDC | `0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48` | Native USDC `0x3c499c542cef5e3811e1192ce70d8cc03d5c3359` / bridged USDC.e `0x2791bca1f2de4661ed88a30c99a7a9449aa84174` |

> Aave V3 is deployed independently per chain — never reuse an address
> across chains without verifying it on the target chain's explorer.

## Deploy

### Option A — Foundry (recommended)

```bash
forge install foundry-rs/forge-std --no-git
cp .env.example .env   # fill in RPC + key
forge build
forge test -vv
forge script script/Deploy.s.sol --rpc-url $ETH_RPC_URL \
  --private-key $PRIVATE_KEY --broadcast --verify
# For Polygon, replace $ETH_RPC_URL with $POLYGON_RPC_URL.
```

### Option B — Remix

Open `contracts/ArbitrageBot.sol` in Remix (Solidity 0.8.24), deploy with
constructor args `(AavePool, WETH)`, then deploy each adapter with its
router address. The bot file is fully self-contained.

After deployment, authorize your keeper wallet:

```solidity
bot.setKeeper(keeperAddress, true);
```

## Web console

A wallet-connected Vite interface lives in `web/`. It supports Ethereum and
Polygon, reads Uniswap V2/V3 quotes and the current Aave premium from the
connected RPC, lets you simulate against your configured bot, and only enables
execution after a successful simulation plus an explicit live-transaction
confirmation. Contract and adapter addresses are saved in browser local
storage; the app does not collect or persist wallet keys.

```bash
cd web
npm install
npm run dev
```

For Vercel, set the project root directory to `web`, framework to Vite, and
use `npm run build` with output directory `dist`. The frontend needs no server
secrets; wallet reads and signing happen through the user's injected wallet.

## Run the keeper

```bash
npm install
cp .env.example .env   # set ARBITRAGE_BOT, DEX_A, DEX_B, TOKEN_IN/OUT, ...
npm run keeper
```

For Polygon, point `RPC_URL` at Polygon (it takes precedence over the
`ETH_RPC_URL` / `POLYGON_RPC_URL` fallback variables) and set the token,
quoter, and router addresses for that chain.

The keeper polls both venues at one block snapshot, computes
`profit = outB − loan − currentPremium`, and submits only when the quote
covers `MIN_PROFIT + GAS_COST_TOKEN_IN`. It passes that threshold as the
on-chain profit floor, so the contract re-checks the actual premium and
realized balances. Quotes carry a `SLIPPAGE_BPS` buffer and a configurable
`DEADLINE_SECONDS` validity window (90 seconds by default).

## Safety design

- **Atomicity** — flash loan + both swaps + repayment in one tx; failure = revert.
- **Slippage floors** — `minOutA` / `minOutB` enforced by adapters *and* the bot.
- **Minimum-profit check** — on-chain, after both swaps, before repayment.
- **Access control** — only owner/keepers can trigger; only the Aave Pool
  can call the callback; owner can pause, rotate keepers, rescue funds.
- **Reentrancy guard** — the callback path is locked during execution.
- **Exact approvals** — the bot grants each adapter an exact, temporary input
  allowance; adapters grant routers exact per-swap allowances and clear them;
  the bot approves Aave for exactly `amount + premium`.
- **No inventory** — the bot holds no funds between executions; profit is
  swept immediately. `rescueERC20` exists only for accidental transfers.

## Risks & honest warnings

- **This is not audited code.** Do not deploy with real funds until audited.
- Arbitrage spreads are usually tiny and competitive — most attempts will
  revert (costing gas) or be frontrun. Profitability depends on gas costs,
  MEV competition, and pool liquidity.
- Aave's flash-loan premium is market/governance configurable. The keeper
  reads the current Pool rate, but gas costs must still be estimated in
  `GAS_COST_TOKEN_IN`; small trades rarely cover execution costs.
- Quotes go stale fast — the keeper's slippage buffer and deadline exist
  for this reason. Consider private mempools (Flashbots Protect) to avoid
  frontrunning your arbitrage.
- Test on a fork first: `forge test --fork-url $ETH_RPC_URL` with real
  pool state, and simulate with `cast` / Tenderly before mainnet.

## License

MIT

### Governed execution upgrade

The independent signer, approved route/intent contract interface, durable budget
reservations, 5% drawdown stop, reconciliation alerts and linked audit chain are
described in [the governed-execution runbook](backend/MANDATE.md). This release
remains shadow-only until the separate funded activation requirements are met.
The software signer is not an HSM; the equity endpoint requires independently
verified attestations. No new Mainnet contract is deployed by a backend update.
