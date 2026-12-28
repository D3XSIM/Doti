// Doti'nin penceresi. Mesajların biçimi: gui/protocol.py

import { Wave, light, sweep } from "./dots.js";
import { $, GUARD_MS, LEVELS, button, deleteButton, dotted, fillList, fillSelect, host, icon, keyed, make, onClick, onSubmit, send } from "./page.js";
import { keepLanguage, labelled, language, phrase, t } from "./language.js";
import { chooseModel, fillModels, showModelState } from "./models.js";
import * as settings from "./settings.js";
import { chip, fenceAfter, formatted } from "./text.js";

// Basılı tutulan Enter bir düğmeye ikinci kez basmasın: "Sil"den sonraki soru da onaylanmış olurdu.
document.addEventListener("keydown", (event) => {
  const presses = ["Enter", " "].includes(event.key) && event.target.matches("button");
  if (event.repeat && presses) event.preventDefault();
});

let state = null;

// --- araçların adları -----------------------------------------------------------------------

/** Araç adı -> yapılırken, yapılınca, adı, simgesi ve izin metninde aynı işi anlatan söz. */
const TOOLS = {
  dosya_oku: [t("Dosyayı okuyor"), t("Dosyayı okudu"), t("Dosya okuma"), "file", t("Dosyayı oku")],
  dosya_yaz: [t("Dosyaya yazıyor"), t("Dosyaya yazdı"), t("Dosya yazma"), "pen", t("Dosyaya yaz")],
  dosya_duzenle: [t("Dosyayı düzenliyor"), t("Dosyayı düzenledi"), t("Dosya düzenleme"), "pen", t("Dosyayı düzenle")],
  klasor_listele: [t("Klasöre bakıyor"), t("Klasöre baktı"), t("Klasöre bakma"), "folder", t("Klasörü listele")],
  klasor_olustur: [
    t("Klasörü hazırlıyor"), t("Klasörü hazırladı"), t("Klasör oluşturma"), "folder", t("Klasör oluştur"),
  ],
  dosya_ara: [t("Dosyalarda arıyor"), t("Dosyalarda aradı"), t("Dosya arama"), "search"],
  dosya_tasi: [t("Taşıyor"), t("Taşıdı"), t("Taşıma"), "folder", t("Taşı")],
  dosya_sil: [t("Siliyor"), t("Sildi"), t("Silme"), "trash", t("Sil")],
  komut_calistir: [t("Komut çalıştırıyor"), t("Komut çalıştırdı"), t("Komut"), "terminal", t("Komut çalıştır")],
  uygulama_ac: [t("Açıyor"), t("Açtı"), t("Açma"), "window", t("Aç")],
  web_ara: [t("İnternette arıyor"), t("İnternette aradı"), t("İnternet araması"), "search", t("İnternette ara")],
  sayfa_oku: [t("Sayfayı okuyor"), t("Sayfayı okudu"), t("Sayfa okuma"), "globe", t("Sayfayı oku")],
  hafiza: [t("Hafızasını güncelliyor"), t("Hafızasını güncelledi"), t("Hafıza"), "memory"],
  gecmis_ara: [t("Eski sohbetlere bakıyor"), t("Eski sohbetlere baktı"), t("Eski sohbetler"), "memory", t("Eski sohbetlerde ara")],
  arac_seti_ac: [t("Yeni araçlar açıyor"), t("Yeni araçlar açtı"), t("Araç açma"), "plug"],
  pencereler: [t("Pencerelerle ilgileniyor"), t("Pencerelerle ilgilendi"), t("Pencereler"), "window"],
  ekrani_oku: [t("Ekranı okuyor"), t("Ekranı okudu"), t("Ekran okuma"), "window"],
  ekran_goruntusu: [t("Ekran görüntüsü alıyor"), t("Ekran görüntüsü aldı"), t("Ekran görüntüsü"), "camera"],
  tikla: [t("Tıklıyor"), t("Tıkladı"), t("Tıklama"), "mouse", t("Tıkla")],
  yaz: [t("Klavyeyle yazıyor"), t("Klavyeyle yazdı"), t("Klavyeyle yazma"), "keyboard", t("Klavyeyle yaz")],
  tus: [t("Tuşa basıyor"), t("Tuşa bastı"), t("Tuşa basma"), "keyboard", t("Tuşa bas")],
  kaydir: [t("Kaydırıyor"), t("Kaydırdı"), t("Kaydırma"), "mouse"],
  tarayici_git: [t("Siteye gidiyor"), t("Siteye gitti"), t("Siteye gitme"), "globe", t("Tarayıcıda aç")],
  tarayici_oku: [
    t("Açık sayfayı okuyor"), t("Açık sayfayı okudu"), t("Açık sayfayı okuma"), "globe", t("Açık sayfayı oku"),
  ],
  tarayici_tikla: [t("Sayfada tıklıyor"), t("Sayfada tıkladı"), t("Sayfada tıklama"), "mouse", t("Tıkla")],
  tarayici_doldur: [t("Formu dolduruyor"), t("Formu doldurdu"), t("Form doldurma"), "keyboard", t("Doldur")],
  tarayici_sekme: [t("Sekmelerle ilgileniyor"), t("Sekmelerle ilgilendi"), t("Sekmeler"), "globe"],
  tarayici_indir: [t("İndiriyor"), t("İndirdi"), t("İndirme"), "download", t("İndir")],
  gorev_zamanla: [t("Görev zamanlıyor"), t("Görevi zamanladı"), t("Görev zamanlama"), "clock", t("Görev zamanla")],
  gorev_listele: [t("Görevlere bakıyor"), t("Görevlere baktı"), t("Görevler"), "clock"],
  gorev_sil: [t("Görevi iptal ediyor"), t("Görevi iptal etti"), t("Görev iptali"), "clock", t("Görevi iptal et")],
  alt_gorev: [t("Yardımcısı çalışıyor"), t("Yardımcısı bitirdi"), t("Yardımcı"), "branch", t("Alt görev")],
};

function toolNamed(name) {
  const [doing, done, title, picture, verb] = Object.hasOwn(TOOLS, name) ? TOOLS[name] : [name, name, name, "plug"];
  return { doing, done, title, picture, verb };
}

/** "Dosyayı oku: C:\a.txt" satırında başlığın söylediği kısım yinelenmez; fazlası varsa satır aynen kalır. */
function objectOf(line, verb) {
  if (!verb) return line;
  const colon = line.indexOf(": ");
  if (line.slice(0, colon).trim() === verb) return line.slice(colon + 2); // Fransızcada ":" önünde boşluk olur
  const [before, after] = t("Komut çalıştır (klasör: {folder})").split("{folder}");
  return line.startsWith(before) ? t("klasör: {folder}", { folder: line.slice(before.length, -after.length) }) : line;
}

// --- konuşma --------------------------------------------------------------------------------

const CHUNK = 2000;
const FRESH = 10; // belirerek gelen son parçaların sayısı
const OUTCOMES = {
  run: t("çalışıyor"),
  side: t("yardımcı"),
  ok: t("bitti"),
  error: t("hata"),
  denied: t("reddedildi"),
  held: t("istekte geçmiyor, modele yeniden soruldu"),
  again: t("atlandı"),
  stopped: t("yarıda kaldı"),
};
let log = $("log");
let open = null; // yazılmakta olan cevap ya da düşünme
let work = null; // art arda gelen adımların kutusu
let isPast = false; // kayıtlı bir sohbet diziliyor
const running = new Map(); // araç çağrısının kimliği -> kaydı

const isAtBottom = () => {
  const box = $("scroller");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 40;
};
const scrollToBottom = () => {
  // Karşılamada en alta inilmez, başı görünsün; yalnızca gelen not görünene kadar kayılır.
  if (document.body.dataset.view === "start") return log.lastElementChild?.scrollIntoView({ block: "nearest" });
  $("scroller").scrollTop = $("scroller").scrollHeight;
};

// Yazma kutusu büyüyünce ya da yan bölüm açılınca son satır görünür kalsın.
let isFollowing = true;
$("scroller").addEventListener("scroll", () => (isFollowing = isAtBottom()));
new ResizeObserver(fitHint).observe($("hint"));
new ResizeObserver(() => isFollowing && scrollToBottom()).observe($("scroller"));

const spoken = (name) => make("span", { className: "unseen who" }, name);

function append(kind, ...children) {
  closeOpen();
  if (!(kind.startsWith("note") && running.size)) closeWork(); // not gelse de süren iş bitmiş görünmesin
  const entry = make("div", { className: `entry ${kind}` }, ...children);
  log.append(entry);
  return entry;
}

const folded = (title, text) =>
  make("details", {}, make("summary", {}, title), make("pre", { tabIndex: 0 }, text));
const showUser = (text) => append("user", spoken(t("Sen")), make("div", { className: "text" }, text));
const showNote = (text, level = "bilgi") =>
  append(`note ${level}`, make("p", { className: "text" }, LEVELS[level] + text));

const undoable = new Map(); // notun numarası ve yazısı -> sohbetteki satırı
const noteKey = ({ number, text }) => `${number} ${text}`;

/** Doti kendiliğinden not aldı: ne yazdığı görünür, tek basışla geri alınır. */
function showRemembered({ number, text, before }) {
  const takeBack = () => send({ type: "undo_note", number, text, before });
  const node = button(t("Geri al"), takeBack, { className: "small-button", ariaLabel: labelled(t("Geri al"), text) });
  const said = make("p", { className: "text" }, before ? t("Not değişti: {text}", { text }) : t("Not aldı: {text}", { text }));
  append("note memory", icon("memory"), said, node);
  undoable.set(noteKey({ number, text }), { said, node });
}

function showUndone(event) {
  const line = undoable.get(noteKey(event));
  if (!line) return; // düğmeye iki kez basıldı ya da sohbet değişti
  undoable.delete(noteKey(event));
  const { said, node } = line;
  said.textContent = event.done ? t("Geri alındı: {text}", { text: event.text }) : t("Bu not sonradan değişti, dokunulmadı.");
  if (node === document.activeElement) $("prompt").focus();
  node.remove();
}

const answerEntry = (...children) => append("assistant", logo(), spoken("Doti"), ...children);
const showAnswer = (text) => answerEntry(...formatted(text));

function logo() {
  const mark = $("welcome").querySelector(".logo").cloneNode(true);
  mark.setAttribute("class", "avatar");
  return mark;
}

function openEntry(kind) {
  const box = make("div", { className: "text" });
  const entry = kind === "text" ? answerEntry(box) : addThought(box);
  entry.ariaLive = "off"; // ekran okuyucu her parçayı ayrı okumasın; cevap bitince bir kez okunur
  return { kind, entry, box, text: "", from: 0, scanned: 0, fence: "", tail: null, fresh: [] };
}

function write(kind, text) {
  if (!text) return;
  if (open?.kind !== kind) open = openEntry(kind);
  open.text += text;
  const cut = kind === "text" ? finishedPart() : 0;
  if (cut) {
    open.box.before(...formatted(open.text.slice(open.from, cut).trimEnd()));
    text = open.text.slice(cut);
    open.from = cut;
    open.box.replaceChildren();
    Object.assign(open, { tail: null, fresh: [] });
  }
  if (text) stream(text);
}

/** Boş satırla biten bölümler biçimlenebilir. Her satıra bir kez bakılır; kod bloğu bölünmez. */
function finishedPart() {
  let cut = 0;
  for (let end; (end = open.text.indexOf("\n", open.scanned)) >= 0; open.scanned = end + 1) {
    const line = open.text.slice(open.scanned, end);
    open.fence = fenceAfter(line, open.fence);
    if (!open.fence && !line.trim() && open.scanned > open.from) cut = end + 1;
  }
  return cut;
}

/** Yeni parça belirerek gelir, eskiyenler düz yazıya katılır: ekranda hep birkaç küçük düğüm oynar. */
function stream(text) {
  if (!open.tail) openSection();
  const { fresh, tail } = open;
  fresh.push(make("span", { className: "fresh" }, text));
  tail.parentNode.append(fresh.at(-1));
  if (fresh.length <= FRESH) return;
  const oldest = fresh.shift();
  oldest.remove();
  settleText(oldest.textContent);
}

function openSection() {
  open.tail = document.createTextNode("");
  open.box.append(make("div", {}, open.tail, ...open.fresh));
}

/** Dolan bölüm satır sonunda kapanır: yeni parça gelince yalnızca son bölüm yeniden dizilir. */
function settleText(text) {
  const cut = open.tail.length > CHUNK ? text.lastIndexOf("\n") + 1 : 0;
  if (cut) {
    open.tail.appendData(text.slice(0, cut));
    openSection();
  }
  open.tail.appendData(text.slice(cut));
}

function closeOpen() {
  if (!open) return;
  const { kind, entry, box, text, from } = open;
  open = null;
  if (!text.trim()) {
    entry.remove();
    if (work && !work.box.childElementCount) dropWork();
    return;
  }
  if (kind === "thinking") return endStep(entry.step, "ok");
  box.replaceWith(...formatted(text.slice(from)));
  const parts = [...entry.childNodes];
  entry.ariaLive = null;
  keepingPlace(entry, () => entry.replaceChildren(...parts)); // ekran okuyucu cevabın tamamını şimdi okur
}

/** Düğümler yeniden eklenince klavyenin yeri ve seçili yazı kaybolmasın. */
function keepingPlace(entry, work) {
  const focused = document.activeElement;
  const selection = getSelection();
  const { anchorNode, anchorOffset, focusNode, focusOffset } = selection;
  work();
  if (entry.contains(focused)) focused.focus({ preventScroll: true });
  if (!anchorNode || !entry.contains(anchorNode) || !entry.contains(focusNode)) return;
  selection.setBaseAndExtent(anchorNode, anchorOffset, focusNode, focusOffset);
}

// --- adımlar --------------------------------------------------------------------------------

const seconds = (from) => {
  const spent = Math.max(1, Math.round((performance.now() - from) / 1000));
  return spent < 60
    ? t("{seconds} sn", { seconds: spent })
    : t("{minutes} dk {seconds} sn", { minutes: Math.floor(spent / 60), seconds: spent % 60 });
};

function openWork() {
  closeOpen();
  if (work) return work;
  const label = make("span", { className: "label" }, t("Çalışıyor"));
  const time = make("span", { className: "time", ariaHidden: "true" }); // her saniye okunmasın
  const box = make("div", { className: "steps" });
  const node = make("details", { open: !isPast }, make("summary", {}, icon("chevron"), label, " ", time), box);
  const entry = append("work", node);
  entry.dataset.state = "run";
  work = { entry, box, label, time, from: performance.now() };
  return work;
}

function closeWork() {
  if (!work) return;
  const { entry, box, label, time, from } = work;
  work = null;
  const count = box.querySelectorAll(".tool").length;
  entry.dataset.state = "ok";
  label.textContent = count ? t("{count} adım", { count }) : t("Düşündü");
  time.textContent = isPast ? "" : seconds(from);
}

function dropWork() {
  work.entry.remove();
  work = null;
}

/** ``step``: başı, durumu ve simgesi iş bitince değişen satır. */
function addStep(kind, tool, status, ...children) {
  const { box } = openWork();
  const label = make("span", { className: "label" }, tool.doing);
  const outcome = make("span", { className: "outcome" });
  const mark = make("span", { className: "mark" });
  const head = make("p", { className: "head", title: tool.name ?? "" }, label, " ", outcome);
  const what = make("div", { className: "what" }, head, ...children);
  const entry = make("div", { className: `step ${kind}` }, mark, what);
  box.append(entry);
  const step = { entry, what, label, outcome, mark, tool };
  entry.step = step;
  if (status === "run") {
    const canvas = make("canvas", { ariaHidden: "true" });
    mark.append(canvas);
    light(canvas, kind === "thinking" ? "think" : "work");
  }
  mark.append(icon(tool.picture));
  setOutcome(step, status);
  return step;
}

function setOutcome({ entry, label, outcome, tool }, status) {
  entry.dataset.state = status;
  outcome.textContent = OUTCOMES[status];
  if (status === "ok") label.textContent = tool.done;
  else if (status !== "run") label.textContent = tool.title; // yardımcının işinin bittiği bildirilmez
}

function endStep(step, status, text = "") {
  step.mark.querySelector("canvas")?.remove();
  setOutcome(step, status);
  if (!text.trim()) return;
  const first = text.trim().split("\n", 1)[0].slice(0, 160);
  step.what.append(folded(t("Sonuç: {first}", { first }), text));
}

function addThought(box) {
  const thought = { doing: t("Düşünüyor"), done: t("Düşündü"), title: t("Düşünme"), picture: "spark" };
  const text = make("details", {}, make("summary", {}, t("Ne düşündü?")), box);
  return addStep("thinking", thought, "run", text).entry;
}

function addTool(name, lines, status) {
  const tool = { name, ...toolNamed(name) };
  const objects = lines.map((line) => chip(objectOf(line, tool.verb)));
  return addStep("tool", tool, status, ...(objects.length ? [make("ul", { className: "chips" }, ...objects)] : []));
}

/** İş bitti ya da durduruldu: durdurulan aracın sonucu gelmez. */
function settle() {
  closeOpen();
  for (const step of running.values()) endStep(step, "stopped");
  running.clear();
  closeWork();
}

function showItem({ kind, text, name, outcome }) {
  if (kind === "user") showUser(text);
  else if (kind === "assistant") showAnswer(text);
  else if (kind === "tool") endStep(addTool(name, [], ""), outcome, text);
  else append("summary", folded(t("Önceki konuşmanın özeti"), text));
}

/** Kayıtlar yeni bir kutuda hazırlanır: ekran okuyucu eski konuşmayı baştan sona okumasın. */
function showHistory(items) {
  settle();
  offerPlan(false);
  const old = log;
  log = old.cloneNode(false);
  isPast = true;
  items.forEach(showItem);
  settle();
  isPast = false;
  old.replaceWith(log);
  showView();
  uncover();
  sweep($("sweep").firstElementChild, $("scroller"));
}

/** Konuşma başlayınca karşılama yazısı gider, arkadaki ışık kısılır. Notlar konuşma sayılmaz. */
function showView() {
  const view = log.querySelector(":scope > :not(.note)") ? "chat" : "start";
  if (document.body.dataset.view !== view) document.body.dataset.view = view;
}

const IDEAS = [
  ["pen", t("Masaüstüne notlar.txt aç, içine alışveriş listesi yaz")],
  ["search", t("Bu hafta çıkan açık kaynak yapay zekâ modellerini araştır")],
  ["folder", t("İndirilenler klasörüme bak, nasıl düzenleyeceğimi söyle")],
  ["window", t("Hesap Makinesi'ni aç, 1250'nin yüzde 18'ini bul")],
];

function fillIdeas() {
  const use = (text) => () => {
    $("prompt").value = text; // gönderilmez: kullanıcı önce okuyup değiştirebilir
    isTyped = true;
    $("prompt").focus();
    showBusy();
  };
  const row = ([picture, text]) => {
    const node = button(text, use(text));
    node.prepend(icon(picture));
    return make("li", {}, node);
  };
  $("ideas").replaceChildren(...IDEAS.map(row));
}

// --- ne yapıyor -----------------------------------------------------------------------------

const wave = new Wave($("wave"), $("composer"));
const VOICE = {
  preparing: ["think", t("Mikrofon hazırlanıyor")],
  listening: ["listen", t("Dinliyor. Bitirince düğmeye yeniden bas, vazgeçmek için Esc")],
  writing: ["think", t("Söylediklerini yazıya çeviriyor")],
};
let voice = "off"; // mikrofonun durumu
let isTyped = false; // söylenen yazıya çevrilirken kutuya yazıldı
let doing = { shape: "think", text: t("Düşünüyor") };
let busySince = 0;

function nowDoing(shape, text) {
  doing = { shape, text };
  showActivity();
}

function showActivity() {
  const isBusy = Boolean(state?.busy);
  const isWaiting = waiting.length > 0;
  let { shape, text } = doing;
  // Konuşma modeli dakikalarca iner; o sırada çalışan ajanın ne yaptığı görünmeli.
  if (voice !== "off" && !isWaiting && !(voice === "preparing" && isBusy)) [shape, text] = VOICE[voice];
  else if (isWaiting) [shape, text] = ["wait", t("Cevabını bekliyor")];
  else if (!isBusy) [shape, text] = ["off", state?.provider === "yok" ? t("Önce bir model seç") : ""];
  else if (state.busy !== "Çalışıyor") [shape, text] = ["think", state.busy_text];
  $("status").hidden = !text;
  if ($("activity").textContent !== text) $("activity").textContent = text;
  if (text) light($("glow"), { off: "wait", listen: "write" }[shape] ?? shape);
  const isActive = isBusy || isWaiting || voice !== "off";
  wave.shape = isActive ? shape : "off";
  document.body.dataset.doing = isActive ? shape : "off";
}

function showTime() {
  if (!state?.busy) return;
  const spent = Math.floor((performance.now() - busySince) / 1000);
  const two = (part) => String(part).padStart(2, "0");
  $("timer").textContent = `${two(Math.floor(spent / 60))}:${two(spent % 60)}`;
  if (work) work.time.textContent = seconds(work.from);
}
setInterval(showTime, 1000);

// --- mikrofon -------------------------------------------------------------------------------

function showVoice({ stage, level }) {
  if (stage === "listening") wave.hear(level);
  if (stage === voice) return;
  voice = stage;
  isTyped = false;
  const isOn = stage !== "off";
  const name = !isOn ? t("Konuşarak yaz") : stage === "listening" ? t("Konuşmayı bitir") : t("Vazgeç");
  Object.assign($("talk"), { ariaLabel: name, title: name, ariaPressed: String(isOn) });
  $("talk").dataset.stage = stage;
  showActivity();
}

/** Yazılmakta olan mesaj silinmez, söylenen sonuna eklenir. */
function showHeard({ text, sends }) {
  const box = $("prompt");
  box.value = [box.value.trimEnd(), text].filter(Boolean).join(" ");
  const { activeElement } = document;
  const isElsewhere = settings.isSettingsOpen() || dialog || $("models").matches(":popover-open");
  // Başka bir düğmede gezenin odağı alınmaz: basacağı Enter, okumadığı metni gönderirdi.
  if (!isElsewhere && (activeElement === document.body || $("composer").contains(activeElement))) box.focus();
  if (sends && !isTyped) sendPrompt(); // yarım kalan cümle gitmesin
}
$("prompt").addEventListener("input", () => (isTyped = true));

const talk = (action) => send({ type: "talk", action });
// Çift tıklamanın ikincisi sayılmaz: başlayan konuşmayı bitirir, bitirileni atardı.
onClick("talk", ({ detail }) => detail < 2 && talk({ off: "start", listening: "finish" }[voice] ?? "cancel"));
document.addEventListener("keydown", (event) => {
  const isTaken = event.repeat || event.defaultPrevented || event.target.closest("select:open");
  if (event.key !== "Escape" || isTaken || dialog || settings.isSettingsOpen() || $("models").matches(":popover-open")) return;
  if (isNarrow.matches && !$("side").hidden) toggleSide(false); // dar pencerede sohbetin üstünü örter
  else if (voice !== "off") talk("cancel");
});

function offerPlan(offered) {
  $("plan").hidden = !offered;
  $("say").textContent = offered ? t("Plan hazır. Uygulansın mı?") : "";
  if (offered) guard($("plan"));
}

// --- ilerleme -------------------------------------------------------------------------------

const bars = new Map();

/** Her dosyanın tek çubuğu olur: indirilen dosya sonra aynı satırda doğrulanır ve açılır. */
function showProgress({ name, phase, done, total }) {
  if (!bars.has(name)) {
    const row = { title: make("span"), share: make("span", { className: "share" }), bar: make("progress") };
    bars.set(name, row);
    $("progress").append(make("label", {}, row.title, row.share, row.bar));
  }
  const { title, share, bar } = bars.get(name);
  const isNew = !title.textContent;
  title.textContent = `${phase} ${name}`;
  if (isNew) $("progress").scrollTop = $("progress").scrollHeight;
  if (!total) return;
  Object.assign(bar, { max: total, value: done });
  share.textContent = t("%{percent}", { percent: Math.floor((100 * done) / total) });
}

function endProgress() {
  bars.clear();
  $("progress").replaceChildren();
}

// --- izin ve soru pencereleri ---------------------------------------------------------------

const DOUBLE_CLICK_MS = 300;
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
  showActivity();
  const [oldest] = waiting;
  if (!oldest) return;
  dialog = oldest.type === "approval" ? approvalDialog(oldest) : questionDialog(oldest);
  document.body.append(dialog);
  dialog.showModal();
  dialog.focus();
  dialog.scrollTop = 0; // açılırken ilk düğmeye kaymış olabilir; soru başından okunsun
  countWaiting();
  guard(dialog);
}

/** Yeri hep doludur: sıra değişince düğmeler tıklanmak üzereyken kaymasın. */
function countWaiting() {
  const others = waiting.length - 1;
  dialog.querySelector(".waiting").textContent = others
    ? t("Sırada {others} soru daha var.", { others })
    : t("Sırada başka soru yok.");
}

/** Yalnızca ekrana çizilen süre sayılır: yeni açılan ya da görünmeyen pencerede düğmeler kapalı bekler. */
function guard(box) {
  const buttons = box.querySelectorAll("button");
  const turn = (guards.get(box) ?? 0) + 1;
  guards.set(box, turn);
  if ([...buttons].includes(document.activeElement)) (dialog ?? $("prompt")).focus();
  for (const each of buttons) each.disabled = true;
  const enable = () => {
    if (guards.get(box) === turn) for (const each of buttons) each.disabled = false;
  };
  const wait = (left, last) =>
    requestAnimationFrame((now) => (left > 0 ? wait(left - Math.min(now - last, 50), now) : enable()));
  requestAnimationFrame((now) => wait(GUARD_MS, now));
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
      if (!entry.isIntersecting) {
        hint.hidden = false;
        allowing.setAttribute("aria-describedby", hint.id);
        return;
      }
      observer.disconnect();
      allowing.disabled = false;
      allowing.removeAttribute("aria-describedby");
      hint.classList.add("done"); // yeri kalır: düğmeler tıklanmak üzereyken kaymasın
    }, // kök verilmez: içteki kutu da, pencerenin kendisi de kaydırılıyorsa ikisinde de görünmeli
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

/**
 * ``before``: düğmelerin üstünde duranlar. Enter, düğmelerden biri seçili değilse yalnızca reddedebilir:
 * formu gönderen tek düğme reddetmektir.
 */
function questionFrame({ title, body, before = [], refuse, allowing, onRefuse }) {
  const onsubmit = (event) => {
    event.preventDefault();
    onRefuse();
  };
  const box = make("div", { className: "body", tabIndex: 0, role: "group", ariaLabel: t("Ayrıntılar") }, ...body);
  const allow = make("fieldset", {}, ...allowing);
  const hint = make("p", { id: "read-first", className: "read", hidden: true }, t("İzin verebilmek için sonuna kadar kaydır."));
  if (body.length) openWhenRead(box, allow, hint);
  const canvas = make("canvas", { ariaHidden: "true" });
  const answers = make("div", { className: "answers" }, make("button", {}, refuse), stopButton(), allow);
  const frame = make(
    "dialog",
    { tabIndex: -1, closedBy: "none" }, // Esc kapatmaz: cevapsız kalan soru ajanı bekletir
    make(
      "div",
      { className: "sheet" },
      make(
        "div",
        { className: "sheet-head" },
        make("span", { className: "led" }, canvas),
        make("div", {}, make("h2", { id: "question-title" }, title), make("p", { className: "waiting" })),
      ),
      box,
      hint,
      make("form", { onsubmit }, ...before, answers),
    ),
  );
  const gist = [...frame.querySelectorAll(".gist")];
  gist.forEach((node, index) => (node.id = `gist-${index}`));
  frame.setAttribute("role", "alertdialog");
  frame.setAttribute("aria-labelledby", "question-title");
  frame.setAttribute("aria-describedby", gist.map(({ id }) => id).join(" "));
  light(canvas, "wait");
  return frame;
}

const stopButton = () =>
  button(t("İşi durdur"), () => send({ type: "stop" }), { className: "quiet", hidden: !state?.busy });
const warning = (text) => make("p", { className: "warning gist" }, text);

function approvalDialog({ id, cards, warnings, rules }) {
  const answer = (value, note = "") => {
    send({ type: "approve", id, answer: value, note });
    dismiss(id);
  };
  const kinds = [...new Set(cards.flatMap((card) => card.kinds))].join(", ");
  const reason = make("input", { maxLength: 2000, autocomplete: "off", placeholder: t("Boş kalabilir") });
  const added = t("Hep izin verilirse eklenecek kural: {rules}", { rules: rules.join(", ") });
  const rule = make("p", { className: "rules exact" }, ...inOrder(added));
  const lasting = [
    button(t("Bu oturumda hep"), () => answer("session")),
    button(t("Her zaman"), () => answer("always")),
  ];
  return questionFrame({
    title: t("İzin gerekiyor: {kinds}", { kinds }),
    body: [...warnings.map(warning), ...cards.map(showCard), ...(rules.length ? [rule] : [])],
    before: [make("label", {}, make("span", {}, t("Reddetme nedeni")), reason)],
    refuse: t("Reddet"),
    allowing: [
      ...(rules.length ? lasting : []),
      button(t("Bir kez izin ver"), () => answer("once"), { className: "main" }),
    ],
    onRefuse: () => answer("deny", reason.value.trim().toWellFormed()),
  });
}

function showCard({ kinds, summary, targets, beside, folder, hosts, details }) {
  const line = (text) => make("p", { className: "exact" }, ...inOrder(text));
  const detail = (text) => [
    make("p", { className: "small" }, t("Ayrıntı ({lines} satır):", { lines: text.split("\n").length })),
    make("pre", { tabIndex: 0 }, ...inOrder(text)),
  ];
  return make(
    "section",
    {},
    make("p", { className: "exact gist" }, make("strong", {}, labelled(kinds.join(", "), "")), ...inOrder(summary)),
    ...targets.map((text) => make("p", { className: "exact target gist" }, ...inOrder(text))),
    ...beside.map((text) => line(t("Yanında yazan: {text}", { text }))),
    ...(folder ? [line(t("Klasör: {folder}", { folder }))] : []),
    ...hosts.map((name) =>
      warning(t("Bağlanılacak site: {name} (adında İngiliz alfabesinde olmayan harf var)", { name })),
    ),
    ...details.flatMap(detail),
  );
}

function questionDialog({ id, text, about, body, files }) {
  const answer = (yes) => {
    send({ type: "reply", id, yes });
    dismiss(id);
  };
  const sizes = files.map(({ name, size }) => make("li", {}, make("span", {}, name), " ", make("small", {}, size)));
  return questionFrame({
    title: text,
    body: [
      ...(about ? [warning(about)] : []),
      ...(files.length ? [make("ul", { className: "files" }, ...sizes)] : []),
      ...(body ? [make("pre", {}, ...inOrder(body))] : []),
    ],
    refuse: t("Hayır"),
    allowing: [button(t("Evet"), () => answer(true), { className: "main" })],
    onRefuse: () => answer(false),
  });
}

// --- üst bölüm ------------------------------------------------------------------------------

const LETTERS = {
  openai: [14, 17, 17, 17, 14], // O
  gemini: [15, 16, 19, 17, 15], // G
  claude: [15, 16, 16, 16, 15], // C
  grok: [17, 10, 4, 10, 17], // X
  uyumlu: [4, 4, 31, 4, 4], // +
};

/** Kullanılan sağlayıcı önde, öbürleri arkasında durur. */
function showFaces({ provider, providers }) {
  const others = providers.map(({ id }) => id).filter((id) => id !== provider);
  const wanted = [...(provider === "yok" ? [] : [provider]), ...others].slice(0, 3);
  if ($("faces").dataset.shown === wanted.join()) return;
  $("faces").dataset.shown = wanted.join();
  const face = (id) => make("i", {}, Object.hasOwn(LETTERS, id) ? dotted(LETTERS[id]) : logo());
  $("faces").replaceChildren(...wanted.map(face));
}

function showState(next) {
  // Süren iş ve uyarıları sayfayla birlikte gitmesin: yenilemek işin bitmesini bekler
  const canReload = !next.busy && voice === "off" && !settings.isFilling();
  if (next.language !== language && canReload && keepLanguage(next.language)) {
    settings.keepPlace();
    return location.reload(); // Python durumun tamamını yeniden gönderir
  }
  const before = state;
  state = next;
  const title = next.title || t("Yeni sohbet");
  document.title = `${title} - Doti`;
  $("title").textContent = title;
  for (const each of document.querySelectorAll(".cloud")) each.hidden = !next.is_cloud;
  const missing = next.provider === "yok" && !isOpening(next);
  const none = missing ? t("Model seçilmedi") : t("Model hazırlanıyor");
  const model = next.model ? labelled(next.provider_name, next.model) : none;
  const maker = make("span", { className: "maker" }, labelled(next.provider_name, ""));
  $("model-name").replaceChildren(...(next.model ? [maker, next.model] : [model]));
  $("model-pill").title = t("{model} (değiştirmek için tıkla)", { model });
  showFaces(next);
  const folder = t("Klasör: {folder}", { folder: next.folder });
  $("folder").lastElementChild.textContent = next.folder.split(/[\\/]/).filter(Boolean).at(-1) ?? next.folder;
  Object.assign($("folder"), { ariaLabel: folder, title: `${folder}\n${t("Başka klasör seçmek için tıkla")}` });
  if (!next.can_undo && document.activeElement === $("undo")) $("prompt").focus();
  $("undo").disabled = !next.can_undo;
  $("version").textContent = `Doti ${next.version}`;
  $("where").textContent = whereItRuns(next);
  if (!missing && document.activeElement === $("choose-model")) $("prompt").focus();
  $("choose-model").hidden = !missing;
  $("ideas").hidden = missing;
  showHint(next);
  fillSelect($("mode"), next.modes);
  showChosen();
  settings.showSettings(next);
  showModelState(next);
  markChat();
  if (next.busy && !before?.busy) {
    offerPlan(false);
    busySince = performance.now();
    doing = { shape: "think", text: t("Düşünüyor") };
  }
  showBusy();
}

/** Model açılırken ya da inerken sağlayıcı henüz "yok"tur. Ad bridge.py ile aynı. */
const isOpening = ({ busy }) => busy === "Model açılıyor";

function whereItRuns({ busy, provider, provider_name, is_cloud }) {
  if (provider === "yok" && isOpening({ busy })) return t("Model hazırlanıyor. İsteğini şimdiden yazabilirsin.");
  if (provider === "yok") return t("Başlamak için bir model gerekiyor.");
  return is_cloud
    ? t("Yazdıkların ve okunan dosyalar {provider} sunucusuna gider.", { provider: provider_name })
    : t("Model bu bilgisayarda çalışıyor.");
}

function showHint({ stop_key, show_key, tokens }) {
  const key = (name) => make("kbd", {}, name);
  $("hint").replaceChildren(
    make("span", {}, ...phrase("{send} gönderir, {newline} alt satır", { send: key("Enter"), newline: key("Shift+Enter") })),
    stop_key
      ? make("span", {}, ...phrase("{key} her yerde durdurur", { key: key(stop_key) }))
      : make("span", { className: "missing" }, t("Her pencerede çalışan durdurma kısayolu kullanılamıyor")),
    ...(show_key ? [make("span", {}, ...phrase("{key} Doti'yi öne getirir", { key: key(show_key) }))] : []),
    make("span", { className: "tokens" }, t("{tokens} token", { tokens: tokens.toLocaleString(language) })),
  );
  fitHint();
}

/** Tek satırda kalsın: alt satıra inerse yazma kutusu yerinden oynar. Önce Doti'yi getiren, sonra gönderen
 * kısayol gizlenir; durdurma kısayolu hep yazar. Yazıların boyu dile göre değiştiği için ölçülür. */
function fitHint() {
  const [sends, stops, ...others] = $("hint").children;
  const canHide = [...others.slice(0, -1), ...(sends ? [sends] : [])];
  for (const part of canHide) part.hidden = false;
  for (const part of canHide) if ($("hint").offsetHeight > stops.offsetHeight * 1.5) part.hidden = true;
}

/** Ekranda seçilmek istenen değil, geçerli olan durur: Python kabul edince yeni durumu gönderir. */
function showChosen() {
  $("mode").value = state.mode;
  $("mode-pill").dataset.mode = state.mode;
  $("thinking").checked = state.thinking;
}

let switchedAt = -Infinity;

function showBusy() {
  const isBusy = Boolean(state?.busy);
  if (isBusy === $("stop").hidden) switchedAt = performance.now();
  $("send").disabled = !canSend();
  $("act").classList.toggle("busy", isBusy);
  if (!isBusy && document.activeElement === $("stop")) $("prompt").focus();
  $("stop").hidden = !isBusy;
  if (!isBusy) {
    settle();
    dropPassing();
  }
  showTime();
  showActivity();
}

const PASSING = [t("Model yükleniyor…"), t("Görüntü dosyası yükleniyor…")];

/** Süren bir işi bildiren not, iş bitince yanlış olur. */
function dropPassing() {
  for (const note of log.querySelectorAll(".note.bilgi")) if (PASSING.includes(note.textContent)) note.remove();
}

// --- listeler -------------------------------------------------------------------------------

const showChat = ({ id, title, when }) =>
  make(
    "li",
    {},
    keyed(`chat:${id}`, button(title, () => send({ type: "open_chat", id }), { title })),
    make("small", {}, when),
    deleteButton(title, { type: "delete_chat", id }),
  );

function markChat() {
  for (const each of $("chats").querySelectorAll("button")) {
    each.ariaCurrent = each.dataset.key === `chat:${state?.chat}` ? "true" : null;
  }
}

function showLists(lists) {
  fillList($("chats"), lists.chats.map(showChat), $("new-chat"));
  markChat();
  if (!lists.chats.length && document.activeElement === $("delete-chats")) $("new-chat").focus();
  $("delete-chats").hidden = !lists.chats.length;
  settings.showSettingLists(lists);
  fillModels(lists);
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
    text({ text }) {
      write("text", text);
      wave.feed(text.length);
      nowDoing("write", t("Yazıyor"));
    },
    thinking({ text }) {
      write("thinking", text);
      nowDoing("think", t("Düşünüyor"));
    },
    tool_draft({ name }) {
      closeOpen();
      nowDoing("work", t("{tool} hazırlanıyor", { tool: toolNamed(name).title }));
    },
    tool_start({ id, name, lines, side }) {
      const step = addTool(name, lines, side ? "side" : "run");
      if (!side) running.set(id, step);
      nowDoing("work", toolNamed(name).doing);
    },
    tool_end({ id, name, outcome, text }) {
      endStep(running.get(id) ?? addTool(name, [], ""), outcome, text);
      running.delete(id);
      nowDoing("think", t("Düşünüyor"));
    },
    note({ text, level }) {
      const isHidden = settings.isSettingsOpen();
      if (isHidden) settings.tell(text, level);
      // Süren işin notu, uyarılar ve hatalar sohbette de kalır: ayarlardaki birazdan kaybolur. Yazılmakta
      // olan cevabı ise ayarda yapılan işin notu bölmez.
      const isDoing = state?.busy && open?.kind !== "text";
      if (!isHidden || isDoing || level !== "bilgi") showNote(text, level);
    },
    remembered: showRemembered,
    note_undone: showUndone,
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
    models: settings.showModels,
    voice: showVoice,
    heard: showHeard,
    update: settings.showUpdate,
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
  const brings = ["said", "history", ...(document.body.dataset.view === "start" ? ["note"] : [])];
  const follows = isAtBottom() || events.some(({ type }) => brings.includes(type));
  events.forEach(handle);
  showView();
  if (follows) scrollToBottom();
});

// --- düğmeler ve formlar --------------------------------------------------------------------

const MAX_TEXT = 200_000; // protocol.py ile aynı

/** İstek reddedileceği baştan belliyse yazılan metin kutuda kalır. */
const canSend = () => state !== null && !state.busy && state.provider !== "yok";

function sendPrompt() {
  const box = $("prompt");
  const text = box.value.trim().toWellFormed(); // yarım emoji köprüden geçmiyor
  if (!text || !canSend()) return;
  box.setCustomValidity(text.length > MAX_TEXT ? t("Mesaj çok uzun: en fazla {limit} karakter olabilir.", { limit: MAX_TEXT.toLocaleString(language) }) : "");
  if (!box.reportValidity()) return;
  send({ type: "send", text });
  settings.dropDraft(); // güncelleme başlamadıysa eskisi bir gün geri gelmesin
  wave.burst($("send"));
  box.value = "";
  box.focus();
}

const isNarrow = window.matchMedia("(max-width: 1000px)");

/** Dar pencerede sohbet listesi konuşmanın üstüne açılır. */
function toggleSide(isOpen = $("side").hidden) {
  const hadFocus = $("side").contains(document.activeElement);
  $("side").hidden = !isOpen;
  $("side-toggle").ariaExpanded = String(isOpen);
  if (!isOpen && hadFocus) $("side-toggle").focus();
  if (isOpen && isNarrow.matches) $("side").querySelector("button").focus(); // arkada kalan düğmelerde gezilmesin
}

/** Dar pencerede konuşmaya dönülünce üstündeki liste kapanır. */
function uncover() {
  if (isNarrow.matches) toggleSide(false);
}

/** Renk halkası imlecin girdiği yerden yayılır. */
$("model-pill").addEventListener("pointerenter", ({ target, clientX, clientY }) => {
  const box = target.getBoundingClientRect();
  target.style.setProperty("--x", `${clientX - box.x}px`);
  target.style.setProperty("--y", `${clientY - box.y}px`);
  target.classList.add("lit"); // imleç hemen çıksa da halka yarıda kesilmez
});
$("model-pill").addEventListener("animationend", ({ target }) => target.classList.remove("lit"));

// Gönder ile Durdur aynı yerde durur: birine giden geç ya da çift tıklama öbürüne sayılmasın.
$("act").addEventListener(
  "click",
  (event) => {
    const limit = state?.busy ? DOUBLE_CLICK_MS : GUARD_MS; // bilerek durduran beklemesin
    if (!event.detail || performance.now() - switchedAt >= limit) return; // 0: klavyeden
    event.preventDefault();
    event.stopPropagation();
  },
  true,
);
onSubmit("composer", sendPrompt);
$("prompt").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  sendPrompt();
});
onClick("stop", () => send({ type: "stop" }));
onClick("side-toggle", () => toggleSide());
onClick("settings-toggle", () => settings.openSettings());
onClick("choose-model", chooseModel);
for (const id of ["side", "side-toggle"]) {
  $(id).addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || $("side").hidden) return;
    event.preventDefault(); // aynı tuş konuşmadan da vazgeçirmesin
    toggleSide(false);
  });
}
$("stage").addEventListener("pointerdown", ({ target }) => target.closest("[aria-expanded]") || uncover());
isNarrow.addEventListener("change", () => toggleSide(!isNarrow.matches));
onClick("new-chat", () => send({ type: "new_chat" }));
onClick("undo", () => send({ type: "undo" }));
onClick("folder", () => send({ type: "pick_folder" }));
onClick("delete-chats", () => send({ type: "delete_chat", id: "" }));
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

fillIdeas();
if (!isNarrow.matches) toggleSide(true);
settings.restoreDraft();
settings.restorePlace();
send({ type: "ready" });
