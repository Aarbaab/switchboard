/* Small chart kit: line, vertical bars (single or grouped), horizontal bars,
   funnel, heatmap. Hand-built SVG/HTML, drawn at the container's real pixel
   width (so text never scales), redrawn on resize, with hover tooltips. */
(() => {
  const { esc, showTip, hideTip } = SB;
  const RAMP = ["#e0e3ff", "#c3c8ff", "#9fa6fb", "#7c84f5", "#5b5bf0", "#4740c9", "#33299a"];   // sequential indigo

  const ro = new ResizeObserver((entries) => {
    for (const e of entries) {
      const el = e.target;
      const w = Math.round(e.contentRect.width);
      if (el._draw && w && w !== el._w) { el._w = w; el._draw(w); }
    }
  });
  function mount(el, draw) {
    el._draw = draw;
    el._w = Math.round(el.clientWidth) || 600;
    draw(el._w);
    ro.observe(el);
  }

  function niceTicks(min, max, count = 4) {
    if (max === min) max = min + 1;
    const step0 = (max - min) / count;
    const mag = 10 ** Math.floor(Math.log10(step0));
    const r = step0 / mag;
    const step = (r >= 7.5 ? 10 : r >= 3.5 ? 5 : r >= 1.5 ? 2 : 1) * mag;
    const lo = Math.floor(min / step) * step;
    const hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 1e6; v += step) ticks.push(+v.toFixed(10));
    return { lo, hi, ticks };
  }

  function legend(series) {
    if (series.length < 2) return "";
    return `<div class="legend">${series.map((s) => `<span><i style="background:var(${s.color})"></i>${esc(s.name)}</span>`).join("")}</div>`;
  }

  // ------------------------------------------------------------------ line
  function line(el, o) {
    const series = o.series.map((s, i) => ({ color: i ? "--arm-b" : "--arm-a", ...s }));
    const fmt = o.format || ((v) => v);
    const H = o.height || 200;
    mount(el, (W) => {
      const L = o.compact ? 8 : 46, R = series.length > 1 && !o.compact ? 74 : o.compact ? 8 : 16, T = (o.markers || []).some((m) => m.badge != null) ? 34 : 12, B = o.compact ? 6 : 24;
      const vals = series.flatMap((s) => s.values).filter((v) => v != null);
      if (o.threshold) vals.push(o.threshold.value);
      const { lo, hi, ticks } = niceTicks(o.yMin ?? Math.min(...vals), o.yMax ?? Math.max(...vals));
      const n = o.labels.length;
      const x = (i) => L + (n > 1 ? (i / (n - 1)) * (W - L - R) : (W - L - R) / 2);
      const y = (v) => T + (1 - (v - lo) / (hi - lo || 1)) * (H - T - B);
      const path = (s) => s.values.map((v, i) => (v == null ? "" : `${i && s.values[i - 1] != null ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`)).join("");
      const xTicks = [...new Set([0, Math.round((n - 1) / 3), Math.round((2 * (n - 1)) / 3), n - 1])];
      const last = (s) => { for (let i = s.values.length - 1; i >= 0; i--) if (s.values[i] != null) return i; return -1; };
      el.innerHTML = legend(series) + `<svg width="${W}" height="${H}" role="img" aria-label="${esc(o.label || "line chart")}">
        ${o.compact ? "" : ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${esc(fmt(v))}</text>`).join("")}
        ${o.compact ? "" : xTicks.map((i) => `<text x="${x(i)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === n - 1 ? "end" : "middle"}">${esc(o.xFormat ? o.xFormat(o.labels[i]) : o.labels[i])}</text>`).join("")}
        ${o.threshold ? `<line x1="${L}" x2="${W - R}" y1="${y(o.threshold.value)}" y2="${y(o.threshold.value)}" class="threshold"/>
          <text class="threshold-label" x="${W - R - 4}" y="${y(o.threshold.value) - 5}" text-anchor="end">${esc(o.threshold.label)}</text>` : ""}
        ${(o.markers || []).map((m) => m.badge != null
          ? `<g class="marker badge ${m.kind || ""}"><line x1="${x(m.index)}" x2="${x(m.index)}" y1="${T - 5}" y2="${H - B}"/>
              <circle cx="${x(m.index)}" cy="${T - 14}" r="9"/><text x="${x(m.index)}" y="${T - 10}" text-anchor="middle">${esc(m.badge)}</text></g>`
          : `<g class="marker"><line x1="${x(m.index)}" x2="${x(m.index)}" y1="${T}" y2="${H - B}"/>
          <text x="${x(m.index) + (m.index > n * 0.7 ? -6 : 6)}" y="${T + 10}" text-anchor="${m.index > n * 0.7 ? "end" : "start"}">${esc(m.label)}</text></g>`).join("")}
        ${series.map((s) => `<path d="${path(s)}" fill="none" style="stroke:var(${s.color})" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`).join("")}
        ${series.length > 1 ? series.map((s) => { const i = last(s); return i < 0 ? "" : `<text class="lbl" x="${x(i) + 8}" y="${y(s.values[i]) + 4}">${esc(s.short || s.name)} ${esc(fmt(s.values[i]))}</text>`; }).join("") : ""}
        <line class="cross" x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/>
        ${series.map((s, k) => `<circle class="dot" data-k="${k}" r="4" style="fill:var(${s.color})" visibility="hidden"/>`).join("")}
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg>`;
      const svg = el.querySelector("svg"), hit = svg.querySelector(".hit"), cross = svg.querySelector(".cross");
      const dots = [...svg.querySelectorAll(".dot")];
      hit.addEventListener("mousemove", (e) => {
        const r = svg.getBoundingClientRect();
        const i = Math.max(0, Math.min(n - 1, Math.round(((e.clientX - r.left - L) / (W - L - R)) * (n - 1))));
        cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
        dots.forEach((d, k) => {
          const v = series[k].values[i];
          d.setAttribute("visibility", v == null ? "hidden" : "visible");
          if (v != null) { d.setAttribute("cx", x(i)); d.setAttribute("cy", y(v)); }
        });
        showTip(e, `<b>${esc(o.xFormat ? o.xFormat(o.labels[i]) : o.labels[i])}</b>` + series.map((s) =>
          `<br><span style="color:var(${s.color})">●</span> ${esc(s.name)}: ${esc(s.values[i] == null ? "–" : fmt(s.values[i]))}`).join("")
          + (o.extraTip ? o.extraTip(i) : "")
          + (o.markers || []).filter((m) => m.index === i && m.tip).map((m) => `<br><span class="mk ${m.kind || ""}">${esc(m.badge ?? "")}</span> ${esc(m.tip)}`).join(""));
      });
      hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); hideTip(); });
    });
  }

  // ------------------------------------------------- vertical bars
  function vbars(el, o) {
    const series = o.series.map((s, i) => ({ color: o.series.length > 1 ? (i ? "--arm-b" : "--arm-a") : "--bar", ...s }));
    const fmt = o.format || ((v) => v.toLocaleString());
    const H = o.height || 200;
    mount(el, (W) => {
      const L = 44, R = 8, T = 16, B = 34;
      const n = o.labels.length, k = series.length;
      const max = Math.max(...series.flatMap((s) => s.values), 0);
      const { hi, ticks } = niceTicks(0, max || 1);
      const band = (W - L - R) / n;
      const gap = Math.min(10, band * 0.25);
      const bw = Math.max(2, (band - gap) / k - (k > 1 ? 2 : 0));
      const y = (v) => T + (1 - v / hi) * (H - T - B);
      const every = Math.ceil(n / Math.floor((W - L - R) / 46));
      const peak = k === 1 ? series[0].values.indexOf(max) : -1;
      el.innerHTML = legend(series) + `<svg width="${W}" height="${H}" role="img" aria-label="${esc(o.label || "bar chart")}">
        ${ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${esc(fmt(v))}</text>`).join("")}
        ${o.labels.map((lab, i) => `<g class="band" data-i="${i}">
          ${series.map((s, j) => { const v = s.values[i] || 0; const bx = L + i * band + gap / 2 + j * (bw + 2); const h = Math.max(0, H - B - y(v));
            return `<path d="M${bx},${H - B} v${-Math.max(0, h - 3)} q0,-3 3,-3 h${Math.max(0, bw - 6)} q3,0 3,3 v${Math.max(0, h - 3)} z" style="fill:var(${s.color})" opacity="${o.highlight != null && o.highlight !== i ? 0.45 : 1}"/>`; }).join("")}
          ${i % every === 0 ? `<text x="${L + i * band + band / 2}" y="${H - B + 14}" text-anchor="middle">${esc(lab)}</text>` : ""}
          ${i === peak && o.labelPeak !== false ? `<text class="val" x="${L + i * band + band / 2}" y="${y(max) - 5}" text-anchor="middle">${esc(fmt(max))}</text>` : ""}
          <rect x="${L + i * band}" y="${T}" width="${band}" height="${H - T - B}" fill="transparent"/></g>`).join("")}
        <line x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}" class="axis"/>
      </svg>`;
      el.querySelectorAll(".band").forEach((g) => {
        const i = +g.dataset.i;
        g.addEventListener("mousemove", (e) => showTip(e, `<b>${esc(o.labels[i])}</b>` + series.map((s) =>
          `<br>${k > 1 ? `<span style="color:var(${s.color})">●</span> ${esc(s.name)}: ` : ""}${esc(fmt(s.values[i] || 0))}`).join("")));
        g.addEventListener("mouseleave", hideTip);
      });
    });
  }

  // ------------------------------------------------ horizontal bars
  function hbars(el, items, o = {}) {
    const fmt = o.format || ((v) => v.toLocaleString());
    if (!items.length) { el.innerHTML = `<div class="empty">${esc(o.empty || "No data yet")}</div>`; return; }
    const max = o.max ?? Math.max(...items.map((i) => i.value));
    el.innerHTML = items.map((it, i) => `
      <div class="hbar" data-i="${i}">
        <span class="name" title="${esc(it.label)}">${esc(it.label)}</span>
        <span class="track">${o.ref != null ? `<span class="ref" style="left:${Math.min(100, (o.ref / max) * 100)}%"></span>` : ""}
          <span class="fill ${it.tone || ""}" style="width:${max ? Math.min(100, (it.value / max) * 100) : 0}%"></span></span>
        <span class="val">${esc(fmt(it.value))}</span>
      </div>`).join("");
    el.querySelectorAll(".hbar").forEach((row) => {
      const it = items[+row.dataset.i];
      row.addEventListener("mousemove", (e) => showTip(e, `<b>${esc(it.label)}</b><br>${esc(fmt(it.value))}${it.sub ? `<br><span class="muted">${esc(it.sub)}</span>` : ""}`));
      row.addEventListener("mouseleave", hideTip);
    });
  }

  // --------------------------------------------------------- funnel
  function funnel(el, steps) {
    const top = steps[0].count || 1;
    el.innerHTML = `<div class="funnel">${steps.map((s, i) => {
      const prev = i ? steps[i - 1].count : null;
      const step = prev ? s.count / prev : null;
      return `<div class="fstep" data-i="${i}">
        <div class="fhead"><span>${esc(s.label)}</span><span class="fnum">${s.count.toLocaleString()} <span class="muted">· ${((s.count / top) * 100).toFixed(0)}%</span></span></div>
        <div class="ftrack"><div class="ffill" style="width:${(s.count / top) * 100}%"></div></div>
        ${step != null ? `<div class="fdrop ${step < 0.7 ? "big" : ""}">${(step * 100).toFixed(0)}% continue · ${(prev - s.count).toLocaleString()} drop out</div>` : ""}
      </div>`;
    }).join("")}</div>`;
  }

  // -------------------------------------------------------- heatmap
  function heatmap(el, o) {
    const max = Math.max(1, ...o.cells.flat());
    const color = (v) => (v ? RAMP[Math.min(RAMP.length - 1, Math.floor((v / max) * (RAMP.length - 0.01)))] : null);
    el.innerHTML = `<div class="table-wrap"><table class="heat"><thead><tr><th></th>${o.cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${o.rows.map((r, i) => `<tr><th>${esc(r)}</th>${o.cells[i].map((v, j) => {
        const bg = color(v); const dark = bg && RAMP.indexOf(bg) >= 3;
        return `<td data-i="${i}" data-j="${j}" style="${bg ? `background:${bg};color:${dark ? "#fff" : "#0b0b0b"}` : ""}">${v || ""}</td>`;
      }).join("")}</tr>`).join("")}</tbody></table></div>
      <div class="heat-legend"><span>fewer</span>${RAMP.map((c) => `<i style="background:${c}"></i>`).join("")}<span>more</span></div>`;
    el.querySelectorAll("td[data-i]").forEach((td) => {
      const i = +td.dataset.i, j = +td.dataset.j;
      td.addEventListener("mousemove", (e) => showTip(e, `<b>${esc(o.rows[i])} · ${esc(o.cols[j])}</b><br>${o.cells[i][j]} ${esc(o.unit || "")}`));
      td.addEventListener("mouseleave", hideTip);
    });
  }

  // ------------------------------------------- diverging bars (+/−)
  // Profit and loss on one axis: losses go left in red, gains go right in green.
  function diverge(el, items, o = {}) {
    const fmt = o.format || ((v) => v.toLocaleString());
    const max = Math.max(1, ...items.map((i) => Math.abs(i.value)));
    el.innerHTML = `<div class="diverge">${items.map((it, i) => {
      const w = (Math.abs(it.value) / max) * 36;      // leaves room for the value label
      return `<div class="drow" data-i="${i}"><span class="name" title="${esc(it.label)}">${esc(it.label)}</span>
        <span class="dtrack"><span class="${it.value < 0 ? "neg" : "pos"}" style="width:${w}%"></span>
          <span class="dval ${it.value < 0 ? "neg" : "pos"}" style="${it.value < 0 ? `right:calc(50% + ${w}% + 6px)` : `left:calc(50% + ${w}% + 6px)`}">${it.value < 0 ? "−" : "+"}${esc(fmt(Math.abs(it.value)))}</span></span></div>`;
    }).join("")}<div class="daxis"><span>${esc(o.left || "loses money")}</span><span>${esc(o.right || "makes money")}</span></div></div>`;
    el.querySelectorAll(".drow").forEach((row) => {
      const it = items[+row.dataset.i];
      row.addEventListener("mousemove", (e) => showTip(e, `<b>${esc(it.label)}</b><br>${it.value < 0 ? "−" : ""}${esc(fmt(Math.abs(it.value)))}${it.sub ? `<br><span class="muted">${esc(it.sub)}</span>` : ""}`));
      row.addEventListener("mouseleave", hideTip);
    });
  }

  // ------------------------------------- paired bars (A vs B per row)
  function pairbars(el, rows, o = {}) {
    const fmt = o.format || ((v) => v.toLocaleString());
    const max = o.max ?? Math.max(...rows.flatMap((r) => [r.a, r.b]));
    const names = o.names || ["A", "B"];
    el.innerHTML = `<div class="legend"><span><i style="background:var(--arm-a)"></i>${esc(names[0])}</span><span><i style="background:var(--arm-b)"></i>${esc(names[1])}</span></div>
      <div class="pairs">${rows.map((r, i) => `<div class="prow" data-i="${i}">
        <div class="plabel"><span>${esc(r.label)}</span>${r.note ? `<span class="pnote ${r.tone || ""}">${esc(r.note)}</span>` : ""}</div>
        <div class="pbar"><span class="fa" style="width:${(r.a / (max || 1)) * 100}%"></span><b>${esc(fmt(r.a))}</b></div>
        <div class="pbar"><span class="fb" style="width:${(r.b / (max || 1)) * 100}%"></span><b>${esc(fmt(r.b))}</b></div>
      </div>`).join("")}</div>`;
    el.querySelectorAll(".prow").forEach((row) => {
      const r = rows[+row.dataset.i];
      row.addEventListener("mousemove", (e) => showTip(e, `<b>${esc(r.label)}</b><br><span class="arm-a">●</span> ${esc(names[0])}: ${esc(fmt(r.a))}<br><span class="arm-b">●</span> ${esc(names[1])}: ${esc(fmt(r.b))}${r.sub ? `<br><span class="muted">${esc(r.sub)}</span>` : ""}`));
      row.addEventListener("mouseleave", hideTip);
    });
  }

  SB.charts = { line, vbars, hbars, funnel, heatmap, diverge, pairbars };
})();
