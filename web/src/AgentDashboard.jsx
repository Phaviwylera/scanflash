import { useEffect, useState } from "react";
import "./agent.css";
import "./intelligence.css";

const fmt = (value, digits = 2) => value == null ? "—" : Number(value).toLocaleString("en-US", {
  maximumFractionDigits: digits, minimumFractionDigits: digits,
});
const rate = (value) => value == null ? "—" : `${fmt(Number(value) * 100, 2)}%`;
const labels = {
  "usdc-v3-500-sushi": "Uniswap V3 0.05% → SushiSwap",
  "usdc-sushi-v3-500": "SushiSwap → Uniswap V3 0.05%",
  "usdc-v3-3000-sushi": "Uniswap V3 0.30% → SushiSwap",
};
const routeName = (id) => labels[id] ?? id;
const score = (row) => Number(row.friction.quoted_net) / Number(row.loan) * 10000;

export default function AgentDashboard() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [selection, setSelection] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const response = await fetch("/api/agent", { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error("Market data is temporarily unavailable.");
        const payload = await response.json();
        if (!controller.signal.aborted) { setData(payload); setError(""); }
      } catch (err) {
        if (!controller.signal.aborted) setError(err.message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(refresh, 5000);
      }
    }
    refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, []);

  const rows = data?.strategies ?? [];
  const loans = [...new Set(rows.map(row => Number(row.loan)))].sort((a, b) => a - b);
  const routes = [...new Set(rows.map(row => row.route_id))];
  const comparable = row => !error && row?.friction && !row.stale && row.block === data?.comparison_block;
  const fresh = rows.filter(comparable);
  const ranked = fresh.filter(row => row.friction.fci != null).sort((a, b) => Number(a.friction.fci) - Number(b.friction.fci));
  const best = [...fresh].sort((a, b) => Number(b.friction.quoted_net) - Number(a.friction.quoted_net))[0];
  const selected = rows.find(row => row.strategy === selection) ?? ranked[0] ?? best;
  const series = rows.filter(row => row.route_id === selected?.route_id && comparable(row)).sort((a, b) => Number(a.loan) - Number(b.loan));
  const maxBps = Math.max(1, ...series.map(row => Math.abs(score(row))));
  const f = selected?.friction;
  const uncertainty = selected?.forecast_uncertainty;

  return <main className="agent-console intelligence" id="agent">
    <header className="agent-heading">
      <div><div className="eyebrow">SCANFLASH · ETHEREUM MAINNET</div><h1>Market intelligence</h1></div>
      <span className="status-pill">Read-only</span>
    </header>
    <h2>Trade viability heatmap</h2>
    <p>FCI measures how much of the positive spot spread swap fees and price impact consume. At 100%, they erase the spread.</p>
    <p role="status">{error || (data?.comparison_block ? `Block ${fmt(data.comparison_block, 0)} · ${fresh.length} of ${rows.length} candidates comparable` : "Waiting for fresh quotes and spot prices.")}</p>
    {rows.length > 0 && <div className="agent-table-wrap"><table className="heatmap">
      <thead><tr><th scope="col">Route</th>{loans.map(loan => <th key={loan} scope="col">{fmt(loan, 0)} USDC</th>)}</tr></thead>
      <tbody>{routes.map(id => <tr key={id}><th scope="row">{routeName(id)}</th>{loans.map(loan => {
        const row = rows.find(item => item.route_id === id && Number(item.loan) === loan);
        if (!row) return <td key={loan}>—</td>;
        const valid = comparable(row);
        const ratio = valid ? row.friction.fci : null;
        return <td key={loan}><button aria-pressed={selected?.strategy === row.strategy}
          className={ratio == null ? "heat-cell neutral" : "heat-cell"}
          style={ratio == null ? {} : { "--intensity": Math.min(.55, Math.max(.09, Math.log10(1 + Math.max(0, Number(ratio))) * .22)) }}
          onClick={() => setSelection(row.strategy)}>
          <strong>{valid ? (ratio != null ? rate(ratio) : row.friction.status === "SPREAD_TOO_SMALL" ? "Spread too small" : "No positive spread") : row.error ? "Quote unavailable" : "Awaiting same block"}</strong>
          {valid && <small>Net {fmt(row.friction.quoted_net)} {row.symbol}</small>}
          {ranked[0]?.strategy === row.strategy && <small>Lowest FCI</small>}
          {best?.strategy === row.strategy && <small>Highest estimated net</small>}
        </button></td>;
      })}</tr>)}</tbody>
    </table></div>}
    {f && <section className="agent-extension">
      <h2>{routeName(selected.route_id)} · {fmt(selected.loan, 0)} {selected.symbol}</h2>
      <p>{comparable(selected) ? "" : "Historical snapshot · "}Block {fmt(selected.block, 0)}</p>
      <dl className="friction-details">{[
        ["Gross spot spread", f.gross_spread], ["Swap fees at spot", f.swap_fees], ["Price impact", f.price_impact],
        ["Loan premium", f.loan_premium], ["Estimated gas", f.gas], ["Estimated net", f.quoted_net],
      ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{fmt(value)} {selected.symbol}</dd></div>)}</dl>
      <h3>Volume degradation curve</h3>
      {series.length ? <ol className="volume-points">{series.map(row => <li key={row.strategy}>
        <span>{fmt(row.loan, 0)} {row.symbol}</span>
        <span className="volume-track" aria-hidden="true"><i className={score(row)<0?"loss":""} style={{width:`${Math.abs(score(row))/maxBps*50}%`}} /></span>
        <span>{fmt(score(row))} bps · {fmt(row.friction.quoted_net)} {row.symbol}</span>
      </li>)}</ol> : <p>Waiting for comparable sizes from the same block.</p>}
      <h3>Forecast uncertainty</h3>
      <p>{uncertainty?.coverage_samples
        ? `${uncertainty.coverage_breaches} of ${uncertainty.coverage_samples} next-block quotes breached the forecast floor (${rate(uncertainty.breach_rate)}; nominal target ${rate(uncertainty.nominal_breach_rate)}). Mean excess on breach: ${fmt(uncertainty.mean_breach_excess)} ${selected.symbol}.`
        : "Waiting for resolved next-block forecasts."}</p>
    </section>}
  </main>;
}
