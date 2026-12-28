// Üst çubuktaki model düğmesinin paneli: yalnızca hemen kullanılabilecek modeller durur.

import { $, button, fillList, icon, keyed, make, onClick, send } from "./page.js";
import { openSettings } from "./settings.js";
import { labelled, t } from "./language.js";

const ICONS = { yerel: "chip", uyumlu: "plug" };

let state = null;
let models = [];

export function showModelState(next) {
  state = next;
  $("models-wait").hidden = !next.busy;
  showModels();
}

export function fillModels(lists) {
  models = lists.models;
  $("get-models").hidden = !lists.downloads.length;
  showModels();
}

/** Karşılamadaki düğme: seçilecek model yoksa panel boş olurdu. */
export function chooseModel() {
  if (models.length) $("models").showPopover({ source: $("choose-model") });
  else openSettings("model", "downloads");
}

$("models").addEventListener("beforetoggle", ({ newState }) => {
  if (newState === "open") send({ type: "refresh_lists" });
});

/** Bulut satırında model, açıklamadadır. */
const isOpen = ({ provider, id, about }) =>
  provider === state?.provider && (id || about || state.model) === state.model;

function showModels() {
  if (state) fillList($("model-list"), models.map(showModel), $("model-settings"));
}

function showModel(model) {
  const { provider, id, name, about } = model;
  const chosen = isOpen(model);
  const use = () => {
    if (state.busy) return;
    $("models").hidePopover();
    if (!chosen) send({ type: "use_model", provider, model: id });
  };
  const text = make("span", {}, make("b", {}, name), make("small", {}, about));
  const choice = button("", use, { ariaLabel: labelled(name, about), ariaDisabled: String(Boolean(state.busy)) });
  choice.append(icon(ICONS[provider] ?? "cloud"), text, ...(chosen ? [icon("check")] : []));
  if (chosen) choice.ariaCurrent = "true";
  return make("li", {}, keyed(`use:${provider}:${id}`, choice));
}

function leaveFor(section) {
  $("models").hidePopover();
  openSettings("model", section);
}
onClick("get-models", () => leaveFor("downloads"));
onClick("model-settings", () => leaveFor("provider"));
