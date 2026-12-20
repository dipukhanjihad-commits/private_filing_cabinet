"use strict";
// These two functions are injected into the page, only after the toolbar button is clicked.
// Each must be self-contained: nothing outside its own body exists there.

function scanPage() {
  const SKIP = new Set(["hidden", "password", "submit", "button", "reset", "image", "checkbox", "color", "range", "search"]);
  const NEVER = /captcha|otp|one.?time|verification code|security code|cvv|cvc|card.?number|password|passcode|\bpin\b/i;
  const clean = text => (text || "").replace(/\s+/g, " ").trim().slice(0, 160);

  // Invisible inputs are skipped: some sites hide extra fields to collect what autofill puts in them.
  const visible = node => {
    const box = node.getBoundingClientRect();
    if (box.width < 3 || box.height < 3 || box.right + scrollX < 0 || box.bottom + scrollY < 0) return false;
    if (node.closest("[aria-hidden=true], [inert]")) return false;
    for (let n = node; n; n = n.parentElement) if (Number(getComputedStyle(n).opacity) < 0.1) return false;
    return getComputedStyle(node).visibility === "visible";
  };
  const labelOf = node => {
    const named = (node.getAttribute("aria-labelledby") || "").split(/\s+/).map(id => id && document.getElementById(id)?.textContent).join(" ");
    const label = [...(node.labels || [])].map(l => {
      const copy = l.cloneNode(true);
      copy.querySelectorAll("input, select, textarea, option, script, style").forEach(n => n.remove());
      return copy.textContent;
    }).join(" ");
    return clean(node.getAttribute("aria-label")) || clean(named) || clean(label);
  };
  const nearby = node => {  // text just before the field, for forms without real labels
    for (let n = node, depth = 0; n && depth < 4 && n !== document.body; n = n.parentElement, depth++) {
      for (let before = n.previousSibling; before; before = before.previousSibling) {
        if (before.nodeType === 1 && (/^(INPUT|SELECT|TEXTAREA|SCRIPT|STYLE)$/.test(before.tagName) || before.querySelector("input, select, textarea"))) return "";
        if (clean(before.textContent)) return clean(before.textContent);
      }
    }
    return "";
  };
  const sectionOf = node => {  // "Father's details" above a field that is only called "Name"
    const legend = clean(node.closest("fieldset")?.querySelector("legend")?.textContent);
    if (legend) return legend;
    let last = "";
    for (const h of (node.form || document.body).querySelectorAll("h1, h2, h3, h4, h5, h6, legend")) {
      if (h.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) last = h.textContent; else break;
    }
    return clean(last);
  };

  const nodes = [], fields = [], radios = new Set();
  for (const node of document.querySelectorAll("input, select, textarea")) {
    const type = node.tagName === "INPUT" ? node.type : node.tagName.toLowerCase();
    if (SKIP.has(type) || node.disabled || node.readOnly) continue;
    const shown = type === "file" || type === "radio" ? node.closest("label") || node.labels?.[0] || node : node;
    if (!visible(shown) && !visible(node)) continue;
    const autocomplete = (node.getAttribute("autocomplete") || "").toLowerCase();
    if (/\bcc-|one-time-code|password/.test(autocomplete)) continue;

    const field = { id: nodes.length, type, autocomplete, name: node.name || "", htmlId: node.id || "", placeholder: clean(node.placeholder),
      section: sectionOf(node), label: labelOf(node) || nearby(node), maxLength: node.maxLength > 0 ? node.maxLength : 0, filled: !!node.value };
    if (type === "radio") {
      const key = `${node.form ? [...document.forms].indexOf(node.form) : ""}|${node.name || node.id}`;
      if (radios.has(key)) continue;
      radios.add(key);
      const group = node.name ? [...document.querySelectorAll("input[type=radio]")].filter(r => r.name === node.name && r.form === node.form) : [node];
      field.options = group.map(r => ({ value: r.value, text: labelOf(r) || clean(r.nextSibling?.textContent) }));
      field.filled = group.some(r => r.checked);
      const box = node.closest("[role=radiogroup], fieldset");
      const named = box?.getAttribute("aria-label") || box?.querySelector("legend")?.textContent;
      field.label = clean(named) || nearby(group[0].closest("label") || group[0]);
      if (NEVER.test(`${field.label} ${field.name}`)) continue;
      nodes.push(group);
      fields.push(field);
      continue;
    }
    if (type === "select") {
      field.options = [...node.options].map(o => ({ value: o.value, text: clean(o.textContent) }));
      field.filled = node.selectedIndex > 0 && !!node.value;
    }
    if (type === "file") field.accept = node.accept || "";
    if (NEVER.test(`${field.label} ${field.name} ${field.htmlId} ${field.placeholder}`)) continue;
    nodes.push(node);
    fields.push(field);
  }
  globalThis.__cabinetNodes = nodes;
  return fields;
}

function fillPage(items) {
  const nodes = globalThis.__cabinetNodes || [];
  const tell = (node, ...types) => types.forEach(t => node.dispatchEvent(new Event(t, { bubbles: true })));
  return items.map(({ id, value, file }) => {
    let node = nodes[id];
    try {
      if (Array.isArray(node)) {
        const choice = node.find(r => r.value === value);
        if (!choice?.isConnected) return { id, ok: false };
        choice.click();
        return { id, ok: choice.checked };
      }
      if (!node?.isConnected) return { id, ok: false };
      if (file) {
        const bytes = Uint8Array.from(atob(file.base64), c => c.charCodeAt(0));
        const transfer = new DataTransfer();
        transfer.items.add(new File([bytes], file.name, { type: file.type }));
        node.files = transfer.files;
        tell(node, "input", "change");
        return { id, ok: true };
      }
      // The native setter makes frameworks such as React notice the change.
      const proto = { INPUT: HTMLInputElement, SELECT: HTMLSelectElement, TEXTAREA: HTMLTextAreaElement }[node.tagName].prototype;
      node.focus();
      Object.getOwnPropertyDescriptor(proto, "value").set.call(node, value);
      tell(node, "input", "change");
      node.blur();
      return { id, ok: node.value === value };
    } catch {
      return { id, ok: false };
    }
  });
}
