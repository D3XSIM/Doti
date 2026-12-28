// Sayfanın ortak parçaları: Python'a giden yol, düğüm yapımı, simgeler.
// Gelen hiçbir metin HTML olarak yorumlanmaz: hepsi düz yazı düğümü olarak eklenir.

import { labelled, t } from "./language.js";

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

// --- düğme, form ve listeler ----------------------------------------------------------------

export const GUARD_MS = 600; // yanlışlıkla onay olmasın: o sırada başka yere tıklayan ya da yazan olabilir

export const LEVELS = { bilgi: "", uyarı: t("Uyarı: "), hata: t("Hata: ") };

export const onClick = (id, action) => $(id).addEventListener("click", action);

export function onSubmit(id, action) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const values = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value.trim().toWellFormed()]));
    action(values, form);
  });
}

/** Seçenekler değişmediyse dokunulmaz: açık liste her durum mesajında kapanmasın. */
export function fillSelect(select, choices) {
  const wanted = JSON.stringify(choices);
  if (select.dataset.choices === wanted) return;
  select.dataset.choices = wanted;
  const { value } = select;
  select.replaceChildren(...choices.map(({ id, name }) => new Option(name, id)));
  pick(select, value);
}

export function pick(select, value) {
  select.value = value;
  if (select.selectedIndex < 0) select.selectedIndex = 0;
}

/**
 * Liste yenilenince klavyeyle gezen yerini kaybetmesin; seçili satır silindiyse ``next``e geçilir.
 * Boş listede ne yazacağı ``data-empty``dedir.
 */
export function fillList(list, items, next) {
  const focused = list.contains(document.activeElement) && document.activeElement;
  const none = () => make("li", { className: "none" }, list.dataset.empty ?? t("Yok"));
  list.replaceChildren(...(items.length ? items : [none()]));
  if (!focused) return;
  const same = [...list.querySelectorAll("[data-key]")].find((each) => each.dataset.key === focused.dataset.key);
  (same ?? next).focus();
}

export function keyed(key, node) {
  node.dataset.key = key;
  return node;
}

/** Silinen geri gelmez; ilk basış yalnızca sorar, çift tıklama da ilk basıştır. */
export function deleteButton(what, command) {
  let askedAt = 0;
  let isAsking = false;
  const ask = (asks) => {
    isAsking = asks;
    node.textContent = asks ? t("Silinsin mi?") : t("Sil");
    node.ariaLabel = labelled(node.textContent, what);
    node.classList.toggle("sure", asks);
  };
  const press = ({ timeStamp }) => {
    if (!isAsking) {
      askedAt = timeStamp;
      return ask(true);
    }
    if (timeStamp - askedAt < GUARD_MS) return;
    ask(false);
    send(command);
  };
  const node = button("", press, { className: "delete" });
  node.addEventListener("blur", () => ask(false));
  ask(false);
  return keyed(JSON.stringify(command), node);
}
