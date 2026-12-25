// NeuroX penceresi. Mesajların biçimi: gui/protocol.py
// Gelen hiçbir metin HTML olarak yorumlanmaz: hepsi düz yazı düğümü olarak eklenir.

const host = window.chrome.webview;
const send = (command) => host.postMessage(command);
const $ = (id) => document.getElementById(id);

/** Metin olarak verilen çocuklar yazı düğümü olur. */
function make(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

const button = (label, onclick, properties = {}) =>
  make("button", { type: "button", onclick, ...properties }, label);

// Basılı tutulan Enter bir düğmeye ikinci kez basmasın: "Sil"den sonraki soru da onaylanmış olurdu.
document.addEventListener("keydown", (event) => {
  const presses = ["Enter", " "].includes(event.key) && event.target.matches("button");
  if (event.repeat && presses) event.preventDefault();
});

let state = null;

// --- cevabın yazılışı -----------------------------------------------------------------------

const MAX_LINK = 4000;
const LINK = /https?:\/\/[^\s<>"'`\p{Cc}\p{Cf}]+/giu;
const PUNCTUATION = ".,;:!?…»”’*_|";

/** Cümlenin noktası ve adresi saran ayraç bağlantıya girmez; adresin kendi ayraçları kalır. */
function withoutTail(address) {
  const count = (mark) => address.split(mark).length - 1;
  const extra = { ")": count(")") - count("("), "]": count("]") - count("[") };
  let end = address.length;
  for (; end > 0; end--) {
    const last = address[end - 1];
    if (PUNCTUATION.includes(last)) continue;
    if (!(extra[last] > 0)) break;
    extra[last]--;
  }
  return address.slice(0, end);
}

/** Açılacak adresin aynısı ipucunda yazar: site adındaki yabancı harfler orada xn-- olarak görünür. */
function link(label, address) {
  const url = URL.canParse(address) ? new URL(address) : null;
  if (!url || !["http:", "https:"].includes(url.protocol) || url.href.length > MAX_LINK) return label;
  const open = () => send({ type: "open_link", url: url.href });
  return button(label, open, { className: "link", title: url.href });
}

function withLinks(text) {
  const nodes = [];
  let end = 0;
  for (const match of text.matchAll(LINK)) {
    if (match[0].length > MAX_LINK) continue;
    const address = withoutTail(match[0]);
    nodes.push(text.slice(end, match.index), link(address, address));
    end = match.index + address.length;
  }
  return make("div", { className: "text" }, ...nodes, text.slice(end));
}

/** Satır satır: tek düzenli ifade, kapanmamış çok sayıda ``` olan metinde dakikalarca sürebilir. */
function formatted(text) {
  const blocks = [];
  let lines = [];
  let fence = "";
  const flush = () => {
    const part = lines.join("\n");
    if (fence) blocks.push(make("pre", { tabIndex: 0 }, make("code", {}, part)));
    else if (part.trim()) blocks.push(withLinks(part));
    lines = [];
  };
  for (const line of text.split("\n")) {
    const [, marks, rest] = /^\s*(`{3,})(.*)$/.exec(line) ?? [];
    const opens = !fence && marks && !rest.includes("`");
    const closes = fence && marks?.startsWith(fence) && !rest.trim();
    if (opens || closes) {
      flush();
      fence = opens ? marks : "";
    } else {
      lines.push(line);
    }
  }
  if (lines.length) flush();
  return blocks;
}

// --- konuşma --------------------------------------------------------------------------------

const CHUNK = 2000;
const OUTCOMES = {
  ok: "bitti",
  error: "hata",
  denied: "reddedildi",
  held: "istekte geçmiyor, modele yeniden soruldu",
};
const LEVELS = { bilgi: "", uyarı: "Uyarı: ", hata: "Hata: " };

let log = $("log");
let open = null; // yazılmakta olan cevap ya da düşünme
const running = new Map(); // araç çağrısının kimliği -> kaydı

const isAtBottom = () => {
  const box = $("scroller");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 40;
};
const scrollToBottom = () => {
  $("scroller").scrollTop = $("scroller").scrollHeight;
};

function append(kind, ...children) {
  closeOpen();
  showActivity();
  const entry = make("div", { className: `entry ${kind}` }, ...children);
  log.append(entry);
  return entry;
}

const folded = (title, text) =>
  make("details", {}, make("summary", {}, title), make("pre", { tabIndex: 0 }, text));
const who = (name) => make("p", { className: "who" }, name);
const showUser = (text) => append("user", who("Sen"), make("div", { className: "text" }, text));
const showNote = (text) => append("note", make("p", { className: "text" }, text));
const showAnswer = (text) => append("assistant", who("NeuroX"), ...formatted(text));

function openEntry(kind) {
  const box = make("div", { className: "text" });
  const entry =
    kind === "text"
      ? append("assistant", who("NeuroX"), box)
      : append("thinking", make("details", {}, make("summary", {}, "Düşünme"), box));
  entry.ariaLive = "off"; // ekran okuyucu her parçayı ayrı okumasın; cevap bitince bir kez okunur
  return { kind, entry, box, text: "", tail: null };
}

/** Dolan bölüm satır sonunda kapanır: yeni parça gelince yalnızca son bölüm yeniden dizilir. */
function write(kind, text) {
  if (!text) return;
  if (open?.kind !== kind) open = openEntry(kind);
  open.text += text;
  const cut = open.tail?.length > CHUNK ? text.lastIndexOf("\n") + 1 : 0;
  if (cut) open.tail.appendData(text.slice(0, cut));
  if (cut || !open.tail) {
    open.tail = document.createTextNode("");
    open.box.append(make("div", {}, open.tail));
  }
  open.tail.appendData(text.slice(cut));
}

function closeOpen() {
  if (!open) return;
  const { kind, entry, box, text } = open;
  open = null;
  if (!text.trim()) return entry.remove();
  if (kind === "text") {
    entry.ariaLive = null;
    box.replaceWith(...formatted(text));
  }
}

function addTool(name, lines, status) {
  const label = make("span", {}, status);
  const entry = append(
    "tool",
    make("p", {}, make("span", { className: "who" }, name), " - ", label),
    make("ul", {}, ...lines.map((line) => make("li", {}, line))),
  );
  return { entry, label };
}

function endTool({ entry, label }, status, text) {
  label.textContent = status;
  if (!text.trim()) return;
  const first = text.trim().split("\n", 1)[0].slice(0, 160);
  entry.append(folded(`Sonuç: ${first}`, text));
}

/** İş bitti ya da durduruldu: durdurulan aracın sonucu gelmez. */
function settle() {
  closeOpen();
  showActivity();
  for (const tool of running.values()) endTool(tool, "yarıda kaldı", "");
  running.clear();
}

function showItem({ kind, text, name, ok }) {
  if (kind === "user") showUser(text);
  else if (kind === "assistant") showAnswer(text);
  else if (kind === "tool") endTool(addTool(name, [], ""), OUTCOMES[ok ? "ok" : "error"], text);
  else append("summary", folded("Önceki konuşmanın özeti", text));
}

/** Kayıtlar yeni bir kutuda hazırlanır: ekran okuyucu eski konuşmayı baştan sona okumasın. */
function showHistory(items) {
  settle();
  offerPlan(false);
  const old = log;
  log = old.cloneNode(false);
  items.forEach(showItem);
  old.replaceWith(log);
}

function showActivity(draft = "") {
  const parts = [
    state?.busy,
    state?.provider === "yok" && !state.busy && "Önce bir model seç (Listeler ve ayarlar > Model).",
    draft && `${draft} çağrısı yazılıyor…`,
  ];
  const text = parts.filter(Boolean).join(" - ");
  if ($("activity").textContent !== text) $("activity").textContent = text;
}

function offerPlan(offered) {
  $("plan").hidden = !offered;
  if (offered) guard($("plan"));
}

// --- ilerleme -------------------------------------------------------------------------------

const bars = new Map();

function showProgress({ name, phase, done, total }) {
  const label = `${phase} ${name}`;
  if (!bars.has(label)) {
    bars.set(label, make("progress"));
    $("progress").append(make("label", {}, label, bars.get(label)));
  }
  if (total) Object.assign(bars.get(label), { max: total, value: done });
}

function endProgress() {
  bars.clear();
  $("progress").replaceChildren();
}

// --- izin ve soru pencereleri ---------------------------------------------------------------

const GUARD_MS = 600; // yanlışlıkla onay olmasın: o sırada başka yere tıklayan ya da yazan olabilir
const guards = new WeakMap(); // kutunun kaçıncı beklemesinde olduğu
const waiting = []; // cevap bekleyenler, en eskisi önde
let dialog = null;

function ask(question) {
  if (waiting.some(({ id }) => id === question.id)) return;
  waiting.push(question);
  if (waiting.length === 1) showOldest();
  else countWaiting();
}

/** Kullanıcı cevapladı ya da Python soruyu kapattı. */
function dismiss(id) {
  const index = waiting.findIndex((question) => question.id === id);
  if (index < 0) return;
  waiting.splice(index, 1);
  if (index === 0) showOldest();
  else countWaiting();
}

function showOldest() {
  dialog?.close();
  dialog?.remove();
  dialog = null;
  const [oldest] = waiting;
  if (!oldest) return;
  dialog = oldest.type === "approval" ? approvalDialog(oldest) : questionDialog(oldest);
  document.body.append(dialog);
  dialog.showModal();
  dialog.focus();
  countWaiting();
  guard(dialog);
}

/** Yeri hep doludur: sıra değişince düğmeler tıklanmak üzereyken kaymasın. */
function countWaiting() {
  const others = waiting.length - 1;
  dialog.querySelector(".waiting").textContent = others
    ? `Sırada ${others} soru daha var.`
    : "Sırada başka soru yok.";
}

/** Süre kutu ekrana çizilince başlar; görünmeyen pencerede hiç başlamaz. */
function guard(box) {
  const buttons = box.querySelectorAll("button");
  const turn = (guards.get(box) ?? 0) + 1;
  guards.set(box, turn);
  if ([...buttons].includes(document.activeElement)) (dialog ?? $("prompt")).focus();
  for (const each of buttons) each.disabled = true;
  const enable = () => {
    if (guards.get(box) === turn) for (const each of buttons) each.disabled = false;
  };
  requestAnimationFrame(() => setTimeout(enable, GUARD_MS));
}

// Arkadaki pencereyi öne getiren tıklama bir düğmeye denk gelebilir.
window.addEventListener("focus", () => {
  if (dialog) guard(dialog);
  if (!$("plan").hidden) guard($("plan"));
});

/** Görülmeyen satıra izin verilmesin: sonu ekrana gelene kadar ``allowing`` kapalı kalır. */
function openWhenRead(body, allowing, hint) {
  const end = make("div", { className: "end" });
  body.append(end);
  allowing.disabled = true;
  const observer = new IntersectionObserver(
    ([entry]) => {
      hint.hidden = false; // ilk ölçümden önce bilinmez; kısa soruda yanıp sönmesin
      if (!entry.isIntersecting) return;
      observer.disconnect();
      allowing.disabled = false;
      hint.classList.add("done"); // yeri kalır: düğmeler tıklanmak üzereyken kaymasın
    },
    { root: body },
  );
  observer.observe(end);
}

const RTL = /[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\u{10800}-\u{10fff}\u{1e800}-\u{1efff}]/u;

/** Sağdan sola yazılan adlar çevresindekilerle yer değiştirir; "A'yı B'ye taşı" ters okunurdu. */
function inOrder(text) {
  if (!RTL.test(text)) return [text];
  const parts = text.split(/([^\p{L}\p{M}\p{N}]+)/u); // tek sıradakiler ayraç
  return parts.map((part, index) => (index % 2 ? part : make("bdi", {}, part)));
}

/** Enter, düğmelerden biri seçili değilse yalnızca reddedebilir: formu gönderen tek düğme reddetmektir. */
function questionFrame(title, body, allowing, refusing, onRefuse) {
  const onsubmit = (event) => {
    event.preventDefault();
    onRefuse();
  };
  const box = make("div", { className: "body", tabIndex: 0 }, ...body);
  const allow = make("fieldset", {}, ...allowing);
  const hint = make("p", { hidden: true }, "İzin verebilmek için yukarıdakini sonuna kadar kaydır.");
  if (body.length) openWhenRead(box, allow, hint);
  const frame = make(
    "dialog",
    { tabIndex: -1, closedBy: "none" }, // Esc kapatmaz: cevapsız kalan soru ajanı bekletir
    make(
      "div",
      {},
      make("h2", { id: "question-title" }, title),
      make("p", { className: "waiting" }),
      box,
      hint,
      make("form", { className: "answers", onsubmit }, allow, ...refusing, stopButton()),
    ),
  );
  const gist = [...frame.querySelectorAll(".gist")];
  gist.forEach((node, index) => (node.id = `gist-${index}`));
  frame.setAttribute("role", "alertdialog");
  frame.setAttribute("aria-labelledby", "question-title");
  frame.setAttribute("aria-describedby", gist.map(({ id }) => id).join(" "));
  return frame;
}

const stopButton = () => button("İşi durdur", () => send({ type: "stop" }), { hidden: !state?.busy });
const warning = (text) => make("p", { className: "warning gist" }, text);

function approvalDialog({ id, cards, warnings, rules }) {
  const answer = (value, note = "") => {
    send({ type: "approve", id, answer: value, note });
    dismiss(id);
  };
  const kinds = [...new Set(cards.flatMap((card) => card.kinds))].join(", ");
  const reason = make("input", { maxLength: 2000, autocomplete: "off" });
  const lasting = [
    make("p", { className: "rules exact" }, ...inOrder(`Hep izin verilirse eklenecek kural: ${rules.join(", ")}`)),
    button("Bu oturumda hep", () => answer("session")),
    button("Her zaman", () => answer("always")),
  ];
  return questionFrame(
    `İzin gerekiyor: ${kinds}`,
    [...warnings.map(warning), ...cards.map(showCard)],
    [button("Bir kez izin ver", () => answer("once")), ...(rules.length ? lasting : [])],
    [
      make("label", {}, "Reddetme nedeni (boş olabilir) ", reason),
      make("button", {}, "Reddet"),
    ],
    () => answer("deny", reason.value.trim()),
  );
}

function showCard({ kinds, summary, targets, beside, folder, hosts, details }) {
  const line = (text) => make("p", { className: "exact" }, ...inOrder(text));
  const detail = (text) => [
    make("p", {}, `Ayrıntı (${text.split("\n").length} satır):`),
    make("pre", { tabIndex: 0 }, ...inOrder(text)),
  ];
  return make(
    "section",
    {},
    make("p", { className: "exact gist" }, make("strong", {}, `${kinds.join(", ")}: `), ...inOrder(summary)),
    ...targets.map(line),
    ...beside.map((text) => line(`Yanında yazan: ${text}`)),
    ...(folder ? [line(`Klasör: ${folder}`)] : []),
    ...hosts.map((name) =>
      warning(`Bağlanılacak site: ${name} (adında İngiliz alfabesinde olmayan harf var)`),
    ),
    ...details.flatMap(detail),
  );
}

function questionDialog({ id, text, about, body, files }) {
  const answer = (yes) => {
    send({ type: "reply", id, yes });
    dismiss(id);
  };
  const sizes = files.map(({ name, size }) => make("li", {}, `${name} - ${size}`));
  return questionFrame(
    text,
    [
      ...(about ? [warning(about)] : []),
      ...(files.length ? [make("ul", {}, ...sizes)] : []),
      ...(body ? [make("pre", {}, ...inOrder(body))] : []),
    ],
    [button("Evet", () => answer(true))],
    [make("button", {}, "Hayır")],
    () => answer(false),
  );
}

// --- üst bölüm ------------------------------------------------------------------------------

const LAST_USED = { id: "", name: "En son kullanılan" };

/** Seçenekler değişmediyse dokunulmaz: açık liste her durum mesajında kapanmasın. */
function fillSelect(select, choices) {
  const wanted = JSON.stringify(choices);
  if (select.dataset.choices === wanted) return;
  select.dataset.choices = wanted;
  const { value } = select;
  select.replaceChildren(...choices.map(({ id, name }) => new Option(name, id)));
  pick(select, value);
}

function pick(select, value) {
  select.value = value;
  if (select.selectedIndex < 0) select.selectedIndex = 0;
}

function showState(next) {
  const before = state;
  state = next;
  document.title = `${next.title || "Yeni sohbet"} - NeuroX`;
  $("title").textContent = next.title || "Yeni sohbet";
  $("cloud").hidden = !next.is_cloud;
  $("model-name").textContent = next.model ? `${next.provider_name}: ${next.model}` : "Model seçilmedi";
  $("folder").textContent = `Klasör: ${next.folder}`;
  $("tokens").textContent = `${next.tokens.toLocaleString("tr")} token`;
  $("undo").disabled = !next.can_undo;
  $("version").textContent = `NeuroX ${next.version}`;
  $("hint").textContent = [
    "Enter gönderir, Shift+Enter alt satıra geçer.",
    next.stop_key
      ? `Her pencerede durdurur: ${next.stop_key}.`
      : "Her pencerede çalışan durdurma kısayolu kullanılamıyor.",
    next.show_key && `NeuroX'i öne getirir: ${next.show_key}.`,
  ].filter(Boolean).join(" ");
  fillSelect($("mode"), next.modes);
  showChosen();
  fillSelect($("provider"), next.providers);
  if (next.provider !== before?.provider) chooseProvider(next.provider);
  markChat();
  if (next.busy && !before?.busy) offerPlan(false);
  showBusy();
}

/** Ekranda seçilmek istenen değil, geçerli olan durur: Python kabul edince yeni durumu gönderir. */
function showChosen() {
  $("mode").value = state.mode;
  $("thinking").checked = state.thinking;
}

function showBusy() {
  const isBusy = Boolean(state.busy);
  $("send").disabled = !canSend();
  if (!isBusy && document.activeElement === $("stop")) $("prompt").focus();
  $("stop").hidden = !isBusy;
  if (!isBusy) settle();
  showActivity();
}

function chooseProvider(id) {
  pick($("provider"), id);
  fillSelect($("model"), [LAST_USED]);
}

function showModels({ provider, current, items }) {
  if (provider !== $("provider").value) return; // bu arada başka sağlayıcı seçildi
  fillSelect($("model"), [LAST_USED, ...items]);
  pick($("model"), current);
}

const listModels = () => send({ type: "list_models", provider: $("provider").value });

// --- yan listeler ---------------------------------------------------------------------------

/** Liste yenilenince klavyeyle gezen yerini kaybetmesin; seçili satır silindiyse başlığa dönülür. */
function fillList(id, items) {
  const list = $(id);
  const key = list.contains(document.activeElement) ? document.activeElement.dataset.key : "";
  list.replaceChildren(...(items.length ? items : [make("li", {}, "Yok")]));
  if (!key) return;
  const same = [...list.querySelectorAll("button")].find((each) => each.dataset.key === key);
  (same ?? list.closest("details").querySelector("summary")).focus();
}

function keyed(key, node) {
  node.dataset.key = key;
  return node;
}

/** Silinen geri gelmez; ilk basış yalnızca sorar, çift tıklama da ilk basıştır. */
function deleteButton(what, command) {
  let askedAt = 0;
  const name = (label) => {
    node.textContent = label;
    node.ariaLabel = `${label}: ${what}`;
  };
  const node = button("", ({ timeStamp }) => {
    if (node.textContent === "Sil") {
      askedAt = timeStamp;
      return name("Silinsin mi?");
    }
    if (timeStamp - askedAt < GUARD_MS) return;
    name("Sil");
    send(command);
  });
  node.addEventListener("blur", () => name("Sil"));
  name("Sil");
  return keyed(JSON.stringify(command), node);
}

const numbered = (type) => ({ number, text }) =>
  make("li", {}, make("span", {}, text), deleteButton(text, { type, number }));

const showChat = ({ id, title, when }) =>
  make(
    "li",
    {},
    keyed(`chat:${id}`, button(title, () => send({ type: "open_chat", id }))),
    make("small", {}, when),
    deleteButton(title, { type: "delete_chat", id }),
  );

const showServer = ({ name, where, is_open }) =>
  make(
    "li",
    {},
    make("span", {}, `${name} (${is_open ? "bağlı" : "bağlı değil"}): ${where}`),
    deleteButton(name, { type: "delete_server", name }),
  );

const showKey = ({ name, title, exists, url }) =>
  make(
    "li",
    {},
    make("span", {}, `${title}: ${exists ? "kayıtlı" : "yok"}`),
    ...(url ? [link("Anahtar al", url)] : []),
    ...(exists ? [deleteButton(`${title} anahtarı`, { type: "delete_key", name })] : []),
  );

function markChat() {
  for (const each of $("chats").querySelectorAll("button")) {
    each.ariaCurrent = each.dataset.key === `chat:${state?.chat}` ? "true" : null;
  }
}

function showLists(lists) {
  fillList("chats", lists.chats.map(showChat));
  markChat();
  $("delete-chats").hidden = !lists.chats.length;
  fillList("notes", lists.notes.map(numbered("delete_note")));
  fillList("jobs", lists.jobs.map(numbered("delete_job")));
  fillList("servers", lists.servers.map(showServer));
  fillList("keys", lists.keys.map(showKey));
  fillSelect($("key-name"), lists.keys.map(({ name, title }) => ({ id: name, name: title })));
  for (const id of ["allow", "session", "ask", "deny"]) {
    fillList(id, lists[id].map((rule) => make("li", {}, rule)));
  }
  // Varsayılan değer değişir: kullanıcının o sırada yazdığı silinmez.
  $("address-form").elements.url.defaultValue = lists.address;
  $("address-form").elements.model.defaultValue = lists.address_model;
}

// --- Python'dan gelenler --------------------------------------------------------------------

const handlers = new Map(
  Object.entries({
    state: showState,
    lists: showLists,
    history: ({ items }) => showHistory(items),
    said({ text }) {
      offerPlan(false);
      showUser(text);
    },
    text: ({ text }) => write("text", text),
    thinking: ({ text }) => write("thinking", text),
    tool_draft({ name }) {
      closeOpen();
      showActivity(name);
    },
    tool_start({ id, name, lines, side }) {
      const tool = addTool(name, lines, side ? "yardımcı" : "çalışıyor");
      if (!side) running.set(id, tool);
    },
    tool_end({ id, name, outcome, text }) {
      endTool(running.get(id) ?? addTool(name, [], ""), OUTCOMES[outcome], text);
      running.delete(id);
    },
    note: ({ text, level }) => showNote(LEVELS[level] + text),
    turn_end({ note, plan }) {
      settle();
      if (note) showNote(note);
      offerPlan(plan);
    },
    approval: ask,
    question: ask,
    closed: ({ id }) => dismiss(id),
    progress: showProgress,
    progress_end: endProgress,
    models: showModels,
  }),
);

function handle(event) {
  const handler = handlers.get(event.type);
  if (!handler) return console.error(`Bilinmeyen mesaj: ${event.type}`);
  try {
    handler(event);
  } catch (error) {
    console.error(`${event.type} işlenemedi`, error); // aynı pakette izin sorusu da olabilir
  }
}

host.addEventListener("message", ({ data: events }) => {
  const follows = isAtBottom() || events.some(({ type }) => type === "said" || type === "history");
  events.forEach(handle);
  if (follows) scrollToBottom();
});

// --- düğmeler ve formlar --------------------------------------------------------------------

const onClick = (id, action) => $(id).addEventListener("click", action);

function onSubmit(id, action) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const values = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value.trim()]));
    action(values, form);
  });
}

const MAX_TEXT = 200_000; // protocol.py ile aynı

/** İstek reddedileceği baştan belliyse yazılan metin kutuda kalır. */
const canSend = () => state !== null && !state.busy && state.provider !== "yok";

function sendPrompt() {
  const box = $("prompt");
  const text = box.value.trim();
  if (!text || !canSend()) return;
  box.setCustomValidity(text.length > MAX_TEXT ? "Mesaj çok uzun: en fazla 200.000 karakter olabilir." : "");
  if (!box.reportValidity()) return;
  send({ type: "send", text });
  box.value = "";
  box.focus();
}

function toggleSide() {
  const side = $("side");
  side.hidden = !side.hidden;
  $("side-toggle").ariaExpanded = String(!side.hidden);
}

onSubmit("composer", sendPrompt);
$("prompt").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  sendPrompt();
});
onClick("stop", () => send({ type: "stop" }));
onClick("side-toggle", toggleSide);
onClick("new-chat", () => send({ type: "new_chat" }));
onClick("undo", () => send({ type: "undo" }));
onClick("folder", () => send({ type: "pick_folder" }));
onClick("delete-chats", () => send({ type: "delete_chat", id: "" }));
onClick("list-models", listModels);
onClick("plan", ({ target }) => {
  if (!target.matches("button:enabled")) return;
  if (target.value) send({ type: "run_plan", mode: target.value });
  offerPlan(false);
  $("prompt").focus();
});

$("mode").addEventListener("change", ({ target }) => {
  send({ type: "set_mode", mode: target.value });
  showChosen();
});
$("thinking").addEventListener("change", ({ target }) => {
  send({ type: "set_thinking", on: target.checked });
  showChosen();
});
$("provider").addEventListener("change", ({ target }) => {
  chooseProvider(target.value);
  listModels();
});

onSubmit("model-form", ({ provider, model }) => send({ type: "use_model", provider, model }));
onSubmit("key-form", ({ name, key }, form) => {
  send({ type: "set_key", name, key });
  form.elements.key.value = "";
});
onSubmit("address-form", ({ url, model }, form) => {
  send({ type: "set_address", url, model });
  form.reset();
});
onSubmit("note-form", ({ text }, form) => {
  send({ type: "add_note", text });
  form.reset();
});
onSubmit("server-form", ({ name, target, args }, form) => {
  const lines = args.split("\n").map((each) => each.trim());
  send({ type: "add_server", name, target, args: lines.filter(Boolean) });
  form.reset();
});

if (window.matchMedia("(min-width: 701px)").matches) toggleSide();
send({ type: "ready" });
