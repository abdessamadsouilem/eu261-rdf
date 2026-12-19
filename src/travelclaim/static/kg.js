// Knowledge graph diagram. Two lanes, six columns. Click a node to read its RDF in the side panel.
// data = { lanes: [{id, title, summary}], nodes: [{id, lane, col, kind, domain, label, sub, iris, href}], edges: [{from, to, label}] }
const SVG_NS = "http://www.w3.org/2000/svg";
const KG_COLUMNS = ["Origin", "Named graph", "Records", "Linked records", "Named graph", "Origin"];

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) if (value != null) node.setAttribute(key, value);
  for (const child of children.flat()) if (child != null) node.append(child.nodeType ? child : String(child));
  return node;
}

const clip = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

function renderKnowledgeGraph(data, onSelect) {
  const W = 184, H = 44, GAP_X = 52, GAP_Y = 10, PAD = 20, HEAD = 34, LANE_HEAD = 40, LANE_GAP = 26;
  const width = PAD * 2 + KG_COLUMNS.length * W + (KG_COLUMNS.length - 1) * GAP_X;
  const at = {};
  let y = HEAD;
  const lanes = data.lanes.map((lane) => {
    const columns = KG_COLUMNS.map((_, col) => data.nodes.filter((n) => n.lane === lane.id && n.col === col));
    const rows = Math.max(1, ...columns.map((list) => list.length));
    const inner = rows * H + (rows - 1) * GAP_Y;
    const top = y + LANE_HEAD;
    columns.forEach((list, col) => {
      const height = list.length * H + Math.max(0, list.length - 1) * GAP_Y;
      list.forEach((node, i) => { at[node.id] = { x: PAD + col * (W + GAP_X), y: top + (inner - height) / 2 + i * (H + GAP_Y) }; });
    });
    const band = { lane, y, height: LANE_HEAD + inner + 16 };
    y += band.height + LANE_GAP;
    return band;
  });
  const height = y - LANE_GAP + PAD;

  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "kg-svg", role: "img",
    "aria-label": "Knowledge graph: legal sources and live data, from origin through named graphs to linked records" });
  KG_COLUMNS.forEach((title, col) =>
    root.append(svg("text", { x: PAD + col * (W + GAP_X), y: 18, class: "kg-col" }, title.toUpperCase())));
  for (const band of lanes) {
    root.append(svg("rect", { x: 6, y: band.y, width: width - 12, height: band.height, rx: 8, class: "kg-lane" }),
      svg("text", { x: PAD, y: band.y + 25, class: "kg-lane-title" }, band.lane.title),
      svg("text", { x: PAD + band.lane.title.length * 8.4 + 14, y: band.y + 25, class: "kg-lane-sub" }, band.lane.summary));
  }

  const edgeLayer = svg("g"), nodeLayer = svg("g");
  root.append(edgeLayer, nodeLayer);
  const edgeEls = [];
  for (const edge of data.edges) {
    let a = at[edge.from], b = at[edge.to];
    if (!a || !b) continue;
    if (a.x > b.x) [a, b] = [b, a];
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, bend = (x2 - x1) / 2;
    const group = svg("g", { class: `kg-edge${edge.label === "in graph" || edge.label.startsWith("prov:") ? " structural" : ""}` },
      svg("path", { d: `M${x1} ${y1} C${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}` }),
      svg("text", { x: (x1 + x2) / 2, y: (y1 + y2) / 2 - 5, "text-anchor": "middle" }, edge.label));
    edgeLayer.append(group);
    edgeEls.push({ edge, group });
  }

  const nodeEls = {};
  const wrapper = el("div", { class: "kg" }, el("div", { class: "kg-scroll" }, root));

  function trace(id) {
    wrapper.classList.toggle("tracing", id != null);
    const linked = new Set([id]);
    for (const { edge, group } of edgeEls) {
      const on = edge.from === id || edge.to === id;
      group.classList.toggle("on", on);
      if (on) { linked.add(edge.from); linked.add(edge.to); }
    }
    for (const [key, node] of Object.entries(nodeEls)) node.classList.toggle("on", linked.has(key));
  }

  function select(node) {
    for (const other of Object.values(nodeEls)) other.classList.remove("selected");
    nodeEls[node.id].classList.add("selected");
    const links = data.edges.filter((e) => e.from === node.id || e.to === node.id).map((e) => {
      const other = data.nodes.find((n) => n.id === (e.from === node.id ? e.to : e.from));
      return { label: e.label, other: other ? other.label : "" };
    });
    onSelect(node, links);
  }

  for (const node of data.nodes) {
    const { x, y: top } = at[node.id];
    const group = svg("g", { class: `kg-node kind-${node.kind} domain-${node.domain}`, transform: `translate(${x} ${top})`,
      tabindex: 0, role: "button", "aria-label": `${node.label}. ${node.sub}. Show RDF.` },
      svg("title", {}, `${node.label}${node.sub ? ` · ${node.sub}` : ""}`),
      svg("rect", { width: W, height: H, rx: 6 }),
      svg("circle", { cx: 14, cy: H / 2, r: 4 }),
      svg("text", { x: 26, y: 19, class: "label" }, clip(node.label, 24)),
      svg("text", { x: 26, y: 34, class: "sub" }, clip(node.sub || "", 29)));
    group.addEventListener("mouseenter", () => trace(node.id));
    group.addEventListener("mouseleave", () => trace(null));
    group.addEventListener("focus", () => trace(node.id));
    group.addEventListener("blur", () => trace(null));
    group.addEventListener("click", () => select(node));
    group.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(node); }
    });
    nodeLayer.append(group);
    nodeEls[node.id] = group;
  }

  wrapper.selectById = (id) => { const node = data.nodes.find((n) => n.id === id); if (node) select(node); };
  wrapper.clearSelection = () => { for (const other of Object.values(nodeEls)) other.classList.remove("selected"); };
  return wrapper;
}
