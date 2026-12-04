// Pull every public, finished project from a running Paperstein and write src/results.json,
// which the scoreboard scene and its narration read.
// Usage: PAPERSTEIN_API=http://localhost:8001 PAPERSTEIN_USER=alice PAPERSTEIN_PASSWORD=... npm run results
import { writeFileSync } from "node:fs";

const api = process.env.PAPERSTEIN_API ?? "http://localhost:8001";
const login = await fetch(`${api}/api/sessions`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    username: process.env.PAPERSTEIN_USER ?? "alice",
    password: process.env.PAPERSTEIN_PASSWORD ?? "paperstein",
  }),
});
const { access_token: token } = (await login.json()) as { access_token: string };
const auth = { Authorization: `Bearer ${token}` };
type FeedItem = {
  id: string;
  name: string;
  status: string;
  reproduced_count?: number | null;
  experiment_count?: number | null;
};
const feed = (await (await fetch(`${api}/api/feed`, { headers: auth })).json()) as FeedItem[];

// Short names for titles with no ":" subtitle to split on; anything else is only truncated by the scene.
const SHORT_NAMES: Record<string, string> = {
  "Categorical Reparameterization with Gumbel-Softmax": "Gumbel-Softmax",
  "Neural Ordinary Differential Equations": "Neural ODEs",
  "Auto-Encoding Variational Bayes": "VAE (Variational Bayes)",
};
const displayName = (name: string) => SHORT_NAMES[name] ?? name.split(":")[0].trim();

const papers = feed
  .filter((p) => p.status === "completed" && !p.name.endsWith("(example data)"))
  .map((p) => ({
    name: p.name,
    displayName: displayName(p.name),
    reproduced: p.reproduced_count ?? 0,
    total: p.experiment_count ?? 0,
  }));
const out = { generated_at: new Date().toISOString(), papers };
writeFileSync("src/results.json", `${JSON.stringify(out, null, 2)}\n`);
console.log(out);
