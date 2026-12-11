// Runs inside a page in the dedicated Chrome. Two jobs:
//   1. Read a form as data: window.__jobsAgent.fields() -> [{kind, label, options, value, ...}]
//   2. Teach mode: when the engine has exposed window.__jobsTeach, report what the user fills in and
//      which "advance" buttons he presses. Passwords, codes and card details are never read.
(() => {
  if (window.__jobsAgent) return;

  const SENSITIVE = /pass(word|code)?\b|passwd|\botp\b|one[-\s]?time|\bcvv\b|\bcvc\b|card[-\s]?(number|no\b)|credit card|debit card|\biban\b|routing|\bssn\b|social security|aadhaar|\bpan (number|no|card)|\bpin\b|security (code|answer|question)|verification code|captcha/i;
  const ADVANCE = /\b(submit|apply|send|next|continue|review|save|finish|done|proceed)\b/i;
  const FIELD = "input, select, textarea, [contenteditable=''], [contenteditable='true'], [role='combobox'], [role='radiogroup'], [role='checkbox'], [role='switch'], [role='textbox']";
  const BUTTON = "button, [role='button'], input[type='submit'], input[type='button'], a[href]";

  const clean = s => (s || "").replace(/@media[^{]+\{[^}]*\{[^}]*\}[^}]*\}/g, " ").replace(/\.[a-z0-9_-]+\s*\{[^}]*\}/gi, " ").replace(/\s+/g, " ").replace(/[*✱]/g, "").trim();
  const textOf = n => clean(n ? (n.innerText ?? n.textContent) : "");
  const byIds = (el, attr) => {
    const root = el.getRootNode();
    return clean((el.getAttribute(attr) || "").split(/\s+/).filter(Boolean)
      .map(id => textOf(root.getElementById ? root.getElementById(id) : null)).join(" "));
  };

  function ownLabel(el) {
    let t = byIds(el, "aria-labelledby");
    if (t) return t;
    if (el.labels && el.labels.length) { t = clean([...el.labels].map(textOf).join(" ")); if (t) return t; }
    if (el.id) { const l = el.getRootNode().querySelector?.(`label[for="${CSS.escape(el.id)}"]`); if (l && textOf(l)) return textOf(l); }
    t = clean(el.getAttribute("aria-label"));
    if (t) return t;
    const wrap = el.closest("label");
    return wrap ? textOf(wrap) : "";
  }

  function groupLabel(el) {
    const g = el.closest("fieldset, [role='radiogroup'], [role='group']");
    if (!g) return "";
    const legend = g.querySelector("legend");
    return (legend && textOf(legend)) || byIds(g, "aria-labelledby") || clean(g.getAttribute("aria-label"));
  }

  // No proper label: look for label-like text that sits just before the field.
  function nearbyLabel(el) {
    // Floating label (Webflow): it follows the box inside the box's own wrapper. "Text just before" is the previous field's.
    const next = el.nextElementSibling;
    if (el.matches("input:not([type=radio]):not([type=checkbox]):not([type=file]), textarea") && !el.previousElementSibling
        && next && next.matches("label") && !/error|invalid|help|hint/i.test(next.className)
        && textOf(next).length > 1 && el.parentElement.querySelectorAll(FIELD).length === 1) return textOf(next);
    let node = el;
    for (let i = 0; i < 4 && node.parentElement; i++) {
      node = node.parentElement;
      const hit = [...node.querySelectorAll("label, legend, [class*='label' i], [class*='question' i], h3, h4")]
        .filter(c => !c.contains(el) && (c.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))
        .reverse().find(c => { const t = textOf(c); return t.length > 1 && t.length < 300 && !c.querySelector(FIELD); });
      if (hit) return textOf(hit);
    }
    node = el;
    for (let i = 0; i < 4 && node.parentElement; i++) {
      node = node.parentElement;
      const hit = [...node.querySelectorAll("p, span, div")]
        .filter(c => !c.contains(el) && (c.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))
        .reverse().find(c => { const t = textOf(c); return t.length >= 4 && t.length < 220 && !c.querySelector(FIELD) && !c.querySelector("button, a"); });
      if (hit) return textOf(hit);
    }
    return clean(el.getAttribute("placeholder")) || clean(el.getAttribute("title"));
  }

  function kindOf(el) {
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute("type") || "").toLowerCase(), role = el.getAttribute("role");
    if (tag === "select") return el.multiple ? "multiselect" : "select";
    if (tag === "textarea") return "textarea";
    if (tag === "input") {
      if (type === "radio") return "radio";
      if (type === "checkbox") return "checkbox";
      if (type === "file") return "file";
      if (type === "password") return "password";
      if (["hidden", "submit", "button", "image", "reset", "search"].includes(type) || role === "searchbox") return null;
      return role === "combobox" || el.getAttribute("aria-autocomplete") ? "combobox" : "text";
    }
    if (role === "radiogroup") return "radiogroup";
    if (role === "checkbox" || role === "switch") return "toggle";
    if (role === "combobox") return "combobox";
    if (el.isContentEditable || role === "textbox") return "textarea";
    return null;
  }

  // Custom dropdowns (react-select and friends) show the chosen value beside an empty input.
  function shownValue(el) {
    const box = el.closest("[class*='select' i], [class*='combobox' i], [class*='dropdown' i]");
    const shown = box && box.querySelector("[class*='single-value' i], [class*='singleValue' i], [class*='multi-value__label' i]");
    return shown ? textOf(shown) : "";
  }

  // The question a field sits under ("What is your expected salary?" above Salary / Currency / Frequency boxes).
  function questionContext(el, label) {
    let node = el;
    for (let i = 0; i < 6 && node.parentElement; i++) {
      node = node.parentElement;
      let sib = node.previousElementSibling;
      for (let k = 0; k < 3 && sib; k++, sib = sib.previousElementSibling) {
        if (sib.querySelector && sib.querySelector(FIELD)) break;
        const t = textOf(sib);
        if (t.length > 3 && t.length < 260 && t !== label) return t;
      }
    }
    return "";
  }

  function describe(el) {
    let kind = kindOf(el);
    if (!kind) return null;
    const root = el.getRootNode();
    const named = type => el.name ? [...root.querySelectorAll(`input[type="${type}"][name="${CSS.escape(el.name)}"]`)] : [el];
    const optionText = o => ownLabel(o) || o.value;
    let label = "", value = "", options;

    if (kind === "radio") {
      const group = named("radio");
      label = groupLabel(el) || nearbyLabel(group[0]);
      options = group.map(optionText);
      const on = group.find(r => r.checked);
      value = on ? optionText(on) : "";
    } else if (kind === "checkbox") {
      const group = named("checkbox");
      if (group.length > 1) {
        kind = "checkboxes";
        label = groupLabel(el) || nearbyLabel(group[0]);
        options = group.map(optionText);
        value = group.filter(c => c.checked).map(optionText);
      } else {
        label = ownLabel(el) || nearbyLabel(el);
        value = el.checked ? "yes" : "no";
      }
    } else if (kind === "select" || kind === "multiselect") {
      // No own label: the placeholder option names it ("Position Applied For", "Notice Period"); a label nearby may be the field before's.
      const first = el.options[0], ph = first && (first.value === "" || first.disabled) ? clean(first.text) : "";
      label = ownLabel(el) || (ph && !/^\W*(select|choose|please|pick)\b|^\W*$/i.test(ph) ? ph : "") || nearbyLabel(el);
      options = [...el.options].map(o => clean(o.text)).filter(Boolean).slice(0, 80);
      const picked = [...el.selectedOptions].filter(o => o.value !== "").map(o => clean(o.text));
      value = kind === "select" ? (picked[0] || "") : picked;
    } else if (kind === "file") {
      const own = ownLabel(el);
      label = groupLabel(el) || (/^(attach|upload|choose|browse|select|drop|add) ?(a |your )?(file|document)?s?$/i.test(own) ? "" : own) || nearbyLabel(el) || own;
      value = [...(el.files || [])].map(f => f.name);
    } else if (kind === "radiogroup") {
      const opts = [...el.querySelectorAll("[role='radio']")];
      label = byIds(el, "aria-labelledby") || clean(el.getAttribute("aria-label")) || nearbyLabel(el);
      options = opts.map(textOf);
      value = textOf(opts.find(o => o.getAttribute("aria-checked") === "true"));
    } else if (kind === "toggle") {
      // a styled checkbox (Radix and friends) sits beside its own text: "I agree to the terms..."
      const beside = el.parentElement ? clean(el.parentElement.innerText || "") : "";
      label = ownLabel(el) || byIds(el, "aria-labelledby") || clean(el.getAttribute("aria-label")) || textOf(el)
        || (beside.length > 1 && beside.length < 300 && !el.parentElement.querySelector("input:not([type=checkbox]):not([aria-hidden=true]), textarea, select") ? beside : "")
        || nearbyLabel(el);
      value = el.getAttribute("aria-checked") === "true" ? "yes" : "no";
    } else if (kind === "combobox") {
      label = ownLabel(el) || nearbyLabel(el);
      value = clean(el.value) || shownValue(el) || (el.tagName === "INPUT" ? "" : textOf(el));
    } else if (kind === "password") {
      label = ownLabel(el) || nearbyLabel(el);
    } else {
      label = ownLabel(el) || nearbyLabel(el);
      value = el.isContentEditable ? textOf(el) : (el.value || "");
    }

    const secret = kind === "password" || SENSITIVE.test([label, el.name, el.id, el.getAttribute("autocomplete")].join(" "));
    return {
      kind, label: label.slice(0, 300), context: questionContext(el, label).slice(0, 260),
      placeholder: el.getAttribute("placeholder") || "", type: (el.getAttribute("type") || "").toLowerCase(),
      name: el.getAttribute("name") || "", id: el.id || "",
      autocomplete: el.getAttribute("autocomplete") || "", testid: el.getAttribute("data-testid") || el.getAttribute("data-automation-id") || "",
      required: !!el.required || el.getAttribute("aria-required") === "true",
      options, value: secret ? null : value, secret,
    };
  }

  function allFields(root = document) {
    const found = [], seen = new Set();
    const walk = scope => {
      for (const el of scope.querySelectorAll(FIELD)) {
        const type = (el.getAttribute("type") || "").toLowerCase();
        if (type !== "file" && !el.getClientRects().length) continue;           // hidden, except upload inputs
        if (el.closest("[role='radiogroup']") && el.getAttribute("role") !== "radiogroup" && type !== "radio") continue;
        const key = (type === "radio" || type === "checkbox") && el.name ? `${type}:${el.name}` : el;
        if (seen.has(key)) continue;
        seen.add(key);
        if (el.getAttribute("aria-hidden") === "true" || /required-?input/i.test(el.className?.baseVal ?? el.className ?? "")) continue;
        const f = describe(el);
        const twin = f && f.kind === "text" && !f.value && found.some(o => o.kind === "combobox" && o.label === f.label);
        if (f && !twin) { el.setAttribute("data-jobs-idx", String(found.length)); f.idx = found.length; found.push(f); }
      }
      for (const el of scope.querySelectorAll("*")) if (el.shadowRoot) walk(el.shadowRoot);
    };
    walk(root);
    return found;
  }

  window.__jobsAgent = { fields: allFields, describe };

  // ---- Teach mode ----
  const send = (kind, data) => {
    if (typeof window.__jobsTeach !== "function") return;
    try { window.__jobsTeach(JSON.stringify({ kind, url: location.href, title: document.title, at: Date.now(), ...data })); } catch (e) { /* engine not listening */ }
  };
  // The form, dialog or page section a button belongs to, so a site-wide search box is left out.
  const formOf = el => {
    for (const n of [el, ...(function* () { let r = el.getRootNode(); while (r && r.host) { yield r.host; r = r.host.getRootNode(); } })()]) {
      const box = n.closest?.("form, dialog, [role='dialog'], [aria-modal='true']");
      if (box) return box;
    }
    return document.querySelector("main") || document;
  };
  document.addEventListener("change", e => {
    const el = e.composedPath()[0];
    if (!el || el.nodeType !== 1 || !el.matches?.(FIELD)) return;
    const field = describe(el);
    if (field) send("field", { field });
  }, true);
  document.addEventListener("click", e => {
    const el = e.composedPath().find(n => n.nodeType === 1 && n.matches?.(BUTTON));
    if (!el) return;
    const label = clean(el.getAttribute("aria-label")) || textOf(el) || clean(el.value);
    if (!label || label.length > 80 || !ADVANCE.test(label)) return;            // only the buttons that move an application forward
    send("step", { trigger: label, fields: allFields(formOf(el)) });
  }, true);
  document.addEventListener("submit", e => send("step", { trigger: "submit", fields: allFields(e.target) }), true);
})();
