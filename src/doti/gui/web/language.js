// Sayfanın dili. Türkçe metin çevirinin anahtarıdır; çeviriler languages/ içindedir (core/language.py).

const KEY = "dil";
const TRANSLATED = ["en", "de", "es", "fr", "pt", "ru", "zh"];

/** Python seçili dili söyler; ilk açılışta o gelene kadar tarayıcının dili kullanılır. */
export const language = guess(localStorage.getItem(KEY) ?? navigator.language.slice(0, 2));
const texts = language === "tr" ? {} : (await import(`./languages/${language}.js`)).default;

function guess(name) {
  return name === "tr" || TRANSLATED.includes(name) ? name : "en";
}

/** Sayfa yenilenince konuşulacak dil. Saklanamadıysa yenilemek işe yaramaz: ``false``. */
export function keepLanguage(name) {
  localStorage.setItem(KEY, name);
  return localStorage.getItem(KEY) === name;
}

/** ``t("Klasör: {folder}", { folder })`` */
export const t = (text, values = {}) => phrase(text, values).join("");

/** "Komut: git push". Fransızcada iki noktanın önünde de boşluk olur. */
export const labelled = (name, value) => t("{name}: {value}", { name, value });

/** İçinde düğüm de olabilen cümle: parçalarını dizi olarak verir. */
export function phrase(text, values) {
  const parts = (texts[text] ?? text).split(/\{(\w+)\}/); // tek sıradakiler ad
  return parts.map((part, index) => (index % 2 ? (values[part] ?? `{${part}}`) : part));
}

const SHOWN = ["aria-label", "title", "placeholder", "data-empty"];

/** index.html'de yazan metinler. Baştaki ve sondaki boşluk düzenindir, anahtara girmez. */
function translatePage() {
  document.documentElement.lang = language;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = node.data.trim();
    if (text) node.data = node.data.replace(text, () => t(text));
  }
  for (const name of SHOWN) {
    for (const node of document.querySelectorAll(`[${name}]`)) node.setAttribute(name, t(node.getAttribute(name)));
  }
}

translatePage();
delete document.documentElement.dataset.waiting; // çeviri inene kadar sayfa Türkçe görünmesin (style.css)
