import { useEffect, useState } from "react";
import { Activity, ShieldCheck, Zap, Download, RefreshCw } from "lucide-react";
import "./agent.css";

const number = (value, digits = 2) => value == null ? "—" : Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });

export default function AgentDashboard() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [clock, setClock] = useState(Date.now());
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
  const verdict = state === "PAUSED" ? "PAUSED" : stale ? "NO_GO" : decision?.status ?? "WAITING";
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
      <div className="agent-actions"><span className="status-pill">READ-ONLY OBSERVER</span><button onClick={() => setRefresh(v => v + 1)} aria-label="Refresh agent"><RefreshCw size={14}/></button><button onClick={download} disabled={!data} aria-label="Download decision audit"><Download size={14}/></button></div>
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
        <p role="status">{error || data?.health.error || "Continuous observation; transaction signing disabled."}</p>
        <dl><div><dt>Observed block</dt><dd>{number(latest?.block, 0)}</dd></div><div><dt>Quote age</dt><dd>{age == null ? "—" : `${Math.floor(age)}s`}</dd></div><div><dt>Executor check</dt><dd>{latest?.simulation_status?.replaceAll("_", " ") ?? "NOT VERIFIED"}</dd></div></dl>
        <p>Recovery candidates: {(data?.recovery_candidates ?? []).flat().map(s => `${number(s.loan)} USDC: ${s.decision.status.replaceAll("_", " ")}`).join(" · ") || "Waiting for size-specific history"}</p>
      </article>
    </div>
    <div className="agent-audit"><span>{latest ? `Block hash ${latest.hash}` : "No live metrics are fabricated when the backend is unavailable."}</span><span>Observer does not control the wallet workbench below.</span></div>
  </section>;
}
