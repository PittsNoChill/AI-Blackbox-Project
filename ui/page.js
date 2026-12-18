"use strict";
const $ = id => document.getElementById(id), key = document.querySelector("meta[name=gate-key]").content;
const KINDS = { instructions: "Coding instructions", memory: "Memory the gate picked", code: "Project code", attempt: "Last rejected files", message: "Your message" };
// Measured with Qwen4 35B on a 16 GB graphics card, coding questions through the gate, about 8,000-10,000 tokens read. Yours will differ.
const SIZES = [[61440, "60k", "about 50 s a question, writing 53 tokens a second"], [102400, "100k", "about 45 s a question, writing 50 tokens a second"], [204800, "200k", "about 70 s a question, writing 45 tokens a second"]];
let state = null, project = null, shown = null, watching = null;
const num = n => Number(n || 0).toLocaleString("en-US");

function el(tag, props = {}, ...kids) { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k !== null && k !== undefined)); return e; }
async function api(path, body) {
  const r = await fetch(path, { method: body ? "POST" : "GET", headers: { "X-Gate-Key": key, "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const d = await r.json().catch(() => ({ error: "The program gave no answer." }));
  if (!r.ok) throw new Error(d.error || "Something went wrong.");
  return d;
}
function say(text, bad = false) { $("notice").textContent = text; $("notice").classList.toggle("bad", bad); $("notice").hidden = !text; }
const guard = fn => async (...a) => { try { say(""); await fn(...a); } catch (e) { say(e instanceof TypeError ? "The Context Gate program can't be reached. Is it still running?" : e.message, true); } };
function ask(text, yes) {
  $("ask-text").textContent = text; $("ask-yes").textContent = yes; $("ask").showModal();
  return new Promise(done => { const end = v => { $("ask").onclose = null; $("ask").close(); done(v); }; $("ask-yes").onclick = () => end(true); $("ask-no").onclick = () => end(false); $("ask").onclose = () => done(false); });
}

async function refresh() {
  state = await api("/api/state");
  if (!project || !state.projects.some(p => p.name === project)) project = state.waiting?.project || (state.job && !state.job.done ? state.job.project : null) || state.projects[0]?.name || null;
  const busy = !!(state.job && !state.job.done);
  $("memory-kind").textContent = state.live ? "Using the LIVE memory" : "Using its own copy of the memory. The live one is not touched.";
  $("memory-kind").classList.toggle("live", state.live);
  $("projects").replaceChildren(...state.projects.map(p => {
    const b = el("button", { type: "button", onclick: guard(() => open(p.name)) }, p.name, el("span", { className: "meta", textContent: `${num(p.records)} ${p.records === 1 ? "memory" : "memories"}${p.code ? ", has code" : ""}${p.context_files ? `, ${p.context_files} context file${p.context_files === 1 ? "" : "s"}` : ""}` }));
    b.setAttribute("aria-current", p.name === project); return el("li", {}, b);
  }));
  const ai = state.ai, outside = ai.use === "api";
  $("ai-local").setAttribute("aria-pressed", !outside); $("ai-outside").setAttribute("aria-pressed", outside); $("ai-local").disabled = $("ai-outside").disabled = $("ai-save").disabled = busy;
  $("ai-note").textContent = outside ? `${ai.model} at ${ai.host}. Click Outside AI to change it.` : `${state.model}, on your own computer. Nothing leaves it.`;
  $("goes-to").hidden = !outside; $("goes-to").textContent = outside ? `Your message and the memory the gate picks for it go to ${ai.host}. It may charge for each message.` : "";
  $("window-choices").replaceChildren(...SIZES.map(([n, label]) => {
    const b = el("button", { type: "button", textContent: label, disabled: busy, onclick: guard(() => setWindow(n)) }); b.setAttribute("aria-pressed", n === state.window); return b;
  }));
  if (document.activeElement !== $("window-typed")) $("window-typed").value = num(state.window);
  const known = SIZES.find(s => s[0] === state.window);
  $("window-note").textContent = outside ? "This is for the local model. The outside AI has its own limit." : (known ? `Measured on our computer: ${known[2]}.` : state.window < 61440 ? "Smaller than 60k has not been tested." : "This size has not been measured.") + " It applies to this page only. After a change, the next message takes a few seconds longer while the model loads.";
  $("project-name").textContent = project || "Add a project to start";
  $("undo").disabled = busy || !state.undo; $("undo").title = state.undo ? `Takes back: ${state.undo.label} (${state.undo.project})` : "Nothing to undo";
  $("clear").disabled = busy || !project; $("send").disabled = busy || !project || !!state.waiting; $("text").disabled = !project;
  showDecision(state.waiting);
  if (busy) watch(state.job);
}
async function open(name) { if (name !== project) shown = null; project = name; $("editor").hidden = true; await refresh(); await history(); await files(); }
function aiService() {                        // the form follows the picked service
  const s = state.ai.services.find(x => x.id === $("ai-service").value), own = state.ai.service === s.id ? state.ai : null, has = s.address ? s.has_key : !!own?.has_key;
  $("ai-address-row").hidden = !!s.address; $("ai-address").value = own && !s.address ? own.address : ""; $("ai-model").value = own ? own.model : "";
  $("ai-key").value = ""; $("ai-key").placeholder = has ? "Saved. Leave empty to keep it" : "Paste your key here"; $("ai-forget").hidden = !(own && own.has_key); $("ai-models").replaceChildren(); $("ai-checked").textContent = "";
}
const aiForm = () => ({ service: $("ai-service").value, address: $("ai-address").value, key: $("ai-key").value, model: $("ai-model").value });
async function setWindow(n) { await api("/api/window", { window: n }); await refresh(); }

function text(body) {                         // code blocks as code, everything else as plain text
  const out = el("div", { className: "bubble" });
  body.split(/^```[^\n]*\n([\s\S]*?)^```[ \t]*$/m).forEach((s, i) => { if (i % 2) out.append(el("pre", { textContent: s.replace(/\n$/, "") })); else if (s.trim()) s.trim().split(/\*\*([^*\n]+)\*\*/).forEach((p, k) => out.append(k % 2 ? el("strong", { textContent: p }) : p)); });
  return out;
}
async function history() {
  if (!project) { $("chat").replaceChildren(); return; }
  const { turns } = await api("/api/history?project=" + encodeURIComponent(project));
  $("chat").replaceChildren(...(turns.length ? turns.map(t => el("div", { className: "turn" },
    t.user ? el("div", { className: "bubble you", textContent: t.user }) : null, t.reply ? text(t.reply) : null,
    t.result ? el("details", {}, el("summary", { textContent: "Build result" }), el("div", { className: "sent-text", textContent: t.result })) : null,
    el("div", { className: "meta" }, t.at ? new Date(t.at).toLocaleString() : "", t.sent ? el("button", { type: "button", textContent: "What was sent", onclick: guard(() => sent(t.exchange_id)) }) : null)))
    : [el("p", { className: "hint", textContent: "Nothing here yet. Write the first message below." })]));
  $("chat").scrollTop = $("chat").scrollHeight;
  const last = turns.filter(t => t.sent).pop();
  if (shown === null && last) await sent(last.exchange_id, false); else if (!last && shown === null) $("pane-sent").replaceChildren(el("p", { className: "hint", textContent: "After a message, this shows how full the window is and the exact text the model was given." }));
}

async function sent(id, front = true) {
  const { info, parts } = await api("/api/sent?exchange=" + encodeURIComponent(id)); shown = id;
  const share = 100 * info.prompt_tokens / info.window, free = Math.max(0, info.window - info.prompt_tokens - info.reply_room), bar = el("div", { className: "bar" }), list = el("div", { className: "key" });
  bar.setAttribute("role", "img"); bar.setAttribute("aria-label", info.outside ? `${num(info.prompt_tokens)} tokens sent` : `${num(info.prompt_tokens)} of ${num(info.window)} tokens used`);
  const row = (k, label, n) => list.append(el("i", { className: "k-" + k }), el("span", { textContent: label }), el("b", { textContent: num(n) }));
  for (const k of Object.keys(KINDS)) if (info.used[k]) { const s = el("span", { className: "k-" + k }); s.style.flexGrow = info.used[k]; bar.append(s); row(k, KINDS[k], info.used[k]); }
  if (!info.outside) {                         // how much of its window an outside AI has left is not known here
    const room = el("span", { className: "k-room" }); room.style.flexGrow = info.reply_room; bar.append(room); row("room", "Kept for the reply", info.reply_room);
    const f = el("span"); f.style.flexGrow = free; bar.append(f); row("free", "Free", free);
  }
  const secs = (info.read_s || 0) + (info.load_s || 0);
  $("pane-sent").replaceChildren(...[
    el("p", { textContent: info.outside ? `${num(info.prompt_tokens)} tokens sent to ${info.outside} (${info.model}).` : `${num(info.prompt_tokens)} of ${num(info.window)} tokens sent, ${share < 1 ? "under 1" : share.toFixed(0)}% of the window.` }), bar, list,
    info.used.memory || info.older === 0 ? null : el("p", { className: "warn", textContent: "The gate found nothing in memory for this message. It matches words, not meaning, so try the words you used before, for example GPU instead of graphics card." }),
    el("p", { className: "meta", textContent: info.outside ? `${info.counted ? "The total is the service's own count" : "The service gave no count, so the total is an estimate"}; the split is an estimate. The answer took ${Number(info.seconds || 0).toFixed(0)} s` + (info.reply_tokens ? ` and ${num(info.reply_tokens)} tokens, its thinking included.` : ".") + (info.done_reason === "length" ? " The reply was cut off at its size limit." : "") : `The total is the model's own count; the split is an estimate. Loading and reading took ${secs.toFixed(0)} s` + (info.tokens_per_second ? `, and it wrote ${num(info.reply_tokens)} tokens at ${Math.round(info.tokens_per_second)} a second.` : ".") + (info.done_reason === "length" ? " The reply was cut off at its size limit." : "") }),
    ...parts.map((p, i) => { const d = el("details", {}, el("summary", { textContent: `${i + 1}. ${KINDS[p.kind]}, ${num(p.tokens)} tokens` }), el("div", { className: "sent-text", textContent: p.content })); return d; })].filter(Boolean));
  if (front) tab("sent");
}

function showDecision(w) {
  const box = $("decision"); box.hidden = !w; if (!w) { box.replaceChildren(); return; }
  const b = w.build, t = w.tests, broken = t && (!t.built || t.errors.length > 0), diff = el("pre");
  for (const line of w.diff.split("\n")) diff.append(el("span", { className: /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : "", textContent: line + "\n" }));
  const decide = v => guard(async () => { let d; try { d = await api("/api/decide", { approve: v }); } finally { await refresh(); } await history(); say(d.decision === "applied" ? "The files were written to the project." : "The files were not used."); });
  box.replaceChildren(el("strong", { textContent: `${w.project}: ${w.files.length + w.deletes.length} ${w.files.length + w.deletes.length === 1 ? "file" : "files"} waiting for your decision` }),
    el("p", {}, [...w.files, ...w.deletes.map(d => d + " (delete)")].join(", ")),
    b ? el("p", { className: b.ok && !broken ? "ok" : "bad", textContent: b.ok ? "It builds." + (broken ? (t.built ? " Your tests did not finish: " : " Your tests do not build: ") + t.errors.slice(0, 3).join(" | ") : t ? ` Your tests: ${t.passed} of ${t.total} passed.` : "") : "It does not build: " + b.errors.slice(0, 3).join(" | ") }) : null,
    el("div", { className: "row" }, el("button", { id: "approve", type: "button", textContent: "Approve and write files", onclick: decide(true) }), el("button", { type: "button", textContent: "Reject", onclick: decide(false) })),
    el("details", {}, el("summary", { textContent: "Show the changes" }), diff));
}

function watch(job) {
  if (watching === job.id) return; watching = job.id;
  let turn = null; const line = el("div", { className: "meta" });
  if (job.project === project) { turn = el("div", { className: "turn" }, el("div", { className: "bubble you", textContent: job.text }), line); $("chat").append(turn); $("chat").scrollTop = $("chat").scrollHeight; }
  const tick = async () => {
    let j; try { j = await api("/api/job?id=" + job.id); } catch (e) { watching = null; say("The Context Gate program can't be reached. Is it still running?", true); return; }
    if (!j.done) { line.textContent = `The model is working, ${j.seconds} s`; setTimeout(tick, 1000); return; }
    watching = null;
    if (j.error) { say(j.error, true); if (!$("text").value) $("text").value = job.text; } else if (job.project === project) shown = null;
    await refresh(); await history();
  };
  tick();
}

function tab(name) { for (const n of ["sent", "files"]) { $("pane-" + n).hidden = n !== name; $("tab-" + n).setAttribute("aria-selected", n === name); } }
async function files() {
  if (!project) return;
  const d = await api("/api/files?project=" + encodeURIComponent(project));
  $("files").replaceChildren(...(d.files.length ? d.files.map(f => el("li", {}, el("span", {}, f.name, el("span", { className: "meta", textContent: ` about ${num(f.tokens)} tokens` })),
    el("button", { type: "button", textContent: "Edit", onclick: guard(async () => edit(f.name, (await api(`/api/file?project=${encodeURIComponent(project)}&name=${encodeURIComponent(f.name)}`)).text)) }),
    el("button", { type: "button", textContent: "Remove", onclick: guard(async () => { if (await ask(`Remove "${f.name}"? It goes to the trash folder.`, "Remove")) { await api("/api/file/remove", { project, name: f.name }); await files(); await refresh(); } }) })))
    : [el("li", { className: "hint", textContent: "No files yet." })]));
}
function edit(name, body) { $("editor").hidden = false; $("file-name").value = name; $("file-name").readOnly = !!name; $("file-text").value = body; (name ? $("file-text") : $("file-name")).focus(); }

$("composer").onsubmit = e => { e.preventDefault(); guard(async () => { const t = $("text").value; if (!t.trim() || $("send").disabled) return; $("send").disabled = true; try { await api("/api/message", { project, text: t, coding: $("coding").checked }); $("text").value = ""; } finally { await refresh(); } })(); };
$("text").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); } };
$("new-project").onsubmit = e => { e.preventDefault(); guard(async () => { const d = await api("/api/project", { name: $("new-name").value }); $("new-name").value = ""; await open(d.name); })(); };
$("window-form").onsubmit = e => { e.preventDefault(); guard(async () => { const m = $("window-typed").value.trim().match(/^(\d[\d, ]*)(k?)$/i); if (!m) throw new Error("Type a number of tokens, for example 80000 or 80k."); await setWindow(Number(m[1].replace(/[, ]/g, "")) * (m[2] ? 1024 : 1)); })(); };
$("ai-local").onclick = guard(async () => { $("ai-form").hidden = true; if (state.ai.use === "api") await api("/api/ai/local", {}); await refresh(); });
$("ai-outside").onclick = () => { $("ai-service").replaceChildren(...state.ai.services.map(s => el("option", { value: s.id, textContent: s.name }))); $("ai-service").value = state.ai.service; aiService(); $("ai-form").hidden = false; $("ai-service").focus(); };
$("ai-service").onchange = aiService; $("ai-cancel").onclick = () => { $("ai-key").value = ""; $("ai-form").hidden = true; };
$("ai-check").onclick = guard(async () => { $("ai-check").disabled = true; $("ai-checked").textContent = "Checking..."; try { const d = await api("/api/ai/check", aiForm()); $("ai-models").replaceChildren(...d.models.map(m => el("option", { value: m }))); $("ai-checked").textContent = `${d.host} answered with ${num(d.models.length)} ${d.models.length === 1 ? "model" : "models"}. Start typing in the Model box to pick one.`; } catch (e) { $("ai-checked").textContent = ""; throw e; } finally { $("ai-check").disabled = false; } });
$("ai-form").onsubmit = e => { e.preventDefault(); guard(async () => {
  const f = aiForm(), s = state.ai.services.find(x => x.id === f.service), to = s.address ? s.name : f.address.trim();
  if (!await ask(`From now on, your messages and what the gate picks from your memory go to ${to}. It may charge for each message, and its own privacy rules apply. The gate's memory itself stays on your computer.`, "Save and use")) return;
  await api("/api/ai/outside", f); $("ai-key").value = ""; $("ai-form").hidden = true; await refresh(); })(); };
$("ai-forget").onclick = guard(async () => { if (!await ask("Remove the saved key? The local model will answer again.", "Remove key")) return; await api("/api/ai/forget", {}); $("ai-form").hidden = true; await refresh(); say("The key is removed."); });
$("undo").onclick = guard(async () => { if (!state.undo) return; if (!await ask(`Take back the last step? "${state.undo.label}" in ${state.undo.project}. This can't be redone.`, "Undo")) return; const d = await api("/api/undo", {}); shown = null; project = d.undone.project; await open(project); say(`Taken back: ${d.undone.label}`); });
$("clear").onclick = guard(async () => { if (!await ask(`Clear everything the gate remembers in "${project}", and its code? Undo can bring it back. Context files stay.`, "Clear project")) return; await api("/api/clear", { project }); shown = null; await open(project); say("The project is empty. Undo brings it back."); });
$("tab-sent").onclick = () => tab("sent"); $("tab-files").onclick = () => tab("files");
$("file-new").onclick = () => edit("", ""); $("file-cancel").onclick = () => { $("editor").hidden = true; };
$("file-pick").onchange = guard(async () => { const f = $("file-pick").files[0]; $("file-pick").value = ""; if (!f) return; if (f.size > 2e6) throw new Error("A context file must be text, up to 2 MB."); edit("", await f.text()); $("file-name").value = f.name; });
$("editor").onsubmit = e => { e.preventDefault(); guard(async () => { const name = $("file-name").value.trim(); if (!$("file-name").readOnly && [...$("files").querySelectorAll("li > span")].some(s => s.firstChild.textContent === name) && !await ask(`"${name}" already exists. Replace it? The old one goes to the trash folder.`, "Replace")) return; await api("/api/file/save", { project, name, text: $("file-text").value }); $("editor").hidden = true; await files(); await refresh(); })(); };
guard(async () => { await refresh(); await history(); await files(); })();
