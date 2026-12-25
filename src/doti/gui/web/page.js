// Sayfanın ortak parçaları: Python'a giden yol, düğüm yapımı, simgeler.
// Gelen hiçbir metin HTML olarak yorumlanmaz: hepsi düz yazı düğümü olarak eklenir.

export const host = window.chrome.webview;
export const send = (command) => host.postMessage(command);
export const $ = (id) => document.getElementById(id);

/** Metin olarak verilen çocuklar yazı düğümü olur. */
export function make(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

export const button = (label, onclick, properties = {}) =>
  make("button", { type: "button", onclick, ...properties }, label);

const SVG = "http://www.w3.org/2000/svg";

function drawing(tag, attributes, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

/** ``name``: index.html'deki çizimlerden biri. */
export const icon = (name) =>
  drawing("svg", { class: "icon", "aria-hidden": "true" }, drawing("use", { href: `#i-${name}` }));

/** Noktalardan harf: her satır bir sayı, her bit bir nokta. */
export function dotted(rows) {
  const dots = rows.flatMap((row, y) =>
    [0, 1, 2, 3, 4]
      .filter((x) => row & (16 >> x))
      .map((x) => drawing("circle", { cx: x * 2 + 1, cy: y * 2 + 1, r: 0.85 })),
  );
  return drawing("svg", { class: "dotted", viewBox: "0 0 10 10", "aria-hidden": "true" }, ...dots);
}
