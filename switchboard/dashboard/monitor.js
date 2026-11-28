/* Analytics: the health of the line in a handful of plain questions, one chart each. */
(() => {
  const { $, esc, pct, money, day, api, icon } = SB;
  const C = () => SB.charts;
  const secsFmt = (ms) => (ms == null ? "–" : (ms / 1000).toFixed(1) + "s");

  function delta(now, prev, { good = "up", kind = "pts" } = {}) {
    if (now == null || prev == null) return `<span class="muted">no prior week</span>`;
    const d = kind === "pts" ? (now - prev) * 100 : kind === "pct" ? ((now - prev) / (prev || 1)) * 100 : now - prev;
    if (Math.abs(d) < (kind === "ms" ? 50 : 0.3)) return `<span class="delta flat">● steady vs last week</span>`;
    const up = d > 0;
    const isGood = good === "none" ? null : (good === "up") === up;
    const txt = kind === "pts" ? `${Math.abs(d).toFixed(1)} pts` : kind === "pct" ? `${Math.abs(d).toFixed(0)}%` : `${(Math.abs(d) / 1000).toFixed(1)}s`;
    return `<span class="delta ${isGood == null ? "flat" : isGood ? "good" : "bad"}">${up ? "▲" : "▼"} ${txt} vs last week</span>`;
  }

  const card = (id, q, headline, wide = false) => `
    <article class="card mcard ${wide ? "wide" : ""}">
      <h2>${q}</h2>
      ${headline ? `<p class="headline">${headline}</p>` : ""}
      <div class="chart" id="${id}"></div>
    </article>`;
  const section = (n, title) => `<h2 class="section"><span class="num">${n}</span>${title}</h2>`;
  const tile = (label, value, note) => `<div class="tile"><div class="label">${label}</div><div class="value">${value}</div><div class="note">${note}</div></div>`;

  async function render(source) {
    const root = $("#monitor");
    let d;
    try { d = await api(`/api/monitor?source=${source}`); } catch (e) { root.innerHTML = `<div class="card empty">${esc(e.message)}</div>`; return; }
    if (d.empty) {
      root.innerHTML = source === "live" ? `<div class="card empty-state"><span class="ic-wrap">${icon("chart", 24)}</span>
          <h2>No calls of yours yet</h2><p>Make a call on the Live demo page and your own numbers show up here, using the same charts.</p>
          <div class="row"><a class="btn primary" href="#/talk">${icon("phone", 16)} Start a call</a>
          <button class="btn ghost" onclick="SB.setSource('synthetic')">Show the sample history</button></div></div>`
        : `<div class="card empty">No data</div>`;
      return;
    }
    const h = d.headline.last7, p = d.headline.prev7 || {};
    const daily = d.daily, labels = daily.map((r) => r.date);
    const markers = d.alerts.filter((a, i, all) => all.findIndex((b) => b.date === a.date) === i)
      .map((a) => ({ index: labels.indexOf(a.date), label: `Alert ${day(a.date)}` })).filter((m) => m.index >= 0);
    const funnelEnd = d.funnel[d.funnel.length - 1], funnelStart = d.funnel[0];
    const worstStep = d.funnel.slice(1).map((s, i) => ({ s, rate: s.count / (d.funnel[i].count || 1), from: d.funnel[i] }))
      .sort((a, b) => a.rate - b.rate)[0];
    const hangA = d.hangup_hist.A.reduce((a, b) => a + b, 0), hangB = d.hangup_hist.B.reduce((a, b) => a + b, 0);
    const earlyB = d.hangup_hist.B.slice(1, 3).reduce((a, b) => a + b, 0);
    const ad = d.adops;
    const bestSrc = ad.sources[0], worstSrc = ad.sources[ad.sources.length - 1];
    const langs = d.languages || [], unmet = d.unmet || { categories: [] };
    const en = langs.find((l) => l.code === "en"), fr = langs.find((l) => l.code === "fr");
    const nonEn = langs.filter((l) => l.code !== "en").reduce((a, l) => a + l.share, 0);
    const reds = d.safety.filter((s) => s.tone === "bad");

    root.innerHTML = `
      ${d.alerts.length ? `<div class="alerts">${d.alerts.map((a) => `<div class="alert"><span class="pill crit">Alert</span> <b>${day(a.date)}</b> ${esc(a.text)}</div>`).join("")}
        <p class="small muted">An alert fires when the slowest 1 in 20 callers waits more than ${d.thresholds.latency_ms / 1000}s for a reply, or when hang-ups after the greeting jump well past the 7-day average.</p></div>`
        : `<div class="alerts ok"><span class="pill good">No alerts in this period</span></div>`}

      <div class="notice info" style="margin-top:0">${icon("chart", 16)}<span><b>The view of the company running the line.</b> In this demo setup (a pay-per-call
        model) it runs ads so people call, and providers pay a fee for every qualified caller they're connected to. These charts show
        whether that's working, and where it isn't.</span></div>

      <div class="tiles mtiles">
        ${tile("Calls, last 7 days", h.calls.toLocaleString(), delta(h.calls, p.calls, { good: "none", kind: "pct" }))}
        ${tile("Callers connected to a business", pct(h.transfer_rate), delta(h.transfer_rate, p.transfer_rate))}
        ${tile("Hung up after greeting", pct(h.abandon_rate), delta(h.abandon_rate, p.abandon_rate, { good: "down" }))}
        ${tile("Slowest replies (p95)", secsFmt(h.latency_p95), delta(h.latency_p95, p.latency_p95, { good: "down", kind: "ms" }))}
        ${tile("Sent to a person", pct(h.human_rate), delta(h.human_rate, p.human_rate, { good: "down" }))}
        ${tile("Revenue, 7 days", money(h.revenue), delta(h.revenue, p.revenue, { kind: "pct" }))}
        ${tile("Margin after ad spend", money(h.revenue - h.spend), delta(h.revenue - h.spend, p.revenue != null ? p.revenue - p.spend : null, { kind: "pct" }))}
      </div>

      ${section(1, "Are callers getting connected to businesses?")}
      <div class="mgrid">
        ${card("m-funnel", "Where do callers drop out?",
          `${pct(funnelEnd.count / funnelStart.count)} of answered calls end ${esc(funnelEnd.label.toLowerCase())}. The biggest drop is <b>${esc(worstStep.from.label)} → ${esc(worstStep.s.label)}</b> (${pct(1 - worstStep.rate, 0)} lost).`, true)}
        ${card("m-rate", "Callers connected to a business, per day", `${pct(h.transfer_rate)} of callers who heard the greeting were connected to a paying business in the last 7 days.`)}
        ${card("m-outcomes", "How did calls end?", "Every call gets exactly one outcome, so nothing disappears from the totals.")}
      </div>

      ${section(2, "Which ads bring in calls that pay?")}
      <div class="mgrid">
        ${card("m-sources", "Which ads and partner sites make money?",
          worstSrc && worstSrc.margin < 0
            ? `<b>${esc(worstSrc.name)}</b> lost ${money(-worstSrc.margin)}: ${pct(worstSrc.quick_hangup_rate, 0)} of its calls hang up within ${ad.quick_seconds} seconds, and only ${pct(worstSrc.transfer_rate, 0)} become transfers.`
            : `Every source made money in this period. Best: <b>${esc(bestSrc.name)}</b> (${money(bestSrc.margin)}).`, true)}
        ${card("m-spend", "Spend vs revenue, each day", "The gap between the two lines is the day's margin.", true)}
      </div>

      ${section(3, "Is it a good experience for callers?")}
      <div class="mgrid">
        ${card("m-latency", "How fast does the agent reply?",
          `A typical reply takes ${secsFmt(daily.length ? daily[daily.length - 1].latency_p50 : null)}; the slowest 1 in 20 waits ${secsFmt(h.latency_p95)}. Above about two seconds a phone call feels broken.`, true)}
        ${card("m-hangup", "When do callers hang up?",
          `${earlyB.toLocaleString()} of opening B's ${hangB.toLocaleString()} hang-ups happen 10–30 seconds in, while its menu is being read. Opening A: ${hangA.toLocaleString()} in total.`)}
        ${card("m-langs", "Which languages do callers speak?",
          langs.length ? `${pct(nonEn, 0)} of callers don't speak English to the agent. It answers in French and Spanish and hands other languages to a person.` : "")}
      </div>

      ${section(4, "What is the line missing?")}
      <div class="mgrid">
        ${card("m-unmet", "What do callers ask for that the line doesn't offer?",
          unmet.calls ? `About <b>${unmet.per_month.toLocaleString()}</b> callers a month ask for a service the line doesn't cover. The agent says so kindly and logs what they wanted.` : "No requests for services the line doesn't offer yet.")}
        ${card("m-langconv", "Do callers convert as well in every language?",
          en && fr ? `French callers convert at <b>${pct(fr.transfer_rate, 0)}</b> vs ${pct(en.transfer_rate, 0)} in English: they qualify fine but fewer buyers can take them.` : "")}
        ${card("m-coverage", "Where do callers have no business to talk to?",
          `${d.coverage.calls.toLocaleString()} qualified callers had no business available in their area or at that hour, about <b>${money(d.coverage.lost_revenue_estimate)}</b> in missed transfers.`, true)}
      </div>

      ${section(5, "Is the agent safe and honest?")}
      <div class="mgrid">
        ${card("m-safety", "What did the guardrails catch?",
          `<b>${reds.every((s) => s.count === 0) ? "No safety failures." : "Safety failures need review."}</b> The red lines must stay at zero; everything else was caught and handled by a guardrail.`, true)}
      </div>
      <p class="footnote">The sample history is generated with known effects built in (opening B's menu loses impatient callers, a slow-reply incident on
        ${d.alerts[0] ? day(d.alerts[0].date) : "one day"}, fewer buyers for French callers, a publisher that loses money), so you can check that the charts find them.
        Switch to <b>Your calls</b> to see the same charts for the calls you make.</p>
    `;

    C().funnel($("#m-funnel"), d.funnel);
    C().line($("#m-rate"), { labels, xFormat: day, series: [{ name: "Qualified transfer rate", values: daily.map((r) => r.transfer_rate) }],
      format: (v) => `${Math.round(v * 100)}%`, markers, label: "Daily qualified transfer rate" });
    C().hbars($("#m-outcomes"), d.outcomes.map((o) => ({ label: o.label, value: o.count,
      tone: o.key === "transferred_buyer" ? "good" : ["no_buyer", "caller_hung_up", "ended_silence"].includes(o.key) ? "warn" : "",
      sub: `${pct(o.count / d.period.calls)} of calls` })));
    C().diverge($("#m-sources"), ad.sources.map((r) => ({ label: r.name, value: r.margin,
      sub: `${r.calls.toLocaleString()} calls · spend ${money(r.spend)} · revenue ${money(r.revenue)} · ${pct(r.transfer_rate, 0)} transfer · ${pct(r.quick_hangup_rate, 0)} quick hang-ups` })),
      { format: money, left: "loses money", right: "makes money" });
    $("#m-sources").insertAdjacentHTML("beforeend", `<details class="howto"><summary>Show the numbers</summary><div class="table-wrap"><table class="sources"><thead><tr>
      <th>Source</th><th class="num">Calls</th><th class="num">Transfer rate</th><th class="num">Quick hang-ups</th>
      <th class="num">Spend</th><th class="num">Revenue</th><th class="num">Margin</th></tr></thead><tbody>
      ${ad.sources.map((r) => `<tr><td>${esc(r.name)}</td><td class="num">${r.calls.toLocaleString()}</td><td class="num">${pct(r.transfer_rate, 0)}</td>
        <td class="num ${r.quick_hangup_rate > 1.6 * ad.quick_hangup_avg ? "bad" : ""}">${pct(r.quick_hangup_rate, 0)}</td>
        <td class="num">${money(r.spend)}</td><td class="num">${money(r.revenue)}</td>
        <td class="num ${r.margin < 0 ? "bad" : ""}"><b>${r.margin < 0 ? "−" : ""}${money(Math.abs(r.margin))}</b></td></tr>`).join("")}</tbody></table></div></details>`);
    C().line($("#m-spend"), { labels, xFormat: day, format: (v) => money(v), yMin: 0, markers,
      series: [{ name: "Revenue", values: daily.map((r) => r.revenue), color: "--arm-a" },
               { name: "Media spend", values: daily.map((r) => r.spend), color: "--arm-b" }],
      extraTip: (i) => `<br><b>Margin: ${money(daily[i].revenue - daily[i].spend)}</b>` });
    C().line($("#m-latency"), { labels, xFormat: day,
      series: [{ name: "Typical reply", short: "typical", values: daily.map((r) => r.latency_p50), color: "--arm-a" },
               { name: "Slowest 1 in 20 calls", short: "slowest", values: daily.map((r) => r.latency_p95), color: "--arm-b" }],
      format: (ms) => `${(ms / 1000).toFixed(1)}s`, yMin: 0, threshold: { value: d.thresholds.latency_ms, label: "alert: 2s" }, markers,
      extraTip: (i) => `<br><span class="muted">Hung up after greeting: ${pct(daily[i].abandon_rate, 0)}</span>` });
    C().vbars($("#m-hangup"), { labels: d.hangup_hist.bins, series: [{ name: "A · Open question", values: d.hangup_hist.A }, { name: "B · Guided menu", values: d.hangup_hist.B }] });
    C().hbars($("#m-langs"), langs.map((l) => ({ label: l.label, value: l.share, tone: l.code === "other" ? "warn" : "",
      sub: `${l.calls.toLocaleString()} calls${l.code === "other" ? " · handed to a person" : ""}` })), { format: (v) => pct(v, 1), max: 1, empty: "No calls yet" });
    C().hbars($("#m-langconv"), langs.filter((l) => l.code !== "other").map((l) => ({ label: l.label, value: l.transfer_rate,
      tone: en && l.code !== "en" && l.transfer_rate < en.transfer_rate - 0.03 ? "bad" : "",
      sub: `${l.calls.toLocaleString()} calls${l.declined_rate != null ? ` · ${pct(l.declined_rate, 0)} of qualified callers dropped at the transfer` : ""}` })),
      { format: (v) => pct(v, 0), ref: en ? en.transfer_rate : null, empty: "No calls yet" });
    C().hbars($("#m-unmet"), unmet.categories.slice(0, 8).map((c, i) => ({ label: c.label, value: c.per_month, tone: i === 0 ? "warn" : "",
      sub: `${c.count} calls in this period · about ${c.per_month} a month` })), { format: (v) => v.toLocaleString(), empty: "Nothing logged yet" });
    C().heatmap($("#m-coverage"), { rows: d.coverage.verticals, cols: d.coverage.zone_labels || d.coverage.zones, cells: d.coverage.cells, unit: "qualified callers with no buyer" });
    const TILE = {
      bad: (n) => n ? ["breach", "Red line: investigate now"] : ["zero", "Red line: must stay at zero"],
      watch: () => ["watch", "Handled · a person reviews these"],
      "": () => ["handled", "Handled by a guardrail"],
    };
    $("#m-safety").innerHTML = `<div class="stiles">${d.safety.map((r) => { const [cls, note] = TILE[r.tone](r.count);
      return `<div class="stile ${cls}"><div class="n">${r.count.toLocaleString()}</div><div class="l">${esc(r.label)}</div><div class="s">${esc(note)}</div></div>`; }).join("")}</div>`;
  }

  SB.pages.monitor = { render };
})();
