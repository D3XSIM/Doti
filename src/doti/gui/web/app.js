// Doti'nin penceresi. Mesajların biçimi: gui/protocol.py

import { Wave, light, sweep } from "./dots.js";
import { $, button, dotted, host, icon, make, send } from "./page.js";
import { chip, fenceAfter, formatted, link } from "./text.js";

// Basılı tutulan Enter bir düğmeye ikinci kez basmasın: "Sil"den sonraki soru da onaylanmış olurdu.
document.addEventListener("keydown", (event) => {
  const presses = ["Enter", " "].includes(event.key) && event.target.matches("button");
  if (event.repeat && presses) event.preventDefault();
});

let state = null;

// --- araçların adları -----------------------------------------------------------------------

/** Araç adı -> yapılırken, yapılınca, adı, simgesi ve izin metninde aynı işi anlatan söz. */
const TOOLS = {
  dosya_oku: ["Dosyayı okuyor", "Dosyayı okudu", "Dosya okuma", "file", "Dosyayı oku"],
  dosya_yaz: ["Dosyaya yazıyor", "Dosyaya yazdı", "Dosya yazma", "pen", "Dosyaya yaz"],
  dosya_duzenle: ["Dosyayı düzenliyor", "Dosyayı düzenledi", "Dosya düzenleme", "pen", "Dosyayı düzenle"],
  klasor_listele: ["Klasöre bakıyor", "Klasöre baktı", "Klasöre bakma", "folder", "Klasörü listele"],
  klasor_olustur: ["Klasörü hazırlıyor", "Klasörü hazırladı", "Klasör oluşturma", "folder", "Klasör oluştur"],
  dosya_ara: ["Dosyalarda arıyor", "Dosyalarda aradı", "Dosya arama", "search"],
  dosya_tasi: ["Taşıyor", "Taşıdı", "Taşıma", "folder", "Taşı"],
  dosya_sil: ["Siliyor", "Sildi", "Silme", "trash", "Sil"],
  komut_calistir: ["Komut çalıştırıyor", "Komut çalıştırdı", "Komut", "terminal", "Komut çalıştır"],
  uygulama_ac: ["Açıyor", "Açtı", "Açma", "window", "Aç"],
  web_ara: ["İnternette arıyor", "İnternette aradı", "İnternet araması", "search", "İnternette ara"],
  sayfa_oku: ["Sayfayı okuyor", "Sayfayı okudu", "Sayfa okuma", "globe", "Sayfayı oku"],
  hafiza: ["Hafızasını güncelliyor", "Hafızasını güncelledi", "Hafıza", "memory"],
  arac_seti_ac: ["Yeni araçlar açıyor", "Yeni araçlar açtı", "Araç açma", "plug"],
  pencereler: ["Pencerelerle ilgileniyor", "Pencerelerle ilgilendi", "Pencereler", "window"],
  ekrani_oku: ["Ekranı okuyor", "Ekranı okudu", "Ekran okuma", "window"],
  ekran_goruntusu: ["Ekran görüntüsü alıyor", "Ekran görüntüsü aldı", "Ekran görüntüsü", "camera"],
  tikla: ["Tıklıyor", "Tıkladı", "Tıklama", "mouse", "Tıkla"],
  yaz: ["Klavyeyle yazıyor", "Klavyeyle yazdı", "Klavyeyle yazma", "keyboard", "Yaz"],
  tus: ["Tuşa basıyor", "Tuşa bastı", "Tuşa basma", "keyboard", "Tuşa bas"],
  kaydir: ["Kaydırıyor", "Kaydırdı", "Kaydırma", "mouse"],
  tarayici_git: ["Siteye gidiyor", "Siteye gitti", "Siteye gitme", "globe", "Tarayıcıda aç"],
  tarayici_oku: ["Açık sayfayı okuyor", "Açık sayfayı okudu", "Açık sayfayı okuma", "globe", "Açık sayfayı oku"],
  tarayici_tikla: ["Sayfada tıklıyor", "Sayfada tıkladı", "Sayfada tıklama", "mouse", "Tıkla"],
  tarayici_doldur: ["Formu dolduruyor", "Formu doldurdu", "Form doldurma", "keyboard", "Doldur"],
  tarayici_sekme: ["Sekmelerle ilgileniyor", "Sekmelerle ilgilendi", "Sekmeler", "globe"],
  tarayici_indir: ["İndiriyor", "İndirdi", "İndirme", "download", "İndir"],
  gorev_zamanla: ["Görev zamanlıyor", "Görevi zamanladı", "Görev zamanlama", "clock", "Görev zamanla"],
  gorev_listele: ["Görevlere bakıyor", "Görevlere baktı", "Görevler", "clock"],
  gorev_sil: ["Görevi iptal ediyor", "Görevi iptal etti", "Görev iptali", "clock", "Görevi iptal et"],
  alt_gorev: ["Yardımcısı çalışıyor", "Yardımcısı bitirdi", "Yardımcı", "branch", "Alt görev"],
};

function toolNamed(name) {
  const [doing, done, title, picture, verb] = Object.hasOwn(TOOLS, name) ? TOOLS[name] : [name, name, name, "plug"];
  return { doing, done, title, picture, verb };
}

/** "Dosyayı oku: C:\a.txt" satırında başlığın söylediği kısım yinelenmez; fazlası varsa satır aynen kalır. */
function objectOf(line, verb) {
  if (!verb) return line;
  if (line.startsWith(`${verb}: `)) return line.slice(verb.length + 2);
  return line.startsWith(`${verb} (klasör: `) ? line.slice(verb.length + 2, -1) : line;
}

// --- konuşma --------------------------------------------------------------------------------

const CHUNK = 2000;
const FRESH = 10; // belirerek gelen son parçaların sayısı
const OUTCOMES = {
  run: "çalışıyor",
  side: "yardımcı",
  ok: "bitti",
  error: "hata",
  denied: "reddedildi",
  held: "istekte geçmiyor, modele yeniden soruldu",
  stopped: "yarıda kaldı",
};
const LEVELS = { bilgi: "", uyarı: "Uyarı: ", hata: "Hata: " };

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
const showUser = (text) => append("user", spoken("Sen"), make("div", { className: "text" }, text));
const showNote = (text, level = "bilgi") =>
  append(`note ${level}`, make("p", { className: "text" }, LEVELS[level] + text));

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
  return spent < 60 ? `${spent} sn` : `${Math.floor(spent / 60)} dk ${spent % 60} sn`;
};

function openWork() {
  closeOpen();
  if (work) return work;
  const label = make("span", { className: "label" }, "Çalışıyor");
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
  label.textContent = count ? `${count} adım` : "Düşündü";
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
  step.what.append(folded(`Sonuç: ${first}`, text));
}

function addThought(box) {
  const thought = { doing: "Düşünüyor", done: "Düşündü", title: "Düşünme", picture: "spark" };
  const text = make("details", {}, make("summary", {}, "Ne düşündü?"), box);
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

function showItem({ kind, text, name, ok }) {
  if (kind === "user") showUser(text);
  else if (kind === "assistant") showAnswer(text);
  else if (kind === "tool") endStep(addTool(name, [], ""), ok ? "ok" : "error", text);
  else append("summary", folded("Önceki konuşmanın özeti", text));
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
  ["pen", "Masaüstüne notlar.txt aç, içine alışveriş listesi yaz"],
  ["search", "Bu hafta çıkan açık kaynak yapay zekâ modellerini araştır"],
  ["folder", "İndirilenler klasörüme bak, nasıl düzenleyeceğimi söyle"],
  ["window", "Hesap Makinesi'ni aç, 1250'nin yüzde 18'ini bul"],
];

function fillIdeas() {
  const use = (text) => () => {
    $("prompt").value = text; // gönderilmez: kullanıcı önce okuyup değiştirebilir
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
let doing = { shape: "think", text: "Düşünüyor" };
let busySince = 0;

function nowDoing(shape, text) {
  doing = { shape, text };
  showActivity();
}

function showActivity() {
  const isBusy = Boolean(state?.busy);
  const isWaiting = waiting.length > 0;
  let { shape, text } = doing;
  if (isWaiting) [shape, text] = ["wait", "Cevabını bekliyor"];
  else if (!isBusy) [shape, text] = ["off", state?.provider === "yok" ? "Önce bir model seç" : ""];
  else if (state.busy !== "Çalışıyor") [shape, text] = ["think", state.busy];
  $("status").hidden = !text;
  if ($("activity").textContent !== text) $("activity").textContent = text;
  if (text) light($("glow"), shape === "off" ? "wait" : shape);
  wave.shape = isBusy || isWaiting ? shape : "off";
  document.body.dataset.doing = isBusy || isWaiting ? shape : "off";
}

function showTime() {
  if (!state?.busy) return;
  const spent = Math.floor((performance.now() - busySince) / 1000);
  const two = (part) => String(part).padStart(2, "0");
  $("timer").textContent = `${two(Math.floor(spent / 60))}:${two(spent % 60)}`;
  if (work) work.time.textContent = seconds(work.from);
}
setInterval(showTime, 1000);

function offerPlan(offered) {
  $("plan").hidden = !offered;
  $("say").textContent = offered ? "Plan hazır. Uygulansın mı?" : "";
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
  share.textContent = `%${Math.floor((100 * done) / total)}`;
}

function endProgress() {
  bars.clear();
  $("progress").replaceChildren();
}

// --- izin ve soru pencereleri ---------------------------------------------------------------

const DOUBLE_CLICK_MS = 300;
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
    ? `Sırada ${others} soru daha var.`
    : "Sırada başka soru yok.";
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
  const box = make("div", { className: "body", tabIndex: 0, role: "group", ariaLabel: "Ayrıntılar" }, ...body);
  const allow = make("fieldset", {}, ...allowing);
  const hint = make("p", { id: "read-first", className: "read", hidden: true }, "İzin verebilmek için sonuna kadar kaydır.");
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
  button("İşi durdur", () => send({ type: "stop" }), { className: "quiet", hidden: !state?.busy });
const warning = (text) => make("p", { className: "warning gist" }, text);

function approvalDialog({ id, cards, warnings, rules }) {
  const answer = (value, note = "") => {
    send({ type: "approve", id, answer: value, note });
    dismiss(id);
  };
  const kinds = [...new Set(cards.flatMap((card) => card.kinds))].join(", ");
  const reason = make("input", { maxLength: 2000, autocomplete: "off", placeholder: "Boş kalabilir" });
  const rule = make("p", { className: "rules exact" }, ...inOrder(`Hep izin verilirse eklenecek kural: ${rules.join(", ")}`));
  const lasting = [
    button("Bu oturumda hep", () => answer("session")),
    button("Her zaman", () => answer("always")),
  ];
  return questionFrame({
    title: `İzin gerekiyor: ${kinds}`,
    body: [...warnings.map(warning), ...cards.map(showCard), ...(rules.length ? [rule] : [])],
    before: [make("label", {}, make("span", {}, "Reddetme nedeni"), reason)],
    refuse: "Reddet",
    allowing: [
      ...(rules.length ? lasting : []),
      button("Bir kez izin ver", () => answer("once"), { className: "main" }),
    ],
    onRefuse: () => answer("deny", reason.value.trim().toWellFormed()),
  });
}

function showCard({ kinds, summary, targets, beside, folder, hosts, details }) {
  const line = (text) => make("p", { className: "exact" }, ...inOrder(text));
  const detail = (text) => [
    make("p", { className: "small" }, `Ayrıntı (${text.split("\n").length} satır):`),
    make("pre", { tabIndex: 0 }, ...inOrder(text)),
  ];
  return make(
    "section",
    {},
    make("p", { className: "exact gist" }, make("strong", {}, `${kinds.join(", ")}: `), ...inOrder(summary)),
    ...targets.map((text) => make("p", { className: "exact target gist" }, ...inOrder(text))),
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
  const sizes = files.map(({ name, size }) => make("li", {}, make("span", {}, name), " ", make("small", {}, size)));
  return questionFrame({
    title: text,
    body: [
      ...(about ? [warning(about)] : []),
      ...(files.length ? [make("ul", { className: "files" }, ...sizes)] : []),
      ...(body ? [make("pre", {}, ...inOrder(body))] : []),
    ],
    refuse: "Hayır",
    allowing: [button("Evet", () => answer(true), { className: "main" })],
    onRefuse: () => answer(false),
  });
}

// --- üst bölüm ------------------------------------------------------------------------------

const LAST_USED = { id: "", name: "En son kullanılan" };
const LETTERS = {
  openai: [14, 17, 17, 17, 14], // O
  gemini: [15, 16, 19, 17, 15], // G
  claude: [15, 16, 16, 16, 15], // C
  grok: [17, 10, 4, 10, 17], // X
  uyumlu: [4, 4, 31, 4, 4], // +
};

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
  const before = state;
  state = next;
  document.title = `${next.title || "Yeni sohbet"} - Doti`;
  $("title").textContent = next.title || "Yeni sohbet";
  $("cloud").hidden = !next.is_cloud;
  const missing = next.provider === "yok" && !isOpening(next);
  const none = missing ? "Model seçilmedi" : "Model hazırlanıyor";
  const model = next.model ? `${next.provider_name}: ${next.model}` : none;
  const maker = make("span", { className: "maker" }, `${next.provider_name}: `);
  $("model-name").replaceChildren(...(next.model ? [maker, next.model] : [model]));
  $("model-pill").title = `${model} (değiştirmek için tıkla)`;
  showFaces(next);
  const folder = `Klasör: ${next.folder}`;
  $("folder").lastElementChild.textContent = next.folder.split(/[\\/]/).filter(Boolean).at(-1) ?? next.folder;
  Object.assign($("folder"), { ariaLabel: folder, title: `${folder}\nBaşka klasör seçmek için tıkla` });
  if (!next.can_undo && document.activeElement === $("undo")) $("prompt").focus();
  $("undo").disabled = !next.can_undo;
  $("version").textContent = `Doti ${next.version}`;
  $("where").textContent = whereItRuns(next);
  $("choose-model").hidden = !missing;
  $("ideas").hidden = missing;
  showHint(next);
  fillSelect($("mode"), next.modes);
  showChosen();
  fillSelect($("provider"), next.providers);
  if (next.provider !== before?.provider) chooseProvider(next.provider);
  markChat();
  if (next.busy && !before?.busy) {
    offerPlan(false);
    busySince = performance.now();
    doing = { shape: "think", text: "Düşünüyor" };
  }
  showBusy();
}

/** Model açılırken ya da inerken sağlayıcı henüz "yok"tur. Ad bridge.py ile aynı. */
const isOpening = ({ busy }) => busy === "Model açılıyor";

function whereItRuns({ busy, provider, provider_name, is_cloud }) {
  if (provider === "yok" && isOpening({ busy })) return "Model hazırlanıyor. İsteğini şimdiden yazabilirsin.";
  if (provider === "yok") return "Başlamak için bir model gerekiyor.";
  return is_cloud
    ? `Yazdıkların ve okunan dosyalar ${provider_name} sunucusuna gider.`
    : "Model bu bilgisayarda çalışıyor.";
}

function showHint({ stop_key, show_key, tokens }) {
  const key = (name) => make("kbd", {}, name);
  $("hint").replaceChildren(
    make("span", {}, key("Enter"), " gönderir, ", key("Shift+Enter"), " alt satır"),
    stop_key
      ? make("span", {}, key(stop_key), " her yerde durdurur")
      : make("span", { className: "missing" }, "Her pencerede çalışan durdurma kısayolu kullanılamıyor"),
    ...(show_key ? [make("span", {}, key(show_key), " Doti'yi öne getirir")] : []),
    make("span", { className: "tokens" }, `${tokens.toLocaleString("tr")} token`),
  );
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

/** "Model yükleniyor…" gibi süren bir işi bildiren not, iş bitince yanlış olur. */
function dropPassing() {
  for (const note of log.querySelectorAll(".note.bilgi")) if (note.textContent.endsWith("yükleniyor…")) note.remove();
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

// --- listeler -------------------------------------------------------------------------------

/** Liste yenilenince klavyeyle gezen yerini kaybetmesin; seçili satır silindiyse yakınındakine geçilir. */
function fillList(id, items) {
  const list = $(id);
  const key = list.contains(document.activeElement) ? document.activeElement.dataset.key : "";
  list.replaceChildren(...(items.length ? items : [make("li", { className: "none" }, "Yok")]));
  if (!key) return;
  const same = [...list.querySelectorAll("button")].find((each) => each.dataset.key === key);
  (same ?? list.closest("details")?.querySelector("summary") ?? $("new-chat")).focus();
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
    node.classList.toggle("sure", label !== "Sil");
  };
  const press = ({ timeStamp }) => {
    if (node.textContent === "Sil") {
      askedAt = timeStamp;
      return name("Silinsin mi?");
    }
    if (timeStamp - askedAt < GUARD_MS) return;
    name("Sil");
    send(command);
  };
  const node = button("", press, { className: "delete" });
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
    keyed(`chat:${id}`, button(title, () => send({ type: "open_chat", id }), { title })),
    make("small", {}, when),
    deleteButton(title, { type: "delete_chat", id }),
  );

const showServer = ({ name, where, is_open }) =>
  make(
    "li",
    { className: is_open ? "on" : "off" },
    make("span", {}, `${name} (${is_open ? "bağlı" : "bağlı değil"}): ${where}`),
    deleteButton(name, { type: "delete_server", name }),
  );

const showKey = ({ name, title, exists, url }) =>
  make(
    "li",
    { className: exists ? "on" : "off" },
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
  if (!lists.chats.length && document.activeElement === $("delete-chats")) $("new-chat").focus();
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
    text({ text }) {
      write("text", text);
      wave.feed(text.length);
      nowDoing("write", "Yazıyor");
    },
    thinking({ text }) {
      write("thinking", text);
      nowDoing("think", "Düşünüyor");
    },
    tool_draft({ name }) {
      closeOpen();
      nowDoing("work", `${toolNamed(name).title} hazırlanıyor`);
    },
    tool_start({ id, name, lines, side }) {
      const step = addTool(name, lines, side ? "side" : "run");
      if (!side) running.set(id, step);
      nowDoing("work", toolNamed(name).doing);
    },
    tool_end({ id, name, outcome, text }) {
      endStep(running.get(id) ?? addTool(name, [], ""), outcome, text);
      running.delete(id);
      nowDoing("think", "Düşünüyor");
    },
    note: ({ text, level }) => showNote(text, level),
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
  const brings = ["said", "history", ...(document.body.dataset.view === "start" ? ["note"] : [])];
  const follows = isAtBottom() || events.some(({ type }) => brings.includes(type));
  events.forEach(handle);
  showView();
  if (follows) scrollToBottom();
});

// --- düğmeler ve formlar --------------------------------------------------------------------

const onClick = (id, action) => $(id).addEventListener("click", action);

function onSubmit(id, action) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const values = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value.trim().toWellFormed()]));
    action(values, form);
  });
}

const MAX_TEXT = 200_000; // protocol.py ile aynı

/** İstek reddedileceği baştan belliyse yazılan metin kutuda kalır. */
const canSend = () => state !== null && !state.busy && state.provider !== "yok";

function sendPrompt() {
  const box = $("prompt");
  const text = box.value.trim().toWellFormed(); // yarım emoji köprüden geçmiyor
  if (!text || !canSend()) return;
  box.setCustomValidity(text.length > MAX_TEXT ? "Mesaj çok uzun: en fazla 200.000 karakter olabilir." : "");
  if (!box.reportValidity()) return;
  send({ type: "send", text });
  wave.burst($("send"));
  box.value = "";
  box.focus();
}

const isNarrow = window.matchMedia("(max-width: 1000px)");

/** Dar pencerede iki yan bölüm konuşmanın üstüne açılır; ikisi birden sığmaz. */
function togglePanel(id, isOpen = $(id).hidden) {
  const other = id === "side" ? "settings" : "side";
  if (isOpen && isNarrow.matches && !$(other).hidden) togglePanel(other, false);
  const hadFocus = $(id).contains(document.activeElement);
  $(id).hidden = !isOpen;
  $(`${id}-toggle`).ariaExpanded = String(isOpen);
  if (!isOpen && hadFocus) $(`${id}-toggle`).focus();
  if (isOpen && isNarrow.matches) $(id).querySelector("button").focus(); // arkada kalan düğmelerde gezilmesin
}

/** Dar pencerede konuşmaya dönülünce üstündeki bölüm kapanır. */
function uncover() {
  if (!isNarrow.matches) return;
  togglePanel("side", false);
  togglePanel("settings", false);
}

function openModelSettings() {
  togglePanel("settings", true);
  $("model-settings").open = true;
  $("provider").focus();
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
onClick("side-toggle", () => togglePanel("side"));
onClick("settings-toggle", () => togglePanel("settings"));
onClick("settings-close", () => togglePanel("settings", false));
onClick("model-pill", openModelSettings);
onClick("choose-model", openModelSettings);
for (const id of ["side", "settings"]) {
  for (const node of [$(id), $(`${id}-toggle`)]) {
    node.addEventListener("keydown", ({ key, target }) => {
      const isClosingList = target.closest("select:open");
      if (key === "Escape" && !isClosingList && !$(id).hidden) togglePanel(id, false);
    });
  }
}
$("stage").addEventListener("pointerdown", ({ target }) => target.closest("[aria-expanded]") || uncover());
isNarrow.addEventListener("change", () => togglePanel("side", !isNarrow.matches));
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

fillIdeas();
if (!isNarrow.matches) togglePanel("side", true);
send({ type: "ready" });
