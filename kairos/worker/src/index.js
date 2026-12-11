// Kairos front door: one fixed workers.dev link with a login. It forwards each signed-in person to their own
// dashboard through a Cloudflare quick tunnel. Secrets: KAIROS_KEY, SESSION_SECRET, USERS.
const enc = new TextEncoder();
const b64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (s.length % 4)) % 4)), (c) => c.charCodeAt(0));
const DAY = 86400;
const TUNNEL = /^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/;

function same(a, b) {
  const x = enc.encode(String(a)), y = enc.encode(String(b));
  return x.byteLength === y.byteLength && crypto.subtle.timingSafeEqual(x, y);
}

async function hmac(secret, data) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64u(await crypto.subtle.sign("HMAC", key, enc.encode(data)));
}

async function checkPassword(stored, password) {
  const [scheme, iter, salt, hash] = String(stored).split("$");
  if (scheme !== "pbkdf2") return false;
  const key = await crypto.subtle.importKey("raw", enc.encode(password), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: unb64u(salt), iterations: Number(iter) }, key, 256);
  return same(b64u(bits), hash);
}

function cookies(req) {
  const out = {};
  for (const part of (req.headers.get("Cookie") || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0) out[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return out;
}

async function sessionUser(req, env, users) {
  const raw = cookies(req).kairos;
  if (!raw || !raw.includes(".")) return null;
  const [body, sig] = raw.split(".");
  if (!same(sig, await hmac(env.SESSION_SECRET, body))) return null;
  const s = JSON.parse(new TextDecoder().decode(unb64u(body)));
  if (!s.u || !users[s.u] || s.exp < Date.now() / 1000) return null;
  return s.u;
}

const PAGE_CSS = `
:root{--bg:#F4F5F7;--panel:#fff;--ink:#14161A;--muted:#667085;--line:#E3E6EB;--accent:#3B5BDB}
@media (prefers-color-scheme:dark){:root{--bg:#0E1014;--panel:#171A20;--ink:#ECEEF2;--muted:#9AA3B2;--line:#272C35;--accent:#7C93F2}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--ink);
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;padding:16px}
.card{width:100%;max-width:360px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:28px}
h1{margin:0 0 4px;font-size:22px;letter-spacing:-.01em}p{margin:0 0 20px;color:var(--muted)}
label{display:block;font-size:13px;color:var(--muted);margin:14px 0 6px}
input{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:9px;background:var(--bg);color:var(--ink);font:inherit}
button{margin-top:20px;width:100%;padding:11px;border:0;border-radius:9px;background:var(--accent);color:#fff;font:600 15px/1 inherit;cursor:pointer}
.err{margin-top:14px;color:#D9480F;font-size:14px}`;

function page(title, inner, status = 200) {
  return new Response(`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>${title}</title><style>${PAGE_CSS}</style></head><body><div class="card">${inner}</div></body></html>`,
    { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

const loginPage = (err = "") => page("Kairos", `<h1>Kairos</h1><p>Sign in to your job dashboard.</p>
<form method="post" action="/login"><label for="u">Username</label><input id="u" name="u" autocomplete="username" autocapitalize="none" required>
<label for="p">Password</label><input id="p" name="p" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button>${err ? `<div class="err">${err}</div>` : ""}</form>`, err ? 401 : 200);

const offlinePage = (name) => page("Kairos is offline", `<h1>Kairos is offline</h1>
<p>${name}'s dashboard can't be reached right now. The host computer is asleep, switched off, or Kairos is restarting. It comes back by itself once the host is online.</p>
<form method="get" action="/"><button type="submit">Try again</button></form>`, 503);

function bar(user, users, viewing) {
  const me = users[user];
  const links = me.role === "admin"
    ? Object.entries(users).map(([u, x]) => x.person === viewing
        ? `<b>${x.name}</b>` : `<a href="/_kairos/view/${x.person}">${x.name}</a>`).join(" · ")
    : `<b>${me.name}</b>`;
  return `<div id="kairos-bar" style="position:fixed;right:12px;bottom:12px;z-index:9999;display:flex;gap:10px;align-items:center;
padding:7px 12px;border-radius:999px;font:12px/1.4 -apple-system,sans-serif;background:rgba(20,22,26,.86);color:#ECEEF2;
backdrop-filter:blur(8px)"><span style="opacity:.7">Kairos</span>${links}<a href="/logout" style="opacity:.7">Log out</a></div>
<style>#kairos-bar a{color:#9DB0FF;text-decoration:none}#kairos-bar b{font-weight:600}</style>`;
}

async function proxy(req, env, user, users, viewing) {
  const name = Object.values(users).find((x) => x.person === viewing)?.name || viewing;
  const origin = await env.KV.get(`origin:${viewing}`);
  if (!origin) return offlinePage(name);
  const url = new URL(req.url);
  const headers = new Headers(req.headers);
  for (const h of ["cookie", "host", "x-kairos-gate", "x-kairos-user"]) headers.delete(h);
  headers.set("X-Kairos-Gate", env.KAIROS_KEY);
  headers.set("X-Kairos-User", user);
  let resp;
  try {
    resp = await fetch(origin + url.pathname + url.search, {
      method: req.method, headers, redirect: "manual",
      body: ["GET", "HEAD"].includes(req.method) ? undefined : req.body,
    });
  } catch {
    return offlinePage(name);
  }
  if ([502, 503, 504, 530].includes(resp.status) || resp.headers.get("cf-error-code")) return offlinePage(name);
  if (!(resp.headers.get("Content-Type") || "").includes("text/html")) return resp;
  return new HTMLRewriter().on("body", { element: (el) => el.append(bar(user, users, viewing), { html: true }) }).transform(resp);
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const users = JSON.parse(env.USERS || "{}");
    const secure = "HttpOnly; Secure; SameSite=Lax; Path=/";

    if (url.pathname === "/_kairos/origin" && req.method === "POST") {
      if (!same(req.headers.get("X-Kairos-Key") || "", env.KAIROS_KEY)) return new Response("no", { status: 403 });
      const { person, origin } = await req.json();
      if (!Object.values(users).some((x) => x.person === person) || !TUNNEL.test(origin)) return new Response("bad", { status: 400 });
      await env.KV.put(`origin:${person}`, origin);
      return Response.json({ ok: true });
    }

    if (url.pathname === "/_kairos/agent" && req.method === "POST") {
      // a person's own Mac reports where its Chrome gateway can be reached; its key only works for that person
      const agents = JSON.parse(env.AGENTS || "{}");
      const given = req.headers.get("X-Kairos-Agent") || "";
      const person = Object.keys(agents).find((p) => same(given, agents[p]));
      const { origin } = await req.json().catch(() => ({}));
      if (!person) return new Response("no", { status: 403 });
      if (!TUNNEL.test(origin || "")) return new Response("bad", { status: 400 });
      await env.KV.put(`cdp:${person}`, origin);
      await env.KV.put(`seen:${person}`, String(Date.now()));
      return Response.json({ ok: true, person });
    }

    const cdp = url.pathname.match(/^\/_kairos\/cdp\/([a-z0-9_-]+)$/);
    if (cdp && req.method === "GET") {
      if (!same(req.headers.get("X-Kairos-Key") || "", env.KAIROS_KEY)) return new Response("no", { status: 403 });
      return Response.json({ origin: await env.KV.get(`cdp:${cdp[1]}`), seen: Number(await env.KV.get(`seen:${cdp[1]}`)) || null });
    }

    if (url.pathname === "/login" && req.method === "POST") {
      const ip = req.headers.get("CF-Connecting-IP") || "?";
      const fails = Number((await env.KV.get(`fail:${ip}`)) || 0);
      if (fails >= 8) return loginPage("Too many attempts. Wait 15 minutes and try again.");
      const form = await req.formData();
      const u = String(form.get("u") || "").trim().toLowerCase();
      const ok = users[u] && (await checkPassword(users[u].pw, String(form.get("p") || "")));
      if (!ok) {
        await env.KV.put(`fail:${ip}`, String(fails + 1), { expirationTtl: 900 });
        return loginPage("That username and password don't match.");
      }
      const body = b64u(enc.encode(JSON.stringify({ u, exp: Math.floor(Date.now() / 1000) + 30 * DAY })));
      const token = `${body}.${await hmac(env.SESSION_SECRET, body)}`;
      return new Response(null, { status: 303, headers: [["Location", "/"], ["Set-Cookie", `kairos=${token}; Max-Age=${30 * DAY}; ${secure}`]] });
    }

    if (url.pathname === "/logout") {
      return new Response(null, { status: 303, headers: [["Location", "/login"], ["Set-Cookie", `kairos=; Max-Age=0; ${secure}`]] });
    }

    const user = await sessionUser(req, env, users);
    if (!user) {
      if (url.pathname.startsWith("/api/")) return Response.json({ error: "signed out" }, { status: 401 });
      return url.pathname === "/login" ? loginPage() : Response.redirect(`${url.origin}/login`, 303);
    }
    if (url.pathname === "/login") return Response.redirect(`${url.origin}/`, 303);

    const me = users[user];
    let viewing = me.person;
    if (me.role === "admin") {
      const m = url.pathname.match(/^\/_kairos\/view\/([a-z0-9_-]+)$/);
      if (m && Object.values(users).some((x) => x.person === m[1])) {
        return new Response(null, { status: 303, headers: [["Location", "/"], ["Set-Cookie", `kairos_view=${m[1]}; Max-Age=${30 * DAY}; ${secure}`]] });
      }
      const chosen = cookies(req).kairos_view;
      if (chosen && Object.values(users).some((x) => x.person === chosen)) viewing = chosen;
    }
    return proxy(req, env, user, users, viewing);
  },
};
