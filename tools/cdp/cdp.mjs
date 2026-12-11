// Plain-CDP driver (no Playwright: teach mode already holds the Playwright connection).
// node cdp.mjs new <url> | list | eval <id> <js> | click <id> <x> <y> | type <id> <text> | key <id> <Key> | shot <id> <png>
import fs from "node:fs";
const BASE = "http://127.0.0.1:9222";
const [cmd, id, ...rest] = process.argv.slice(2);

async function session(targetId, fn) {
  const t = (await (await fetch(`${BASE}/json/list`)).json()).find(x => x.id === targetId);
  if (!t) throw new Error("no such target " + targetId);
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
  let n = 0; const wait = new Map();
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.id && wait.has(m.id)) { wait.get(m.id)(m); wait.delete(m.id); } };
  const send = (method, params = {}) => new Promise(ok => { const i = ++n; wait.set(i, ok); ws.send(JSON.stringify({ id: i, method, params })); });
  try { return await fn(send); } finally { ws.close(); }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

if (cmd === "new") {
  const t = await (await fetch(`${BASE}/json/new?${encodeURI(id)}`, { method: "PUT" })).json();
  console.log(t.id);
} else if (cmd === "list") {
  for (const t of await (await fetch(`${BASE}/json/list`)).json()) if (t.type === "page") console.log(t.id, "|", t.title.slice(0, 60), "|", t.url.slice(0, 100));
} else if (cmd === "eval") {
  const r = await session(id, s => s("Runtime.evaluate", { expression: rest.join(" "), returnByValue: true, awaitPromise: true }));
  console.log(JSON.stringify(r.result.result?.value ?? r.result.exceptionDetails ?? r.result, null, 1));
} else if (cmd === "click") {
  const [x, y] = rest.map(Number);
  await session(id, async s => {
    await s("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await sleep(120);
    await s("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await sleep(80);
    await s("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
  });
  console.log("clicked", x, y);
} else if (cmd === "clickel") {
  // clickel <id> <js expression that returns the element>: scroll it into view, then a real mouse click on its centre
  const expr = `(()=>{const e=(${rest.join(" ")});if(!e)return null;e.scrollIntoView({block:'center'});const r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2,(e.innerText||e.value||e.id||'').slice(0,40)]})()`;
  const out = await session(id, async s => {
    const r = await s("Runtime.evaluate", { expression: expr, returnByValue: true });
    const v = r.result.result?.value;
    if (!v) return null;
    await sleep(300);
    const [x, y] = v;
    await s("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await sleep(120);
    await s("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await sleep(80);
    await s("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
    return v;
  });
  console.log(out ? `clicked "${out[2]}" at ${Math.round(out[0])},${Math.round(out[1])}` : "NOT FOUND");
} else if (cmd === "type") {
  await session(id, s => s("Input.insertText", { text: rest.join(" ") }));
  console.log("typed");
} else if (cmd === "typekeys") {
  // real key events, one character at a time (autocomplete boxes that ignore pasted text)
  await session(id, async s => {
    for (const ch of rest.join(" ")) {
      await s("Input.dispatchKeyEvent", { type: "keyDown", text: ch, key: ch, unmodifiedText: ch });
      await s("Input.dispatchKeyEvent", { type: "keyUp", key: ch });
      await sleep(40);
    }
  });
  console.log("typed keys");
} else if (cmd === "key") {
  await session(id, async s => {
    await s("Input.dispatchKeyEvent", { type: "keyDown", key: rest[0], code: rest[0], windowsVirtualKeyCode: rest[0] === "Tab" ? 9 : rest[0] === "Enter" ? 13 : 0 });
    await s("Input.dispatchKeyEvent", { type: "keyUp", key: rest[0], code: rest[0] });
  });
  console.log("key", rest[0]);
} else if (cmd === "shot") {
  const r = await session(id, s => s("Page.captureScreenshot", { format: "png" }));
  fs.writeFileSync(rest[0], Buffer.from(r.result.data, "base64"));
  console.log("saved", rest[0]);
} else if (cmd === "activate") {
  await fetch(`${BASE}/json/activate/${id}`);
  console.log("activated");
}
