"use strict";
const $ = id => document.getElementById(id), key = document.querySelector("meta[name=gate-key]").content;
const KINDS = { instructions: "Coding instructions", rules: "Your rules", memory: "Memory the gate picked", code: "Project code", attempt: "Last rejected files", message: "Your message" };
// Measured with Qwen4 35B on a 16 GB graphics card, coding questions through the gate, about 8,000-10,000 tokens read. Yours will differ.
const SIZES = [[61440, "60k", "About 50 s a question"], [102400, "100k", "About 45 s a question"], [204800, "200k", "About 70 s a question"]];
let state = null, project = null, shown = null, watching = null, clean = "", draft = null, savedRules = "";
const num = n => Number(n || 0).toLocaleString("en-US"), many = (n, one, more) => `${num(n)} ${n === 1 ? one : more}`;
const busy = () => !!(state?.job && !state.job.done), sizeName = n => state.window_ai_default ? "default" : SIZES.find(s => s[0] === n)?.[1] || num(n);
const keep = { get: k => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* the page works without it */ } } };

function el(tag, props = {}, ...kids) { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k !== null && k !== undefined)); return e; }
async function api(path, body) {
  const r = await fetch(path, { method: body ? "POST" : "GET", headers: { "X-Gate-Key": key, "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const d = await r.json().catch(() => ({ error: "The program gave no answer." }));
  if (!r.ok) throw new Error(d.error || "Something went wrong.");
  return d;
}

// ---- messages to the user: in the open window if there is one, otherwise above the conversation
function say(text, wrong = false, action = null) {
  for (const n of document.querySelectorAll(".notice")) n.hidden = true;
  if (!text) return;
  const box = document.querySelector("dialog[open] .notice") || $("notice"); box.classList.toggle("wrong", wrong); box.hidden = false;
  box.replaceChildren(el("span", { textContent: text }), el("span", { className: "row" }, action ? el("button", { type: "button", textContent: action[0], onclick: action[1] }) : null, el("button", { type: "button", className: "quiet", textContent: "OK", onclick: () => { box.hidden = true; } })));
}
const guard = fn => async (...a) => { try { say(""); await fn(...a); } catch (e) { say(e instanceof TypeError ? "The Context Gate program can't be reached. Is its window still open?" : e.message, true); } };
function ask(text, yes) {
  $("ask-text").textContent = text; $("ask-yes").textContent = yes; $("ask").showModal();
  return new Promise(done => { const end = v => { $("ask").onclose = null; $("ask").close(); done(v); }; $("ask-yes").onclick = () => end(true); $("ask-no").onclick = () => end(false); $("ask").onclose = () => done(false); });
}

// ---- everything that follows the program's state
async function refresh() {
  state = await api("/api/state");
  if (!project || !state.projects.some(p => p.name === project)) project = state.waiting?.project || (busy() ? state.job.project : null) || state.projects[0]?.name || null;
  $("projects").replaceChildren(...state.projects.map(p => {
    const facts = [p.records ? many(p.records, "memory", "memories") : "Empty", p.code ? "code" : null, p.context_files ? many(p.context_files, "file", "files") : null].filter(Boolean).join(", ");
    const b = el("button", { type: "button", onclick: guard(() => open(p.name)) }, p.name, el("span", { className: "meta", textContent: facts })); b.setAttribute("aria-current", p.name === project); return el("li", {}, b);
  }));
  const ai = state.ai, outside = ai.use === "api", local = state.model.replace(/:latest$/, "");
  $("ai-now").textContent = outside ? ai.model : "Local model"; $("window-now").textContent = (outside ? ai.host : `${local}, ${sizeName(state.window)} window`) + (state.live ? ". LIVE memory" : "");
  $("ai-local").setAttribute("aria-pressed", !outside); $("ai-outside").setAttribute("aria-pressed", outside); $("ai-local").disabled = $("ai-outside").disabled = $("ai-save").disabled = busy();
  $("ai-local-note").textContent = `${local}, on your own computer. Nothing leaves it.`; $("ai-outside-note").textContent = outside ? `${ai.model} at ${ai.host}. Click to change it.` : "Uses your own key, and may cost money.";
  $("goes-to").classList.toggle("out", outside); const armed = state.projects.find(p => p.name === project)?.rules_once ? "Your rules go along with your next message. " : "";
  $("goes-to").textContent = armed + (outside ? `Your message and the memory picked for it go to ${ai.host}. It may charge for each message.` : state.waiting ? "Approve or reject the files first, then you can send the next message." : "Enter sends. Shift + Enter starts a new line.");
  const own = state.window_ai_default, seen = state.window_seen;
  const choice = (n, label, note) => { const b = el("button", { type: "button", disabled: busy(), onclick: guard(() => setWindow(n)) }, el("strong", { textContent: label }), el("span", { className: "meta", textContent: note })); b.setAttribute("aria-pressed", n === (own ? "default" : state.window)); return b; };
  showApps();
  $("window-choices").replaceChildren(choice("default", "Default", seen ? `Ollama uses ${num(seen)}` : "The size set in Ollama"), ...SIZES.map(s => choice(...s)), ...(own || SIZES.some(s => s[0] === state.window) ? [] : [choice(state.window, num(state.window), state.window < 61440 ? "Under 60k isn't tested" : "Not measured here")]));
  $("window-note").textContent = outside ? "This is for the local model. The outside AI has its own limit." : own ? "The gate asks for no size, so the model uses the one set in Ollama." + (!seen ? " The page shows it after the next message." : seen < 8192 ? ` That is ${num(seen)} tokens now, which is small: replies can break off. Set a larger one in Ollama, or pick a size here.` : "") : "How much the local model can hold at once. After a change, the next message takes a few seconds longer.";
  if (document.activeElement !== $("window-typed")) $("window-typed").value = "";
  $("memory-kind").textContent = state.live ? "This page uses the LIVE memory." : "This page uses its own copy of the memory. The live one isn't touched."; $("memory-kind").classList.toggle("live", state.live);
  $("project-name").textContent = project || "Context Gate";
  const mine = state.projects.find(p => p.name === project); $("rules-open").hidden = !state.has_rules || !project; $("rules-count").textContent = (mine?.rules ? `Rules (${mine.rules})` : "Rules") + (mine?.rules_once ? ": with next message" : ""); $("rules-open").classList.toggle("armed", !!mine?.rules_once);
  showHold();
  $("undo").disabled = busy() || !state.undo; $("undo").title = state.undo ? `Takes back: ${state.undo.label} (${state.undo.project})` : "Nothing to undo";
  if ($("new-start").options.length < 2) $("new-start").append(...(state.starts || []).map(s => el("option", { value: s.id, textContent: s.name })));
  $("save").disabled = busy() || !project || !!state.waiting || !state.projects.some(p => p.name === project && p.records); $("save").title = "Keeps this project as a new save file"; $("saves-open").disabled = !project;
  $("clear").disabled = busy() || !project; $("files-open").disabled = !project; $("text").disabled = !project;
  $("send").disabled = busy() || !project || !!state.waiting; $("send").textContent = busy() ? "Working" : "Send"; $("send").title = state.waiting ? "Approve or reject the files first" : "";
  mode(); showDecision(state.waiting); pending();
  if (busy()) watch(state.job);
}
async function open(name) {
  if (name !== project) { drafts[project] = $("text").value; shown = null; project = name; $("text").value = drafts[name] || ""; grow(); }
  side(false); await refresh(); await history();
}
const drafts = {}, coding = () => keep.get("code:" + project) === "1";
function mode(code) {
  if (code !== undefined) keep.set("code:" + project, code ? "1" : "0");
  $("mode-chat").setAttribute("aria-pressed", !coding()); $("mode-code").setAttribute("aria-pressed", coding());
  $("mode-note").textContent = coding() ? (p => p ? `${p.language} files in the reply are ${p.checked}, then wait for your OK.` : "")(state?.projects.find(p => p.name === project)) : ""; $("text").placeholder = project ? (coding() ? "Describe the code you want" : `Write to ${project}`) : "Add a project first";
}

// ---- a reply as readable text. Everything is added as plain text, so nothing in a reply can run or load
function inline(box, s) { s.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*|(?<![\w*])\*[^\s*](?:[^*\n]*[^\s*])?\*(?![\w*]))/).forEach(p => box.append(/^`.+`$/.test(p) ? el("code", { textContent: p.slice(1, -1) }) : /^\*\*.+\*\*$/.test(p) ? el("strong", { textContent: p.slice(2, -2) }) : /^\*[^\s*].*\*$/.test(p) ? el("em", { textContent: p.slice(1, -1) }) : p)); return box; }
const copyButton = (get, label = "Copy") => { const b = el("button", { type: "button", className: "quiet", textContent: label }); b.onclick = guard(async () => { await navigator.clipboard.writeText(get()); b.textContent = "Copied"; setTimeout(() => { b.textContent = label; }, 1500); }); return b; };
const ITEM = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/, RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/, cells = s => s.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
function reply(body) {
  const out = el("div", { className: "reply" }), L = body.replace(/\r/g, "").split("\n"); let i = 0, name = "";
  const special = k => /^\s*```/.test(L[k]) || /^#{1,6}\s/.test(L[k]) || ITEM.test(L[k]) || /^\s*>/.test(L[k]) || /^\s*([-*_])(\s*\1){2,}\s*$/.test(L[k]) || (L[k].includes("|") && RULE.test(L[k + 1] || "") && L[k + 1].includes("|"));
  while (i < L.length) {
    const s = L[i]; let m;
    if (!s.trim()) { i++; continue; }
    if ((m = s.match(/^\s*```\s*(\S*)/))) {
      const code = []; for (i++; i < L.length && !/^\s*```\s*$/.test(L[i]); i++) code.push(L[i]); i++;
      out.append(el("div", { className: "block" }, el("div", { className: "head" }, el("span", { textContent: name || m[1] || "Text" }), copyButton(() => code.join("\n"))), el("pre", { textContent: code.join("\n") }))); name = ""; continue;
    }
    if ((m = s.match(/^#{1,6}\s+(.*)$/))) {
      const file = m[1].match(/^FILE:\s*`?([^`]+)`?\s*$/); let k = i + 1; while (k < L.length && !L[k].trim()) k++;
      if (file && /^\s*```/.test(L[k] || "")) name = file[1].trim(); else out.append(inline(el("h4"), m[1].replace(/\s#+\s*$/, "")));
      i++; continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(s)) { out.append(el("hr")); i++; continue; }
    if (s.includes("|") && RULE.test(L[i + 1] || "") && L[i + 1].includes("|")) {
      const row = (t, tag) => el("tr", {}, ...cells(t).map(c => inline(el(tag), c))), head = el("thead", {}, row(s, "th")), rows = el("tbody");
      for (i += 2; i < L.length && L[i].includes("|") && L[i].trim(); i++) rows.append(row(L[i], "td"));
      out.append(el("div", { className: "scroll" }, el("table", {}, head, rows))); continue;
    }
    if (ITEM.test(s)) {
      const open = [];                          // the lists we are inside of, outermost first
      for (; i < L.length; i++) {
        if (!L[i].trim()) { let k = i; while (k < L.length && !L[k].trim()) k++; if (k < L.length && ITEM.test(L[k])) continue; break; }
        const t = L[i].match(ITEM);
        if (!t) { if (/^\s+\S/.test(L[i]) && !/^\s*```/.test(L[i])) { inline(open.at(-1).list.lastChild, " " + L[i].trim()); continue; } break; }
        const deep = t[1].replace(/\t/g, "    ").length, kind = /\d/.test(t[2]) ? "OL" : "UL";
        while (open.length > 1 && deep < open.at(-1).deep) open.pop();
        if (!open.length || deep > open.at(-1).deep + 1) { const list = el(kind); if (kind === "OL") list.start = parseInt(t[2], 10); (open.length ? open.at(-1).list.lastChild : out).append(list); open.push({ deep, list }); }
        else if (open.at(-1).list.tagName !== kind) { const list = el(kind); if (kind === "OL") list.start = parseInt(t[2], 10); open.at(-1).list.after(list); open.at(-1).list = list; }
        open.at(-1).list.append(inline(el("li"), t[3]));
      }
      continue;
    }
    if (/^\s*>/.test(s)) { const q = []; for (; i < L.length && /^\s*>/.test(L[i]); i++) q.push(L[i].replace(/^\s*>\s?/, "")); out.append(inline(el("blockquote"), q.join("\n"))); continue; }
    const p = [s]; for (i++; i < L.length && L[i].trim() && !special(i); i++) p.push(L[i]);
    out.append(inline(el("p"), p.join("\n")));
  }
  return out;
}

// ---- the conversation
function when(at) { const d = new Date(at), today = d.toDateString() === new Date().toDateString(); return el("time", { className: "meta", dateTime: at, title: d.toLocaleString(), textContent: d.toLocaleString([], today ? { hour: "numeric", minute: "2-digit" } : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) }); }
const atEnd = () => { $("chat").scrollTop = $("chat").scrollHeight; };
async function history() {
  if (!project) { $("chat").replaceChildren(el("div", { className: "start" }, el("h3", { textContent: "Start with a project" }), el("p", { textContent: "Each project has its own memory." }), el("button", { type: "button", className: "main", textContent: "New project", onclick: () => { side(true); newProject(true); } }))); return; }
  const name = project, { turns } = await api("/api/history?project=" + encodeURIComponent(name)); if (name !== project) return;       // another project was opened meanwhile
  $("chat").replaceChildren(...(turns.length || (busy() && state.job.project === project) ? turns.map(t => el("div", { className: "turn" },
    t.user ? el("div", { className: "you", textContent: t.user }) : null, t.reply ? reply(t.reply) : null,
    t.result ? el("details", {}, el("summary", { textContent: "Build result" }), el("div", { className: "sent-text", textContent: t.result })) : null,
    el("div", { className: "tools" }, t.reply ? copyButton(() => t.reply) : null, t.sent ? el("button", { type: "button", className: "quiet", textContent: "What was sent", onclick: guard(() => !$("details").hidden && shown === t.exchange_id ? details(false) : sent(t.exchange_id)) }) : null, t.rules ? el("span", { className: "tag", textContent: `${many(t.rules, "rule", "rules")} sent` }) : null, t.at ? when(t.at) : null)))
    : [el("div", { className: "start" }, el("h3", { textContent: project }), el("p", { textContent: "Nothing here yet. Tell it the facts and decisions that matter. The gate remembers them and brings back what fits each message." }), el("button", { type: "button", className: "quiet", textContent: "How it works", onclick: () => help() }))]));
  pending(); atEnd();
  if (!$("details").hidden && shown === null) { const last = turns.filter(t => t.sent).pop(); if (last) await sent(last.exchange_id); else details(false); }
}
const clock = el("div", { className: "meta working" }), waitingTurn = el("div", { className: "turn" });
function pending() {                            // the message that is being answered now
  if (!busy() || state.job.project !== project) { waitingTurn.remove(); return; }
  if (!waitingTurn.isConnected) { waitingTurn.replaceChildren(el("div", { className: "you", textContent: state.job.text }), clock); $("chat").querySelector(".start")?.remove(); $("chat").append(waitingTurn); atEnd(); }
}
function watch(job) {
  if (watching === job.id) return; watching = job.id; clock.textContent = "Working on it";
  const tick = async () => {
    let j; try { j = await api("/api/job?id=" + job.id); } catch { watching = null; say("The Context Gate program can't be reached. Is its window still open?", true); return; }
    if (!j.done) { clock.textContent = `Working on it, ${j.seconds} s`; setTimeout(tick, 1000); return; }
    watching = null;
    if (j.error) { say(j.error, true); if (job.project !== project) drafts[job.project] ||= job.text; else if (!$("text").value) { $("text").value = job.text; grow(); } } else if (job.project === project) shown = null;
    await refresh(); await history();
  };
  tick();
}

// ---- what was sent
function details(on) { $("details").hidden = !on; if (!on) shown = null; }
const peek = s => { const l = s.split("\n").map(x => x.trim()).filter(Boolean); return (l.find(x => !/source_id=|^```/.test(x)) || l[0] || "").replace(/^[#>*\-\s]+|\*\*|`/g, "").slice(0, 140); };
async function sent(id) {
  const { info, parts } = await api("/api/sent?exchange=" + encodeURIComponent(id)); shown = id;
  const sized = !info.outside && info.window > 0, share = sized ? 100 * info.prompt_tokens / info.window : 0, left = Math.max(0, info.window - info.prompt_tokens), kept = Math.min(info.reply_room, left), free = left - kept, bar = el("div", { className: "bar" }), list = el("div", { className: "key" });
  bar.setAttribute("role", "img"); bar.setAttribute("aria-label", !sized ? `${num(info.prompt_tokens)} tokens sent` : `${num(info.prompt_tokens)} of ${num(info.window)} tokens used`);
  const row = (k, label, n) => list.append(el("i", { className: "k-" + k }), el("span", { textContent: label }), el("b", { textContent: num(n) }));
  for (const k of Object.keys(KINDS)) if (info.used[k]) { const s = el("span", { className: "k-" + k }); s.style.flexGrow = info.used[k]; bar.append(s); row(k, KINDS[k], info.used[k]); }
  if (sized) {                                 // how much of its window an outside AI has left is not known here
    const room = el("span", { className: "k-room" }); room.style.flexGrow = kept; bar.append(room); row("room", "Kept for the reply", kept);
    const f = el("span"); f.style.flexGrow = free; bar.append(f); row("free", "Free", free);
  }
  const secs = (info.read_s || 0) + (info.load_s || 0), cut = info.done_reason === "length" ? " The reply was cut off at its size limit." : "", items = []; let kind = null;
  for (const p of parts) {
    if (p.kind !== kind) { kind = p.kind; items.push(el("h3", { textContent: KINDS[kind] })); }
    const lines = p.kind === "rules" ? p.content.split("\n").filter(x => /^\d+\. /.test(x)).map(x => x.replace(/^\d+\. /, "")) : null;      // the rules part: say how many, and the first one
    items.push(el("details", { className: "part" }, el("summary", {}, el("span", { textContent: lines ? `${many(lines.length, "rule", "rules")}: ${lines[0] || ""}`.slice(0, 140) : peek(p.content) }), el("span", { className: "meta", textContent: num(p.tokens) })), el("div", { className: "sent-text", textContent: p.content })));
  }
  $("pane-sent").replaceChildren(...[
    el("p", { className: "big" }, el("strong", { textContent: many(info.prompt_tokens, "token", "tokens") }), info.outside ? ` to ${info.outside} (${info.model})` : !sized ? ". Ollama didn't say how large its window is." : `, ${share < 1 ? "under 1" : share.toFixed(0)}% of the window`), bar, list,
    !("rules_asked" in info) ? null : info.rules_sent ? (info.rules_left_out ? el("p", { className: "meta", textContent: `${many(info.rules_left_out, "of your rules", "of your rules")} already stood in this request word for word and ${info.rules_left_out === 1 ? "was" : "were"} not added again.` }) : null)
      : el("p", { className: info.rules_asked ? "warn" : "meta", textContent: info.rules_asked ? "You asked for your rules with this message. Each of them already stood in the request word for word, so none was added." : "Your rules were not sent with this message." }),
    info.used.memory || info.older === 0 ? null : el("p", { className: "warn", textContent: "The gate found nothing in memory for this message. It matches words, not meaning, so try the words you used before, for example GPU instead of graphics card." }),
    ...items,
    el("p", { className: "meta", textContent: info.outside ? `${info.counted ? "The total is the service's own count" : "The service gave no count, so the total is an estimate"}; the split is an estimate. The answer took ${Number(info.seconds || 0).toFixed(0)} s` + (info.reply_tokens ? ` and ${num(info.reply_tokens)} tokens, its thinking included.` : ".") + cut
      : `Loading and reading took ${secs.toFixed(0)} s` + (info.tokens_per_second ? `, and it wrote ${num(info.reply_tokens)} tokens at ${Math.round(info.tokens_per_second)} a second.` : ".") + cut + " The total is the model's own count; the split is an estimate." })].filter(Boolean));
  $("details").hidden = false;
}

// ---- files that wait for a decision
function showDecision(w) {
  const box = $("decision"); box.hidden = !w; if (!w) { box.replaceChildren(); return; }
  const b = w.build, t = w.tests, broken = t && (!t.built || t.errors.length > 0), n = w.files.length + w.deletes.length, diff = el("pre");
  for (const line of w.diff.split("\n")) diff.append(el("span", { className: /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : "", textContent: line + "\n" }));
  const decide = v => guard(async () => { for (const x of box.querySelectorAll("button")) x.disabled = true; let d; try { d = await api("/api/decide", { approve: v }); } finally { await refresh(); } await history(); say(d.decision === "applied" ? "The files were written to the project." : "The files were not used."); });
  box.replaceChildren(el("strong", { textContent: `${many(n, "file waits", "files wait")} for your OK${w.project === project ? "" : ` in ${w.project}`}` }),
    el("p", {}, [...w.files, ...w.deletes.map(d => d + " (delete)")].join(", "), ...(b ? [el("br"), el("span", { className: b.checked === false ? "meta" : b.ok && !broken ? "ok" : "bad", textContent: b.checked === false ? `Not checked: ${b.note || "no files"}` : b.ok ? (b.label || "It builds.") + (broken ? (t.built ? " Your tests did not finish: " : " Your tests do not build: ") + t.errors.slice(0, 3).join(" | ") : t ? ` Your tests: ${t.passed} of ${t.total} passed.` : "") : (b.label && b.label !== "It builds." ? "It has errors: " : "It does not build: ") + b.errors.slice(0, 3).join(" | ") })] : [])),
    el("div", { className: "row" }, el("button", { type: "button", className: "main", textContent: "Approve and write files", onclick: decide(true) }), el("button", { type: "button", textContent: "Reject", onclick: decide(false) })),
    el("details", {}, el("summary", { textContent: "Show the changes" }), diff));
}

// ---- context files
async function files() {
  const d = await api("/api/files?project=" + encodeURIComponent(project));
  $("files").replaceChildren(...(d.files.length ? d.files.map(f => el("li", {}, el("span", {}, f.name, el("span", { className: "meta", textContent: ` about ${num(f.tokens)} tokens` })),
    el("button", { type: "button", className: "quiet", textContent: "Edit", onclick: guard(async () => edit(f.name, (await api(`/api/file?project=${encodeURIComponent(project)}&name=${encodeURIComponent(f.name)}`)).text)) }),
    el("button", { type: "button", className: "quiet bad", textContent: "Remove", onclick: guard(async () => { if (await ask(`Remove "${f.name}"? It goes to the trash folder.`, "Remove")) { await api("/api/file/remove", { project, name: f.name }); await files(); await refresh(); } }) })))
    : [el("li", { className: "meta", textContent: "No files in this project yet." })]));
}
function edit(name, body, suggested = "") { $("files-list").hidden = true; $("editor").hidden = false; $("file-name").value = name || suggested; $("file-name").readOnly = !!name; $("file-text").value = body; clean = name ? body : ""; (name || suggested ? $("file-text") : $("file-name")).focus(); }
const unsaved = () => !$("editor").hidden && $("file-text").value !== clean;
async function leaveEditor() { if (unsaved() && !await ask("Close without saving? Your changes to this file are lost.", "Close without saving")) return false; $("editor").hidden = true; $("files-list").hidden = false; return true; }

// ---- the user's rules. Only this window writes them, and they go out only on the user's button
const tokens = t => Math.ceil(t.length / 4) + 2, ruleData = () => ({ rules: draft.rules.map(r => ({ id: r.id, text: r.text, on: r.on })) });
const rulesChanged = () => !!draft && JSON.stringify(ruleData()) !== savedRules;
function takeRules(d) { draft = d; draft.rules = d.rules.map(r => ({ ...r })); savedRules = JSON.stringify(ruleData()); showRules(); }
function showRules() {
  const d = draft;
  $("rules-file").textContent = d.file;
  $("rules-list").replaceChildren(...(d.rules.length ? d.rules.map((r, i) => {
    const text = el("textarea", { rows: 2, value: r.text, maxLength: d.max_chars, placeholder: "For example: Answer in metric units." }); text.setAttribute("aria-label", `Rule ${i + 1}`);
    const sw = el("input", { type: "checkbox", checked: r.on });
    text.oninput = () => { r.text = text.value; marks(); }; sw.onchange = () => { r.on = sw.checked; marks(); };
    return el("li", {}, text, el("div", { className: "row" }, el("label", { className: "check" }, sw, " On"), el("button", { type: "button", className: "quiet bad", textContent: "Remove", onclick: () => { d.rules.splice(i, 1); showRules(); } })));
  }) : [el("li", { className: "meta", textContent: "No rules yet." })]));
  $("rule-add").disabled = d.rules.length >= d.max_rules;
  const l = d.last, at = l?.at ? new Date(l.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
  $("rules-last").textContent = !l ? "Your rules were never sent in this project."
    : (l.at ? (l.sent ? `Last sent ${at}: ${many(l.sent, "rule", "rules")}` : `Last asked for ${at}: none was added`) + (l.left_out ? `, ${l.left_out} left out because ${l.left_out === 1 ? "it" : "they"} already stood in that request word for word.` : ".") : "Your rules were never sent in this project.")
      + (l.since ? ` ${many(l.since, "message", "messages")} since then went without them.` : "");
  marks();
}
function marks() {                              // what follows every keystroke: the cost, and whether there is something to save
  const d = draft, on = d.rules.filter(r => r.on && r.text.trim()), all = on.reduce((n, r) => n + tokens(r.text.trim()), 0), changed = rulesChanged();
  $("rules-cost").textContent = on.length ? `Sending ${on.length === 1 ? "it" : `all ${num(on.length)}`} takes about ${num(all)} tokens.` : "";
  $("rules-save").disabled = !changed || busy(); $("rules-save").textContent = changed ? "Save rules" : "Saved";
  $("rules-once").disabled = changed || busy() || !on.length; $("rules-once").setAttribute("aria-pressed", !!d.once); $("rules-once").textContent = d.once ? "Your rules go with your next message. Click to cancel" : "Send my rules with my next message";
  $("rules-once-note").textContent = d.once ? "That one message carries them. After it they are not sent again until you press the button again." : changed ? "Save first, then you can send them." : on.length ? "Not switched on: your next message goes without your rules." : "";
  $("rules-once-note").className = d.once ? "ok" : "meta";
}
async function leaveRules() { if (rulesChanged() && !await ask("Close without saving? Your changes to the rules are lost.", "Close without saving")) return false; draft = null; return true; }

// ---- the gate's RAM, and its limit
function showHold() {
  const h = state.hold; $("hold-part").hidden = !h; if (!h) return;
  const n = h.now, mb = x => x >= 10 ? x.toFixed(0) : x.toFixed(1), now = n ? n.now_mb : h.gate_mb, guess = !(n ? n.measured : h.measured);
  $("hold-note").textContent = `The gate takes ${guess ? "about " : ""}${mb(now)} MB of RAM now. Its limit is ${num(h.mb)} MB. `
    + (n ? `About ${mb(n.program_mb)} MB is the program and the page. The rest is what it holds of your projects, ${many(n.held, "entry", "entries")}, and the search tables for them. ` + (n.let_go ? `${many(n.let_go, "entry is", "entries are")} let go for now, the ones sent least and oldest first. They stay on disk and come back when you raise the limit. ` : "") : "")
    + "This isn't the model's window, and it doesn't change how much is sent." + (guess ? " This system doesn't say how much RAM a program takes, so the number is an estimate." : "");
  if (document.activeElement !== $("hold-typed")) $("hold-typed").value = ""; $("hold-typed").placeholder = String(h.mb);
}

// ---- save files
async function saves() {
  const d = await api("/api/saves?project=" + encodeURIComponent(project));
  $("saves-folder").textContent = d.folder; if (d.problem) say(d.problem, true);
  $("saves-list").replaceChildren(...(d.saves.length ? d.saves.map(s => el("li", {}, el("span", {}, s.auto ? "Automatic" : s.name, el("span", { className: "meta", textContent: s.messages === null ? " can't be read" : ` ${s.at ? new Date(s.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : ""}, ${many(s.messages, "message", "messages")}` })),
    el("button", { type: "button", className: "quiet", textContent: "Open", disabled: s.messages === null || busy(), onclick: guard(async () => { if (!await ask(`Put "${project}" back as it was in this file? What came after it is taken out. Undo can bring it back.`, "Open save file")) return; await api("/api/save/open", { project, name: s.name }); $("saves").close(); shown = null; await open(project); say("The project is as it was in the save file.", false, ["Undo", undo]); }) }),
    s.auto ? null : el("button", { type: "button", className: "quiet bad", textContent: "Remove", onclick: guard(async () => { if (await ask(`Remove the save file "${s.name}"? It goes to the trash folder.`, "Remove")) { await api("/api/save/remove", { project, name: s.name }); await saves(); } }) })))
    : [el("li", { className: "meta", textContent: "Nothing saved yet. It starts with your first message." })]));
}
async function saveNow(name) { const d = await api("/api/save", { project, name }); return `Saved as "${d.name}".`; }

// ---- buttons and keys
function side(on) { $("side").classList.toggle("open", on); $("shade").hidden = !on; }
function menu(on) { $("more-list").hidden = !on; $("more").setAttribute("aria-expanded", on); }
function grow() { const t = $("text"); t.style.height = "auto"; t.style.height = t.scrollHeight + "px"; }
function newProject(on) { $("new-project").hidden = !on; $("new-open").hidden = on; if (on) $("new-name").focus(); else { $("new-name").value = ""; $("new-start").value = ""; } }
function showApps() {                          // Settings: a person's own AI apps
  const a = state.apps;
  for (const id of ["apps-on", "apps-more"]) $(id).hidden = !a;
  if (!a) { $("apps-note").textContent = "Close and reopen the Context Gate to use this."; return; }          // an older program is still running
  const on = a.on && !!a.port, names = [...new Set([a.project, ...state.projects.map(p => p.name)])];
  $("apps-note").textContent = a.port ? "Use your normal app. A chat is remembered once you send a second message in it." : "Apps can't reach the gate now, because its address was taken when the program started.";
  $("apps-yes").setAttribute("aria-pressed", on); $("apps-no").setAttribute("aria-pressed", !on); $("apps-yes").disabled = $("apps-no").disabled = !a.port; $("apps-more").hidden = !on;
  $("apps-project").replaceChildren(...names.map(n => el("option", { value: n, textContent: n, selected: n === a.project })));
  $("apps-list").replaceChildren(...a.apps.map(x => { const b = el("input", { type: "checkbox", checked: x.remember }); b.onchange = guard(async () => { try { await api("/api/apps/remember", { name: x.name, on: b.checked }); } finally { await refresh(); } }); return el("li", {}, el("label", {}, b, ` Remember chats from ${x.name}`)); }));
  const base = `http://127.0.0.1:${a.port}`, rows = [["Ollama apps", base], ["Local model, other apps", base + "/v1"], ...a.outside.map(o => [o.name, base + o.path])];
  $("apps-addresses").replaceChildren(...rows.flatMap(([n, u]) => [el("dt", { textContent: n }), el("dd", {}, el("code", { textContent: u }), copyButton(() => u))]));
  $("apps-messages").replaceChildren(...(a.recent.length ? a.recent.map(m => el("li", {}, el("span", {}, el("span", { textContent: m.text || "(no text)" }), el("span", { className: "meta", textContent: `${m.app}. ${m.what}${m.project ? `. Project ${m.project}` : ""}` })), when(m.at),
    m.can_keep ? el("button", { type: "button", textContent: "Keep", onclick: guard(async () => { await api("/api/apps/keep", { id: m.id }); await refresh(); }) }) : null)) : [el("li", { className: "meta", textContent: "Nothing yet." })]));
}
window.addEventListener("focus", async () => {             // back from an app: show what came in
  if (!state || busy() || document.querySelector("dialog[open]")) return;
  const had = JSON.stringify(state.projects); try { await refresh(); if (JSON.stringify(state.projects) !== had) await history(); } catch { /* the next click says it */ }
});
async function setApps(change) { try { await api("/api/apps", change); } finally { await refresh(); } }
async function setWindow(n) { await api("/api/window", { window: n }); $("window-typed").value = ""; await refresh(); }
$("side-open").onclick = () => side(true); $("shade").onclick = () => side(false); $("details-close").onclick = () => details(false);
$("new-open").onclick = () => newProject(true); $("new-name").onkeydown = e => { if (e.key === "Escape") { e.stopPropagation(); newProject(false); $("new-open").focus(); } };
$("new-project").onsubmit = e => { e.preventDefault(); guard(async () => { const d = await api("/api/project", { name: $("new-name").value, start: $("new-start").value || null }); newProject(false); await open(d.name); $("text").focus(); })(); };
$("more").onclick = () => menu($("more-list").hidden);
document.addEventListener("click", e => { if (!e.target.closest(".menu")) menu(false); });
document.addEventListener("keydown", e => { if (e.key !== "Escape" || document.querySelector("dialog[open]")) return; if (!$("more-list").hidden) { menu(false); $("more").focus(); } else if ($("side").classList.contains("open")) side(false); else details(false); });
$("mode-chat").onclick = () => { mode(false); $("text").focus(); }; $("mode-code").onclick = () => { mode(true); $("text").focus(); };
$("text").oninput = grow;
// The reply is watched by its own number: one that is ready, or has failed, before the next look at the state must still be shown.
$("composer").onsubmit = e => { e.preventDefault(); guard(async () => { const t = $("text").value; if (!t.trim() || $("send").disabled) return; $("send").disabled = true; try { const d = await api("/api/message", { project, text: t, coding: coding() }); $("text").value = ""; grow(); watch({ id: d.job, project, text: t }); } finally { await refresh(); } })(); };
$("text").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); } };
const undo = guard(async () => { await refresh(); if (!state.undo) return; if (!await ask(`Take back the last step? "${state.undo.label}" in ${state.undo.project}. This can't be redone.`, "Undo")) return; const d = await api("/api/undo", {}); shown = null; await open(d.undone.project); say(`Taken back: ${d.undone.label}`); });
$("undo").onclick = undo;
$("save").onclick = guard(async () => say(await saveNow(), false, ["Show save files", () => $("saves-open").onclick()]));
$("saves-open").onclick = guard(async () => { menu(false); $("saves").showModal(); await saves(); });
$("saves-form").onsubmit = e => { e.preventDefault(); guard(async () => { const t = await saveNow($("saves-name").value); $("saves-name").value = ""; await saves(); say(t); })(); };
$("clear").onclick = guard(async () => { menu(false); if (!await ask(`Clear everything the gate remembers in "${project}", and its code? Undo can bring it back. Context files and save files stay.`, "Clear project")) return; await api("/api/clear", { project }); shown = null; await open(project); say("The project is empty now.", false, ["Undo", undo]); });

for (const b of document.querySelectorAll("[data-close]")) b.onclick = async () => { const d = b.closest("dialog"); if (d.id === "files-box" ? await leaveEditor() : d.id === "rules-box" ? await leaveRules() : true) d.close(); };
$("rules-box").oncancel = e => { if (rulesChanged()) { e.preventDefault(); leaveRules().then(ok => { if (ok) $("rules-box").close(); }); } };
$("rules-open").onclick = guard(async () => { $("rules-title").textContent = `Rules in ${project}`; $("rules-box").showModal(); takeRules(await api("/api/rules?project=" + encodeURIComponent(project))); });
$("rule-add").onclick = () => { draft.rules.push({ text: "", on: true }); showRules(); $("rules-list").lastChild.querySelector("textarea").focus(); };
$("rules-save").onclick = guard(async () => { const once = draft.once; takeRules(await api("/api/rules", { project, rules: ruleData() })); draft.once = once; marks(); await refresh(); say("The rules are saved. They are sent only when you press the button for it."); });
$("rules-once").onclick = guard(async () => { const d = await api("/api/rules/once", { project, on: !draft.once }); draft.once = d.once; marks(); await refresh(); });
$("hold-form").onsubmit = e => { e.preventDefault(); guard(async () => { const m = $("hold-typed").value.trim().match(/^(\d[\d, ]*)\s*(mb)?$/i); if (!m) throw new Error("Type a limit in MB, for example 100."); await api("/api/hold", { mb: Number(m[1].replace(/[, ]/g, "")) }); $("hold-typed").value = ""; await refresh(); say("Set. It takes effect with your next message."); })(); };
$("files-box").oncancel = e => { if (unsaved()) { e.preventDefault(); leaveEditor().then(ok => { if (ok) $("files-box").close(); }); } };
// ---- help
function help(topic = "steps") { side(false); $("help-" + topic).open = true; $("help").showModal(); $("help").scrollTop = 0; }
for (const d of document.querySelectorAll("#help > details")) d.ontoggle = () => { if (d.open && $("help").open) d.scrollIntoView({ block: "nearest" }); };
for (const b of document.querySelectorAll("#help [data-go]")) b.onclick = guard(async () => { $("help").close(); await $("settings-open").onclick(); $(b.dataset.go).scrollIntoView(); });
$("help-open").onclick = () => help();
$("settings-open").onclick = guard(async () => { side(false); $("ai-form").hidden = true; $("settings").showModal(); await refresh(); });
$("apps-yes").onclick = guard(() => setApps({ on: true })); $("apps-no").onclick = guard(() => setApps({ on: false })); $("apps-project").onchange = guard(() => setApps({ project: $("apps-project").value }));
$("settings").onclose = () => { $("ai-key").value = ""; };
$("window-form").onsubmit = e => { e.preventDefault(); guard(async () => { const m = $("window-typed").value.trim().match(/^(\d[\d, ]*)(k?)$/i); if (!m) throw new Error("Type a number of tokens, for example 80000 or 80k."); await setWindow(Number(m[1].replace(/[, ]/g, "")) * (m[2] ? 1024 : 1)); })(); };
function aiService() {                        // the form follows the picked service
  const s = state.ai.services.find(x => x.id === $("ai-service").value), own = state.ai.service === s.id ? state.ai : null, has = s.address ? s.has_key : !!own?.has_key;
  $("ai-address-row").hidden = !!s.address; $("ai-address").value = own && !s.address ? own.address : ""; $("ai-model").value = own ? own.model : "";
  $("ai-key").value = ""; $("ai-key").placeholder = has ? "Saved. Leave empty to keep it" : "Paste your key here"; $("ai-forget").hidden = !(own && own.has_key); $("ai-models").replaceChildren(); $("ai-checked").textContent = "";
}
const aiForm = () => ({ service: $("ai-service").value, address: $("ai-address").value, key: $("ai-key").value, model: $("ai-model").value });
$("ai-local").onclick = guard(async () => { $("ai-form").hidden = true; if (state.ai.use === "api") await api("/api/ai/local", {}); await refresh(); });
$("ai-outside").onclick = () => { $("ai-service").replaceChildren(...state.ai.services.map(s => el("option", { value: s.id, textContent: s.name }))); $("ai-service").value = state.ai.service; aiService(); $("ai-form").hidden = false; $("ai-service").focus(); };
$("ai-service").onchange = aiService; $("ai-cancel").onclick = () => { $("ai-key").value = ""; $("ai-form").hidden = true; };
$("ai-check").onclick = guard(async () => { $("ai-check").disabled = true; $("ai-checked").textContent = "Checking..."; try { const d = await api("/api/ai/check", aiForm()); $("ai-models").replaceChildren(...d.models.map(m => el("option", { value: m }))); $("ai-checked").textContent = `${d.host} answered with ${many(d.models.length, "model", "models")}. Start typing in the Model box to pick one.`; } catch (e) { $("ai-checked").textContent = ""; throw e; } finally { $("ai-check").disabled = false; } });
$("ai-form").onsubmit = e => { e.preventDefault(); guard(async () => {
  const f = aiForm(), s = state.ai.services.find(x => x.id === f.service), to = s.address ? s.name : f.address.trim();
  if (!await ask(`From now on, your messages and what the gate picks from your memory go to ${to}. It may charge for each message, and its own privacy rules apply. The gate's memory itself stays on your computer.`, "Save and use")) return;
  await api("/api/ai/outside", f); $("ai-key").value = ""; $("ai-form").hidden = true; await refresh(); })(); };
$("ai-forget").onclick = guard(async () => { if (!await ask("Remove the saved key? The local model will answer again.", "Remove key")) return; await api("/api/ai/forget", {}); $("ai-form").hidden = true; await refresh(); say("The key is removed."); });

$("files-open").onclick = guard(async () => { menu(false); $("editor").hidden = true; $("files-list").hidden = false; $("files-title").textContent = `Context files in ${project}`; $("files-box").showModal(); await files(); });
$("file-new").onclick = () => edit("", ""); $("file-cancel").onclick = leaveEditor;
$("file-pick").onchange = guard(async () => { const f = $("file-pick").files[0]; $("file-pick").value = ""; if (!f) return; if (f.size > 2e6) throw new Error("A context file must be text, up to 2 MB."); edit("", await f.text(), f.name); });
$("editor").onsubmit = e => { e.preventDefault(); guard(async () => {
  const name = $("file-name").value.trim(); if (!$("file-name").readOnly && (await api("/api/files?project=" + encodeURIComponent(project))).files.some(f => f.name === name) && !await ask(`"${name}" already exists. Replace it? The old one goes to the trash folder.`, "Replace")) return;
  await api("/api/file/save", { project, name, text: $("file-text").value }); $("editor").hidden = true; $("files-list").hidden = false; await files(); await refresh(); })(); };
guard(async () => { await refresh(); await history(); if (project && matchMedia("(min-width: 761px)").matches) $("text").focus(); })();
