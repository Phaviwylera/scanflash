// Vercel runtime variables only. Never expose the backend token through VITE_*.
export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  if (req.method !== "GET") return res.status(405).json({ error: "Method not allowed" });
  if (req.query?.attempt) return res.status(404).json({ error: "Unknown endpoint" });
  const base = process.env.AGENT_API_BASE_URL;
  const token = process.env.AGENT_API_TOKEN;
  if (!base || !token) return res.status(503).json({ error: "Agent backend is not connected", configured: false });
  try {
    const url = new URL("/v1/dashboard", base);
    if (url.protocol !== "https:" && url.hostname !== "localhost") throw new Error("Invalid backend URL");
    const response = await fetch(url, { headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(8000) });
    if (!response.ok) return res.status(502).json({ error: "Agent backend unavailable" });
    const data = await response.json();
    // The observer publishes only operational data; no credentials/config URLs.
    return res.status(200).json(data);
  } catch {
    return res.status(502).json({ error: "Agent connection timed out or failed" });
  }
}
