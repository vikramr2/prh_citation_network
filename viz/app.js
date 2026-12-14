/* PRH debates citation network: swimlane layout, one lane per debate.
 * x = ordinal column of the chosen ordering (year first appeared, or topological bin);
 * y = lane, with papers that share a column stacked inside it.
 * Edges run citing -> cited, i.e. right -> left; dashed when they point "forward"
 * in the current ordering (revised preprints, citation cycles). */
(function () {
  "use strict";
  const DATA = window.PRH_DATA;
  const ESSAY = 0;
  const GUTTER = 236, AXIS_H = 34, RIGHT = 28, LANE_GAP = 6, LANE_PAD = 14, MIN_LANE = 58;
  const MAX_GROW = 70, NODE_GAP = 4, BASE_COL = 30, BREAK_W = 14, CELL_W = 20, DUR = 650, TOP_LABEL_INDEG = 10;
  // short names for the filter chips (the lanes show the full question)
  const SHORT = {
    "Essay & original PRH paper": "Essay & PRH paper",
    "Is the Platonic Representation Hypothesis proven?": "PRH proven?",
    "What structure is shared between representations?": "Shared structure",
    "How strong is the alignment?": "Alignment strength",
    "Are representations converging to reality?": "Converging to reality?",
    "Isn't universality of representations an old idea?": "An old idea?",
    "The quest for representational universals": "Quest for universals",
  };

  const nodes = DATA.nodes.map(d => ({ ...d }));
  const byId = new Map(nodes.map(n => [n.id, n]));
  const edges = DATA.edges.map(([s, t]) => ({ s: byId.get(s), t: byId.get(t), key: s + "-" + t }));
  const debates = DATA.debates;  // [{id, name}], id -1 = unlabeled lane
  const debateName = new Map(debates.map(d => [d.id, d.name]));
  const cites = new Map(nodes.map(n => [n.id, []]));
  const citedBy = new Map(nodes.map(n => [n.id, []]));
  for (const e of edges) { cites.get(e.s.id).push(e.t); citedBy.get(e.t.id).push(e.s); }
  for (const n of nodes) n.r = 3.5 + 1.6 * Math.sqrt(n.indeg);

  // The PDFs are local only (never deployed). Offer "Open PDF" from disk, or when the
  // server actually has papers/; the hosted page falls back to the "Source" link.
  let localPdfs = location.protocol === "file:";
  if (!localPdfs) {
    const probe = nodes.find(n => n.pdf);
    if (probe) fetch(probe.pdf, { method: "HEAD" }).then(r => {
      localPdfs = r.ok;
      if (localPdfs && state.selected != null) renderPanel();
    }).catch(() => {});
  }

  const color = id => `var(--d${id < 0 ? 0 : id})`;
  const yearText = y => (y < 0 ? `${-y} BC` : String(y));
  const label = n => `${n.authors} ${yearText(n.year)}`;

  const state = {
    order: "year",
    visible: new Set(debates.map(d => d.id)),
    essayEdges: false,
    allLabels: false,
    query: "",
    hover: null,
    selected: null,
    table: false,
  };

  // ---------------------------------------------------------------- DOM scaffolding
  const stage = d3.select("#stage");
  const svg = stage.append("svg").attr("role", "img")
    .attr("aria-label", "Citation network laid out in one lane per debate, ordered left to right");
  const defs = svg.append("defs");
  defs.append("clipPath").attr("id", "plot-clip").append("rect");
  const plotWrap = svg.append("g").attr("clip-path", "url(#plot-clip)");
  const plot = plotWrap.append("g");
  const gLanes = plot.append("g");
  const gGrid = plot.append("g");
  const gEdges = plot.append("g");
  const gNodes = plot.append("g");
  const gLabels = plot.append("g").attr("class", "labels");  // above every node
  const gGutter = svg.append("g").attr("class", "gutter");
  gGutter.append("rect").attr("class", "bg");
  // the axis lives in its own strip above the scrolling stage, so it stays in view
  const axisSvg = d3.select("#axis").append("svg").attr("aria-hidden", "true");
  const gAxis = axisSvg.append("g").attr("class", "axis");
  const tip = d3.select("#tip");

  d3.select("#subtitle").text(
    `${nodes.length} papers, ${edges.length} citations. Each debate gets its own lane; ` +
    `citations run from the citing paper (right) to the paper it cites (left). `);
  const sub = d3.select("#subtitle");
  sub.append("span").attr("class", "key").html('<i style="color:var(--ink)"></i>')
    .append("span").text("cites");
  sub.append("span").attr("class", "key").html('<i style="color:var(--accent)"></i>')
    .append("span").text("cited by");
  sub.append("span").attr("class", "key").html('<i class="dash" style="color:var(--ink-2)"></i>')
    .append("span").text("cites a later column");

  let zoomT = d3.zoomIdentity;
  // plain wheel scrolls the page; ⌘/Ctrl + wheel (and trackpad pinch) zooms; drag pans
  const zoom = d3.zoom().scaleExtent([0.5, 6])
    .filter(ev => (ev.type === "wheel" ? ev.ctrlKey || ev.metaKey : !ev.button && ev.type !== "dblclick"))
    .on("zoom", ev => { zoomT = ev.transform; applyZoom(); });
  svg.call(zoom).on("dblclick.zoom", null);
  svg.on("click", ev => { if (ev.target === svg.node() || ev.target.classList.contains("lane-bg")) select(null); });

  // ---------------------------------------------------------------- layout
  let L = null;  // last computed layout

  function layout() {
    const width = Math.max(720, stage.node().clientWidth);  // excludes the scrollbar
    const key = n => (state.order === "year" ? n.year : n.bin);
    const vis = nodes.filter(n => state.visible.has(n.debate));
    const cols = [...new Set(vis.map(key))].sort((a, b) => a - b);
    const counts = d3.rollup(vis, v => v.length, key);

    // Column widths: a small base for every column, and the remaining width shared out
    // in proportion to how many papers each column holds, so dense recent years get room
    // and sparse old ones stay narrow. Always fits the stage width (nothing is clipped).
    const isBreak = i => i > 0 && state.order === "year" && cols[i] - cols[i - 1] > 6;
    const nBreaks = cols.filter((_, i) => isBreak(i)).length;
    const avail = width - GUTTER - RIGHT - nBreaks * BREAK_W;
    const free = Math.max(0, avail - cols.length * BASE_COL);
    const scale = free > 0 ? 1 : avail / (cols.length * BASE_COL);
    const col = new Map(), breaks = [];
    let x = GUTTER;
    cols.forEach((c, i) => {
      if (isBreak(i)) { breaks.push(x + BREAK_W / 2); x += BREAK_W; }
      const w = (BASE_COL + free * (counts.get(c) / vis.length)) * scale;
      col.set(c, { x0: x, w, cx: x + w / 2 });
      x += w;
    });
    const xOf = c => col.get(c).cx;

    // Lanes: in each (lane, column) cell the papers form a small centred grid,
    // most-cited first, as wide as the column allows.
    const specs = [];
    for (const d of debates) {
      if (!state.visible.has(d.id)) continue;
      const mine = vis.filter(n => n.debate === d.id);
      const cells = [];
      for (const [c, g] of d3.group(mine, key)) {
        g.sort((a, b) => b.indeg - a.indeg || a.id - b.id);
        const { w, cx } = col.get(c);
        const fit = Math.max(1, Math.floor((w - 4) / CELL_W));
        const perRow = Math.min(fit, g.length, Math.ceil(Math.sqrt(g.length * 1.6)));
        const rows = d3.range(Math.ceil(g.length / perRow)).map(i => g.slice(i * perRow, (i + 1) * perRow));
        const rowH = rows.map(r => d3.max(r, n => 2 * n.r) + NODE_GAP);
        cells.push({ rows, rowH, h: d3.sum(rowH) - NODE_GAP, cx, w });
      }
      const h = Math.max(MIN_LANE, (d3.max(cells, c => c.h) || 0) + 2 * LANE_PAD);
      specs.push({ d, mine, cells, h });
    }
    // stretch lanes to fill the visible height (up to a limit) so edges have room
    const natural = 8 + d3.sum(specs, sp => sp.h + LANE_GAP);
    const extra = Math.max(0, stage.node().clientHeight - 10 - natural);
    const grow = specs.length ? Math.min(MAX_GROW, extra / specs.length) : 0;
    let y = 8;
    const lanes = [];
    for (const { d, mine, cells, h: h0 } of specs) {
      const laneH = h0 + grow;
      for (const cell of cells) {
        let yy = y + (laneH - cell.h) / 2;
        cell.rows.forEach((r, i) => {
          const rowW = d3.sum(r, n => 2 * n.r) + NODE_GAP * (r.length - 1);
          const sx = Math.min(1, (cell.w - 2) / rowW);   // squeeze a row that's too wide
          let xx = cell.cx - (rowW * sx) / 2;
          for (const n of r) {
            n.x = xx + n.r * sx;
            n.y = yy + cell.rowH[i] / 2 - NODE_GAP / 2;
            xx += (2 * n.r + NODE_GAP) * sx;
          }
          yy += cell.rowH[i];
        });
      }
      lanes.push({ id: d.id, name: d.name, y, h: laneH, count: mine.length });
      y += laneH + LANE_GAP;
    }
    for (const n of nodes) n.vis = state.visible.has(n.debate);
    const visEdges = edges.filter(e => e.s.vis && e.t.vis && (state.essayEdges || e.s.id !== ESSAY));
    for (const e of visEdges) e.back = key(e.s) < key(e.t);
    const plotRight = GUTTER + avail + nBreaks * BREAK_W;
    placeLabels(vis, plotRight, y);
    return { width, height: Math.max(y + 10, stage.node().clientHeight), cols, xOf, breaks,
             lanes, visEdges, key, plotRight };
  }

  // Greedy label placement, most-cited first: try right, left, above, below the node;
  // a label that fits nowhere without overlapping another label or a node is hidden
  // (it still appears when its paper is hovered or selected).
  const measureCtx = document.createElement("canvas").getContext("2d");
  measureCtx.font = '11px system-ui, -apple-system, "Segoe UI", sans-serif';
  function placeLabels(vis, plotRight, plotBottom) {
    const H = 13, P = 4;
    const hit = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
    const obstacles = vis.map(n => ({ x0: n.x - n.r, x1: n.x + n.r, y0: n.y - n.r, y1: n.y + n.r, id: n.id }));
    const placed = [];
    const order = [...vis].sort((a, b) => b.indeg - a.indeg || a.id - b.id);
    for (const n of order) {
      const w = measureCtx.measureText(label(n)).width + 2;
      const opts = [
        { dx: n.r + P, dy: 0, anchor: "start", box: { x0: n.x + n.r + P, x1: n.x + n.r + P + w, y0: n.y - H / 2, y1: n.y + H / 2 } },
        { dx: -(n.r + P), dy: 0, anchor: "end", box: { x0: n.x - n.r - P - w, x1: n.x - n.r - P, y0: n.y - H / 2, y1: n.y + H / 2 } },
        { dx: 0, dy: -(n.r + 2 + H / 2), anchor: "middle", box: { x0: n.x - w / 2, x1: n.x + w / 2, y0: n.y - n.r - 2 - H, y1: n.y - n.r - 2 } },
        { dx: 0, dy: n.r + 2 + H / 2, anchor: "middle", box: { x0: n.x - w / 2, x1: n.x + w / 2, y0: n.y + n.r + 2, y1: n.y + n.r + 2 + H } },
      ];
      const ok = o => o.box.x0 >= GUTTER && o.box.x1 <= plotRight + RIGHT && o.box.y0 >= 0 && o.box.y1 <= plotBottom
        && !placed.some(b => hit(b, o.box)) && !obstacles.some(b => b.id !== n.id && hit(b, o.box));
      const wanted = state.allLabels || n.indeg >= TOP_LABEL_INDEG;
      const best = opts.find(ok);
      n.lab = { ...(best || opts.find(o => o.box.x1 <= plotRight + RIGHT) || opts[1]), show: wanted && !!best };
      if (n.lab.show) placed.push(n.lab.box);
    }
  }

  function edgePath(e) {
    const a = e.s, b = e.t;
    if (a.debate === b.debate) {          // same lane: arch over the lane
      const dx = b.x - a.x, lift = Math.min(70, Math.abs(dx) * 0.22 + 10);
      return `M${a.x},${a.y}C${a.x + dx * 0.25},${a.y - lift} ${a.x + dx * 0.75},${b.y - lift} ${b.x},${b.y}`;
    }
    const mx = (a.x + b.x) / 2;            // across lanes: horizontal-tangent S-curve
    return `M${a.x},${a.y}C${mx},${a.y} ${mx},${b.y} ${b.x},${b.y}`;
  }

  // ---------------------------------------------------------------- render
  function render(animate) {
    L = layout();
    const t = animate ? d3.transition().duration(DUR).ease(d3.easeCubicInOut) : null;
    const tr = sel => (t ? sel.transition(t) : sel);

    svg.attr("width", L.width).attr("height", L.height);
    defs.select("#plot-clip rect").attr("x", GUTTER).attr("y", 0)
      .attr("width", L.width - GUTTER).attr("height", L.height);

    // lane backgrounds
    gLanes.selectAll("rect.lane-bg").data(L.lanes, d => d.id).join(
      enter => enter.append("rect").attr("class", "lane-bg").attr("x", 0).attr("y", d => d.y)
        .attr("height", d => d.h).attr("opacity", 0),
      update => update,
      exit => tr(exit).attr("opacity", 0).remove())
      .attr("width", L.width * 4).attr("x", -L.width)
      .style("fill", d => color(d.id)).call(s => tr(s).attr("y", d => d.y).attr("height", d => d.h).attr("opacity", 0.07));

    // column hairlines
    const top = 0, bottom = L.lanes.length ? L.lanes.at(-1).y + L.lanes.at(-1).h : 0;
    gGrid.selectAll("line").data(L.cols, c => c).join(
      enter => enter.append("line").attr("class", "colgrid").attr("x1", L.xOf).attr("x2", L.xOf)
        .attr("y1", top).attr("y2", bottom).attr("opacity", 0),
      update => update,
      exit => exit.remove())
      .call(s => tr(s).attr("x1", L.xOf).attr("x2", L.xOf).attr("y1", top).attr("y2", bottom).attr("opacity", 1));

    // edges
    gEdges.selectAll("path.edge").data(L.visEdges, e => e.key).join(
      enter => enter.append("path").attr("class", "edge").attr("d", edgePath).attr("opacity", 0),
      update => update,
      exit => tr(exit).attr("opacity", 0).remove())
      .classed("back", e => e.back)
      .style("stroke", e => color(e.s.debate))
      .call(s => tr(s).attr("d", edgePath).attr("opacity", 1));

    // nodes
    const vn = nodes.filter(n => n.vis);
    gNodes.selectAll("g.node").data(vn, n => n.id).join(
      enter => {
        const g = enter.append("g").attr("class", "node").classed("essay", n => n.id === ESSAY)
          .attr("transform", n => `translate(${n.x},${n.y})`).attr("opacity", 0)
          .attr("tabindex", 0).attr("role", "button")
          .attr("aria-label", n => `${label(n)}: ${n.title}`);
        g.append("circle").attr("class", "dot").attr("r", n => n.r).style("fill", n => color(n.debate));
        g.append("circle").attr("class", "hit").attr("r", n => Math.max(12, n.r + 4));
        g.on("pointerenter", (ev, n) => { state.hover = n.id; highlight(); showTip(ev, n); })
          .on("pointermove", (ev, n) => showTip(ev, n))
          .on("pointerleave", () => { state.hover = null; highlight(); tip.style("display", "none"); })
          .on("click", (ev, n) => { ev.stopPropagation(); select(n.id); })
          .on("focus", (ev, n) => { state.hover = n.id; highlight(); })
          .on("blur", () => { state.hover = null; highlight(); })
          .on("keydown", (ev, n) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(n.id); } });
        return g;
      },
      update => update,
      exit => tr(exit).attr("opacity", 0).remove())
      .call(s => tr(s).attr("transform", n => `translate(${n.x},${n.y})`).attr("opacity", 1));
    gLabels.selectAll("text.lbl").data(vn, n => n.id).join(
      enter => enter.append("text").attr("class", "lbl").text(n => label(n))
        .attr("transform", n => `translate(${n.x},${n.y})`).attr("opacity", 0),
      update => update,
      exit => exit.remove())
      .attr("text-anchor", n => n.lab.anchor)
      .attr("x", n => n.lab.dx).attr("y", n => n.lab.dy).attr("dy", "0.32em")
      .classed("hidden", n => !n.lab.show)
      .call(s => tr(s).attr("transform", n => `translate(${n.x},${n.y})`).attr("opacity", 1));

    renderGutter(tr);
    renderAxis();
    applyZoom();
    highlight();
    if (state.table) renderTable();
  }

  function wrap(text, maxChars) {
    const words = text.split(/\s+/), lines = [];
    let cur = "";
    for (const w of words) {
      if ((cur + " " + w).trim().length > maxChars && cur) { lines.push(cur); cur = w; }
      else cur = (cur + " " + w).trim();
    }
    if (cur) lines.push(cur);
    return lines;
  }

  function renderGutter() {
    gGutter.select("rect.bg").attr("x", 0).attr("y", 0).attr("width", GUTTER - 8).attr("height", L.height);
    const g = gGutter.selectAll("g.lane").data(L.lanes, d => d.id).join(enter => {
      const e = enter.append("g").attr("class", "lane");
      e.append("rect").attr("class", "bar").attr("x", 12).attr("width", 4).attr("rx", 2);
      e.append("text").attr("class", "name").attr("x", 26);
      e.append("text").attr("class", "count").attr("x", 26);
      return e;
    });
    g.select("rect.bar").style("fill", d => color(d.id));
    g.select("text.name").each(function (d) {
      const lines = wrap(d.name, 30);
      d3.select(this).selectAll("tspan").data(lines).join("tspan")
        .attr("x", 26).attr("dy", (_, i) => (i ? "1.25em" : 0)).text(s => s);
      d.lines = lines.length;
    });
    g.select("text.count").text(d => `${d.count} paper${d.count === 1 ? "" : "s"}`);
  }

  function renderAxis() {
    axisSvg.attr("width", L.width).attr("height", AXIS_H);
    gAxis.selectAll("text.title").data([0]).join("text").attr("class", "title")
      .attr("x", 26).attr("y", AXIS_H - 12)
      .text(state.order === "year" ? "Year first appeared →" : "Topological bin (citation depth) →");
    gAxis.selectAll("line.base").data([0]).join("line").attr("class", "base")
      .attr("x1", GUTTER).attr("y1", AXIS_H - 0.5).attr("y2", AXIS_H - 0.5);
    gAxis.selectAll("text.tick").data(L.cols, c => c).join("text").attr("class", "tick")
      .attr("text-anchor", "middle").attr("y", AXIS_H - 12)
      .text(c => (state.order === "year" ? yearText(c) : c));
    gAxis.selectAll("g.brk").data(L.breaks).join(enter => {
      const e = enter.append("g").attr("class", "brk");
      e.append("line").attr("class", "brk").attr("x1", -4).attr("x2", 0).attr("y1", 5).attr("y2", -5);
      e.append("line").attr("class", "brk").attr("x1", 0).attr("x2", 4).attr("y1", 5).attr("y2", -5);
      return e;
    });
  }

  function applyZoom() {
    if (!L) return;
    plot.attr("transform", zoomT);
    const k = zoomT.k;
    gLabels.selectAll("text.lbl").style("font-size", `${11 / k}px`).style("stroke-width", `${3 / k}px`);
    gNodes.selectAll("g.node circle.dot").attr("r", n => n.r);
    gGutter.selectAll("g.lane").each(function (d) {
      const top = zoomT.applyY(d.y), h = d.h * k, mid = top + h / 2;
      const g = d3.select(this);
      const blockH = (d.lines || 1) * 15 + 14;
      const y0 = Math.max(top + 4, mid - blockH / 2);
      g.select("rect.bar").attr("y", top + 4).attr("height", Math.max(0, h - 8));
      g.select("text.name").attr("y", y0 + 11);
      g.select("text.count").attr("y", y0 + 11 + (d.lines || 1) * 15);
      g.attr("display", top + h < 0 || top > L.height ? "none" : null);
    });
    gAxis.selectAll("text.tick").attr("x", c => zoomT.applyX(L.xOf(c)))
      .attr("display", c => (zoomT.applyX(L.xOf(c)) < GUTTER ? "none" : null));
    gAxis.select("line.base").attr("x2", L.width - RIGHT);
    gAxis.selectAll("g.brk").attr("transform", b => `translate(${zoomT.applyX(b)},${AXIS_H - 1})`)
      .attr("display", b => (zoomT.applyX(b) < GUTTER ? "none" : null));
  }

  // ---------------------------------------------------------------- highlight / search / select
  function matches(n) {
    const q = state.query.trim().toLowerCase();
    return !q || n.title.toLowerCase().includes(q) || n.authors.toLowerCase().includes(q);
  }

  function highlight() {
    const focus = state.hover ?? state.selected;
    const q = state.query.trim();
    const on = new Set();
    let mode = null;
    if (focus != null && byId.get(focus).vis) {
      mode = "focus";
      on.add(focus);
      for (const t of cites.get(focus)) on.add(t.id);
      for (const s of citedBy.get(focus)) on.add(s.id);
    } else if (q) {
      mode = "search";
      for (const n of nodes) if (n.vis && matches(n)) on.add(n.id);
    }
    svg.classed("focus", mode !== null);
    gNodes.selectAll("g.node").classed("on", n => on.has(n.id)).classed("sel", n => n.id === state.selected);
    gLabels.selectAll("text.lbl").classed("on", n => on.has(n.id)).classed("focus", n => n.id === focus);
    gEdges.selectAll("path.edge")
      .classed("out", e => mode === "focus" && e.s.id === focus)
      .classed("in", e => mode === "focus" && e.t.id === focus)
      .classed("match", e => mode === "search" && on.has(e.s.id) && on.has(e.t.id));
    // raise highlighted edges above the rest
    gEdges.selectAll("path.out, path.in").raise();
  }

  function showTip(ev, n) {
    tip.style("display", "block").selectAll("*").remove();
    tip.append("div").attr("class", "t").text(n.title);
    tip.append("div").attr("class", "m").text(
      `${n.authors} · ${yearText(n.year)} · bin ${n.bin} · cited by ${n.indeg} · cites ${n.outdeg}`);
    tip.append("div").attr("class", "m").text(debateName.get(n.debate));
    const pad = 14, w = tip.node().offsetWidth, h = tip.node().offsetHeight;
    let x = ev.clientX + pad, y = ev.clientY + pad;
    if (x + w > window.innerWidth - 8) x = ev.clientX - w - pad;
    if (y + h > window.innerHeight - 8) y = ev.clientY - h - pad;
    tip.style("left", `${x}px`).style("top", `${y}px`);
  }

  function select(id) {
    state.selected = id;
    document.body.classList.toggle("panel-open", id != null);
    renderPanel();
    render(false);  // stage width changes with the panel
  }

  function paperList(parent, list) {
    const ul = parent.append("ul");
    const sorted = [...list].sort((a, b) => b.year - a.year || a.authors.localeCompare(b.authors));
    for (const p of sorted) {
      const b = ul.append("li").append("button").attr("type", "button").on("click", () => select(p.id));
      b.append("span").attr("class", "sw").style("background", color(p.debate));
      b.append("span").text(`${label(p)}: ${p.title}`);
    }
    if (!list.length) parent.append("div").attr("class", "meta").text("None in this network.");
  }

  function renderPanel() {
    const panel = d3.select("#panel");
    panel.selectAll("*").remove();
    if (state.selected == null) return;
    const n = byId.get(state.selected);
    const top = panel.append("div").attr("class", "top");
    top.append("span").attr("class", "meta").text(`Node ${n.id}`);
    top.append("button").attr("type", "button").attr("aria-label", "Close").text("Close")
      .on("click", () => select(null));
    panel.append("h2").text(n.title);
    panel.append("div").attr("class", "meta").text(
      `${n.authors} · first appeared ${yearText(n.year)} · topological bin ${n.bin}`);
    const deb = panel.append("div").attr("class", "deb");
    deb.append("span").attr("class", "sw").style("background", color(n.debate));
    deb.append("span").text(debateName.get(n.debate));
    const links = panel.append("div").attr("class", "links");
    if (n.pdf && localPdfs) {
      links.append("a").attr("class", "pdf").attr("href", n.pdf)
        .attr("target", "_blank").attr("rel", "noopener").text("Open PDF ↗");
    }
    if (n.url) {
      links.append("a").attr("class", "pdf").attr("href", n.url)
        .attr("target", "_blank").attr("rel", "noopener").text("Source ↗");
    }
    panel.append("h3").text("Abstract");
    panel.append("p").attr("class", n.abstract ? "abs" : "abs none")
      .text(n.abstract || "No abstract available.");
    panel.append("h3").text(`Cites (${cites.get(n.id).length})`);
    paperList(panel, cites.get(n.id));
    panel.append("h3").text(`Cited by (${citedBy.get(n.id).length})`);
    paperList(panel, citedBy.get(n.id));
  }

  // ---------------------------------------------------------------- table view
  function renderTable() {
    const cols = [
      ["Year", n => yearText(n.year), "num"], ["Bin", n => n.bin, "num"],
      ["Authors", n => n.authors], ["Title", n => n.title],
      ["Debate", n => debateName.get(n.debate)],
      ["Cited by", n => n.indeg, "num"], ["Cites", n => n.outdeg, "num"],
    ];
    d3.select("#table-wrap thead").selectAll("tr").data([0]).join("tr")
      .selectAll("th").data(cols).join("th").attr("class", c => c[2] || null).text(c => c[0]);
    const key = state.order === "year" ? (n => n.year) : (n => n.bin);
    const rows = nodes.filter(n => n.vis && matches(n))
      .sort((a, b) => key(a) - key(b) || a.debate - b.debate || a.authors.localeCompare(b.authors));
    const tr = d3.select("#table-wrap tbody").selectAll("tr").data(rows, n => n.id).join("tr")
      .on("click", (ev, n) => select(n.id));
    tr.order();
    tr.selectAll("td").data(n => cols.map(c => [c, n])).join("td")
      .attr("class", ([c]) => c[2] || null)
      .each(function ([c, n]) {
        const td = d3.select(this);
        td.selectAll("*").remove();
        td.text("");
        if (c[0] === "Debate") td.append("span").attr("class", "sw").style("background", color(n.debate));
        td.append("span").text(c[1](n));
      });
  }

  // ---------------------------------------------------------------- controls
  d3.selectAll("[data-order]").on("click", function () {
    state.order = this.dataset.order;
    d3.selectAll("[data-order]").attr("aria-pressed", function () { return String(this.dataset.order === state.order); });
    svg.transition().duration(DUR).call(zoom.transform, d3.zoomIdentity);
    render(true);
  });

  const chipBox = d3.select("#chips");
  const chips = chipBox.selectAll("button.chip").data(debates).join("button")
    .attr("type", "button").attr("class", "chip").attr("title", d => d.name)
    .attr("aria-pressed", "true")
    .on("click", (ev, d) => {
      if (state.visible.has(d.id)) state.visible.delete(d.id); else state.visible.add(d.id);
      syncChips(); render(true);
    });
  chips.append("span").attr("class", "sw").style("background", d => color(d.id));
  chips.append("span").attr("class", "t").text(d => SHORT[d.name] || d.name);
  chipBox.node().appendChild(document.getElementById("all"));
  chipBox.node().appendChild(document.getElementById("none"));
  function syncChips() { chips.attr("aria-pressed", d => String(state.visible.has(d.id))); }
  d3.select("#all").on("click", () => { debates.forEach(d => state.visible.add(d.id)); syncChips(); render(true); });
  d3.select("#none").on("click", () => { state.visible.clear(); syncChips(); render(true); });

  d3.select("#essay-edges").on("change", function () { state.essayEdges = this.checked; render(true); });
  d3.select("#all-labels").on("change", function () { state.allLabels = this.checked; render(false); });
  d3.select("#search").on("input", function () { state.query = this.value; highlight(); if (state.table) renderTable(); });
  d3.select("#view-toggle").on("click", function () {
    state.table = !state.table;
    this.setAttribute("aria-pressed", String(state.table));
    this.textContent = state.table ? "Graph" : "Table";
    document.body.classList.toggle("table-mode", state.table);
    if (state.table) renderTable(); else render(false);
  });
  d3.select("#reset-zoom").on("click", () => svg.transition().duration(DUR).call(zoom.transform, d3.zoomIdentity));
  document.addEventListener("keydown", ev => { if (ev.key === "Escape" && state.selected != null) select(null); });
  let resizeTimer;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => render(false), 120); });

  render(false);
})();
