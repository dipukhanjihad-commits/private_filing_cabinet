"use strict";
const SERVER = "http://127.0.0.1:5000";
const $ = id => document.getElementById(id);
let tabId, data, rows = [];

function say(text, bad = false) {
  $("message").textContent = text;
  $("message").className = bad ? "bad" : "";
  $("message").hidden = !text;
}
async function get(path) {
  let reply;
  try { reply = await fetch(SERVER + path, { cache: "no-store" }); }
  catch { throw new Error("The filing cabinet is not running. Open start.vbs, then try again."); }
  if (!reply.ok) throw new Error((await reply.json().catch(() => ({}))).error || `The filing cabinet answered ${reply.status}`);
  return reply;
}
function option(value, text) {
  const node = document.createElement("option");
  node.value = value;
  node.textContent = text;
  return node;
}
const mask = value => value.length > 4 ? "•••• " + value.slice(-3) : "••••";

async function start() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  tabId = tab.id;
  $("site").textContent = tab.url ? new URL(tab.url).host : "";
  const remembered = (await chrome.storage.local.get("person")).person ?? "self";
  await load(remembered).catch(() => load("self"));
  let frames;
  try { frames = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: scanPage }); }
  catch { throw new Error("This page cannot be filled. Browser pages and the extension store are off limits."); }
  rows = frames.flatMap(f => (f.result ?? []).map(field => ({ field, frameId: f.frameId })));
  render();
}

async function load(person) {
  data = await (await get(`/api/fill?person=${encodeURIComponent(person)}`)).json();
  $("person").replaceChildren(...data.persons.map(p => option(p, p[0].toUpperCase() + p.slice(1))));
  $("person").value = data.person;
}

function render() {
  for (const row of rows) {
    const { field } = row;
    if (field.type === "file") {
      const doc = Matcher.bestDocument(field, data.documents);
      row.choice = doc ? String(data.documents.indexOf(doc)) : "";
    } else {
      const best = Matcher.bestFact(field, data.facts);
      row.choice = best?.fact.key ?? "";
      row.part = best?.part ?? null;
      row.suggested = row.choice;
    }
    row.on = !!row.choice && !field.filled;
  }
  // Matches first; fields nothing fits are still listed, so they can be chosen by hand.
  const order = [...rows].sort((a, b) => !!b.choice - !!a.choice);
  $("fields").replaceChildren(...order.map(draw));
  $("footer").hidden = !rows.length;
  if (!rows.length) say("No form fields were found on this page.");
  else if (!data.facts.length && !data.documents.length) say(`Nothing is saved for "${data.person}" yet. Fill in the Profile tab of the filing cabinet first.`, true);
  else say("Check the list, then press Fill. The form is never submitted for you.");
  update();
}

function draw(row) {
  const { field } = row;
  const line = document.createElement("div"), text = document.createElement("div");
  const name = document.createElement("div"), value = document.createElement("div");
  const tick = document.createElement("input"), select = document.createElement("select");
  line.className = "field"; name.className = "name"; tick.type = "checkbox";
  name.textContent = name.title = field.label || field.placeholder || field.name || "Unnamed field";
  if (field.section && field.section !== field.label) name.title += ` (${field.section})`;
  tick.setAttribute("aria-label", `Fill ${name.textContent}`);
  select.setAttribute("aria-label", `Detail for ${name.textContent}`);
  select.append(option("", "Skip"));
  if (field.type === "file") data.documents.forEach((d, i) => select.append(option(String(i), d.label)));
  else data.facts.forEach(f => select.append(option(f.key, f.label)));
  select.value = row.choice;
  select.onchange = () => {
    row.choice = select.value;
    row.on = !!row.choice;
    update();
  };
  tick.onchange = () => { row.on = tick.checked; update(); };
  row.draw = () => {
    row.result = resolve(row);
    const { problem, show, secret } = row.result;
    tick.disabled = !row.choice || !!problem;
    tick.checked = row.on && !tick.disabled;
    value.className = "value" + (problem ? " bad" : "");
    value.textContent = problem || (show && (secret && !$("show").checked ? mask(show) : show)) || (field.filled ? "Already filled in" : "");
    if (field.filled && row.choice && !problem) value.textContent += " (replaces what is there)";
  };
  text.append(name, value);
  line.append(tick, text, select);
  return line;
}

function resolve(row) {
  if (!row.choice) return {};
  if (row.field.type === "file") {
    const doc = data.documents[Number(row.choice)], picked = Matcher.pickFile(row.field.accept, doc);
    return picked ? { ...picked, show: picked.file.filename } : { problem: "This form accepts neither PDF nor this image type" };
  }
  const fact = data.facts.find(f => f.key === row.choice);
  return { ...Matcher.format(row.field, fact, row.choice === row.suggested ? row.part : null), secret: fact.private };
}

const chosen = () => rows.filter(r => r.on && r.choice && !r.result.problem);
function update() {
  rows.forEach(r => r.draw());
  const count = chosen().length;
  $("fill").disabled = !count;
  $("fill").textContent = count === 1 ? "Fill 1 field" : `Fill ${count} fields`;
}

async function readFile({ file, type }) {
  if (file.bytes > 40 * 1024 * 1024) throw new Error(`${file.filename} is too large to attach from here. Add it by hand.`);
  const blob = await (await get(`/storage/${encodeURIComponent(file.filename)}`)).blob();
  const url = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
  return { name: file.filename, type, base64: url.slice(url.indexOf(",") + 1) };
}

async function fill() {
  const todo = chosen(), frames = new Map();
  for (const row of todo) {
    const item = row.field.type === "file" ? { id: row.field.id, file: await readFile(row.result) } : { id: row.field.id, value: row.result.value };
    frames.set(row.frameId, [...(frames.get(row.frameId) ?? []), item]);
  }
  const failed = [];
  for (const [frameId, items] of frames) {
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, func: fillPage, args: [items] });
    for (const r of result) if (!r.ok) failed.push(todo.find(t => t.frameId === frameId && t.field.id === r.id).field);
  }
  const done = todo.length - failed.length;
  const names = failed.map(f => f.label || f.name || "unnamed field").join(", ");
  say(`Filled ${done} of ${todo.length}. Check the page before you submit it.` + (names ? ` Did not take: ${names}.` : ""), !!failed.length);
}

const guarded = action => action().catch(error => say(error.message, true));
$("show").onchange = update;
$("person").onchange = () => guarded(async () => {
  await load($("person").value);
  await chrome.storage.local.set({ person: data.person });
  render();
});
$("fill").onclick = () => guarded(async () => {
  $("fill").disabled = true;
  try { await fill(); } finally { $("fill").disabled = false; }
});
guarded(start);
