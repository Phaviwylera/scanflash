/**
 * Off-chain keeper for ArbitrageBot.
 *
 * The keeper obtains same-block quotes from two DEX venues, estimates the
 * current Aave V3 flash-loan premium, includes the configured minimum-profit
 * and gas-cost buffers, then submits the trade. The contract independently
 * enforces output floors and profit after repayment; stale quotes revert
 * atomically rather than spending principal.
 *
 * Setup:
 *   npm install
 *   cp .env.example .env   # set RPC, key, deployed bot/adapters, and routes
 *   npm run keeper
 *
 * Supported quote modes:
 *   - v3: Uniswap V3 QuoterV2 quoteExactInput(bytes path, uint256 amountIn)
 *     - v2: V2 Router02 getAmountsOut(amountIn, address[] path)
 */
require("dotenv").config();
const { ethers } = require("ethers");

const env = process.env;
const RPC_URL = env.RPC_URL || env.ETH_RPC_URL || env.POLYGON_RPC_URL;

const BOT_ABI = [
  "function pool() view returns (address)",
  "function executeArbitrage(tuple(address tokenIn,address tokenOut,address dexA,address dexB,uint256 amount,uint256 minOutA,uint256 minOutB,uint256 minProfit,uint256 deadline,bytes dexAData,bytes dexBData) p)",
  "event ArbitrageExecuted(address indexed tokenIn,address indexed tokenOut,uint256 amountIn,uint256 amountOutA,uint256 amountOutB,uint256 premium,uint256 profit)",
];

const AAVE_POOL_ABI = [
  "function FLASHLOAN_PREMIUM_TOTAL() view returns (uint128)",
];

const QUOTER_V2_ABI = [
  "function quoteExactInput(bytes path,uint256 amountIn) returns (uint256 amountOut,uint160[] sqrtPriceX96AfterList,uint32[] initializedTicksCrossedList,uint256 gasEstimate)",
];

const V2_ROUTER_ABI = [
  "function getAmountsOut(uint256 amountIn,address[] path) view returns (uint256[] amounts)",
];

const BPS = 10_000n;
const AAVE_PERCENTAGE_HALF_FACTOR = 5_000n;

function requireAddress(value, label) {
  if (!value || !ethers.isAddress(value)) throw new Error(`Missing or invalid ${label}`);
  return ethers.getAddress(value);
}

function parseRoute(value, fallback, label) {
  const route = (value || "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
  if (route.length === 1) throw new Error(`${label} route must contain at least two tokens`);
  const normalized = (route.length === 0 ? fallback : route).map((address) =>
    requireAddress(address, `${label} route address`)
  );
  if (normalized.length < 2) throw new Error(`${label} route must contain at least two tokens`);
  return normalized;
}

function parseFees(value, hopCount, label) {
  const fees = (value || "500")
    .split(",")
    .map((part) => Number(part.trim()));
  if (fees.length !== hopCount) {
    throw new Error(`${label} must specify one V3 fee tier per route hop (${hopCount} required)`);
  }
  for (const fee of fees) {
    if (!Number.isInteger(fee) || fee <= 0 || fee >= 2 ** 24) {
      throw new Error(`${label} contains an invalid uint24 fee tier`);
    }
  }
  return fees;
}

function encodeV3Path(tokens, fees) {
  if (tokens.length !== fees.length + 1) throw new Error("V3 path/fee count mismatch");
  const types = [];
  const values = [];
  for (let i = 0; i < fees.length; i++) {
    types.push("address", "uint24");
    values.push(tokens[i], fees[i]);
  }
  types.push("address");
  values.push(tokens[tokens.length - 1]);
  return ethers.solidityPacked(types, values);
}

function encodeV2Path(tokens) {
  return ethers.AbiCoder.defaultAbiCoder().encode(["address[]"], [tokens]);
}

function assertRouteEndpoints(tokens, tokenIn, tokenOut, label) {
  if (
    tokens[0].toLowerCase() !== tokenIn.toLowerCase() ||
    tokens[tokens.length - 1].toLowerCase() !== tokenOut.toLowerCase()
  ) {
    throw new Error(`${label} route endpoints must match TOKEN_IN/TOKEN_OUT`);
  }
}

async function quoteVenue(provider, venue, tokenIn, tokenOut, amountIn, blockTag) {
  assertRouteEndpoints(venue.path, tokenIn, tokenOut, venue.label);

  if (venue.mode === "v3") {
    const pathData = encodeV3Path(venue.path, venue.fees);
    const quoter = new ethers.Contract(venue.quoter, QUOTER_V2_ABI, provider);
    // QuoterV2 simulates a swap and returns through eth_call even though its
    // Solidity function is not marked view.
    const result = await quoter.quoteExactInput.staticCall(pathData, amountIn, { blockTag });
    return { amountOut: result[0], data: pathData };
  }

  if (venue.mode === "v2") {
    const router = new ethers.Contract(venue.router, V2_ROUTER_ABI, provider);
    const amounts = await router.getAmountsOut(amountIn, venue.path, { blockTag });
    return {
      amountOut: amounts[amounts.length - 1],
      data: encodeV2Path(venue.path),
    };
  }

  throw new Error(`${venue.label} quote mode must be "v2" or "v3"`);
}

async function tick(provider, bot, pool, cfg) {
  const blockTag = await provider.getBlockNumber();
  const amount = cfg.loanAmount;

  // Read the premium from the configured Aave Pool instead of assuming a
  // fixed fee; governance can change it between deployments or over time.
  const premiumBps = BigInt(await pool.FLASHLOAN_PREMIUM_TOTAL({ blockTag }));
  // Aave PercentageMath.percentMul uses half-up rounding.
  const premium = (amount * premiumBps + AAVE_PERCENTAGE_HALF_FACTOR) / BPS;

  const qA = await quoteVenue(
    provider,
    cfg.venueA,
    cfg.tokenIn,
    cfg.tokenOut,
    amount,
    blockTag
  );
  const qB = await quoteVenue(
    provider,
    cfg.venueB,
    cfg.tokenOut,
    cfg.tokenIn,
    qA.amountOut,
    blockTag
  );

  const quotedProfit = qB.amountOut - amount - premium;
  const requiredOnChainProfit = cfg.minimumProfit + cfg.gasCostTokenIn;

  console.log(
    `[block ${blockTag}] A:${qA.amountOut} B:${qB.amountOut} ` +
      `premium:${premium} quotedProfit:${quotedProfit} ` +
      `required:${requiredOnChainProfit} (gas buffer:${cfg.gasCostTokenIn})`
  );

  if (quotedProfit < requiredOnChainProfit) return;

  const minOutA = (qA.amountOut * (BPS - cfg.slippageBps)) / BPS;
  const minOutB = (qB.amountOut * (BPS - cfg.slippageBps)) / BPS;
  if (minOutA === 0n || minOutB === 0n) return;

  const params = {
    tokenIn: cfg.tokenIn,
    tokenOut: cfg.tokenOut,
    dexA: cfg.dexA,
    dexB: cfg.dexB,
    amount,
    minOutA,
    minOutB,
    // This floor is enforced on-chain after the actual Aave premium. The
    // configured gas estimate is included so the keeper's desired minimum
    // remains net of gas, subject to the accuracy of that estimate.
    minProfit: requiredOnChainProfit,
    deadline: Math.floor(Date.now() / 1000) + cfg.deadlineSeconds,
    dexAData: qA.data,
    dexBData: qB.data,
  };

  console.log("  -> profitable quote, submitting executeArbitrage");
  const tx = await bot.executeArbitrage(params);
  const receipt = await tx.wait();
  console.log(`  -> mined block ${receipt.blockNumber}, tx ${tx.hash}`);
}

function makeVenue(env, side, fallbackTokens) {
  const mode = (env[`QUOTE_MODE_${side}`] || "v3").toLowerCase();
  if (mode !== "v2" && mode !== "v3") throw new Error(`QUOTE_MODE_${side} must be "v2" or "v3"`);
  const path = parseRoute(env[`PATH_${side}`], fallbackTokens, `PATH_${side}`);
  assertRouteEndpoints(path, fallbackTokens[0], fallbackTokens[fallbackTokens.length - 1], `PATH_${side}`);

  return {
    label: `Exchange ${side}`,
    mode,
    path,
    fees: mode === "v3" ? parseFees(env[`FEES_${side}`] || env[`FEE_${side}`], path.length - 1, `FEES_${side}`) : [],
    quoter: requireAddress(
      env[`QUOTER_${side}`] || env.QUOTER_V2 || "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
      `QUOTER_${side}`
    ),
    router: requireAddress(
      env[`V2_ROUTER_${side}`] || env.ROUTER_V2 || "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D",
      `V2_ROUTER_${side}`
    ),
  };
}

async function main() {
  if (!RPC_URL) throw new Error("Set RPC_URL, ETH_RPC_URL, or POLYGON_RPC_URL");
  const privateKey = env.PRIVATE_KEY;
  if (!privateKey) throw new Error("Set PRIVATE_KEY in your local .env file");

  const provider = new ethers.JsonRpcProvider(RPC_URL);
  const wallet = new ethers.Wallet(privateKey, provider);
  const botAddress = requireAddress(env.ARBITRAGE_BOT, "ARBITRAGE_BOT");
  const tokenIn = requireAddress(env.TOKEN_IN, "TOKEN_IN");
  const tokenOut = requireAddress(env.TOKEN_OUT, "TOKEN_OUT");
  const dexA = requireAddress(env.DEX_A, "DEX_A adapter address");
  const dexB = requireAddress(env.DEX_B, "DEX_B adapter address");
  if (dexA.toLowerCase() === dexB.toLowerCase()) throw new Error("DEX_A and DEX_B must differ");
  if (tokenIn.toLowerCase() === tokenOut.toLowerCase()) throw new Error("TOKEN_IN and TOKEN_OUT must differ");

  const bot = new ethers.Contract(botAddress, BOT_ABI, wallet);
  const poolAddress = requireAddress(await bot.pool(), "bot Aave pool");
  const pool = new ethers.Contract(poolAddress, AAVE_POOL_ABI, provider);

  const venueA = makeVenue(env, "A", [tokenIn, tokenOut]);
  const venueB = makeVenue(env, "B", [tokenOut, tokenIn]);
  const slippageBps = BigInt(env.SLIPPAGE_BPS || "30");
  if (slippageBps < 0n || slippageBps >= BPS) throw new Error("SLIPPAGE_BPS must be between 0 and 9999");

  const cfg = {
    tokenIn,
    tokenOut,
    dexA,
    dexB,
    venueA,
    venueB,
    loanAmount: BigInt(env.LOAN_AMOUNT || "1000000"),
    minimumProfit: BigInt(env.MIN_PROFIT || "1000"),
    // Amount of tokenIn units reserved for estimated gas cost. Set to a
    // realistic value from your own gas/token price model; zero disables it.
    gasCostTokenIn: BigInt(env.GAS_COST_TOKEN_IN || "0"),
    slippageBps,
    deadlineSeconds: Number(env.DEADLINE_SECONDS || "90"),
  };
  if (cfg.loanAmount <= 0n) throw new Error("LOAN_AMOUNT must be positive");
  if (cfg.minimumProfit < 0n || cfg.gasCostTokenIn < 0n) throw new Error("Profit/gas values cannot be negative");
  if (cfg.minimumProfit + cfg.gasCostTokenIn === 0n) throw new Error("Set a positive MIN_PROFIT or GAS_COST_TOKEN_IN");
  if (!Number.isInteger(cfg.deadlineSeconds) || cfg.deadlineSeconds < 1 || cfg.deadlineSeconds > 600) {
    throw new Error("DEADLINE_SECONDS must be an integer from 1 to 600");
  }

  const network = await provider.getNetwork();
  console.log(`Keeper wallet=${wallet.address} bot=${botAddress} pool=${poolAddress} chainId=${network.chainId}`);

  const pollMs = Number(env.POLL_MS || "3000");
  if (!Number.isInteger(pollMs) || pollMs < 250) throw new Error("POLL_MS must be at least 250 ms");

  while (true) {
    try {
      await tick(provider, bot, pool, cfg);
    } catch (error) {
      console.error("keeper tick failed:", error.shortMessage || error.message || error);
    }
    await new Promise((resolve) => setTimeout(resolve, pollMs));
  }
}

main().catch((error) => {
  console.error(error.message || error);
  process.exitCode = 1;
});
