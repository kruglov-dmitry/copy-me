"use strict";

const data = JSON.parse(document.querySelector("#universe-data").textContent);
const svg = document.querySelector("#map");
const scene = document.querySelector("#scene");
const viewport = document.querySelector("#viewport");
const panel = document.querySelector("#detail");
const nodeLayer = document.querySelector("#nodes");
const edgeLayer = document.querySelector("#edges");
const ns = "http://www.w3.org/2000/svg";
const positions = [[450, 82], [679, 158], [736, 333], [583, 467], [317, 467], [164, 333], [221, 158]];
const glyphs = [
  ["011110","010010","110011","100001","100001","111111"],
  ["111000","101000","111110","001010","001111","000101"],
  ["011110","010010","110011","100101","101001","111111"],
  ["001100","011110","111111","011110","001100","000000"],
  ["110011","110011","011110","001100","011110","110011"],
  ["000100","001100","011111","110110","001100","001000"],
  ["001100","011110","111111","111111","100001","111111"],
];
let active = null;
let scale = 1;
let offset = {x: 0, y: 0};
let drag = null;

function svgElement(tag, attributes = {}, value = "") {
  const element = document.createElementNS(ns, tag);
  for (const [key, attr] of Object.entries(attributes)) element.setAttribute(key, attr);
  if (value) element.textContent = value;
  return element;
}

function html(tag, value = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

function link(label, url) {
  const element = html("a", label);
  element.href = url;
  return element;
}

const edges = data.relationships.map(({source, target}) => {
  const [x1, y1] = positions[source];
  const [x2, y2] = positions[target];
  const line = svgElement("line", {x1, y1, x2, y2, class: "edge"});
  edgeLayer.append(line);
  return line;
});

const nodes = data.categories.map((category, index) => {
  const [x, y] = positions[index];
  const group = svgElement("g", {
    class: "node", transform: `translate(${x} ${y})`, tabindex: 0,
    role: "button", "aria-pressed": false,
    "aria-label": `${category.name}, ${category.discussion_count} supporting discussions`,
  });
  group.append(svgElement("path", {
    d: "M-81 -45H81v6h6v78h-6v6H-81v-6h-6v-78h6z", class: "plate",
  }));
  const glyph = svgElement("g", {
    transform: "translate(-12 -34)", fill: "currentColor", class: "glyph",
    "shape-rendering": "crispEdges", "aria-hidden": true,
  });
  glyphs[index].forEach((row, py) => [...row].forEach((pixel, px) => {
    if (pixel === "1") glyph.append(svgElement("rect", {x: px * 4, y: py * 4, width: 4, height: 4}));
  }));
  group.append(glyph,
    svgElement("text", {class: "name", y: 10, "text-anchor": "middle"}, category.name),
    svgElement("text", {class: "count", y: 31, "text-anchor": "middle"}, `${category.discussion_count} discussions`));
  group.addEventListener("click", () => select(index));
  group.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      select(index);
    }
  });
  nodeLayer.append(group);
  return group;
});

function highlight(index) {
  active = index;
  const related = new Set();
  data.relationships.forEach(({source, target}, i) => {
    const on = index !== null && (index === source || index === target);
    edges[i].classList.toggle("on", on);
    edges[i].classList.toggle("dim", index !== null && !on);
    if (on) related.add(source === index ? target : source);
  });
  nodes.forEach((node, i) => {
    node.classList.toggle("selected", i === index);
    node.classList.toggle("related", related.has(i));
    node.classList.toggle("dim", index !== null && i !== index && !related.has(i));
    node.setAttribute("aria-pressed", i === index);
  });
}

function button(label, action) {
  const control = html("button", label);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function heading(label) {
  const title = html("h3", label);
  title.tabIndex = -1;
  return title;
}

function select(index) {
  highlight(index);
  const category = data.categories[index];
  const back = button("← Overall map", () => {
    overview();
    nodes[index].focus();
  });
  back.className = "back";
  panel.replaceChildren(back, html("p", category.name), heading(category.principle.title),
    html("p", category.principle.principle));
  const terms = html("dl");
  for (const [label, key] of [
    ["Rationale", "rationale"], ["When it applies", "applicability"],
    ["Exceptions", "exceptions"], ["Agent guidance", "guidance"],
  ]) {
    if (category.principle[key]) terms.append(html("dt", label), html("dd", category.principle[key]));
  }
  panel.append(terms);
  const connections = data.relationships.filter(edge => edge.source === index || edge.target === index);
  if (connections.length) {
    const details = html("details");
    details.append(html("summary", "Why these categories are connected"));
    const list = html("ul");
    for (const edge of connections) {
      const other = edge.source === index ? edge.target : edge.source;
      const item = html("li");
      item.append(button(data.categories[other].name, () => {
        select(other);
        panel.querySelector("h3").focus();
      }), document.createTextNode(` · ${edge.reason}`));
      list.append(item);
    }
    details.append(list);
    panel.append(details);
  }
  panel.append(html("h3", "Supporting evidence"));
  for (const ref of category.principle.evidence) {
    const details = html("details");
    details.append(html("summary", `${ref.repository} #${ref.pr}`));
    if (ref.note) details.append(html("p", ref.note));
    if (ref.body) details.append(html("blockquote", ref.body));
    const links = html("p");
    links.append(link("Local evidence", ref.local));
    if (ref.github) links.append(document.createTextNode(" · "), link("Original on GitHub", ref.github));
    details.append(links);
    panel.append(details);
  }
  panel.scrollTop = 0;
}

function overview() {
  highlight(null);
  const list = html("ul");
  data.categories.forEach((category, index) => {
    const item = html("li");
    item.append(button(category.name, () => {
      select(index);
      panel.querySelector("h3").focus();
    }));
    list.append(item);
  });
  panel.replaceChildren(heading("Explore the findings"),
    html("p", "Choose a category to read its principle, see where it applies, and inspect the original review discussion."),
    list);
}

function updateView() {
  scene.setAttribute("transform", `translate(${offset.x} ${offset.y}) scale(${scale})`);
}

function svgPoint(event) {
  return new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
}

function zoom(multiplier, center = {x: 450, y: 320}) {
  const next = Math.min(3, Math.max(.7, scale * multiplier));
  offset.x = center.x - (center.x - offset.x) * next / scale;
  offset.y = center.y - (center.y - offset.y) * next / scale;
  scale = next;
  updateView();
}

document.querySelector("#map-count").textContent = `${nodes.length} categories`;
document.querySelector("#zoom-in").addEventListener("click", () => zoom(1.25));
document.querySelector("#zoom-out").addEventListener("click", () => zoom(.8));
document.querySelector("#reset").addEventListener("click", () => {
  scale = 1;
  offset = {x: 0, y: 0};
  updateView();
  overview();
});
svg.addEventListener("wheel", event => {
  event.preventDefault();
  zoom(event.deltaY < 0 ? 1.13 : .885, svgPoint(event));
}, {passive: false});
svg.addEventListener("pointerdown", event => {
  if (event.button !== 0 || event.target.closest(".node")) return;
  const point = svgPoint(event);
  drag = {x: point.x - offset.x, y: point.y - offset.y};
  svg.setPointerCapture(event.pointerId);
  viewport.classList.add("dragging");
});
svg.addEventListener("pointermove", event => {
  if (!drag) return;
  const point = svgPoint(event);
  offset = {x: point.x - drag.x, y: point.y - drag.y};
  updateView();
});
svg.addEventListener("lostpointercapture", () => {
  drag = null;
  viewport.classList.remove("dragging");
});
viewport.addEventListener("keydown", event => {
  if (event.target !== viewport) return;
  const step = 30;
  const moves = {ArrowUp: [0, step], ArrowDown: [0, -step], ArrowLeft: [step, 0], ArrowRight: [-step, 0]};
  if (moves[event.key]) {
    const [x, y] = moves[event.key];
    offset.x += x;
    offset.y += y;
    event.preventDefault();
    updateView();
  } else if (["+", "=", "-"].includes(event.key)) {
    event.preventDefault();
    zoom(event.key === "-" ? .8 : 1.25);
  }
});
overview();
