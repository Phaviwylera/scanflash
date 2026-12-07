import DeployContracts from "./DeployContracts.jsx";
import { useEffect, useState } from "react";
import { Activity, ShieldCheck, Zap, Download, RefreshCw } from "lucide-react";
import "./agent.css";

const number = (value, digits = 2) => value == null ? "—" : Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });

export default function AgentDashboard({ walletProvider, walletAccount }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [clock, setClock] = useState(Date.now());
  const [prepared, setPrepared] = useState(null);
  const [walletMessage, setWalletMessage] = useState("");
  const [walletBusy, setWalletBusy] = useState(false);
  const review = async id => {
    try {
      const response = await fetch(`/api/agent?attempt=${id}`, { cache: "no-store" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      setPrepared(result); setWalletMessage("");
    } catch (e) { setWalletMessage(e.message); }
  };
  const sendPrepared = async () => {
    if (!prepared || !walletProvider || walletBusy) return;
    setWalletBusy(true);
    try {
      if (Date.now()/1000 >= prepared.expires_at) throw new Error("Intent expired. Refresh and review a new one.");
      if (walletAccount?.toLowerCase() !== prepared.operator.toLowerCase()) throw new Error("Connect the configured operator account in MetaMask.");
      const network = await walletProvider.getNetwork();
      if (Number(network.chainId) !== prepared.transaction.chainId) throw new Error("Wallet network does not match the intent.");
      const nonce = await walletProvider.getTransactionCount(walletAccount, "pending");
      if (nonce !== prepared.transaction.nonce) throw new Error("Wallet nonce changed. Review a new intent.");
      const { gas, ...fields } = prepared.transaction;
      const tx = { ...fields, gasLimit: BigInt(gas), maxFeePerGas: BigInt(fields.maxFeePerGas), maxPriorityFeePerGas: BigInt(fields.maxPriorityFeePerGas) };
      await walletProvider.call({ ...tx, from: walletAccount });
      const signer = await walletProvider.getSigner();
      const sent = await signer.sendTransaction(tx);
      setWalletMessage(`Submitted ${sent.hash}. Reporting for reconciliation…`);
      const report = await fetch(`/api/agent?attempt=${prepared.attempt_id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tx_hash: sent.hash }) });
      if (!report.ok) throw new Error(`Transaction sent: ${sent.hash}. Automatic reporting failed; retain this hash for reconciliation.`);
      setWalletMessage(`Submitted ${sent.hash}. The agent is tracking its receipt.`);
      setPrepared(null);
    } catch (e) { setWalletMessage(e.shortMessage || e.message); }
    finally { setWalletBusy(false); }
  };
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let timer;
    async function update() {
      try {
        const response = await fetch("/api/agent", { cache: "no-store", signal: controller.signal });
        if (!response.headers.get("content-type")?.includes("application/json")) throw new Error("Agent API is not configured on this deployment");
        const body = await response.json();
        if (!response.ok) throw new Error(body.error || "Agent unavailable");
        if (active) { setData({ ...body, receivedAt: Date.now() }); setError(""); }
      } catch (e) {
        if (active) setError(e.message);
      } finally {
        if (active) timer = setTimeout(update, 5000);
      }
    }
    update();
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, [refresh]);
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const latest = data?.selected ?? data?.latest;
  const decision = data?.effective_decision ?? latest?.decision;
  const age = latest ? Math.max(0, clock / 1000 - latest.timestamp) : null;
  const stale = Boolean(error || data?.stale || (age != null && age > (data?.config.max_age_seconds ?? 30)));
  const state = error ? "DISCONNECTED" : data?.health.status ?? "CONNECTING";
  const verdict = ["PAUSED", "HALTED"].includes(state) ? state : stale ? "NO_GO" : decision?.status ?? "WAITING";
  const canShowGo = verdict === "GO";
  const download = () => {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = `scanflash-dpi-${latest?.block ?? "snapshot"}.json`; link.click();
    URL.revokeObjectURL(url);
  };
  return <section className="agent-console" id="agent" aria-label="DPI agent operational dashboard">
    <div className="agent-heading">
      <div><div className="eyebrow">ETHEREUM MAINNET · RISK-ADJUSTED DECISION LAYER</div><h2>DPI <em>agent</em></h2></div>
      <div className="agent-actions"><span className="status-pill">{data?.execution_enabled ? "RESTRICTED LIVE" : "SHADOW AGENT"}</span><button onClick={() => setRefresh(v => v + 1)} aria-label="Refresh agent"><RefreshCw size={14}/></button><button onClick={download} disabled={!data} aria-label="Download decision audit"><Download size={14}/></button></div>
    </div>
    <div className="agent-cards">
      <article className="agent-card"><div className="agent-label"><ShieldCheck size={14}/> TRADE DECISION</div>
        <div className={`agent-verdict ${canShowGo ? "agent-go" : ""}`}>{verdict.replaceAll("_", " ")}</div>
        <div className="agent-score">{number(decision?.dpi, 4)} <small>DPI · threshold &gt; 1</small></div>
        <p>{stale ? "Fresh, verified observations are required." : decision?.reason ?? "Waiting for an agent observation."}</p>
        <dl><div><dt>Estimated net</dt><dd>{number(decision?.net_profit)} USDC</dd></div><div><dt>Profit / loan</dt><dd>{number(decision?.profit_percent, 3)}%</dd></div><div><dt>Target</dt><dd>{number(data?.config.minimum_profit)} USDC</dd></div></dl>
      </article>
      <article className="agent-card"><div className="agent-label"><Zap size={14}/> RISK & COST FORECAST</div>
        <div className="agent-score">{number(decision?.risk_reserve)} <small>USDC adverse-loss reserve</small></div>
        <div className="agent-progress" role="progressbar" aria-label="Risk observation collection" aria-valuemin={0} aria-valuemax={data?.config.minimum_observations ?? 30} aria-valuenow={Math.min(decision?.samples ?? 0, data?.config.minimum_observations ?? 30)}><i style={{ width: `${Math.min(100, (decision?.samples ?? 0) / (data?.config.minimum_observations ?? 30) * 100)}%` }}/></div>
        <p>{decision?.samples ?? 0} / {data?.config.minimum_observations ?? 30} minimum observations · POC calibration</p>
        <dl><div><dt>Network fee forecast</dt><dd>{number(latest?.gas_gwei, 3)} Gwei</dd></div><div><dt>Total transaction cost</dt><dd>{number(latest?.cost)} USDC</dd></div><div><dt>Lender premium</dt><dd>{number(latest?.premium)} USDC</dd></div></dl>
      </article>
      <article className="agent-card"><div className="agent-label"><Activity size={14}/> SYSTEM & RECOVERY</div>
        <div className="agent-verdict">{state.replaceAll("_", " ")}</div>
        <p role="status">{error || data?.health.error || (data?.execution_enabled ? "Restricted signer enabled; lifecycle reconciliation active." : "Automatic scanning and simulation; server signing disabled.")}</p>
        <dl><div><dt>Observed block</dt><dd>{number(latest?.block, 0)}</dd></div><div><dt>Quote age</dt><dd>{age == null ? "—" : `${Math.floor(age)}s`}</dd></div><div><dt>Executor check</dt><dd>{latest?.simulation_status?.replaceAll("_", " ") ?? "NOT VERIFIED"}</dd></div></dl>
        <p>Recovery candidates: {(data?.recovery_candidates ?? []).flat().map(s => `${number(s.loan)} USDC: ${s.decision.status.replaceAll("_", " ")}`).join(" · ") || "Waiting for size-specific history"}</p>
      </article>
    </div>
    <div className="agent-extension">
      <div className="agent-heading"><h3>Strategy scanner</h3><span className="status-pill">MODEL HEALTH · {data?.model_health?.status?.replaceAll("_", " ") ?? "INSUFFICIENT DATA"}</span></div>
      <p>Quote-tail coverage is diagnostic. Execution-profit calibration is tracked separately.</p>
      <p>Coverage: {data?.model_health?.breaches ?? 0} breaches / {data?.model_health?.samples ?? 0} observations · Binomial p-value: {number(data?.model_health?.p_value, 6)} · No automatic promotion to funded trading.</p>
      <div className="agent-table-wrap"><table><thead><tr><th>Route / size</th><th>Decision</th><th>DPI</th><th>Net estimate</th><th>Model / samples</th><th>Executor</th></tr></thead><tbody>
        {(data?.strategies ?? []).map(route => <tr key={route.strategy}><td>{route.route_id}<small>{number(route.loan)} {route.symbol}</small></td><td>{(route.stale ? "STALE" : route.decision?.status ?? "ERROR").replaceAll("_", " ")}</td><td>{number(route.decision?.dpi, 3)}</td><td>{number(route.decision?.net_profit)} {route.symbol}</td><td>{route.model_health?.status?.replaceAll("_", " ") ?? "WAITING"}<small>{route.decision?.samples ?? 0} risk · {route.model_health?.samples ?? 0} coverage</small></td><td>{route.execution?.status?.replaceAll("_", " ") ?? "WAITING FOR SIGNAL"}</td></tr>)}
      </tbody></table></div>
      {!data?.strategies?.length && <p>Waiting for configured strategies.</p>}
      <h3>Execution mandate</h3>
      <p>Treasury: {data?.governance?.treasury ?? "Not configured"}</p>
      <p>Notional ceiling: $50,000 · Leverage ceiling: 2.5× · Collateral buffer: 15% minimum · Daily drawdown stop: 5%.</p>
      <p>Gas ceiling: 15% of notional, further restricted by an absolute ETH budget and available balance. No absolute budget means no signing.</p>
      <p>Mandate version: {data?.governance?.config_version ?? "Waiting"}</p>
      {data?.governance?.halt_reason && <p role="alert">HALTED: {data.governance.halt_reason}. Automatic recovery cannot clear this stop.</p>}
      <p>{data?.governance?.funded_submission}</p>
      <DeployContracts provider={walletProvider} account={walletAccount}/>
      <h3>Execution lifecycle</h3>
      <p>Contracts: {data?.execution_readiness?.contracts_configured ? "configured" : "missing"} · Server signer: {data?.execution_readiness?.signer_configured ? "configured" : "missing"} · Spending limits: {data?.execution_readiness?.limits_configured ? "configured" : "missing"}</p>
      {(data?.attempts ?? []).slice(0,5).map(attempt => <div className="agent-attempt" key={attempt.id}><span>{attempt.status.replaceAll("_", " ")} · {attempt.strategy}</span>{attempt.reason && <small>{attempt.reason}</small>}{attempt.status === "SHADOW_READY" && <button onClick={() => review(attempt.id)}>Review MetaMask transaction</button>}</div>)}
      {!data?.attempts?.length && <p>No qualifying execution intents yet. Rejected routes do not trigger signatures.</p>}
      {prepared && <div className="agent-review" role="dialog" aria-label="Review prepared transaction"><h3>Review real transaction</h3><p>Operator: {prepared.operator}</p><p>Contract: {prepared.transaction.to}</p><p>Nonce: {prepared.transaction.nonce} · Gas limit: {prepared.transaction.gas}</p><p>Gas is paid by your wallet. A revert still costs gas. MetaMask requires your approval.</p><button disabled={walletBusy || !walletAccount} onClick={sendPrepared}>{walletBusy ? "Waiting for wallet…" : "Simulate and request MetaMask approval"}</button><button disabled={walletBusy} onClick={() => setPrepared(null)}>Cancel</button></div>}
      {walletMessage && <p role="status">{walletMessage}</p>}
    </div>
    <div className="agent-audit"><span>{latest ? `Block hash ${latest.hash}` : "No live metrics are fabricated when the backend is unavailable."}</span><span>Signing mode: {data?.execution_mode ?? "unavailable"}. Manual wallet workbench remains separate.</span></div>
  </section>;
}
