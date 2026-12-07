// Vercel runtime variables only. Never expose the backend token through VITE_*.
export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  const attempt = req.query?.attempt;
  if (attempt && !/^[a-f0-9]{64}$/.test(attempt)) return res.status(400).json({ error: "Invalid attempt ID" });
  if (req.method !== "GET" && !(req.method === "POST" && attempt)) return res.status(405).json({ error: "Method not allowed" });
  const base = process.env.AGENT_API_BASE_URL;
  const token = process.env.AGENT_API_TOKEN;
  if (!base || !token) return res.status(503).json({ error: "Agent backend is not connected", configured: false });
  try {
    const path = attempt ? `/v1/attempts/${attempt}/${req.method === "POST" ? "wallet-submission" : "prepared"}` : "/v1/dashboard";
    const url = new URL(path, base);
    if (url.protocol !== "https:" && url.hostname !== "localhost") throw new Error("Invalid backend URL");
    let payload;
    if (req.method === "POST") {
      const body = typeof req.body === "string" ? JSON.parse(req.body) : req.body;
      if (!/^0x[a-fA-F0-9]{64}$/.test(body?.tx_hash ?? "")) return res.status(400).json({ error: "Invalid transaction hash" });
      payload = JSON.stringify({ tx_hash: body.tx_hash });
    }
    const response = await fetch(url, { method: req.method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }, body: payload, signal: AbortSignal.timeout(8000) });
    if (!response.ok) return res.status(response.status === 409 ? 409 : 502).json({ error: response.status === 409 ? "Intent expired or transaction mismatch; refresh the agent" : "Agent backend unavailable" });
    const data = await response.json();
    // The observer publishes only operational data; no credentials/config URLs.
    return res.status(200).json(data);
  } catch {
    return res.status(502).json({ error: "Agent connection timed out or failed" });
  }
}
