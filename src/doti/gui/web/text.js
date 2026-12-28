// Modelin yazdığı metin: kod, başlık, liste, tablo, kalın yazı ve bağlantılar.
// Uzun ya da bozuk metin sayfayı dondurmasın: her satıra bir kez bakılır, düzenli ifadelerin boyu sınırlıdır.

import { t } from "./language.js";
import { button, icon, make, send } from "./page.js";

const MAX_LINK = 4000;
const MAX_MARKED = 400; // bundan uzun satırda başlık, liste ve çizgi aranmaz
const MAX_COLUMNS = 24;
const PUNCTUATION = ".,;:!?…»”’*_|";
const LINK = /https?:\/\/[^\s<>"'`\p{Cc}\p{Cf}]+/u;
const CODE = /`([^`\n]{1,500})`/;
const BOLD = /\*\*(?!\s)([^*\n]{1,500})(?<!\s)\*\*/;
const NAMED = /\[([^\]\[\n]{1,200})\]\((https?:\/\/[^\s<>"'`()\p{Cc}\p{Cf}]{1,2000})\)/u; // [ad](adres)
const INLINE = new RegExp(`${CODE.source}|${BOLD.source}|${NAMED.source}|(${LINK.source})`, "giu");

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
export function link(label, address) {
  const url = URL.canParse(address) ? new URL(address) : null;
  if (!url || !["http:", "https:"].includes(url.protocol) || url.href.length > MAX_LINK) return label;
  const open = () => send({ type: "open_link", url: url.href });
  return button(label, open, { className: "link", title: url.href });
}

/** Adı başka, gittiği yer başka olabilir: site adı hep yanında yazar. */
function namedLink(label, address) {
  const node = link(label, address);
  if (typeof node === "string") return [`[${label}](${address})`];
  return [node, " ", make("span", { className: "site" }, new URL(address).hostname)];
}

function inline(text) {
  const nodes = [];
  let end = 0;
  for (const match of text.matchAll(INLINE)) {
    const [whole, code, bold, label, named, bare] = match;
    let length = whole.length;
    let found;
    if (code) found = [make("code", {}, code)];
    else if (bold) found = [make("strong", {}, ...inline(bold))];
    else if (label) found = namedLink(label, named);
    else if (bare.length > MAX_LINK) continue;
    else {
      const address = withoutTail(bare);
      length = address.length;
      found = [link(address, address)];
    }
    nodes.push(text.slice(end, match.index), ...found);
    end = match.index + length;
  }
  return [...nodes, text.slice(end)];
}

/** Satırdan sonra hangi kod bloğunun içindeyiz? Boşsa hiçbirinin. */
export function fenceAfter(line, fence) {
  const [, marks, rest] = /^\s*(`{3,})([^]*)$/.exec(line) ?? [];
  if (!marks) return fence;
  if (!fence) return rest.includes("`") ? "" : marks;
  return marks.startsWith(fence) && !rest.trim() ? "" : fence;
}

function codeBlock(text, language) {
  const copy = button(t("Kopyala"), async () => {
    copy.textContent = (await copied(text)) ? t("Kopyalandı") : t("Kopyalanamadı");
    setTimeout(() => (copy.textContent = t("Kopyala")), 1600);
  });
  return make(
    "div",
    { className: "code" },
    make("div", { className: "code-head" }, make("span", {}, language || t("kod")), copy),
    make("pre", { tabIndex: 0 }, make("code", {}, text)),
  );
}

async function copied(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

const HEADING = /^(#{1,6})\s+(\S.*)$/;
const ITEM = /^(\s*)([-*+•]|\d{1,4}[.)])\s+(\S.*)$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;
const RULE = /^\s{0,3}(-{3,}|\*{3,}|_{3,})\s*$/;
const DIVIDER = /^\s*\|?(\s*:?-+:?\s*\|)+(\s*:?-+:?\s*)?$/;

const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|", MAX_COLUMNS);
const isTable = (line, next) =>
  line.includes("|") && next !== undefined && next.length <= MAX_MARKED && next.includes("-") && DIVIDER.test(next);

function table(rows) {
  const row = (tag, line) => make("tr", {}, ...cells(line).map((cell) => make(tag, {}, ...inline(cell.trim()))));
  const [head, , ...body] = rows;
  const node = make(
    "table",
    {},
    make("thead", {}, row("th", head)),
    make("tbody", {}, ...body.map((line) => row("td", line))),
  );
  return make("div", { className: "table", tabIndex: 0 }, node);
}

function list(items) {
  const ordered = /\d/.test(items[0].mark);
  const rows = items.map(({ depth, mark, lines }) => {
    const row = make("li", { className: `in${depth}` }, ...inline(lines.join("\n")));
    if (ordered && /\d/.test(mark)) row.value = parseInt(mark, 10);
    return row;
  });
  return make(ordered ? "ol" : "ul", {}, ...rows);
}

/** Düz satırlar tek kutuda, yazıldığı gibi kalır; işaretli olanlar kendi biçimini alır. */
export function formatted(text) {
  const blocks = [];
  const lines = text.split("\n");
  let plain = [];
  const flush = (isLast = false) => {
    if (blocks.length) while (plain.length && !plain[0].trim()) plain.shift();
    if (!isLast) while (plain.length && !plain.at(-1).trim()) plain.pop();
    if (plain.some((line) => line.trim())) {
      blocks.push(make("div", { className: "text" }, ...inline(plain.join("\n"))));
    }
    plain = [];
  };
  const add = (node) => {
    flush();
    blocks.push(node);
  };
  for (let at = 0; at < lines.length; at++) {
    const line = lines[at];
    let fence = fenceAfter(line, "");
    if (fence) {
      const from = ++at;
      while (at < lines.length && (fence = fenceAfter(lines[at], fence))) at++;
      const language = line.trim().replaceAll("`", "").trim().slice(0, 30);
      add(codeBlock(lines.slice(from, at).join("\n"), language));
      continue;
    }
    if (line.length > MAX_MARKED) {
      plain.push(line);
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      add(make(`h${Math.min(heading[1].length + 2, 6)}`, {}, ...inline(heading[2])));
    } else if (RULE.test(line)) {
      add(make("hr"));
    } else if (isTable(line, lines[at + 1])) {
      const from = at++;
      while (lines[at + 1]?.includes("|")) at++;
      add(table(lines.slice(from, at + 1)));
    } else if (QUOTE.test(line)) {
      const said = [];
      for (; at < lines.length && QUOTE.test(lines[at]); at++) said.push(QUOTE.exec(lines[at])[1]);
      at--;
      add(make("blockquote", {}, ...inline(said.join("\n"))));
    } else if (ITEM.test(line)) {
      const items = [];
      for (; at < lines.length && lines[at].length <= MAX_MARKED * 10; at++) {
        const [, space, mark, rest] = ITEM.exec(lines[at]) ?? [];
        const isOther = mark && !space && items.length && /\d/.test(mark) !== /\d/.test(items[0].mark);
        if (isOther) break; // numaralı listeden sonraki madde işareti yeni listedir
        if (mark) items.push({ depth: Math.min(Math.floor(space.length / 2), 4), mark, lines: [rest] });
        else if (/^\s+\S/.test(lines[at]) && !fenceAfter(lines[at], "")) items.at(-1).lines.push(lines[at].trim());
        else break;
      }
      at--;
      add(list(items));
    } else {
      plain.push(line);
    }
  }
  flush(true);
  return blocks;
}

const PLACE = /^([a-z]:[\\/]|\\\\|~[\\/])/i;

const LONG_CHIP = 160;

/** Yapılan işin nesnesi: dosya, adres ya da başka bir şey. Uzun komutun gizli kalan sonu tıklayınca görünür. */
export function chip(text) {
  if (text.length > LONG_CHIP || text.includes("\n")) {
    const start = text.split("\n", 1)[0].slice(0, LONG_CHIP);
    const whole = make("pre", { tabIndex: 0 }, text);
    return make("li", { className: "long" }, make("details", {}, make("summary", {}, `${start}…`), whole));
  }
  const kind = /^https?:\/\//i.test(text) ? "globe" : PLACE.test(text) ? "file" : "";
  return make("li", { title: text }, ...(kind ? [icon(kind)] : []), make("span", {}, text));
}
