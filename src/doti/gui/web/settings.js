// Ayarlar sayfası: sohbetin yerine açılır, solda bölümler, sağda seçilen bölüm durur.

import {
  $, GUARD_MS, LEVELS, button, deleteButton, fillList, fillSelect, keyed, make, onClick, onSubmit, pick, send,
} from "./page.js";
import { labelled, t } from "./language.js";
import { link } from "./text.js";

const LAST_USED = { id: "", name: t("En son kullanılan") };
const DRAFT = "yarım kalan mesaj";
const PLACE = "açık ayar bölümü";
const TOAST_MS = { bilgi: 6000, uyarı: 12_000, hata: 12_000 };

const page = $("settings");
const parts = [...page.querySelectorAll("nav [data-part]")];
let state = null;
let local = []; // bu bilgisayardaki modeller
let isPicked = false; // kullanıcı bu sağlayıcının modelini elle seçti
let notes = ""; // yeni sürümün anlatıldığı sayfa
let opener = null; // sayfayı açan düğme; kapanınca klavye oraya döner

// --- sayfa ----------------------------------------------------------------------------------

export const isSettingsOpen = () => !page.hidden;

/** ``focus``: bölümde klavyenin geçeceği yer. */
export function openSettings(part = "", focus = "") {
  if (!isSettingsOpen()) opener = document.activeElement;
  if (state) send({ type: "refresh_lists" }); // yenilenen sayfa listeleri zaten alacak
  if (part || !currentPart()) showPart(part || "general");
  page.hidden = false;
  document.body.dataset.page = "settings";
  const place = focus ? $(focus) : currentPart();
  (place.tagName === "UL" ? (place.querySelector("button") ?? currentPart()) : place).focus();
}

export function closeSettings() {
  if (!isSettingsOpen()) return;
  page.hidden = true;
  delete document.body.dataset.page;
  hideToast();
  (opener?.checkVisibility() ? opener : $("prompt")).focus();
}

const currentPart = () => parts.find((each) => each.ariaCurrent);

function showPart(name) {
  for (const each of parts) {
    const isShown = each.dataset.part === name;
    each.ariaCurrent = isShown ? "page" : null;
    $(`part-${each.dataset.part}`).hidden = !isShown;
    if (isShown) $("part-title").textContent = each.title;
  }
  $("parts").scrollTop = 0;
}

let toastTimer = 0;

/** Sohbet görünmezken gelen notlar burada belirir. */
export function tell(text, level) {
  clearTimeout(toastTimer);
  Object.assign($("toast"), { textContent: LEVELS[level] + text, className: level });
  toastTimer = setTimeout(hideToast, TOAST_MS[level]);
}

const hideToast = () => ($("toast").textContent = "");

// --- Python'dan gelenler --------------------------------------------------------------------

export function showSettings(next) {
  const before = state;
  state = next;
  $("theme").value = next.theme;
  fillSelect($("language"), next.languages);
  pick($("language"), next.language_choice);
  $("version-name").textContent = `Doti ${next.version}`;
  $("stop-key").textContent = next.stop_key || t("Kullanılamıyor");
  $("show-key").textContent = next.show_key || t("Kullanılamıyor");
  $("model-now").textContent = next.model ? labelled(next.provider_name, next.model) : next.busy_text || t("Model seçilmedi");
  fillSelect($("provider"), next.providers);
  if (next.provider !== before?.provider) chooseProvider(next.provider);
  // Yeni inen model listeye birazdan girer; showLocalModels onu o zaman seçer.
  else if (next.model !== before.model && next.provider === "yerel" && $("provider").value === "yerel") $("model").value = next.model;
  if (next.busy === "Kapanıyor") closeSettings(); // buradan gönderilen artık işlenmez
}

const UPDATE_TEXTS = {
  source: () => t("Kaynaktan çalışıyor; yeni sürüm git ile alınır."),
  idle: () => t("Yeni sürüm var mı diye henüz bakılmadı."),
  checking: () => t("Denetleniyor…"),
  current: () => t("En son sürümü kullanıyorsun."),
  downloading: ({ version }) => t("Doti {version} indiriliyor…", { version }),
  ready: ({ version }) => t("Doti {version} indi, kurulmaya hazır.", { version }),
  failed: ({ error }) => error,
};

export function showUpdate(update) {
  const { stage, automatic, version, percent } = update;
  const text = UPDATE_TEXTS[stage](update);
  if ($("update-text").textContent !== text) $("update-text").textContent = text;
  notes = update.notes;
  const isReady = stage === "ready";
  if (isReady && $("update-pill").hidden) offeredAt = performance.now();
  const focused = document.activeElement;
  $("auto-update").checked = automatic;
  $("auto-update").disabled = stage === "source";
  $("update-progress").hidden = stage !== "downloading";
  $("update-progress").value = percent;
  $("update-notes").hidden = !version;
  $("update-install").hidden = !isReady;
  $("update-check").hidden = isReady;
  // ``disabled`` olsaydı klavye düğmeden düşerdi.
  $("update-check").ariaDisabled = ["source", "checking", "downloading"].includes(stage);
  if (["update-check", "update-install", "update-notes"].includes(focused.id) && focused.hidden) {
    $(isReady ? "update-install" : "update-check").focus();
  }
  $("update-pill").hidden = !isReady;
  if (focused.id === "update-pill" && !isReady) $("prompt").focus();
  const what = t("Doti {version} hazır: yeniden başlat ve güncelle", { version });
  Object.assign($("update-pill"), { title: what, ariaLabel: what });
}

export function showModels({ provider, current, items }) {
  if (provider !== $("provider").value) return; // bu arada başka sağlayıcı seçildi
  if (provider !== "yerel") fillSelect($("model"), [LAST_USED, ...items]);
  if (!isPicked) pick($("model"), current);
}

function chooseProvider(id) {
  isPicked = false;
  pick($("provider"), id);
  fillSelect($("model"), [LAST_USED]);
  showLocalModels();
}

/** Bu bilgisayardakiler sorulmadan bilinir; inmemiş model listede durmaz. */
function showLocalModels() {
  const isLocal = $("provider").value === "yerel";
  $("list-models").hidden = isLocal;
  $("use-model").disabled = isLocal && !local.length;
  if (!isLocal) return;
  const { value } = $("model");
  fillSelect($("model"), local.length ? local : [{ id: "", name: t("Bu bilgisayarda henüz model yok.") }]);
  if (value && $("model").value === value) return;
  // Yeni inen model listeye durumdan sonra girer: o ana kadar yerinde başka bir model seçili görünmesin.
  if (local.length && state?.provider === "yerel") $("model").value = state.model;
  else pick($("model"), "");
}

const showDownload = ({ provider, id, name, about }) =>
  item(name, about, keyed(`download:${id}`, button(t("İndir"), () => useModel(provider, id), { ariaLabel: labelled(t("İndir"), name) })));

function useModel(provider, model) {
  send({ type: "use_model", provider, model });
  if (!state?.busy) closeSettings(); // indirme, ilerleme ve durdurma düğmesi sohbette
}

const listModels = () => send({ type: "list_models", provider: $("provider").value });

export function showSettingLists(lists) {
  const fill = (id, items) => fillList($(id), items, currentPart() ?? $("settings-close"));
  $("learns").checked = lists.learns;
  $("recalls").checked = lists.recalls;
  $("voice-sends").checked = lists.voice_sends;
  kept = lists.notes;
  let saved = "";
  for (const [number, { item, box, sent }] of editing) {
    const note = kept.find((each) => each.number === number);
    const isDone = note && sent && isSame(note.text, sent) && isSame(box.value, sent);
    if (note && !isDone) continue;
    if (isDone && item.contains(document.activeElement)) saved = `edit_note:${number}`;
    editing.delete(number);
  }
  if (adding && kept.some(({ text }) => isSame(text, adding.text))) {
    if (isSame(adding.form.elements.text.value, adding.text)) adding.form.reset();
    adding = null;
  }
  showNotes(saved);
  local = lists.models.filter(({ provider }) => provider === "yerel");
  showLocalModels();
  fill("downloads", lists.downloads.map(showDownload));
  fill("jobs", lists.jobs.map(numbered("delete_job")));
  fill("servers", lists.servers.map(showServer));
  fill("keys", lists.keys.map(showKey));
  fillSelect($("key-name"), lists.keys.map(({ name, title }) => ({ id: name, name: title })));
  for (const id of ["allow", "session", "ask", "deny"]) {
    fill(id, lists[id].map((rule) => make("li", { className: "item" }, make("code", {}, rule))));
  }
  // Varsayılan değer değişir: kullanıcının o sırada yazdığı silinmez.
  $("address-form").elements.url.defaultValue = lists.address;
  $("address-form").elements.model.defaultValue = lists.address_model;
}

const item = (title, about, ...controls) =>
  make("li", { className: "item" }, make("div", {}, make("b", {}, title), ...(about ? [make("p", {}, about)] : [])), ...controls);

const numbered = (type) => ({ number, text }) =>
  make("li", { className: "item" }, make("div", {}, text), deleteButton(text, { type, number }));

// --- notlar ---------------------------------------------------------------------------------

let kept = [];
let adding = null; // eklenmesi istenen not ve formu; hafıza doluysa yazılan kaybolmasın
// Düzeltilen notların numarası -> satırı, kutusu, gönderilen hâli. Satır, not gerçekten değişince kapanır:
// liste yenilenince ya da kayıt geri çevrilince yazılan kaybolmasın.
const editing = new Map();

const plain = (text) => text.trim().split(/\s+/).join(" ").toLowerCase();
const isSame = (one, other) => plain(one) === plain(other);

function showNotes(focus = "") {
  const items = kept.map((note) => editing.get(note.number)?.item ?? showNoteItem(note));
  fillList($("notes"), items, currentPart() ?? $("settings-close"));
  if (!kept.length && document.activeElement === $("delete-notes")) currentPart()?.focus();
  $("delete-notes").hidden = !kept.length;
  if (focus) $("notes").querySelector(`[data-key="${focus}"]`)?.focus();
}

function showNoteItem({ number, text, about }) {
  const edit = keyed(
    `edit_note:${number}`,
    button(
      t("Düzelt"),
      () => {
        editing.set(number, noteEditor(number, text));
        showNotes(`note_text:${number}`);
      },
      { className: "small-button", ariaLabel: labelled(t("Düzelt"), text) },
    ),
  );
  const what = make("div", {}, text, ...(about ? [make("p", {}, about)] : []));
  return make("li", { className: "item" }, what, edit, deleteButton(text, { type: "delete_note", number }));
}

function noteEditor(number, value) {
  const close = () => {
    editing.delete(number);
    showNotes(`edit_note:${number}`);
  };
  const submitOnEnter = (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    if (!event.repeat) form.requestSubmit(); // Düzelt'e basılı tutulan Enter kutuyu hemen kapatmasın
  };
  const box = make("textarea", {
    value,
    rows: 1,
    maxLength: 300,
    required: true,
    ariaLabel: labelled(t("Notun yeni hâli"), value),
    onkeydown: submitOnEnter,
  });
  const save = (event) => {
    event.preventDefault();
    const text = box.value.toWellFormed().trim();
    if (!text) return box.focus();
    if (text === value) return close();
    editing.get(number).sent = text;
    send({ type: "change_note", number, text });
  };
  const leave = (event) => {
    if (event.key !== "Escape") return;
    event.stopPropagation(); // ayarlar sayfası kapanmasın
    close();
  };
  const form = make(
    "form",
    { autocomplete: "off", onsubmit: save, onkeydown: leave },
    keyed(`note_text:${number}`, box),
    keyed(`save_note:${number}`, make("button", { className: "small-button main" }, t("Kaydet"))),
    keyed(`leave_note:${number}`, button(t("Vazgeç"), close, { className: "small-button" })),
  );
  return { item: make("li", { className: "item editing" }, form), box, sent: "" };
}

const setMemory = () => send({ type: "set_memory", learns: $("learns").checked, recalls: $("recalls").checked });

const mark = (isOn, text) => make("span", { className: isOn ? "mark-on" : "mark-off" }, text);

const showServer = ({ name, where, is_open }) =>
  item(name, where, mark(is_open, is_open ? t("bağlı") : t("bağlı değil")), deleteButton(name, { type: "delete_server", name }));

const showKey = ({ name, title, exists, url }) =>
  item(
    title,
    "",
    mark(exists, exists ? t("kayıtlı") : t("yok")),
    ...(url ? [keyed(`get_key:${name}`, link(t("Anahtar al"), url))] : []),
    exists
      ? deleteButton(t("{title} anahtarı", { title }), { type: "delete_key", name })
      : keyed(
          `add_key:${name}`,
          button(t("Ekle"), () => typeKey(name), {
            className: "small-button",
            ariaLabel: t("Ekle: {title} anahtarı", { title }),
          }),
        ),
  );

function typeKey(name) {
  pick($("key-name"), name);
  $("key-form").elements.key.focus();
}

// --- güncelleme -----------------------------------------------------------------------------

// Düğmeler kendiliğinden belirir; o an tıklayan başka bir şeye basıyordu. Çift tıklama da bir kez sayılır.
let offeredAt = 0;

/** Yazılmış ama gönderilmemiş mesaj, Doti yeniden açılınca kutuda dursun. */
function installUpdate({ timeStamp }) {
  if (timeStamp - offeredAt < GUARD_MS) return;
  offeredAt = timeStamp;
  localStorage.setItem(DRAFT, $("prompt").value);
  send({ type: "install_update" });
  if (!state?.busy) closeSettings(); // ne olduğu sohbette yazar
}

/** Dil değişince sayfa yenilenir: yazılan mesaj ve açık ayar bölümü yerinde kalsın. */
/** Yenilenen sayfa bunları silerdi. */
export const isFilling = () =>
  isSettingsOpen() && [...page.querySelectorAll("input, textarea")].some((each) => each.type !== "checkbox" && each.value !== each.defaultValue);

export function keepPlace() {
  localStorage.setItem(DRAFT, $("prompt").value);
  if (isSettingsOpen()) localStorage.setItem(PLACE, currentPart().dataset.part);
}

export function restorePlace() {
  const part = localStorage.getItem(PLACE);
  localStorage.removeItem(PLACE);
  if (part) openSettings(part);
}

export function restoreDraft() {
  $("prompt").value ||= localStorage.getItem(DRAFT) ?? "";
  dropDraft();
}

export const dropDraft = () => localStorage.removeItem(DRAFT);

// Güncelleme başlamadıysa kullanıcı yazmayı sürdürür: geri gelecek olan, kutunun son hâlidir.
$("prompt").addEventListener("input", ({ target }) => {
  if (localStorage.getItem(DRAFT) !== null) localStorage.setItem(DRAFT, target.value);
});

// --- düğmeler ve formlar --------------------------------------------------------------------

for (const each of parts) each.addEventListener("click", () => showPart(each.dataset.part));
onClick("settings-close", closeSettings);
document.addEventListener("keydown", (event) => {
  const isElsewhere = event.target.closest("select:open") || document.querySelector("dialog[open]");
  if (event.key !== "Escape" || event.repeat || isElsewhere || !isSettingsOpen()) return;
  event.preventDefault(); // aynı tuş konuşmadan da vazgeçirmesin
  closeSettings();
});

$("theme").addEventListener("change", ({ target }) => send({ type: "set_theme", theme: target.value }));
$("language").addEventListener("change", ({ target }) => send({ type: "set_language", language: target.value }));
$("auto-update").addEventListener("change", ({ target }) => send({ type: "set_auto_update", on: target.checked }));
onClick("update-check", ({ target }) => {
  if (target.ariaDisabled !== "true") send({ type: "check_update" });
});
onClick("update-notes", () => send({ type: "open_link", url: notes }));
onClick("update-install", installUpdate);
onClick("update-pill", installUpdate);

onClick("list-models", listModels);
$("model").addEventListener("change", () => (isPicked = true));
$("provider").addEventListener("change", ({ target }) => {
  chooseProvider(target.value);
  listModels();
});
onSubmit("model-form", ({ provider, model }) => useModel(provider, model));
onSubmit("key-form", ({ name, key }, form) => {
  send({ type: "set_key", name, key });
  form.elements.key.value = "";
});
onSubmit("address-form", ({ url, model }, form) => {
  send({ type: "set_address", url, model });
  form.reset();
});
$("voice-sends").addEventListener("change", ({ target }) => send({ type: "set_voice", sends: target.checked }));
$("learns").addEventListener("change", setMemory);
$("recalls").addEventListener("change", setMemory);
onClick("delete-notes", () => send({ type: "delete_notes" }));
onSubmit("note-form", ({ text }, form) => {
  adding = { text, form };
  send({ type: "add_note", text });
});
onSubmit("server-form", ({ name, target, args }, form) => {
  const lines = args.split("\n").map((each) => each.trim());
  send({ type: "add_server", name, target, args: lines.filter(Boolean) });
  form.reset();
});
