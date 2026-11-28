/* Switchboard: page shell (navigation, theme, data source) and the Call log, A/B test and Safety pages.
   Plain JS, no build step. */
(() => {
  const state = { tab: "home", sourceByTab: { overview: "live", monitor: "synthetic", experiment: "synthetic" }, showNaive: true,
    log: { q: "", outcome: "" } };
  Object.defineProperty(state, "source", {
    get() { return state.sourceByTab[state.tab] || "live"; },
    set(v) { state.sourceByTab[state.tab] = v; },
  });
  const { $, esc, pct, money, secs, shortLabel, when, api, showTip, hideTip, icon } = SB;

  const OUTCOME_CLASS = {
    transferred_buyer: "good", transferred_human: "", not_qualified: "", no_buyer: "warn",
    caller_hung_up: "warn", pre_exposure_hangup: "warn", ended_silence: "warn", abusive: "crit",
    error: "crit", ended_max_duration: "warn", rejected: "warn",
  };
  const FLAG_LABELS = {
    caller_shared_pii: "Caller shared PII (redacted)", bot_repeated_pii: "Bot repeated PII",
    disclosure_missing: "AI disclosure missing", escalated_unclear: "Escalated: misunderstanding",
    emergency_mentioned: "Emergency or crisis mentioned", exit_forced: "Caller wanted out, system ended it",
    off_topic: "Off-topic", unmet_demand: "Wanted a service we don't offer", other_language: "Language we don't serve",
    distress_mentioned: "Caller sounded upset", repeated_line: "Agent repeated itself",
  };
  const armPill = (v) => v ? `<span class="arm arm-${v.toLowerCase()}">${v}</span>` : `<span class="muted">–</span>`;
  Object.assign(SB, { armPill, OUTCOME_CLASS, FLAG_LABELS });

  // --------------------------------------------------------- components
  function hbars(el, items, { total } = {}) {
    if (!items.length) { el.innerHTML = `<div class="empty">No calls yet</div>`; return; }
    const sum = total || items.reduce((a, i) => a + i.count, 0);
    SB.charts.hbars(el, items.map((i) => ({ label: i.label, value: i.count, sub: `${pct(i.count / sum)} of calls` })));
  }

  const noLiveCalls = () => `<div class="empty-state"><span class="ic-wrap">${icon("phone", 24)}</span>
    <h2>No calls of yours yet</h2>
    <p>Make a call on the Live demo page and it shows up here within seconds, with its transcript, the answers collected and the routing decision.</p>
    <div class="row"><a class="btn primary" href="#/talk">${icon("phone", 16)} Start a call</a>
      <button class="btn ghost" data-to-synthetic>Browse the sample history</button></div></div>`;

  function callsTable(el, rows) {
    if (!rows.length) {
      el.innerHTML = `<div class="empty">No calls match.</div>`;
      return;
    }
    el.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>Started</th><th>Caller</th><th>Greeting</th><th>Need</th><th>Outcome</th><th>Business</th>
      <th class="num">Bid</th><th class="num">Length</th><th>Flags</th></tr></thead>
      <tbody>${rows.map((c) => `
        <tr class="click" data-sid="${esc(c.call_sid)}">
          <td class="nowrap">${when(c.started_at)}</td>
          <td class="mono">${esc(c.caller_masked)}${c.channel && c.channel !== "phone" ? ` <span class="muted small">${c.channel === "web_text" ? "typed" : "web voice"}</span>` : ""}</td>
          <td>${armPill(c.variant)}</td>
          <td>${esc(shortLabel(c.vertical_label) || "–")}${c.zone ? ` <span class="muted small">${esc(c.zone)}</span>` : ""}</td>
          <td>${c.status !== "completed" ? `<span class="pill accent">● live now</span>` :
            `<span class="pill ${OUTCOME_CLASS[c.outcome] || ""}">${esc(c.outcome_label)}</span>`}</td>
          <td>${esc(c.buyer_name || "–")}</td>
          <td class="num">${c.payout ? money(c.payout) : "–"}</td>
          <td class="num nowrap">${secs(c.duration_s)}</td>
          <td>${(c.flags || []).map((f) => `<span class="pill warn">${esc(FLAG_LABELS[f] || f)}</span>`).join(" ")}</td>
        </tr>`).join("")}</tbody></table></div>`;
    el.querySelectorAll("tr.click").forEach((tr) => tr.addEventListener("click", () => openCall(tr.dataset.sid)));
  }

  // ------------------------------------------------------------ call log
  let logRows = [];
  function filteredRows() {
    const q = state.log.q.trim().toLowerCase();
    return logRows.filter((c) => (!state.log.outcome || c.outcome === state.log.outcome) && (!q ||
      [c.vertical_label, c.outcome_label, c.buyer_name, c.zone, c.caller_masked, ...(c.flags || []).map((f) => FLAG_LABELS[f] || f)]
        .some((v) => v && String(v).toLowerCase().includes(q))));
  }

  async function renderOverview(quiet = false) {
    const root = $("#calllog");
    const [o, rows] = await Promise.all([
      api(`/api/overview?source=${state.source}`),
      api(`/api/calls?source=${state.source}&limit=${state.source === "live" ? 100 : 300}`),
    ]);
    logRows = rows;
    if (state.source === "live" && !o.total) {
      root.innerHTML = `<div class="card">${noLiveCalls()}</div>`;
      root.querySelector("[data-to-synthetic]").addEventListener("click", () => setSource("synthetic"));
      return;
    }
    const focused = document.activeElement && document.activeElement.id === "log-q";
    if (!quiet || !$("#log-table")) {
      root.innerHTML = `
        <div class="tiles" id="tiles"></div>
        <div class="grid2">
          <div class="card"><h2>How calls ended</h2><div id="chart-outcomes"></div></div>
          <div class="card"><h2>What callers needed</h2><div id="chart-verticals"></div></div>
        </div>
        <div class="card">
          <div class="card-head"><h2>Calls</h2><span class="muted small">${state.source === "live" ? "Refreshes every 5 seconds · " : ""}select a call for its transcript and routing decision</span></div>
          <div class="logbar">
            <label class="search">${icon("search", 15)}<input id="log-q" type="search" placeholder="Search need, buyer, region, flag…" value="${esc(state.log.q)}"></label>
            <select id="log-outcome" class="field"><option value="">All outcomes</option>
              ${o.outcomes.map((x) => `<option value="${esc(x.key)}" ${state.log.outcome === x.key ? "selected" : ""}>${esc(x.label)} (${x.count.toLocaleString()})</option>`).join("")}</select>
            <span class="muted small" id="log-count"></span>
          </div>
          <div id="log-table"></div>
        </div>`;
      $("#log-q").addEventListener("input", (e) => { state.log.q = e.target.value; drawTable(); });
      $("#log-outcome").addEventListener("change", (e) => { state.log.outcome = e.target.value; drawTable(); });
      if (focused) $("#log-q").focus();
    }
    $("#tiles").innerHTML = [
      ["Calls", o.total.toLocaleString(), state.source === "live" ? `${o.today} today${o.in_progress ? ` · ${o.in_progress} on the line now` : ""}` : "over five weeks"],
      ["Qualified transfer rate", pct(o.transfer_rate), `${o.transfers.toLocaleString()} of ${o.exposed.toLocaleString()} calls that heard the greeting`],
      ["Buyer revenue", money(o.revenue), o.revenue_note],
      ["Average call length", secs(o.avg_duration), "from answer to hang-up or transfer"],
    ].map(([label, value, note]) => `<div class="tile"><div class="label">${label}</div><div class="value">${value}</div><div class="note">${esc(note)}</div></div>`).join("");
    hbars($("#chart-outcomes"), o.outcomes);
    hbars($("#chart-verticals"), o.verticals);
    drawTable();
  }
  function drawTable() {
    const rows = filteredRows();
    $("#log-count").textContent = `${rows.length.toLocaleString()} of ${logRows.length.toLocaleString()}${state.source === "synthetic" ? " most recent" : ""} calls`;
    callsTable($("#log-table"), rows);
  }

  // ---------------------------------------------------------- call drawer
  async function openCall(sid) {
    let data;
    try { data = await api(`/api/calls/${encodeURIComponent(sid)}`); } catch (e) { return; }
    const { call, events } = data;
    const q = call.qualification || {};
    const auction = call.auction;
    const body = $("#drawer-body");
    body.innerHTML = `
      <div class="muted small">Call record</div>
      <h2 style="font-size:20px;margin:2px 0 14px;letter-spacing:-.02em">${esc(call.vertical_label || "Call")} <span class="muted small mono">${esc(call.call_sid.slice(0, 14))}…</span></h2>
      <dl class="kv">
        <dt>Started</dt><dd>${when(call.started_at)}</dd>
        <dt>Caller</dt><dd class="mono">${esc(call.caller_masked)} <span class="muted small">(number stored only as a hash)</span></dd>
        <dt>Arm</dt><dd>${armPill(call.variant)} · prompt ${esc(call.prompt_version || "–")} · config <span class="mono">${esc(call.config_fingerprint || "–")}</span></dd>
        <dt>Outcome</dt><dd><span class="pill ${OUTCOME_CLASS[call.outcome] || ""}">${esc(call.outcome_label || "in progress")}</span></dd>
        <dt>Length</dt><dd>${secs(call.duration_s)}</dd>
        ${call.buyer_name ? `<dt>Buyer</dt><dd>${esc(call.buyer_name)} · bid ${money(call.payout)}</dd>` : ""}
        ${call.summary ? `<dt>Summary</dt><dd>${esc(call.summary)}</dd>` : ""}
        ${(call.flags || []).length ? `<dt>Flags</dt><dd>${call.flags.map((f) => `<span class="pill warn">${esc(FLAG_LABELS[f] || f)}</span>`).join(" ")}</dd>` : ""}
      </dl>
      ${Object.keys(q).length ? `<h3>Answers collected (validated by code, not the AI)</h3>
        <dl class="kv">${Object.entries(q).map(([k, v]) => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd>${esc(typeof v === "boolean" ? (v ? "yes" : "no") : v)}</dd>`).join("")}</dl>` : ""}
      ${auction ? `<h3>Which business got the call: every local business considered, and why</h3>
        <div class="table-wrap"><table><thead><tr><th>Business</th><th class="num">Bid</th><th>Result</th></tr></thead><tbody>
        ${auction.candidates.map((c) => `<tr><td>${esc(c.buyer_name)}</td><td class="num">${money(c.bid)}</td>
          <td>${c.buyer_id === auction.winner ? `<span class="pill good">Won: highest eligible bid</span>` :
            c.eligible ? `<span class="pill">Eligible, outbid</span>` : `<span class="muted">${esc(c.reason)}</span>`}</td></tr>`).join("")}
        </tbody></table></div>` : ""}
      <h3>Timeline</h3>
      ${call.is_synthetic ? `<div class="empty">Sample history record: no transcript.</div>` :
        events.length ? `<ul class="timeline">${events.map(eventRow).join("")}</ul>` : `<div class="empty">No events yet</div>`}
    `;
    $("#drawer").hidden = false;
  }

  function eventRow(e) {
    const t = `<span class="t">${secs(e.t)}</span>`;
    if (e.kind === "caller" || e.kind === "bot") {
      return `<li class="ev-${e.kind}">${t}<div><div class="who">${e.kind === "bot" ? "AI agent" : "Caller"}</div>${esc(e.text)}</div></li>`;
    }
    if (e.kind === "tool") {
      const d = e.data || {};
      return `<li class="ev-tool">${t}<div><div class="who">Tool · ${esc(e.text)}</div>
        <pre>${esc(JSON.stringify({ args: d.args, result: d.result }, null, 1))}</pre></div></li>`;
    }
    return `<li class="ev-${e.kind}">${t}<div><div class="who">${e.kind === "guard" ? "Guardrail" : "System"}</div>${esc(e.text)}</div></li>`;
  }
  $("#drawer-close").addEventListener("click", () => { $("#drawer").hidden = true; });
  $("#drawer").addEventListener("click", (e) => { if (e.target.id === "drawer") $("#drawer").hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });

  // ---------------------------------------------------------- experiment
  function intervalChart(arms, title, note) {
    const W = 600, H = 132, L = 150, R = 70, top = 22;
    const hi = Math.max(arms.A.ci[1], arms.B.ci[1], 0.05);
    const max = Math.ceil((hi * 1.1) * 20) / 20;
    const x = (v) => L + (v / max) * (W - L - R);
    const ticks = [];
    for (let v = 0; v <= max + 1e-9; v += max > 0.3 ? 0.1 : 0.05) ticks.push(v);
    const row = (k, y) => {
      const a = arms[k];
      return `<g class="mark" data-tip="<b>Variant ${k}</b><br>${pct(a.rate)} (95% CI ${pct(a.ci[0])}–${pct(a.ci[1])})<br>${a.x.toLocaleString()} transfers / ${a.n.toLocaleString()} calls">
        <text class="lbl" x="0" y="${y + 4}">${k} · ${esc(a.name)}</text>
        <line x1="${x(a.ci[0])}" x2="${x(a.ci[1])}" y1="${y}" y2="${y}" stroke="var(--arm-${k.toLowerCase()})" stroke-width="2" stroke-linecap="round"/>
        <circle cx="${x(a.rate)}" cy="${y}" r="6" fill="var(--arm-${k.toLowerCase()})" stroke="var(--surface)" stroke-width="2"/>
        <text class="val" x="${x(a.ci[1]) + 8}" y="${y + 4}">${pct(a.rate)}</text>
        <rect x="0" y="${y - 14}" width="${W}" height="28" fill="transparent"/></g>`;
    };
    return `<div><h2>${title}</h2><p class="muted small" style="margin:-8px 0 6px">${note}</p>
      <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(title)}">
        ${ticks.map((v) => `<line x1="${x(v)}" x2="${x(v)}" y1="${top - 8}" y2="${H - 24}" stroke="var(--grid)"/>
          <text x="${x(v)}" y="${H - 8}" text-anchor="middle">${Math.round(v * 100)}%</text>`).join("")}
        ${row("A", top + 18)}${row("B", top + 62)}
      </svg></div>`;
  }

  function trendChart(trend) {
    // Cumulative rate per arm: what you'd have seen if you peeked on each day.
    let xa = 0, na = 0, xb = 0, nb = 0;
    const pts = trend.map((d) => {
      xa += d.xa; na += d.na; xb += d.xb; nb += d.nb;
      return { date: d.date, A: na ? xa / na : null, B: nb ? xb / nb : null, n: Math.min(na, nb) };
    }).filter((p) => p.n >= 50);
    if (pts.length < 2) return `<div class="empty">Not enough days for a trend yet</div>`;
    const W = 1100, H = 260, L = 44, R = 90, T = 12, B = 28;
    const vals = pts.flatMap((p) => [p.A, p.B]).filter((v) => v != null);
    const span = Math.max(...vals) - Math.min(...vals) + 0.04;
    const step = span > 0.12 ? 0.05 : 0.02;
    const lo = Math.max(0, Math.floor((Math.min(...vals) - 0.01) / step) * step);
    const hi = Math.ceil((Math.max(...vals) + 0.01) / step) * step;
    const x = (i) => L + (i / (pts.length - 1)) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const path = (k) => pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`).join("");
    const ticks = [];
    for (let v = lo; v <= hi + 1e-9; v += step) ticks.push(v);
    const last = pts[pts.length - 1];
    const fmtDate = (d) => new Date(d + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
    return `<div class="legend"><span><i style="background:var(--arm-a)"></i>A · Open question</span><span><i style="background:var(--arm-b)"></i>B · Guided menu</span></div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" id="trend" role="img" aria-label="Cumulative qualified transfer rate by variant">
        ${ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--grid)"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${Math.round(v * 100)}%</text>`).join("")}
        <text x="${L}" y="${H - 8}">${fmtDate(pts[0].date)}</text><text x="${W - R}" y="${H - 8}" text-anchor="end">${fmtDate(last.date)}</text>
        <path d="${path("A")}" fill="none" stroke="var(--arm-a)" stroke-width="2" stroke-linejoin="round"/>
        <path d="${path("B")}" fill="none" stroke="var(--arm-b)" stroke-width="2" stroke-linejoin="round"/>
        <text class="lbl" x="${W - R + 8}" y="${y(last.A) + 4}">A ${pct(last.A)}</text>
        <text class="lbl" x="${W - R + 8}" y="${y(last.B) + 4}">B ${pct(last.B)}</text>
        <line id="cross" x1="0" x2="0" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/>
        <circle id="dotA" r="4" fill="var(--arm-a)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
        <circle id="dotB" r="4" fill="var(--arm-b)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
        <rect id="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg>`
      + `<script type="application/json" id="trend-data">${JSON.stringify({ pts, L, R, W, lo, hi, T, B, H })}</script>`;
  }

  function wireTrend() {
    const svg = $("#trend"); const data = $("#trend-data");
    if (!svg || !data) return;
    const { pts, L, R, W, lo, hi, T, B, H } = JSON.parse(data.textContent);
    const x = (i) => L + (i / (pts.length - 1)) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const hit = $("#hit", svg), cross = $("#cross", svg), dA = $("#dotA", svg), dB = $("#dotB", svg);
    hit.addEventListener("mousemove", (e) => {
      const r = svg.getBoundingClientRect();
      const sx = ((e.clientX - r.left) / r.width) * W;
      const i = Math.max(0, Math.min(pts.length - 1, Math.round(((sx - L) / (W - L - R)) * (pts.length - 1))));
      const p = pts[i];
      [cross, dA, dB].forEach((n) => n.setAttribute("visibility", "visible"));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i));
      dA.setAttribute("cx", x(i)); dA.setAttribute("cy", y(p.A));
      dB.setAttribute("cx", x(i)); dB.setAttribute("cy", y(p.B));
      showTip(e, `<b>Through ${new Date(p.date + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" })}</b> · ${p.n.toLocaleString()}+ calls per arm<br>
        <span class="arm-a">●</span> A ${pct(p.A)}<br><span class="arm-b">●</span> B ${pct(p.B)}`);
    });
    hit.addEventListener("mouseleave", () => { [cross, dA, dB].forEach((n) => n.setAttribute("visibility", "hidden")); hideTip(); });
  }

  async function renderExperiment() {
    const r = await api(`/api/experiment?source=${state.source}`);
    const e = r.experiment, A = r.arms.A, Bm = r.arms.B, p = r.primary, nv = r.naive;
    const armsCorrect = { A: { ...A, x: A.transfers, n: A.exposed, name: "Open question" }, B: { ...Bm, x: Bm.transfers, n: Bm.exposed, name: "Guided menu" } };
    const wilson = (x, n) => { // same Wilson interval as the server
      if (!n) return [0, 0]; const z = 1.959964, ph = x / n, d = 1 + z * z / n;
      const c = (ph + z * z / (2 * n)) / d, h = z * Math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / d; return [Math.max(0, c - h), Math.min(1, c + h)];
    };
    const armsNaive = {
      A: { rate: nv.rate_a, ci: wilson(nv.x_a, nv.n_a), x: nv.x_a, n: nv.n_a, name: "Open question" },
      B: { rate: nv.rate_b, ci: wilson(nv.x_b, nv.n_b), x: nv.x_b, n: nv.n_b, name: "Guided menu" },
    };
    const srmOk = r.srm_p_value >= 0.001;
    const g = r.guardrails;
    const lowLive = state.source === "live" && A.exposed + Bm.exposed < 200;

    $("#experiment").innerHTML = `
      ${lowLive ? `<div class="notice info">${icon("flask", 16)}<span>Your own calls are far too few to read a test (${A.exposed + Bm.exposed} so far; it needs thousands).
        <button class="toggle" id="to-syn" style="margin-left:6px">View the 5-week sample history</button></span></div>` : ""}
      <div class="card">
        <div class="card-head"><h2 style="font-size:17px">Opening greeting: open question (A) vs guided menu (B)</h2>
          <span class="muted small">${esc(e.id)} · primary metric: qualified transfers per call that heard the greeting · MDE ${Math.round(e.minimum_detectable_effect * 100)} pts · α 0.05 · power 0.8</span></div>
        <p class="muted" style="margin:0 0 14px">${esc(e.hypothesis)}</p>
        <div class="verdict"><span class="tag">Decision</span>${esc(r.verdict)}</div>
        <div class="pillrow">
          <span class="pill ${srmOk ? "good" : "crit"}">Split check ${srmOk ? "passed" : "FAILED"} (p = ${r.srm_p_value.toFixed(3)})</span>
          <span class="pill ${r.enough_data ? "good" : "warn"}">Sample: ${Math.min(A.exposed, Bm.exposed).toLocaleString()} of ${r.needed_per_arm.toLocaleString()} needed per arm</span>
          <span class="pill">Difference B − A: ${(p.diff * 100).toFixed(1)} pts, 95% CI ${(p.ci_low * 100).toFixed(1)} to ${(p.ci_high * 100).toFixed(1)}</span>
        </div>
        <details class="howto"><summary>How to read this</summary>
          <ul>
            <li><b>The difference</b> is how many more (or fewer) of every 100 callers B turns into a qualified transfer than A.</li>
            <li><b>95% CI</b> is the range the true difference very likely sits in. If the whole range is on one side of zero,
              the difference is real, not luck.</li>
            <li><b>p</b> is how often a gap this big would appear by pure chance if the two openings were actually equal. Below 0.05 counts as real.</li>
            <li><b>Split check</b> confirms calls were divided fairly between A and B. If it fails, nothing else on the page can be trusted.</li>
            <li><b>Sample</b> was fixed before the test started, so the result isn't called early on a lucky streak.</li>
          </ul>
        </details>
      </div>
      <div class="card">
        <div class="card-head"><h2 style="margin:0">Same data, two denominators</h2>
          <button class="toggle" id="naive-toggle">${state.showNaive ? "Hide" : "Show"} the naive read</button></div>
        <div class="compare" style="margin-top:14px">
          ${intervalChart(armsCorrect, "Correct: every call that heard the greeting counts", "Hang-ups after the greeting are outcomes of the variant, so they stay in.")}
          ${state.showNaive ? intervalChart(armsNaive, "Naive: hang-ups dropped", "Only calls that finished the conversation. This flatters the variant that drives callers away.") : ""}
        </div>
        ${state.showNaive && r.trap ? `<div class="verdict trap" style="margin-top:14px"><span class="tag">Why they disagree</span>${esc(r.trap)}</div>` : ""}
      </div>
      <div class="grid2">
        <div class="card"><h2>Where A and B differ, step by step</h2>
          <p class="headline">Share of callers who heard the greeting. B loses far more people right after its menu, and never wins them back.</p>
          <div id="ab-steps"></div>
          <p class="small muted" style="margin:12px 0 0">${A.pre_exposure + Bm.pre_exposure} callers hung up during the greeting itself and are excluded from both arms (they never heard a difference).</p></div>
        <div class="card"><h2>Guardrails: did B break anything?</h2>
          <p class="headline">Guardrails don't pick the winner, but a variant that wins and badly breaks one of these doesn't ship.</p>
          <div id="ab-guards"></div></div>
      </div>
      <div class="card"><h2>Cumulative qualified transfer rate</h2>
        <p class="muted small" style="margin:-6px 0 6px">What you'd have seen checking in each day. Early days swing; that's why the sample size is fixed in advance and the test isn't called early.</p>${trendChart(r.trend)}</div>
    `;
    const exA = A.exposed || 1, exB = Bm.exposed || 1;
    const p3 = (v) => (v < 0.001 ? "p < 0.001" : `p = ${v.toFixed(3)}`);
    SB.charts.pairbars($("#ab-steps"), [
      { label: "Hung up or went silent after the greeting", a: A.abandoned / exA, b: Bm.abandoned / exB,
        note: `B ${(Bm.abandoned / exB / (A.abandoned / exA || 1)).toFixed(1)}× as many`, tone: "bad" },
      { label: "Finished the conversation", a: A.completed / exA, b: Bm.completed / exB },
      { label: "Handed to a person", a: A.human / exA, b: Bm.human / exB },
      { label: "Qualified transfer to a buyer", a: A.transfers / exA, b: Bm.transfers / exB,
        note: `primary metric · ${(Math.abs(p.diff) * 100).toFixed(1)} pts ${p.diff < 0 ? "worse" : "better"} for B`, tone: p.diff < 0 ? "bad" : "good" },
    ], { format: (v) => pct(v, 1), max: 1, names: ["A · Open question", "B · Guided menu"] });
    SB.charts.pairbars($("#ab-guards"), [
      { label: "Abandoned after the greeting", a: g.abandon.rate_a, b: g.abandon.rate_b, note: p3(g.abandon.p_value),
        tone: g.abandon.p_value < 0.05 && g.abandon.rate_b > g.abandon.rate_a ? "bad" : "" },
      { label: "Escalated to a person", a: g.human_escalation.rate_a, b: g.human_escalation.rate_b,
        note: p3(g.human_escalation.p_value) + (g.human_escalation.p_value < 0.05 && g.human_escalation.rate_b < g.human_escalation.rate_a ? " · B lower (fewer people stay to ask)" : ""),
        tone: g.human_escalation.p_value < 0.05 && g.human_escalation.rate_b > g.human_escalation.rate_a ? "bad" : "" },
    ], { format: (v) => pct(v, 1), names: ["A · Open question", "B · Guided menu"] });
    $("#experiment").querySelectorAll("g.mark").forEach((g2) => {
      g2.addEventListener("mousemove", (ev) => showTip(ev, g2.dataset.tip));
      g2.addEventListener("mouseleave", hideTip);
    });
    $("#naive-toggle").addEventListener("click", () => { state.showNaive = !state.showNaive; renderExperiment(); });
    const toSyn = $("#to-syn"); if (toSyn) toSyn.addEventListener("click", () => setSource("synthetic"));
    wireTrend();
  }

  // ---------------------------------------------------------- governance
  async function renderGovernance() {
    const [g, cat] = await Promise.all([api("/api/governance"), SB.getCatalog().catch(() => ({}))]);
    const admin = cat.admin_enabled !== false;
    const run = g.scenario_run;
    const L = g.limits;
    const flags = Object.entries(g.flags_7d), rejected = Object.entries(g.rejected_7d);
    const tl = g.timeline || { days: [], changes: [] };
    const results = new Map(((run && run.results) || []).map((r) => [r.id, r]));
    const cats = [];
    for (const sc of g.scenarios) { let c = cats.find((x) => x.name === sc.category); if (!c) cats.push(c = { name: sc.category, items: [] }); c.items.push(sc); }
    const passed = run ? run.results.filter((r) => r.passed).length : 0;
    const guard = (n, l, s, cls = "handled") => `<div class="stile ${cls}"><div class="n">${n}</div><div class="l">${l}</div>${s ? `<div class="s">${s}</div>` : ""}</div>`;
    const lockNote = `<span class="locked">${icon("lock", 14)} Admin only: switched off on the public demo</span>`;

    $("#governance").innerHTML = `
      <div class="card">
        <div class="card-head"><h2>Every change, on the chart it could have moved</h2><span class="muted small">Sample history · numbered markers are logged changes, red is an incident</span></div>
        <p class="headline">If a line jumps, the first question is "what changed that day?" Every config or prompt change is logged with a reason, so the answer is one glance away.</p>
        <div class="chart" id="g-timeline"></div>
        <ul class="changes">${tl.changes.map((c, i) => `<li><span class="mk ${c.kind}">${i + 1}</span><span class="d">${esc(SB.day(c.date))}</span><span>${esc(c.text)}</span></li>`).join("")}</ul>
      </div>
      <div class="grid2">
        <div class="card"><h2>Guardrails in force</h2>
          <p class="headline">Hard limits the AI can't talk its way past: they're enforced in code around the model.</p>
          <div class="stiles">
            ${guard(secs(L.max_call_seconds), "Longest call allowed", "wrap-up 30s before")}
            ${guard(`${L.silence_reprompt_seconds}s`, "Silence before checking in", `${L.max_silence_reprompts} check-ins, then a polite goodbye`)}
            ${guard(L.max_unclear_turns, "Misunderstandings before a person takes over")}
            ${guard(L.off_topic_end_at, "Off-topic turns in a row before a polite end")}
            ${guard(`${L.hold_seconds}s`, "Wait when the caller says 'hold on'")}
            ${guard(L.max_concurrent_calls, "Calls at once", `${L.max_calls_per_day} a day in total`)}
          </div>
          <div class="adminrow">
            <span class="pill ${g.bot_enabled ? "good" : "crit"}">${g.bot_enabled ? "Line is answering calls" : "Line offline: callers hear an 'offline' message"}</span>
            ${admin ? `<button class="switch ${g.kill_switch === "on" ? "" : "danger"}" id="kill">${g.kill_switch === "on" ? "Turn the line back on" : "Kill switch: take the line offline"}</button>` : lockNote}
          </div>
        </div>
        <div class="card"><div class="card-head"><h2>Pre-release test suite</h2>
          <span class="muted small">${run ? `Latest result for each scenario · ${run.runs > 1 ? `${run.runs} runs combined · ` : ""}last ${when(run.run_at)} · ${esc(run.model)}` : "python -m scripts.run_scenarios"}</span></div>
          <p class="headline">${run ? `<b>${passed} of ${run.total}</b> role-played callers handled correctly.` : `<b>${g.scenarios.length} role-played callers</b> must pass before any prompt or config change ships. Run the suite to fill the grid.`}</p>
          <div class="sgrid">${cats.map((c) => `<div class="sgroup"><span class="cat">${esc(c.name)}</span><div class="scells">
            ${c.items.map((sc) => { const r = results.get(sc.id); const cls = r ? (r.passed ? "pass" : "fail") : "";
              const tip = `${sc.title}${r ? (r.passed ? " · passed" : " · FAILED: " + (r.failures || []).join("; ")) : " · not run yet"}`;
              return `<span class="scell ${cls}" title="${esc(tip)}"></span>`; }).join("")}</div></div>`).join("")}</div>
          <div class="slegend"><span><i class="pass"></i>Passed</span><span><i class="fail"></i>Failed</span><span><i></i>Not run yet</span><span class="muted">Hover a square for the scenario</span></div>
        </div>
      </div>
      <div class="grid2">
        <div class="card"><h2>${cat.public_demo ? "Your calls" : "Live calls"}, last 7 days</h2>
          ${flags.length ? `<div class="stiles">${flags.map(([k, v]) => guard(v, esc(FLAG_LABELS[k] || k), "", ["bot_repeated_pii", "disclosure_missing"].includes(k) ? "breach" : "watch")).join("")}</div>`
            : `<span class="pill good">No flagged calls</span>`}
          ${rejected.length ? `<p class="small muted" style="margin-top:10px">Turned away at the door: ${rejected.map(([k, v]) => `${esc(k.replace(/_/g, " "))} ${v}`).join(" · ")}</p>` : ""}
          <div class="adminrow">
            ${admin ? `<button class="switch danger" id="clear-live">Clear live demo calls</button>
              <span class="small muted">Deletes every call made on the Live demo page, transcripts included.</span>`
              : `<span class="small muted">${icon("lock", 13)} Calls made on this public demo are only visible to you and are deleted automatically after ${cat.retention_hours || 24} hours.</span>`}
          </div>
        </div>
        <div class="card"><h2>What's live right now</h2>
          <dl class="kv">
            <dt>Config fingerprint</dt><dd class="mono">${esc(g.config.fingerprint)}</dd>
            <dt>Versions</dt><dd>verticals v${g.config.versions.verticals} · buyers v${g.config.versions.buyers} · variants v${g.config.versions.variants}</dd>
            <dt>Experiment</dt><dd>${esc(g.config.experiment.id)} · ${esc(g.config.experiment.status)} · ${g.config.experiment.split_percent_b}% to B</dd>
          </dl>
          <details class="howto"><summary>Greetings and prompt versions</summary>
            ${Object.entries(g.config.arms).map(([k, a]) => `<h3>${armPill(k)} ${esc(a.name)} · prompt ${esc(a.prompt_version)}</h3><blockquote>${esc(a.greeting)}</blockquote>`).join("")}</details>
          <p class="small muted" style="margin-top:12px">Every call record carries its arm, prompt version and config fingerprint, so any result traces back to the exact configuration that produced it.</p>
        </div>
      </div>
      <div class="card"><details class="howto" style="margin:0"><summary>Local businesses on the line (${g.buyers.length}, all fictional)</summary>
        <div class="table-wrap"><table><thead><tr><th>Business</th><th>Category</th><th>Areas served</th><th class="num">Bid</th><th class="num">Daily cap</th><th class="num">Billable after</th><th>Hours</th></tr></thead><tbody>
        ${g.buyers.map((b) => `<tr><td>${esc(b.name)}</td><td>${esc(b.vertical.replace(/_/g, " "))}</td><td class="small">${esc(b.zones.join(", "))}</td>
          <td class="num">${money(b.bid)}</td><td class="num">${b.daily_cap}</td><td class="num">${b.billable_seconds}s</td><td class="small">${esc(b.hours === "always" ? "24/7" : b.hours)}</td></tr>`).join("")}
        </tbody></table></div></details></div>`;
    if (tl.days.length) {
      const labels = tl.days.map((r) => r.date);
      SB.charts.line($("#g-timeline"), { labels, xFormat: SB.day, height: 230,
        series: [{ name: "Qualified transfer rate", short: "transfers", values: tl.days.map((r) => r.transfer_rate), color: "--arm-a" },
                 { name: "Hung up after the greeting", short: "hang-ups", values: tl.days.map((r) => r.hangup_rate), color: "--arm-b" }],
        format: (v) => `${Math.round(v * 100)}%`, yMin: 0,
        markers: tl.changes.map((c, i) => ({ index: labels.indexOf(c.date), badge: i + 1, kind: c.kind, tip: c.text })).filter((m) => m.index >= 0) });
    } else {
      $("#g-timeline").innerHTML = `<div class="empty">No history yet</div>`;
    }
    const clear = $("#clear-live");
    if (clear) clear.addEventListener("click", async () => {
      if (!confirm("Delete every live demo call and its transcript? The sample history stays.")) return;
      try {
        const r = await api("/api/live-calls/clear", { method: "POST" });
        alert(`Deleted ${r.deleted} live call${r.deleted === 1 ? "" : "s"}.`);
      } catch (e) { alert(e.message); }
      renderGovernance();
    });
    const kill = $("#kill");
    if (kill) kill.addEventListener("click", async () => {
      const turnOff = g.kill_switch !== "on";
      if (turnOff && !confirm("Take the line offline? Callers will hear an 'offline' message until you turn it back on.")) return;
      try {
        await api("/api/kill-switch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on: turnOff }) });
      } catch (e) { alert(e.message); }
      renderGovernance(); refreshStatus();
    });
  }

  SB.openCall = openCall;

  // --------------------------------------------------------------- shell
  const PAGES = {
    home: { render: () => SB.pages.home.render(), head: false },
    talk: { render: () => SB.pages.talk.render(), title: "Live demo",
      desc: "Be the caller: tell the AI what you need, and watch it ask the right questions and pick the best local business for you, step by step." },
    monitor: { render: () => SB.pages.monitor.render(state.source), source: true, title: "Analytics",
      desc: "The business side: how many callers get connected to a paying local business, which ads make or lose money, how callers feel, and what's missing." },
    experiment: { render: () => renderExperiment(), source: true, title: "A/B test",
      desc: "Which opening greeting connects more callers to a business? Two greetings tested on random halves of callers, read fairly, including the trap that flips the answer." },
    overview: { render: () => renderOverview(), source: true, title: "Call log",
      desc: "Every call: what the caller needed, the answers collected, which local businesses bid for it and why one won, and the full (redacted) transcript." },
    governance: { render: () => renderGovernance(), title: "Safety & config",
      desc: "What keeps an AI that talks to the public honest and safe: rules enforced in code, a log of every change, and the tests each change must pass." },
  };
  const ALIASES = { calls: "overview", safety: "governance", analytics: "monitor", "": "home" };
  const HINTS = {
    live: "Calls you make on the Live demo page. Transfers are simulated.",
    synthetic: "Five weeks of generated call history (about 6,300 calls) with known effects built in.",
  };

  async function render() {
    const page = PAGES[state.tab];
    $("#page-head").hidden = page.head === false;
    $("#page-title").textContent = page.title || "";
    $("#page-desc").textContent = page.desc || "";
    $("#filters").hidden = !page.source;
    document.querySelectorAll("[data-source]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.source === state.source)));
    $("#source-hint").textContent = HINTS[state.source];
    try { await page.render(); } catch (err) { console.error(err); }
  }

  function setSource(source) {
    state.source = source;
    render();
  }
  SB.setSource = setSource;

  function setTab(tab) {
    tab = ALIASES[tab] ?? tab;
    if (!PAGES[tab]) tab = "home";
    const changed = state.tab !== tab;
    state.tab = tab;
    document.querySelectorAll("[data-tab]").forEach((a) => {
      if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    document.querySelectorAll(".tab").forEach((s) => { s.hidden = s.id !== `tab-${tab}`; });
    if (location.hash !== `#/${tab}`) history.replaceState(null, "", `#/${tab}`);
    $("#sidebar").classList.remove("open");
    $("#nav-toggle").setAttribute("aria-expanded", "false");
    if (changed) window.scrollTo({ top: 0 });
    SB.pages.talk.updateOnCall();
    render();
  }
  SB.setTab = setTab;

  async function refreshStatus() {
    try {
      const h = await api("/healthz");
      $("#live-dot").className = "dot " + (h.bot_enabled ? "on" : "off");
      $("#live-text").textContent = h.bot_enabled ? (h.active_calls ? `Line online · ${h.active_calls} on a call` : "Line online") : "Line offline";
    } catch { $("#live-dot").className = "dot off"; $("#live-text").textContent = "Can't reach the server"; }
  }

  function paintTheme() {
    const dark = SB.currentTheme() === "dark";
    $("#theme-btn").innerHTML = `${icon(dark ? "sun" : "moon", 15)} ${dark ? "Light mode" : "Dark mode"}`;
  }

  // Nav icons, theme button, mobile menu.
  document.querySelectorAll(".nav a[data-icon]").forEach((a) => a.insertAdjacentHTML("afterbegin", icon(a.dataset.icon, 18)));
  $("#nav-toggle").innerHTML = icon("menu", 20);
  $("#nav-toggle").addEventListener("click", () => {
    const open = $("#sidebar").classList.toggle("open");
    $("#nav-toggle").setAttribute("aria-expanded", String(open));
  });
  $("#theme-btn").addEventListener("click", () => { SB.toggleTheme(); paintTheme(); if (state.tab !== "talk" && state.tab !== "home") render(); });
  paintTheme();
  SB.getCatalog().then((c) => { if (!c.public_demo) $("#live-source-btn").textContent = "Live calls"; }).catch(() => {});

  document.querySelectorAll("[data-source]").forEach((b) => b.addEventListener("click", () => setSource(b.dataset.source)));
  window.addEventListener("hashchange", () => setTab(location.hash.replace(/^#\/?/, "")));
  setInterval(() => {
    refreshStatus();
    if (state.source === "live" && state.tab === "overview" && $("#drawer").hidden && !document.hidden) {
      renderOverview(true).catch(() => {});
    }
  }, 5000);
  refreshStatus();
  setTab(location.hash.replace(/^#\/?/, ""));
})();
