# Remote Access, Tailscale, Cloudflare Tunnels & Partner Chrome Agent

Kairos runs on your computer by default (`http://127.0.0.1:8791`). If you want to monitor runs, approve answers, or share the dashboard securely with a partner from anywhere (phone, work laptop, or partner's home), choose one of the two remote setups below.

---

## Option 1: Tailscale (Simplest Private Network Access)

**Best for:** Solo users or partners inside the same private WireGuard tailnet — zero public URLs exposed to the internet.

1. Install [Tailscale](https://tailscale.com/download) on your Kairos host computer and on your phone / remote laptop, and sign in to both.
2. Start your Kairos dashboard locally:
   ```bash
   JOBS_HOME=~/kairos-workspaces/me .venv/bin/jobs serve --port 8791
   ```
3. Expose port `8791` privately over HTTPS to your tailnet only:
   ```bash
   tailscale serve --bg 8791
   ```
4. Check the generated private tailnet HTTPS URL:
   ```bash
   tailscale serve status
   ```
   You can now open `https://<your-machine>.<your-tailnet>.ts.net` from any device logged into your Tailscale account. To remove exposure later: `tailscale serve reset`.

For multiple users on one machine (e.g., `8791` and `8792`), map distinct HTTPS ports with `tailscale serve --bg --https=8443 8791` and `tailscale serve --bg --https=8444 8792`.

---

## Option 2: Cloudflare Worker + Free Quick Tunnels (Custom Login URL)

**Best for:** Getting a fixed HTTPS URL (`https://<your-worker>.workers.dev`) with built-in username/password authentication, PBKDF2 verification, HMAC session cookies, and multi-user switching — without paying for a VPS.

How it works:
1. `kairos/worker/src/index.js` runs on Cloudflare Workers as the password-protected front door.
2. `tools/kairos_online.py` keeps your local dashboard(s) running, starts a free `cloudflared` quick tunnel (`*.trycloudflare.com`), and registers the live tunnel URL with your Worker every minute.
3. `engine/api.py` rejects any direct tunnel request unless it carries your matching `X-Kairos-Gate` secret header, so leaking a raw `trycloudflare.com` URL still blocks outsiders (`403`).

### Deploying the Cloudflare Worker

1. Install Wrangler & Cloudflared:
   ```bash
   npm install -g wrangler
   brew install cloudflared   # macOS; see Cloudflare docs for Linux/Windows
   ```
2. Configure `kairos/worker/wrangler.toml`:
   Create a KV namespace first:
   ```bash
   cd kairos/worker
   npx wrangler kv namespace create KV
   ```
   Put the returned namespace `id` into `kairos/worker/wrangler.toml`.
3. Set Worker secrets:
   ```bash
   # Shared secret used by tools/kairos_online.py when updating tunnel origins
   npx wrangler secret put KAIROS_KEY

   # Random 32+ char secret for HMAC-signed session cookies
   npx wrangler secret put SESSION_SECRET

   # PBKDF2-hashed user table JSON:
   # {"alice":{"name":"Alice","person":"me","role":"admin","hash":"pbkdf2$100000$<base64url-salt>$<base64url-hash>"}}
   npx wrangler secret put USERS
   ```
4. Deploy:
   ```bash
   npx wrangler deploy
   ```

### Configuring Your Host Machine (`~/.kairos/`)

```bash
mkdir -p ~/.kairos
printf "%s" "<YOUR_KAIROS_KEY>" > ~/.kairos/key
chmod 600 ~/.kairos/key
```

Create `~/.kairos/people.json` so `tools/kairos_online.py` knows which dashboards & Chrome ports to manage:

```json
{
  "dashboards": {
    "me": 8791,
    "partner": 8792
  },
  "cdp_ports": {
    "me": 9222,
    "partner": 9223
  }
}
```

Then start the tunnel & reply daemon:

```bash
export KAIROS_FRONT_URL="https://your-kairos-worker.workers.dev"
.venv/bin/python tools/kairos_online.py
```

---

## Option 3: Partner / Remote Chrome Agent (`kairos/agent/kairos_agent.py`)

When two people share one central engine host (for example, one Mac running Kairos 24/7 for both partners), the partner may prefer applications to go out through **their own laptop's Chrome, their own cookies, and their own residential IP**.

1. **On the partner's Mac/machine:** copy `kairos/agent/kairos_agent.py` and `cloudflared`, and create `~/Library/Application Support/Kairos/agent.json`:
   ```json
   {
     "person": "partner",
     "key": "<PARTNER_AGENT_SECRET>",
     "front": "https://your-kairos-worker.workers.dev"
   }
   ```
   Run `.venv/bin/python kairos/agent/kairos_agent.py`. It opens a local dedicated Chrome (`127.0.0.1:9223`), wraps it behind an authenticated gate on port `9324`, and registers a Cloudflare quick tunnel with the Worker.
2. **On the main Kairos host:** save the matching secret in `~/.kairos/agents.json` (`{"partner": "<PARTNER_AGENT_SECRET>"}`) and run that workspace with `JOBS_CHROME=remote`:
   ```bash
   JOBS_HOME=~/kairos-workspaces/partner JOBS_PERSON=partner JOBS_CHROME=remote .venv/bin/jobs run-all
   ```
