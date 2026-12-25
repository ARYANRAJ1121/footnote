// Footnote web client: talks to the FastAPI backend in the same origin.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = { docs: [], docId: null, engine: "auto", answer: null, page: null, pageCount: 0, health: null, polling: null };

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `${res.status} ${res.statusText}`);
  return body;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), 2600);
}

// ------------------------------------------------------------------ boot
async function boot() {
  try {
    state.health = await api("/api/health");
    const pill = $("#enginePill");
    const eng = state.health.default_engine;
    pill.classList.add(eng === "table" ? "table" : "claude");
    $("#engineText").textContent = eng === "claude" ? `Claude · ${state.health.model}`
      : eng === "groq" ? `Groq · ${state.health.model}` : "Table engine · offline";
    pill.title = eng === "table"
      ? "No LLM key set: the deterministic table engine proposes answers; code verifies them."
      : "The LLM proposes answers as structured JSON; code verifies every figure and does the maths.";
  } catch {
    $("#engineText").textContent = "API offline";
  }
  await loadDocs();
  const examples = await api("/api/examples").catch(() => []);
  $("#chips").innerHTML = examples.map((q) => `<button type="button">${esc(q)}</button>`).join("");
  $$("#chips button").forEach((b) => b.addEventListener("click", () => { $("#question").value = b.textContent; ask(); }));
  renderCode("curl");
}

async function loadDocs(selectId) {
  state.docs = await api("/api/documents").catch(() => []);
  const sel = $("#docSelect");
  sel.innerHTML = state.docs.map((d) => {
    const tag = d.status === "ready" ? `${d.page_count} pages` : d.status === "indexing" ? `indexing ${Math.round(d.progress * 100)}%` : "error";
    return `<option value="${esc(d.id)}">${esc(d.title)} — ${tag}${d.sample ? " · sample" : ""}</option>`;
  }).join("");
  state.docId = selectId || state.docId || (state.docs[0] && state.docs[0].id);
  sel.value = state.docId;
  showDocStatus();
}

function currentDoc() { return state.docs.find((d) => d.id === state.docId); }

function showDocStatus() {
  const d = currentDoc();
  const box = $("#docStatus");
  if (!d || d.status === "ready") { box.hidden = true; return; }
  box.hidden = false;
  if (d.status === "error") { box.innerHTML = `Couldn’t index this PDF: ${esc(d.error || "unknown error")}`; return; }
  box.innerHTML = `Reading ${esc(d.filename)}: extracting text, units and tables <span class="bar"><i style="width:${Math.round(d.progress * 100)}%"></i></span> ${Math.round(d.progress * 100)}%`;
  clearTimeout(state.polling);
  state.polling = setTimeout(async () => { await loadDocs(d.id); }, 1500);
}

// ------------------------------------------------------------------- ask
async function ask() {
  const question = $("#question").value.trim();
  if (question.length < 3) { $("#question").focus(); return; }
  const doc = currentDoc();
  if (doc && doc.status !== "ready") { toast("This filing is still being indexed."); return; }
  const btn = $("#askBtn");
  btn.classList.add("busy"); btn.disabled = true;
  try {
    const a = await api("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, document_id: state.docId, engine: state.engine }),
    });
    state.answer = a;
    renderAnswer(a);
  } catch (e) {
    toast(e.message);
  } finally {
    btn.classList.remove("busy"); btn.disabled = false;
  }
}

function renderAnswer(a) {
  $("#empty").hidden = true;
  $("#result").hidden = false;
  const ok = a.status === "verified";
  const comps = a.components || [];
  const checks = (a.checks || []).map((c, i) => `
    <li class="${c.passed ? "ok" : "bad"}" style="animation-delay:${120 + i * 110}ms">
      <span class="ic">${c.passed ? "✓" : "✕"}</span>
      <span><b>${esc(c.name.replace(/_/g, " "))}</b>${esc(c.detail)}</span>
    </li>`).join("");

  let body = "";
  if (ok) {
    const printed = a.operation === "sum" ? comps.map((c) => c.value_text).join(" + ") : comps[0].value_text;
    body = `
      <div class="headline">${esc(a.headline)}</div>
      <div class="full">${esc(a.value_full)}</div>
      <dl class="facts">
        <dt>Page</dt><dd>PDF page <b>${a.page}</b> · printed page ${esc(a.page_label)} · ${esc(a.section)}</dd>
        <dt>Printed</dt><dd><code>${esc(printed)}</code></dd>
        <dt>Unit</dt><dd>${a.unit === "rupees"
          ? `<span class="unit">₹ per share</span> <span class="muted">page header says “${esc(a.unit_text || "")}”, which doesn’t apply to per-share rows</span>`
          : `<span class="unit">${esc(a.unit_label)}</span> <span class="muted">page says “${esc(a.unit_text)}”</span>`}</dd>
        <dt>Row</dt><dd>${esc(comps[0].row_label)}</dd>
        <dt>Column</dt><dd>${columnsHtml(comps)}</dd>
      </dl>
      <div class="eq"><span class="label">Conversion, done in code</span>${esc(a.conversion)}</div>`;
  } else {
    body = `
      <div class="headline unsure">I’m not sure.</div>
      <p class="reason">${esc(a.reason)}</p>
      ${a.page ? `<dl class="facts"><dt>Looked at</dt><dd>PDF page ${a.page} · printed page ${esc(a.page_label)}</dd></dl>` : ""}`;
  }
  $("#answerCard").innerHTML = `
    <span class="status ${ok ? "verified" : "unsure"}">${ok ? "● Verified against the page" : "● Not verified — no guess"}</span>
    <p class="q-echo">${esc(a.question)}</p>
    ${body}
    ${checks ? `<ul class="checks">${checks}</ul>` : ""}
    ${a.explanation && a.explanation !== a.reason ? `<p class="explain">${esc(a.explanation)}</p>` : ""}
    ${(a.notes || []).length ? `<details class="notes"><summary>notes</summary>${a.notes.map(esc).join("<br>")}</details>` : ""}
    <div class="meta"><span>engine: ${esc(a.engine)}</span><span>${a.latency_ms} ms</span><span>doc: ${esc(a.document_id)}</span></div>`;

  $("#result").classList.toggle("solo", !a.page);
  if (a.page) showPage(a.page, comps, a.page_size);
  else { $("#viewer").hidden = true; }
  if (window.innerWidth < 980) $("#result").scrollIntoView({ behavior: "smooth", block: "start" });
}

function columnsHtml(comps) {
  const cols = comps.map((c) => c.column || "");
  if (cols.length < 2) return esc(cols[0]);
  let p = cols[0];
  for (const c of cols) while (p && !c.startsWith(p)) p = p.slice(0, -1);
  p = p.replace(/\S*$/, "").trim();               // cut at a word boundary
  if (p.length < 8) return cols.map(esc).join("<br>");
  return `<span class="muted">${esc(p)}:</span> ${cols.map((c) => `<b>${esc(c.slice(p.length).trim())}</b>`).join(" + ")}`;
}

// ---------------------------------------------------------------- viewer
function showPage(n, comps = [], size = null) {
  const doc = currentDoc();
  state.page = n;
  state.pageCount = doc ? doc.page_count : n;
  $("#viewer").hidden = false;
  const sheet = $("#sheet");
  const img = $("#pageImg");
  sheet.classList.add("loading");
  $("#marks").innerHTML = "";
  $("#viewerTitle").textContent = `PDF page ${n}${state.answer && state.answer.page === n ? " · cited" : ""}`;
  img.onload = () => {
    sheet.classList.remove("loading");
    if (!size || !comps.length || (state.answer && state.answer.page !== n)) return;
    const [W, H] = size;
    $("#marks").innerHTML = comps.filter((c) => c.bbox).map((c, i) => {
      const [x0, y0, x1, y1] = c.bbox;
      const pad = 2;
      return `<div class="mark pulse" data-n="${comps.length > 1 ? i + 1 : "✓"}" style="left:${((x0 - pad) / W) * 100}%;top:${((y0 - pad) / H) * 100}%;width:${((x1 - x0 + pad * 2) / W) * 100}%;height:${((y1 - y0 + pad * 2) / H) * 100}%;animation-delay:${200 + i * 180}ms"></div>`;
    }).join("");
    const first = $(".mark");
    if (first) {
      const wrap = $("#sheetWrap");
      const top = first.offsetTop - wrap.clientHeight / 3;
      wrap.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
    }
  };
  img.src = `/api/documents/${encodeURIComponent(state.docId)}/pages/${n}.png?scale=2`;
}

$("#prevPage").addEventListener("click", () => {
  if (!state.page || state.page <= 1) return;
  const a = state.answer;
  const n = state.page - 1;
  showPage(n, a && a.page === n ? a.components : [], a && a.page_size);
});
$("#nextPage").addEventListener("click", () => {
  if (!state.page || state.page >= state.pageCount) return;
  const a = state.answer;
  const n = state.page + 1;
  showPage(n, a && a.page === n ? a.components : [], a && a.page_size);
});
$("#zoomBtn").addEventListener("click", () => {
  const s = $("#sheet");
  s.classList.toggle("zoom");
  $("#zoomBtn").textContent = s.classList.contains("zoom") ? "Fit" : "Zoom";
});

// ---------------------------------------------------------------- inputs
$("#askForm").addEventListener("submit", (e) => { e.preventDefault(); ask(); });
$("#docSelect").addEventListener("change", (e) => { state.docId = e.target.value; showDocStatus(); });
$$(".seg button").forEach((b) => b.addEventListener("click", () => {
  const need = { claude: "claude", groq: "groq" }[b.dataset.engine];
  if (need && state.health && !state.health[need]) {
    toast(`No ${need === "claude" ? "ANTHROPIC_API_KEY" : "GROQ_API_KEY"} on the server — requests will fall back to the table engine.`);
  }
  $$(".seg button").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-checked", x === b); });
  state.engine = b.dataset.engine;
}));
$("#fileInput").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const maxMb = state.health?.max_upload_mb;
  if (maxMb && f.size > maxMb * 1024 * 1024) {   // the host would reject it before it reaches the app
    toast(`This demo accepts PDFs up to ${maxMb} MB. Run Footnote locally for full-size annual reports.`);
    e.target.value = "";
    return;
  }
  const fd = new FormData();
  fd.append("file", f);
  toast(`Uploading ${f.name}…`);
  try {
    const r = await api("/api/documents", { method: "POST", body: fd });
    await loadDocs(r.id);
    toast(r.status === "ready" ? "Already indexed — ask away." : "Uploaded. Indexing the filing…");
  } catch (err) { toast(err.message); }
  e.target.value = "";
});

// ----------------------------------------------------------------- bench
$("#runBench").addEventListener("click", async () => {
  const btn = $("#runBench");
  btn.disabled = true; btn.textContent = "Running…";
  const tbody = $("#benchTable tbody");
  tbody.innerHTML = `<tr class="placeholder"><td colspan="6">Asking all ten questions and verifying each answer…</td></tr>`;
  try {
    const engine = state.engine === "auto" ? "auto" : state.engine;
    const r = await api(`/api/eval?engine=${engine}`);
    tbody.innerHTML = r.results.map((x, i) => {
      const a = x.answer;
      const expected = x.expect === "unsure" ? "<i>I’m not sure</i>" : `${esc(x.expected_printed)} <span class="muted">${esc(x.expected_unit)}</span>`;
      const got = a.status === "verified" ? `${esc(a.headline)}<span class="why">${esc(a.value_full)}</span>` : `<i>I’m not sure</i>`;
      return `<tr class="row-in" style="animation-delay:${i * 70}ms">
        <td class="num">${esc(x.id)}</td>
        <td>${esc(x.question)}<span class="why">${esc(x.why)}</span></td>
        <td class="num">${expected}</td>
        <td class="num">${got}</td>
        <td class="num">${a.page ? `<button class="linkish" data-q="${esc(x.question)}">p.${a.page}</button>` : "–"}</td>
        <td><span class="pf ${x.passed ? "pass" : "fail"}">${x.passed ? "PASS" : "FAIL"}</span></td></tr>`;
    }).join("");
    $$("#benchTable .linkish").forEach((b) => b.addEventListener("click", () => {
      $("#question").value = b.dataset.q;
      document.getElementById("ask").scrollIntoView({ behavior: "smooth" });
      ask();
    }));
    $("#scoreNum").textContent = `${r.passed}/${r.total}`;
    $("#scoreSub").textContent = `${r.score}% · ${r.seconds}s · ${r.results[0].answer.engine} engine` + (r.note ? ` (${r.note})` : "");
    $("#ringFill").style.strokeDashoffset = 327 * (1 - r.passed / r.total);
    $("#ringFill").style.stroke = r.passed === r.total ? "var(--green)" : "var(--amber)";
  } catch (e) {
    tbody.innerHTML = `<tr class="placeholder"><td colspan="6">${esc(e.message)}</td></tr>`;
  } finally {
    btn.disabled = false; btn.textContent = "Run again";
  }
});

// ------------------------------------------------------------------ code
const origin = location.origin;
const CODE = {
  curl: () => `<span class="c"># Ask one question, get the figure, the page and the unit</span>
curl -s ${origin}/api/ask \\
  -H <span class="s">"Content-Type: application/json"</span> \\
  -d <span class="s">'{"question": "How much is owed to suppliers for more than a year?"}'</span>

<span class="c"># → { "status": "verified", "headline": "₹69.73 lakh", "value_full": "₹69,73,000",
#     "page": 182, "unit_text": "Amount in Rs. Lac",
#     "conversion": "(45.87 + 7.70 + 16.16) = 69.73 lakh × ₹1,00,000 = ₹69,73,000",
#     "checks": [ {"name": "figure_on_page", "passed": true, ...}, ... ] }</span>`,
  py: () => `<span class="k">import</span> requests

r = requests.post(<span class="s">"${origin}/api/ask"</span>, json={
    <span class="s">"question"</span>: <span class="s">"What was basic earnings per share for 2023-24?"</span>,
})
a = r.json()
<span class="k">if</span> a[<span class="s">"status"</span>] == <span class="s">"verified"</span>:
    print(a[<span class="s">"value_full"</span>], <span class="s">"on page"</span>, a[<span class="s">"page"</span>])   <span class="c"># ₹12.17 on page 191 (plain ₹, not lakhs)</span>
<span class="k">else</span>:
    print(<span class="s">"I'm not sure:"</span>, a[<span class="s">"reason"</span>])`,
  mcp: () => `<span class="c"># stdio: Claude Code / any MCP client runs the server locally</span>
claude mcp add footnote -- python /path/to/footnote/mcp_server.py

<span class="c"># or over HTTP, against this running server</span>
claude mcp add --transport http footnote ${origin}/mcp

<span class="c"># then just ask: "Use footnote to find what Arvind SmartSpaces owes suppliers for over a year"</span>`,
  json: () => `{
  <span class="s">"mcpServers"</span>: {
    <span class="s">"footnote"</span>: {
      <span class="s">"command"</span>: <span class="s">"python"</span>,
      <span class="s">"args"</span>: [<span class="s">"/path/to/footnote/mcp_server.py"</span>],
      <span class="s">"env"</span>: { <span class="s">"ANTHROPIC_API_KEY"</span>: <span class="s">"optional — enables the Claude engine"</span> }
    }
  }
}`,
};
function renderCode(tab) {
  $("#codeText").innerHTML = CODE[tab]();
  $$(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => renderCode(b.dataset.tab)));
$("#copyBtn").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("#codeText").innerText); toast("Copied"); } catch { toast("Copy failed"); }
});

boot();
