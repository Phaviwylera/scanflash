import { useCallback, useEffect, useMemo, useState } from "react";
import { ethers } from "ethers";
import AgentDashboard from "./AgentDashboard";
import { watchMetaMask } from "./walletProviders";
import {
  Activity,
  ArrowDown,
  ArrowDownRight,
  ArrowLeftRight,
  ArrowRight,
  ArrowUpRight,
  BadgeCheck,
  BookOpen,
  Check,
  ChevronDown,
  CircleHelp,
  Command,
  ExternalLink,
  Globe2,
  Info,
  Layers3,
  LoaderCircle,
  LockKeyhole,
  Menu,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Wallet,
  X,
  Zap,
} from "lucide-react";

const CHAINS = {
  1: {
    id: 1,
    name: "Ethereum",
    shortName: "ETH",
    currency: "ETH",
    explorer: "https://etherscan.io",
    pool: "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2",
    provider: "0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e",
    quoterV2: "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
    v3Router: "0xE592427A0AEce92De3Edee1F18E0157C05861564",
    v2Router: "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D",
    usdc: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
    weth: "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
  },
  137: {
    id: 137,
    name: "Polygon",
    shortName: "POL",
    currency: "POL",
    explorer: "https://polygonscan.com",
    pool: "",
    provider: "0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb",
    quoterV2: "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
    v3Router: "0xE592427A0AEce92De3Edee1F18E0157C05861564",
    v2Router: "0xa5e0829caced8ffdd4de3c43696c57f7d7a678ff",
    usdc: "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",
    weth: "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619",
  },
};

const BOT_ABI = [
  "function owner() view returns (address)",
  "function pool() view returns (address)",
  "function profitRecipient() view returns (address)",
  "function isKeeper(address account) view returns (bool)",
  "function executeArbitrage(tuple(address tokenIn,address tokenOut,address dexA,address dexB,uint256 amount,uint256 minOutA,uint256 minOutB,uint256 minProfit,uint256 deadline,bytes dexAData,bytes dexBData) p)",
  "event ArbitrageExecuted(address indexed tokenIn,address indexed tokenOut,uint256 amountIn,uint256 amountOutA,uint256 amountOutB,uint256 premium,uint256 profit)",
];

const TOKEN_ABI = [
  "function decimals() view returns (uint8)",
  "function symbol() view returns (string)",
  "function balanceOf(address account) view returns (uint256)",
];

const POOL_ABI = ["function FLASHLOAN_PREMIUM_TOTAL() view returns (uint128)"];
const PROVIDER_ABI = ["function getPool() view returns (address)"];
const QUOTER_ABI = [
  "function quoteExactInput(bytes path,uint256 amountIn) returns (uint256 amountOut,uint160[] sqrtPriceX96AfterList,uint32[] initializedTicksCrossedList,uint256 gasEstimate)",
];
const V2_ROUTER_ABI = [
  "function getAmountsOut(uint256 amountIn,address[] path) view returns (uint256[] amounts)",
];
const BPS = 10_000n;
const AAVE_HALF_FACTOR = 5_000n;
const STORAGE_PREFIX = "scanflash.console.v1";

function getSaved(key, fallback = "") {
  try {
    return window.localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
}

function configKey(chainId, field) {
  return `${STORAGE_PREFIX}:${chainId}:${field}`;
}

function normalizeAddress(value, label) {
  if (!ethers.isAddress(value || "")) throw new Error(`${label} is not a valid address.`);
  return ethers.getAddress(value);
}

function parseRoute(value, fallback, label) {
  const parts = value.split(",").map((part) => part.trim()).filter(Boolean);
  const tokens = parts.length ? parts : fallback;
  if (tokens.length < 2) throw new Error(`${label} needs at least an input and an output token.`);
  return tokens.map((token, index) => normalizeAddress(token, `${label} token ${index + 1}`));
}

function parseFeeTiers(value, hopCount, label) {
  const fees = value.split(",").map((part) => Number(part.trim()));
  if (fees.length !== hopCount || fees.some((fee) => !Number.isInteger(fee) || fee <= 0 || fee >= 2 ** 24)) {
    throw new Error(`${label} must contain one valid V3 fee tier for each route hop.`);
  }
  return fees;
}

function makeV3Path(tokens, fees) {
  const types = [];
  const values = [];
  for (let index = 0; index < fees.length; index += 1) {
    types.push("address", "uint24");
    values.push(tokens[index], fees[index]);
  }
  types.push("address");
  values.push(tokens[tokens.length - 1]);
  return ethers.solidityPacked(types, values);
}

function makeV2Path(tokens) {
  return ethers.AbiCoder.defaultAbiCoder().encode(["address[]"], [tokens]);
}

function sameAddress(a = "", b = "") {
  return a.toLowerCase() === b.toLowerCase();
}

function shortAddress(value) {
  return value ? `${value.slice(0, 6)}…${value.slice(-4)}` : "Not connected";
}

function formatToken(amount, decimals, maxFractionDigits = 6) {
  if (amount === null || amount === undefined || decimals === null || decimals === undefined) return "—";
  const formatted = ethers.formatUnits(amount, decimals);
  const [whole, fraction = ""] = formatted.split(".");
  const trimmed = fraction.slice(0, maxFractionDigits).replace(/0+$/, "");
  const groupedWhole = BigInt(whole || "0").toLocaleString("en-US");
  return trimmed ? `${groupedWhole}.${trimmed}` : groupedWhole;
}

function getErrorMessage(error) {
  const code = error?.code ?? error?.info?.error?.code;
  if (Number(code) === -32002) return "A MetaMask request is already pending. Open the MetaMask extension to approve or reject it, then retry.";
  if (Number(code) === 4001 || code === "ACTION_REJECTED") return "Request cancelled in MetaMask.";
  const reason = error?.reason || error?.shortMessage || error?.info?.error?.message || error?.message;
  if (!reason) return "The request could not be completed. Check the wallet, route, and contract settings.";
  if (reason.includes("NotKeeper")) return "This wallet is not authorized as a keeper or owner on the bot contract.";
  if (reason.includes("NotPool")) return "The flash-loan callback did not come from the bot's configured Aave Pool.";
  if (reason.includes("InsufficientProfit") || reason.includes("ProfitBelowMinimum")) {
    return "The on-chain trade no longer meets the minimum profit floor. Refresh the quote before retrying.";
  }
  if (reason.includes("user rejected") || reason.includes("User denied")) return "Transaction cancelled in your wallet.";
  return reason.length > 190 ? `${reason.slice(0, 187)}…` : reason;
}

function StatusPill({ children, tone = "neutral", dot = false }) {
  return <span className={`status-pill status-pill--${tone}`}>{dot && <i className="status-dot" />}{children}</span>;
}

function TokenAvatar({ symbol, kind }) {
  return <span className={`token-avatar token-avatar--${kind || "default"}`}>{symbol?.slice(0, 1) || "?"}</span>;
}

function MetricCard({ icon: Icon, label, value, foot, accent = false }) {
  return (
    <div className={`metric-card ${accent ? "metric-card--accent" : ""}`}>
      <div className="metric-card__top"><span>{label}</span><Icon size={16} strokeWidth={1.8} /></div>
      <div className="metric-card__value">{value}</div>
      <div className="metric-card__foot">{foot}</div>
    </div>
  );
}

function App() {
  const [chainId, setChainId] = useState(1);
  const chain = CHAINS[chainId] || CHAINS[1];
  const [injectedProvider, setInjectedProvider] = useState(null);
  const [account, setAccount] = useState("");
  const [isConnecting, setIsConnecting] = useState(false);
  const [isSwitchingChain, setIsSwitchingChain] = useState(false);
  const [botAddress, setBotAddress] = useState(() => getSaved(configKey(1, "bot")));
  const [dexA, setDexA] = useState(() => getSaved(configKey(1, "dexA")));
  const [dexB, setDexB] = useState(() => getSaved(configKey(1, "dexB")));
  const [tokenIn, setTokenIn] = useState(CHAINS[1].usdc);
  const [tokenOut, setTokenOut] = useState(CHAINS[1].weth);
  const [routeA, setRouteA] = useState(`${CHAINS[1].usdc}, ${CHAINS[1].weth}`);
  const [routeB, setRouteB] = useState(`${CHAINS[1].weth}, ${CHAINS[1].usdc}`);
  const [modeA, setModeA] = useState("v3");
  const [modeB, setModeB] = useState("v3");
  const [feesA, setFeesA] = useState("500");
  const [feesB, setFeesB] = useState("500");
  const [quoterA, setQuoterA] = useState(CHAINS[1].quoterV2);
  const [quoterB, setQuoterB] = useState(CHAINS[1].quoterV2);
  const [routerA, setRouterA] = useState(CHAINS[1].v2Router);
  const [routerB, setRouterB] = useState(CHAINS[1].v2Router);
  const [amount, setAmount] = useState("1000");
  const [minProfit, setMinProfit] = useState("1");
  const [slippage, setSlippage] = useState("0.30");
  const [deadlineSeconds, setDeadlineSeconds] = useState("90");
  const [quote, setQuote] = useState(null);
  const [quoteBusy, setQuoteBusy] = useState(false);
  const [simulateBusy, setSimulateBusy] = useState(false);
  const [executeBusy, setExecuteBusy] = useState(false);
  const [simulation, setSimulation] = useState(null);
  const [statusMessage, setStatusMessage] = useState("");
  const [statusTone, setStatusTone] = useState("info");
  const [toast, setToast] = useState(null);
  const [blockNumber, setBlockNumber] = useState(null);
  const [poolAddress, setPoolAddress] = useState(CHAINS[1].pool);
  const [premiumBps, setPremiumBps] = useState(null);
  const [tokenInInfo, setTokenInInfo] = useState({ decimals: null, symbol: "USDC" });
  const [tokenOutInfo, setTokenOutInfo] = useState({ decimals: null, symbol: "WETH" });
  const [walletBalance, setWalletBalance] = useState(null);
  const [saved, setSaved] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(true);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [confirmLive, setConfirmLive] = useState(false);
  const [lastTx, setLastTx] = useState(null);
  const [nowSeconds, setNowSeconds] = useState(() => Math.floor(Date.now() / 1000));

  const supportedChain = Boolean(CHAINS[chainId]);
  const browserProvider = useMemo(() => {
    if (!injectedProvider) return null;
    try {
      return new ethers.BrowserProvider(injectedProvider, "any");
    } catch {
      return null;
    }
  }, [injectedProvider]);

  const showToast = useCallback((message, tone = "success") => {
    setToast({ message, tone });
    window.setTimeout(() => setToast(null), 4200);
  }, []);

  const clearQuote = useCallback(() => {
    setQuote(null);
    setSimulation(null);
    setConfirmLive(false);
  }, []);

  const loadNetworkConfig = useCallback((nextChainId) => {
    const nextChain = CHAINS[nextChainId];
    if (!nextChain) {
      setChainId(nextChainId);
      setPoolAddress("");
      setPremiumBps(null);
      clearQuote();
      return;
    }
    setChainId(nextChain.id);
    setBotAddress(getSaved(configKey(nextChain.id, "bot")));
    setDexA(getSaved(configKey(nextChain.id, "dexA")));
    setDexB(getSaved(configKey(nextChain.id, "dexB")));
    setTokenIn(nextChain.usdc);
    setTokenOut(nextChain.weth);
    setTokenInInfo({ decimals: null, symbol: "USDC" });
    setTokenOutInfo({ decimals: null, symbol: "WETH" });
    setRouteA(`${nextChain.usdc}, ${nextChain.weth}`);
    setRouteB(`${nextChain.weth}, ${nextChain.usdc}`);
    setQuoterA(nextChain.quoterV2);
    setQuoterB(nextChain.quoterV2);
    setRouterA(nextChain.v2Router);
    setRouterB(nextChain.v2Router);
    setPoolAddress(nextChain.pool);
    setPremiumBps(null);
    setWalletBalance(null);
    setLastTx(null);
    clearQuote();
  }, [clearQuote]);

  useEffect(() => {
    return watchMetaMask(window, setInjectedProvider);
  }, []);

  useEffect(() => {
    if (!injectedProvider) return undefined;
    let active = true;
    setAccount("");
    setWalletBalance(null);
    clearQuote();
    const handleAccounts = (accounts) => {
      if (!active) return;
      setAccount(ethers.isAddress(accounts?.[0]) ? ethers.getAddress(accounts[0]) : "");
      clearQuote();
    };
    const handleChain = (hexChainId) => {
      if (active) loadNetworkConfig(Number(hexChainId));
    };
    const handleDisconnect = () => {
      if (!active) return;
      setAccount("");
      setWalletBalance(null);
      clearQuote();
    };
    injectedProvider.on?.("accountsChanged", handleAccounts);
    injectedProvider.on?.("chainChanged", handleChain);
    injectedProvider.on?.("disconnect", handleDisconnect);
    injectedProvider.request({ method: "eth_accounts" }).then(handleAccounts).catch(() => {});
    injectedProvider.request({ method: "eth_chainId" }).then(handleChain).catch(() => {});

    return () => {
      active = false;
      injectedProvider.removeListener?.("accountsChanged", handleAccounts);
      injectedProvider.removeListener?.("chainChanged", handleChain);
      injectedProvider.removeListener?.("disconnect", handleDisconnect);
    };
  }, [injectedProvider, loadNetworkConfig, clearQuote]);

  useEffect(() => {
    const timer = window.setInterval(() => setNowSeconds(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!toast) return undefined;
    const timer = window.setTimeout(() => setToast(null), 4200);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const refreshWalletAndPool = useCallback(async () => {
    if (!browserProvider || !account || !supportedChain) return;
    try {
      const network = await browserProvider.getNetwork();
      if (Number(network.chainId) !== chain.id) return;
      const block = await browserProvider.getBlockNumber();
      setBlockNumber(block);

      const poolContractAddress = botAddress
        ? await new ethers.Contract(normalizeAddress(botAddress, "Bot contract"), BOT_ABI, browserProvider).pool()
        : chain.id === 137
          ? await new ethers.Contract(chain.provider, PROVIDER_ABI, browserProvider).getPool()
          : chain.pool;
      setPoolAddress(ethers.getAddress(poolContractAddress));
      const [currentPremium, nativeBalance] = await Promise.all([
        new ethers.Contract(poolContractAddress, POOL_ABI, browserProvider).FLASHLOAN_PREMIUM_TOTAL(),
        browserProvider.getBalance(account),
      ]);
      setPremiumBps(Number(currentPremium));
      setWalletBalance(nativeBalance);
    } catch (error) {
      if (botAddress && !ethers.isAddress(botAddress)) setPoolAddress(chain.pool);
    }
  }, [account, botAddress, browserProvider, chain, supportedChain]);

  useEffect(() => {
    refreshWalletAndPool();
    if (!browserProvider || !supportedChain) return undefined;
    const timer = window.setInterval(refreshWalletAndPool, 15_000);
    return () => window.clearInterval(timer);
  }, [browserProvider, refreshWalletAndPool, supportedChain]);

  useEffect(() => {
    setSaved(false);
  }, [botAddress, dexA, dexB]);

  const connectWallet = async () => {
    if (!injectedProvider) {
      showToast("MetaMask was not detected. Enable or install the MetaMask extension, then reload this page. Other wallets will not be opened.", "error");
      return;
    }
    setIsConnecting(true);
    try {
      const accounts = await injectedProvider.request({ method: "eth_requestAccounts" });
      if (!ethers.isAddress(accounts?.[0])) throw new Error("MetaMask did not return an account. Unlock MetaMask and choose an account, then retry.");
      const currentChainId = Number(await injectedProvider.request({ method: "eth_chainId" }));
      setAccount(ethers.getAddress(accounts[0]));
      loadNetworkConfig(currentChainId);
      showToast("MetaMask connected.", "success");
    } catch (error) {
      showToast(getErrorMessage(error), "error");
    } finally {
      setIsConnecting(false);
    }
  };

  const switchChain = async (nextChainId) => {
    if (!CHAINS[nextChainId]) return;
    if (!injectedProvider) {
      loadNetworkConfig(nextChainId);
      showToast("Connect a wallet to use on-chain features.", "info");
      return;
    }
    setIsSwitchingChain(true);
    try {
      await injectedProvider.request({
        method: "wallet_switchEthereumChain",
        params: [{ chainId: ethers.toBeHex(nextChainId) }],
      });
      loadNetworkConfig(nextChainId);
    } catch (error) {
      if (error?.code === 4902) {
        showToast("Add this network in your wallet, then switch to it.", "error");
      } else {
        showToast(getErrorMessage(error), "error");
      }
    } finally {
      setIsSwitchingChain(false);
    }
  };

  const saveConfiguration = () => {
    try {
      if (botAddress.trim()) normalizeAddress(botAddress.trim(), "Bot contract");
      if (dexA.trim()) normalizeAddress(dexA.trim(), "Exchange A adapter");
      if (dexB.trim()) normalizeAddress(dexB.trim(), "Exchange B adapter");
      if (dexA.trim() && dexB.trim() && sameAddress(dexA.trim(), dexB.trim())) {
        throw new Error("Exchange A and Exchange B must use different adapter addresses.");
      }
      window.localStorage.setItem(configKey(chain.id, "bot"), botAddress.trim());
      window.localStorage.setItem(configKey(chain.id, "dexA"), dexA.trim());
      window.localStorage.setItem(configKey(chain.id, "dexB"), dexB.trim());
      setSaved(true);
      clearQuote();
      showToast("Bot and adapter addresses saved in this browser.", "success");
    } catch (error) {
      showToast(getErrorMessage(error), "error");
    }
  };

  const quoteVenue = async ({ mode, path, feeText, quoter, router, tokenInAddress, tokenOutAddress, amountIn, atBlock, label }) => {
    const route = parseRoute(path, [tokenInAddress, tokenOutAddress], label);
    if (!sameAddress(route[0], tokenInAddress) || !sameAddress(route[route.length - 1], tokenOutAddress)) {
      throw new Error(`${label} route must start and end with the selected trade tokens.`);
    }

    if (mode === "v3") {
      const fees = parseFeeTiers(feeText, route.length - 1, `${label} fee tiers`);
      const quoterAddress = normalizeAddress(quoter, `${label} QuoterV2`);
      const quoterContract = new ethers.Contract(quoterAddress, QUOTER_ABI, browserProvider);
      const pathBytes = makeV3Path(route, fees);
      const result = await quoterContract.quoteExactInput.staticCall(pathBytes, amountIn, { blockTag: atBlock });
      return { amountOut: result[0], data: pathBytes, route, fees, label };
    }

    const routerAddress = normalizeAddress(router, `${label} V2 Router`);
    const routerContract = new ethers.Contract(routerAddress, V2_ROUTER_ABI, browserProvider);
    const amountsOut = await routerContract.getAmountsOut(amountIn, route, { blockTag: atBlock });
    return {
      amountOut: amountsOut[amountsOut.length - 1],
      data: makeV2Path(route),
      route,
      fees: [],
      label,
    };
  };

  const refreshQuote = async () => {
    if (!browserProvider || !account) {
      showToast("Connect your wallet to read live chain quotes.", "error");
      return;
    }
    if (!supportedChain) {
      showToast("Switch to Ethereum or Polygon to continue.", "error");
      return;
    }
    if (!botAddress.trim() || !dexA.trim() || !dexB.trim()) {
      showToast("Add the deployed bot and both adapter addresses first.", "error");
      setSettingsOpen(true);
      return;
    }

    setQuoteBusy(true);
    clearQuote();
    setStatusMessage("");
    try {
      const [network, validBot, validDexA, validDexB, validTokenIn, validTokenOut] = await Promise.all([
        browserProvider.getNetwork(),
        normalizeAddress(botAddress, "Bot contract"),
        normalizeAddress(dexA, "Exchange A adapter"),
        normalizeAddress(dexB, "Exchange B adapter"),
        normalizeAddress(tokenIn, "Token in"),
        normalizeAddress(tokenOut, "Token out"),
      ]);
      if (Number(network.chainId) !== chain.id) throw new Error("Wallet network does not match the selected network.");
      if (sameAddress(validDexA, validDexB)) throw new Error("Exchange A and Exchange B must use different adapters.");
      if (sameAddress(validTokenIn, validTokenOut)) throw new Error("Choose two different tokens for the round trip.");

      const amountText = amount.trim();
      const profitText = minProfit.trim();
      const slippageBps = Math.round(Number(slippage) * 100);
      const deadline = Number(deadlineSeconds);
      if (!amountText || !Number.isFinite(Number(amountText)) || Number(amountText) <= 0) throw new Error("Enter a loan amount greater than zero.");
      if (!profitText || !Number.isFinite(Number(profitText)) || Number(profitText) <= 0) throw new Error("Enter a positive minimum profit floor.");
      if (!Number.isFinite(slippageBps) || slippageBps < 0 || slippageBps >= Number(BPS)) throw new Error("Slippage must be between 0% and 99.99%.");
      if (!Number.isInteger(deadline) || deadline < 15 || deadline > 600) throw new Error("Deadline must be between 15 and 600 seconds.");

      const [inputDecimals, inputSymbol, outputDecimals, outputSymbol, atBlock] = await Promise.all([
        new ethers.Contract(validTokenIn, TOKEN_ABI, browserProvider).decimals(),
        new ethers.Contract(validTokenIn, TOKEN_ABI, browserProvider).symbol().catch(() => "TOKEN_IN"),
        new ethers.Contract(validTokenOut, TOKEN_ABI, browserProvider).decimals(),
        new ethers.Contract(validTokenOut, TOKEN_ABI, browserProvider).symbol().catch(() => "TOKEN_OUT"),
        browserProvider.getBlockNumber(),
      ]);
      const inputDecimalsNumber = Number(inputDecimals);
      const outputDecimalsNumber = Number(outputDecimals);
      const amountIn = ethers.parseUnits(amountText, inputDecimalsNumber);
      const requiredProfit = ethers.parseUnits(profitText, inputDecimalsNumber);
      if (amountIn <= 0n || requiredProfit <= 0n) throw new Error("Loan and minimum-profit values must be at least one base unit.");

      const botContract = new ethers.Contract(validBot, BOT_ABI, browserProvider);
      const configuredPool = ethers.getAddress(await botContract.pool({ blockTag: atBlock }));
      const [currentPremiumBps, inputBalance] = await Promise.all([
        new ethers.Contract(configuredPool, POOL_ABI, browserProvider).FLASHLOAN_PREMIUM_TOTAL({ blockTag: atBlock }),
        new ethers.Contract(validTokenIn, TOKEN_ABI, browserProvider).balanceOf(account, { blockTag: atBlock }).catch(() => 0n),
      ]);
      const premiumAmount = (amountIn * BigInt(currentPremiumBps) + AAVE_HALF_FACTOR) / BPS;

      const quoteA = await quoteVenue({
        mode: modeA,
        path: routeA,
        feeText: feesA,
        quoter: quoterA,
        router: routerA,
        tokenInAddress: validTokenIn,
        tokenOutAddress: validTokenOut,
        amountIn,
        atBlock,
        label: "Exchange A",
      });
      const resultB = await quoteVenue({
        mode: modeB,
        path: routeB,
        feeText: feesB,
        quoter: quoterB,
        router: routerB,
        tokenInAddress: validTokenOut,
        tokenOutAddress: validTokenIn,
        amountIn: quoteA.amountOut,
        atBlock,
        label: "Exchange B",
      });

      const rawProfit = resultB.amountOut - amountIn - premiumAmount;
      const minOutA = (quoteA.amountOut * (BPS - BigInt(slippageBps))) / BPS;
      const minOutB = (resultB.amountOut * (BPS - BigInt(slippageBps))) / BPS;
      if (minOutA === 0n || minOutB === 0n) throw new Error("Slippage floor rounded to zero. Increase the trade size or lower precision.");

      const quoted = {
        blockNumber: atBlock,
        createdAt: Date.now(),
        expiresAt: Math.floor(Date.now() / 1000) + deadline,
        tokenIn: validTokenIn,
        tokenOut: validTokenOut,
        tokenInSymbol: inputSymbol,
        tokenOutSymbol: outputSymbol,
        inputDecimals: inputDecimalsNumber,
        outputDecimals: outputDecimalsNumber,
        amountIn,
        amountOutA: quoteA.amountOut,
        amountOutB: resultB.amountOut,
        premiumAmount,
        premiumBps: Number(currentPremiumBps),
        rawProfit,
        minimumProfit: requiredProfit,
        minOutA,
        minOutB,
        deadline,
        dexA: validDexA,
        dexB: validDexB,
        bot: validBot,
        dataA: quoteA.data,
        dataB: resultB.data,
        inputBalance,
        quoteA,
        quoteB: resultB,
        routeA: quoteA.route,
        routeB: resultB.route,
      };
      setQuote(quoted);
      setTokenInInfo({ decimals: inputDecimalsNumber, symbol: inputSymbol });
      setTokenOutInfo({ decimals: outputDecimalsNumber, symbol: outputSymbol });
      setPoolAddress(configuredPool);
      setPremiumBps(Number(currentPremiumBps));
      setBlockNumber(atBlock);
      setStatusTone(rawProfit >= requiredProfit ? "success" : "warning");
      setStatusMessage(
        rawProfit >= requiredProfit
          ? "Quote clears your minimum profit before network gas. Simulate it against the bot before sending."
          : "Current quote is below the minimum-profit floor. Adjust the trade or routes; execution is disabled."
      );
      setSimulation(null);
    } catch (error) {
      setStatusTone("error");
      setStatusMessage(getErrorMessage(error));
      showToast(getErrorMessage(error), "error");
    } finally {
      setQuoteBusy(false);
    }
  };

  const makeArbParams = useCallback((activeQuote) => ({
    tokenIn: activeQuote.tokenIn,
    tokenOut: activeQuote.tokenOut,
    dexA: activeQuote.dexA,
    dexB: activeQuote.dexB,
    amount: activeQuote.amountIn,
    minOutA: activeQuote.minOutA,
    minOutB: activeQuote.minOutB,
    minProfit: activeQuote.minimumProfit,
    deadline: activeQuote.expiresAt,
    dexAData: activeQuote.dataA,
    dexBData: activeQuote.dataB,
  }), []);

  const simulateTrade = async () => {
    if (!quote || quoteExpired || !browserProvider || !injectedProvider) return;
    setSimulateBusy(true);
    setStatusMessage("");
    try {
      const signer = await browserProvider.getSigner();
      const bot = new ethers.Contract(quote.bot, BOT_ABI, signer);
      const params = makeArbParams(quote);
      await bot.executeArbitrage.staticCall(params);
      setSimulation({ ok: true, at: Date.now() });
      setStatusTone("success");
      setStatusMessage("Simulation passed. The route, keeper authorization, and repayment all succeed at the simulated state.");
      showToast("Simulation passed. Re-quote before execution if the market moves.", "success");
    } catch (error) {
      setSimulation({ ok: false, at: Date.now(), error: getErrorMessage(error) });
      setStatusTone("error");
      setStatusMessage(getErrorMessage(error));
      showToast(getErrorMessage(error), "error");
    } finally {
      setSimulateBusy(false);
    }
  };

  const executeTrade = async () => {
    if (!quote || quoteExpired || !simulation?.ok || !confirmLive || !browserProvider) return;
    setExecuteBusy(true);
    setStatusMessage("");
    try {
      const signer = await browserProvider.getSigner();
      const bot = new ethers.Contract(quote.bot, BOT_ABI, signer);
      const params = makeArbParams(quote);
      const transaction = await bot.executeArbitrage(params);
      setLastTx({ hash: transaction.hash, state: "pending" });
      setStatusTone("info");
      setStatusMessage("Transaction submitted. Waiting for an on-chain receipt…");
      const receipt = await transaction.wait();
      if (receipt?.status !== 1) throw new Error("The transaction reverted on-chain.");
      setLastTx({ hash: transaction.hash, state: "success", blockNumber: receipt.blockNumber });
      setSimulation(null);
      setQuote(null);
      setConfirmLive(false);
      setStatusTone("success");
      setStatusMessage(`Arbitrage confirmed in block ${receipt.blockNumber}.`);
      showToast("Arbitrage transaction confirmed.", "success");
      await refreshWalletAndPool();
    } catch (error) {
      setLastTx((previous) => previous?.state === "pending" ? { ...previous, state: "error" } : previous);
      setStatusTone("error");
      setStatusMessage(getErrorMessage(error));
      showToast(getErrorMessage(error), "error");
    } finally {
      setExecuteBusy(false);
    }
  };

  const profitPositive = quote && quote.rawProfit >= 0n;
  const quoteExpired = Boolean(quote && nowSeconds >= quote.expiresAt);
  const tradeClearsFloor = quote && quote.rawProfit >= quote.minimumProfit;
  const canExecute = Boolean(
    quote && !quoteExpired && tradeClearsFloor && simulation?.ok && confirmLive && account && !executeBusy && !quoteBusy
  );
  const explorerBase = chain.explorer;
  const formattedPremium = premiumBps === null ? "—" : `${(premiumBps / 100).toFixed(2)}%`;
  const formattedExpectedProfit = quote
    ? `${profitPositive ? "+" : "−"}${formatToken(profitPositive ? quote.rawProfit : -quote.rawProfit, quote.inputDecimals)} ${quote.tokenInSymbol}`
    : "—";
  return (
    <div className="app-shell">
      <div className="ambient ambient--one" />
      <div className="ambient ambient--two" />
      <aside className={`sidebar ${mobileMenuOpen ? "sidebar--open" : ""}`}>
        <div className="brand-lockup">
          <div className="brand-mark"><span className="brand-glyph">S</span><span className="brand-spark">✳</span></div>
          <div className="brand-wordmark">SCAN<span>FLASH</span><small>ARBITRAGE TERMINAL</small></div>
          <button className="icon-button sidebar-close" onClick={() => setMobileMenuOpen(false)} aria-label="Close menu"><X size={18} /></button>
        </div>

        <div className="workspace-label">WORKSPACE</div>
        <nav className="side-nav" aria-label="Main navigation">
          <a className="nav-item" href="#agent" onClick={() => setMobileMenuOpen(false)}><Activity size={17}/><span>DPI Agent</span></a>
          <a className="nav-item nav-item--active" href="#workbench" onClick={() => setMobileMenuOpen(false)}>
            <Layers3 size={17} /><span>Workbench</span><span className="nav-active-mark" />
          </a>
          <a className="nav-item" href="#execution" onClick={() => setMobileMenuOpen(false)}>
            <Activity size={17} /><span>Execution</span><span className="nav-soon">LIVE</span>
          </a>
          <a className="nav-item" href="#route-settings" onClick={() => { setSettingsOpen(true); setMobileMenuOpen(false); }}>
            <ArrowLeftRight size={17} /><span>Routes</span>
          </a>
        </nav>

        <div className="workspace-label workspace-label--spaced">SYSTEM</div>
        <nav className="side-nav" aria-label="System navigation">
          <a className="nav-item" href="#safety"><ShieldCheck size={17} /><span>Safety & limits</span></a>
          <a className="nav-item" href="https://github.com/Phaviwylera/scanflash" target="_blank" rel="noreferrer">
            <BookOpen size={17} /><span>Documentation</span><ExternalLink size={12} className="nav-external" />
          </a>
        </nav>

        <div className="sidebar-bottom">
          <div className="sidebar-build"><span className="build-dot" />CONSOLE <b>v1.0</b></div>
          <div className="sidebar-note"><LockKeyhole size={14} /><span>Non-custodial<br />Wallet-signed execution</span></div>
        </div>
      </aside>

      {mobileMenuOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileMenuOpen(false)} />}

      <div className="main-area">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button menu-toggle" onClick={() => setMobileMenuOpen(true)} aria-label="Open menu"><Menu size={20} /></button>
            <div className="breadcrumb"><span>Console</span><span className="crumb-sep">/</span><strong>Workbench</strong></div>
          </div>
          <div className="topbar-right">
            <div className="network-control">
              <Globe2 size={15} />
              <select
                value={supportedChain ? chain.id : "unsupported"}
                onChange={(event) => switchChain(Number(event.target.value))}
                disabled={isSwitchingChain}
                aria-label="Select network"
              >
                {!supportedChain && <option value="unsupported">Unsupported network</option>}
                <option value="1">Ethereum</option>
                <option value="137">Polygon</option>
              </select>
              <ChevronDown size={13} className="select-chevron" />
            </div>
            {account ? (
              <button className="wallet-connected" onClick={() => showToast(`Connected: ${account}`, "info")}>
                <span className="wallet-avatar"><Wallet size={14} /></span>
                <span className="wallet-connected__address">{shortAddress(account)}</span>
                <span className="wallet-connected__dot" />
              </button>
            ) : (
              <button className="connect-button" onClick={connectWallet} disabled={isConnecting}>
                {isConnecting ? <LoaderCircle className="spin" size={15} /> : <Wallet size={15} />}
                <span>{isConnecting ? "Connecting MetaMask…" : "Connect MetaMask"}</span>
              </button>
            )}
          </div>
        </header>

        <main id="workbench" className="content-wrap">
          <section className="welcome-row">
            <div>
              <div className="eyebrow"><span className="eyebrow-line" />ON-CHAIN EXECUTION LAYER</div>
              <h1>Arbitrage <em>workbench</em></h1>
              <p className="welcome-copy">Quote both legs. Stress-test the route. Execute only when the spread survives.</p>
            </div>
            <div className="welcome-meta">
              <StatusPill tone={account ? "success" : "neutral"} dot>{account ? "WALLET READY" : "WALLET OFFLINE"}</StatusPill>
              <div className="block-meta"><span>BLOCK HEIGHT</span><b>{blockNumber ? `#${blockNumber.toLocaleString()}` : "—"}</b><button className="refresh-inline" onClick={refreshWalletAndPool} aria-label="Refresh on-chain data"><RefreshCw size={12} /></button></div>
            </div>
          </section>

          <section className="metrics-grid" aria-label="Execution metrics">
            <MetricCard icon={Globe2} label="ACTIVE NETWORK" value={supportedChain ? chain.name : "Unsupported"} foot={`${chain.shortName} · Chain ID ${chain.id}`} />
            <MetricCard icon={Zap} label="AAVE FLASH FEE" value={formattedPremium} foot={poolAddress ? `Pool ${shortAddress(poolAddress)}` : "Connect / configure bot"} accent />
            <MetricCard icon={Wallet} label="WALLET GAS BALANCE" value={walletBalance === null ? "—" : `${Number(ethers.formatEther(walletBalance)).toFixed(4)} ${chain.currency}`} foot={account ? shortAddress(account) : "Wallet not connected"} />
            <MetricCard icon={Activity} label="QUOTE PROFIT · PRE-GAS" value={quote ? formattedExpectedProfit : "—"} foot={quote ? `Block ${quote.blockNumber.toLocaleString()} · excludes gas` : "Run a route quote to populate"} accent={Boolean(tradeClearsFloor)} />
          </section>

          <AgentDashboard walletProvider={browserProvider} walletAccount={account} />

          <div className="workbench-grid">
            <section className="panel trade-panel">
              <div className="panel-heading">
                <div className="panel-heading__title">
                  <div className="panel-icon panel-icon--lime"><ArrowLeftRight size={17} /></div>
                  <div><h2>Build a route</h2><p>Atomic buy → sell loop, one flash-loan transaction</p></div>
                </div>
                <StatusPill tone="neutral"><span className="small-live-dot" />SINGLE TX</StatusPill>
              </div>

              <div className="trade-pair-box">
                <div className="pair-label"><span>FLASH-LOAN ASSET</span><span>01 / 02</span></div>
                <div className="pair-row">
                  <div className="pair-token"><TokenAvatar symbol={tokenInInfo.symbol} kind="usdc" /><div><strong>{tokenInInfo.symbol}</strong><small>Borrow · spend · receive profit</small></div></div>
                  <div className="amount-field"><label htmlFor="loan-amount">LOAN SIZE</label><div className="amount-control"><input id="loan-amount" value={amount} onChange={(event) => { setAmount(event.target.value); clearQuote(); }} inputMode="decimal" placeholder="0.00"/><span>{tokenInInfo.symbol}</span></div></div>
                </div>
                <div className="token-address-line"><span>Contract address</span><input value={tokenIn} onChange={(event) => { setTokenIn(event.target.value); setTokenInInfo({ decimals: null, symbol: "TOKEN" }); setRouteA(`${event.target.value}, ${tokenOut}`); setRouteB(`${tokenOut}, ${event.target.value}`); clearQuote(); }} spellCheck="false" /></div>
                <div className="pair-divider"><span className="divider-icon"><ArrowDown size={13} /></span></div>
                <div className="pair-label pair-label--second"><span>INTERMEDIATE ASSET</span><span>02 / 02</span></div>
                <div className="pair-row">
                  <div className="pair-token"><TokenAvatar symbol={tokenOutInfo.symbol} kind="eth" /><div><strong>{tokenOutInfo.symbol}</strong><small>Buy on A · sell on B</small></div></div>
                  <div className="amount-field"><label htmlFor="min-profit">MINIMUM PROFIT</label><div className="amount-control"><input id="min-profit" value={minProfit} onChange={(event) => { setMinProfit(event.target.value); clearQuote(); }} inputMode="decimal" placeholder="0.00"/><span>{tokenInInfo.symbol}</span></div></div>
                </div>
                <div className="token-address-line"><span>Contract address</span><input value={tokenOut} onChange={(event) => { setTokenOut(event.target.value); setTokenOutInfo({ decimals: null, symbol: "TOKEN" }); setRouteA(`${tokenIn}, ${event.target.value}`); setRouteB(`${event.target.value}, ${tokenIn}`); clearQuote(); }} spellCheck="false" /></div>
              </div>

              <div id="route-settings" className={`settings-card ${settingsOpen ? "settings-card--open" : ""}`}>
                <button className="settings-toggle" onClick={() => setSettingsOpen((open) => !open)} aria-expanded={settingsOpen}>
                  <span className="settings-toggle__icon"><Command size={15} /></span>
                  <span><strong>Bot & route configuration</strong><small>Local settings · never shared with a server</small></span>
                  <span className="settings-saved">{saved && <><Check size={12} /> SAVED</>}</span>
                  <ChevronDown size={16} className={`settings-chevron ${settingsOpen ? "settings-chevron--open" : ""}`} />
                </button>
                {settingsOpen && <div className="settings-body">
                  <label className="field-label">DEPLOYED ARBITRAGE BOT <span>Required</span></label>
                  <input className="text-input mono-input" value={botAddress} onChange={(event) => { setBotAddress(event.target.value); clearQuote(); }} placeholder="0x… bot contract" spellCheck="false" />
                  <div className="adapter-grid">
                    <div><label className="field-label">EXCHANGE A ADAPTER <span>Buy side</span></label><input className="text-input mono-input" value={dexA} onChange={(event) => { setDexA(event.target.value); clearQuote(); }} placeholder="0x… adapter" spellCheck="false" /></div>
                    <div><label className="field-label">EXCHANGE B ADAPTER <span>Sell side</span></label><input className="text-input mono-input" value={dexB} onChange={(event) => { setDexB(event.target.value); clearQuote(); }} placeholder="0x… adapter" spellCheck="false" /></div>
                  </div>
                  <div className="route-leg-grid">
                    <div className="route-leg">
                      <div className="route-leg__heading"><span className="route-leg__index">A</span><div><strong>Buy leg</strong><small>Cheaper venue</small></div></div>
                      <div className="select-field"><label>QUOTE MODE</label><div><select value={modeA} onChange={(event) => { setModeA(event.target.value); clearQuote(); }}><option value="v3">Uniswap V3 style</option><option value="v2">Uniswap V2 style</option></select><ChevronDown size={13} /></div></div>
                      {modeA === "v3" ? <><label className="field-label">V3 FEE TIERS <span>One per hop</span></label><input className="text-input" value={feesA} onChange={(event) => { setFeesA(event.target.value); clearQuote(); }} placeholder="500" /><label className="field-label route-detail-label">QUOTER V2</label><input className="text-input mono-input" value={quoterA} onChange={(event) => { setQuoterA(event.target.value); clearQuote(); }} spellCheck="false" /></> : <><label className="field-label">V2 ROUTER</label><input className="text-input mono-input" value={routerA} onChange={(event) => { setRouterA(event.target.value); clearQuote(); }} spellCheck="false" /></>}
                      <label className="field-label route-detail-label">TOKEN PATH <span>Comma-separated</span></label><input className="text-input mono-input" value={routeA} onChange={(event) => { setRouteA(event.target.value); clearQuote(); }} spellCheck="false" />
                    </div>
                    <div className="route-leg">
                      <div className="route-leg__heading"><span className="route-leg__index route-leg__index--blue">B</span><div><strong>Sell leg</strong><small>Pricier venue</small></div></div>
                      <div className="select-field"><label>QUOTE MODE</label><div><select value={modeB} onChange={(event) => { setModeB(event.target.value); clearQuote(); }}><option value="v3">Uniswap V3 style</option><option value="v2">Uniswap V2 style</option></select><ChevronDown size={13} /></div></div>
                      {modeB === "v3" ? <><label className="field-label">V3 FEE TIERS <span>One per hop</span></label><input className="text-input" value={feesB} onChange={(event) => { setFeesB(event.target.value); clearQuote(); }} placeholder="500" /><label className="field-label route-detail-label">QUOTER V2</label><input className="text-input mono-input" value={quoterB} onChange={(event) => { setQuoterB(event.target.value); clearQuote(); }} spellCheck="false" /></> : <><label className="field-label">V2 ROUTER</label><input className="text-input mono-input" value={routerB} onChange={(event) => { setRouterB(event.target.value); clearQuote(); }} spellCheck="false" /></>}
                      <label className="field-label route-detail-label">TOKEN PATH <span>Comma-separated</span></label><input className="text-input mono-input" value={routeB} onChange={(event) => { setRouteB(event.target.value); clearQuote(); }} spellCheck="false" />
                    </div>
                  </div>
                  <div className="execution-options">
                    <div><label className="field-label">SLIPPAGE BUFFER</label><div className="inline-suffix"><input className="text-input" value={slippage} onChange={(event) => { setSlippage(event.target.value); clearQuote(); }} inputMode="decimal" /><span>%</span></div></div>
                    <div><label className="field-label">QUOTE DEADLINE</label><div className="inline-suffix"><input className="text-input" value={deadlineSeconds} onChange={(event) => { setDeadlineSeconds(event.target.value); clearQuote(); }} inputMode="numeric"/><span>SEC</span></div></div>
                    <button className="save-config-button" onClick={saveConfiguration}><Check size={14} /> Save settings</button>
                  </div>
                  <p className="settings-caption"><Info size={13} /> Contract addresses and trade parameters stay in your browser. The app does not request or store private keys.</p>
                </div>}
              </div>

              <div className="quote-actions">
                <button className="quote-button" onClick={refreshQuote} disabled={quoteBusy || !account || !supportedChain}>
                  {quoteBusy ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={15} />}
                  {quoteBusy ? "Reading live pools…" : "Refresh live quote"}
                  {!quoteBusy && <ArrowRight size={15} className="quote-button__arrow" />}
                </button>
                <span className="quote-action-note"><ShieldCheck size={13} /> Quote is read-only. No transaction sent.</span>
              </div>
            </section>

            <aside className="right-column">
              <section className="panel opportunity-panel">
                <div className="panel-heading panel-heading--compact">
                  <div className="panel-heading__title"><div className="panel-icon panel-icon--blue"><Activity size={16} /></div><div><h2>Opportunity check</h2><p>Live state · atomic route</p></div></div>
                  {quote && <StatusPill tone={quoteExpired ? "warning" : tradeClearsFloor ? "success" : "warning"} dot>{quoteExpired ? "QUOTE EXPIRED" : tradeClearsFloor ? "PASS" : "BELOW FLOOR"}</StatusPill>}
                </div>

                {!quote ? <div className="empty-quote">
                  <div className="empty-quote__graphic"><div className="empty-orbit empty-orbit--one"/><div className="empty-orbit empty-orbit--two"/><div className="empty-core"><ArrowLeftRight size={22}/></div><span className="orbit-node orbit-node--a">A</span><span className="orbit-node orbit-node--b">B</span></div>
                  <strong>Route intelligence at a glance</strong>
                  <p>Read both venues at one block to compare output, pool fee, and your profit floor.</p>
                  {!account && <div className="empty-quote__tip"><Wallet size={14}/> Connect a wallet to fetch live quotes</div>}
                </div> : <>
                  <div className="route-flow">
                    <div className="flow-row"><span className="flow-node flow-node--a">A</span><div><strong>Buy {quote.tokenOutSymbol}</strong><small>{quote.quoteA.route.length} token{quote.quoteA.route.length === 1 ? "" : "s"} · {modeA.toUpperCase()}</small></div><div className="flow-amount"><strong>{formatToken(quote.amountOutA, quote.outputDecimals)}</strong><small>{quote.tokenOutSymbol}</small></div><ArrowDownRight size={16} className="flow-arrow"/></div>
                    <div className="flow-divider"/>
                    <div className="flow-row"><span className="flow-node flow-node--b">B</span><div><strong>Sell for {quote.tokenInSymbol}</strong><small>{quote.quoteB.route.length} token{quote.quoteB.route.length === 1 ? "" : "s"} · {modeB.toUpperCase()}</small></div><div className="flow-amount"><strong>{formatToken(quote.amountOutB, quote.inputDecimals)}</strong><small>{quote.tokenInSymbol}</small></div><ArrowUpRight size={16} className="flow-arrow flow-arrow--up"/></div>
                  </div>
                  <div className="profit-summary">
                    <div className="profit-summary__top"><span>EST. PROFIT · BEFORE GAS</span><CircleHelp size={14} /></div>
                    <strong className={profitPositive ? "profit-positive" : "profit-negative"}>{formattedExpectedProfit}</strong>
                    <div className="profit-summary__usd">{profitPositive ? "After Aave premium · excludes gas and token price conversion" : "Negative after Aave premium"}</div>
                  </div>
                  <div className="breakdown-list">
                    <div><span>Flash-loan principal</span><b>{formatToken(quote.amountIn, quote.inputDecimals)} <small>{quote.tokenInSymbol}</small></b></div>
                    <div><span>Aave premium <i>{(quote.premiumBps / 100).toFixed(2)}%</i></span><b className="breakdown-negative">−{formatToken(quote.premiumAmount, quote.inputDecimals)} <small>{quote.tokenInSymbol}</small></b></div>
                    <div><span>Minimum profit floor</span><b>{formatToken(quote.minimumProfit, quote.inputDecimals)} <small>{quote.tokenInSymbol}</small></b></div>
                    <div className="breakdown-total"><span>Quote block</span><b>#{quote.blockNumber.toLocaleString()}</b></div>
                  </div>
                </>}
              </section>

              {quote && <section className="panel simulation-panel" id="execution">
                <div className="panel-heading panel-heading--compact">
                  <div className="panel-heading__title"><div className="panel-icon panel-icon--violet"><Sparkles size={16} /></div><div><h2>Execution gate</h2><p>Simulate before signing</p></div></div>
                </div>
                <div className="gate-steps">
                  <div className={`gate-step ${tradeClearsFloor ? "gate-step--done" : "gate-step--blocked"}`}><span className="gate-check">{tradeClearsFloor ? <Check size={12}/> : <X size={12}/>}</span><div><strong>Profit floor</strong><small>{tradeClearsFloor ? "Quote clears your threshold" : "Quote below required profit"}</small></div></div>
                  <div className={`gate-step ${simulation?.ok ? "gate-step--done" : simulation?.ok === false ? "gate-step--blocked" : ""}`}><span className="gate-check">{simulation?.ok ? <Check size={12}/> : simulation?.ok === false ? <X size={12}/> : "2"}</span><div><strong>Contract simulation</strong><small>{simulation?.ok ? "Route and keeper check passed" : simulation?.ok === false ? "Simulation needs attention" : "Call the bot without submitting"}</small></div></div>
                  <div className={`gate-step ${confirmLive ? "gate-step--active" : ""}`}><span className="gate-check">3</span><div><strong>Wallet confirmation</strong><small>Review the transaction in your wallet</small></div></div>
                </div>
                <button className="simulate-button" onClick={simulateTrade} disabled={!tradeClearsFloor || simulateBusy || quoteBusy || !account || quoteExpired}>
                  {simulateBusy ? <LoaderCircle size={15} className="spin"/> : <BadgeCheck size={15}/>} {simulateBusy ? "Simulating route…" : simulation?.ok ? "Re-simulate route" : "Simulate on bot"}
                </button>
                {simulation?.ok && tradeClearsFloor && !quoteExpired && <label className="confirm-live"><input type="checkbox" checked={confirmLive} onChange={(event) => setConfirmLive(event.target.checked)} /><span className="custom-check"><Check size={11}/></span><span>I understand this sends a <b>real transaction</b> and gas is not included in the displayed profit.</span></label>}
                <button className="execute-button" onClick={executeTrade} disabled={!canExecute}>
                  {executeBusy ? <LoaderCircle size={16} className="spin"/> : <Zap size={16} fill="currentColor"/>}
                  {executeBusy ? "Waiting for confirmation…" : "Execute flash arbitrage"}
                  {!executeBusy && <ArrowRight size={15}/>}
                </button>
                {!simulation?.ok && <div className="execution-hint"><LockKeyhole size={12}/>{quoteExpired ? "Quote expired. Refresh it and simulate again before signing." : !tradeClearsFloor ? "A profitable quote is required before simulation." : "Execution unlocks after a successful simulation."}</div>}
              </section>}

              {statusMessage && <div className={`status-banner status-banner--${statusTone}`} role="status"><span className="status-banner__icon">{statusTone === "success" ? <Check size={15}/> : statusTone === "error" ? <X size={15}/> : <Info size={15}/>}</span><span>{statusMessage}</span></div>}

              {lastTx && <section className={`last-tx last-tx--${lastTx.state}`}><div className="last-tx__icon">{lastTx.state === "pending" ? <LoaderCircle className="spin" size={15}/> : lastTx.state === "success" ? <Check size={15}/> : <X size={15}/>}</div><div><strong>{lastTx.state === "pending" ? "Transaction pending" : lastTx.state === "success" ? `Confirmed in block ${lastTx.blockNumber}` : "Transaction not confirmed"}</strong><a href={`${explorerBase}/tx/${lastTx.hash}`} target="_blank" rel="noreferrer">{shortAddress(lastTx.hash)} <ExternalLink size={11}/></a></div></section>}

              <section className="safety-card" id="safety"><div className="safety-card__icon"><ShieldCheck size={17}/></div><div><strong>Atomic by design</strong><p>If either swap misses its floor or the minimum profit check fails, Aave and both swaps revert together. Gas for failed transactions is still spent.</p><a href="https://github.com/Phaviwylera/scanflash#risks--honest-warnings" target="_blank" rel="noreferrer">Review safety notes <ArrowRight size={12}/></a></div></section>
            </aside>
          </div>

          <footer className="page-footer"><div><span className="footer-brand"><span className="footer-mark">S</span>SCANFLASH</span><span className="footer-separator"/>ON-CHAIN, NON-CUSTODIAL EXECUTION</div><div><span><i className="footer-live"/>RPC {account ? "CONNECTED" : "IDLE"}</span><span>·</span><span>{chain.name} MAINNET</span><span>·</span><a href="https://github.com/Phaviwylera/scanflash" target="_blank" rel="noreferrer">SOURCE <ExternalLink size={11}/></a></div></footer>
        </main>
      </div>

      {toast && <div className={`toast toast--${toast.tone}`} role="status"><span className="toast-icon">{toast.tone === "error" ? <X size={15}/> : toast.tone === "info" ? <Info size={15}/> : <Check size={15}/>}</span><span>{toast.message}</span><button onClick={() => setToast(null)} aria-label="Dismiss"><X size={14}/></button></div>}
    </div>
  );
}

export default App;
