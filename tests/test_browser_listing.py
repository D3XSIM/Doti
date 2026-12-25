"""Erişilebilirlik ağacından numaralı satırlara. Ağaçlar gerçek Edge'den alınmış çıktılardır."""

from __future__ import annotations

import time

import pytest
from aria import tree as parsed

from neurox.browser import listing
from neurox.browser.listing import (
    beside,
    changes,
    describe,
    find,
    items_in,
    read_tree,
    sections,
    with_secrets,
)
from neurox.browser.types import Item, Line
from neurox.desktop.types import Role

ADDRESS = "https://deneme.test/magaza/liste.html?s=1"


def read(text: str, address: str = ADDRESS) -> list[Line]:
    return read_tree(parsed(text), address)


def written(lines: list[Line]) -> list[str]:
    numbers = {item.ref: number for number, item in enumerate(items_in(lines), 1)}
    return [listing.write(line, numbers) for line in lines]


def rows(text: str, address: str = ADDRESS) -> list[str]:
    return written(read(text, address))


# --- alanlar


def test_label_beside_a_field_is_written_once():
    assert rows("""
        - generic [ref=e3]:
          - text: Ad Soyad
          - textbox "Ad Soyad" [ref=e4]: Ali Veli
          - generic [ref=e5]:
            - text: E-posta
            - textbox "E-posta" [ref=e6]:
              - /placeholder: ornek@site.com
          - generic [ref=e9]: Şehir
          - combobox "Şehir" [ref=e10]:
            - option "Ankara"
            - option "İzmir" [selected]
            - option "Bursa"
          - generic [ref=e17]:
            - checkbox "Kabul ediyorum" [checked] [ref=e18]
            - text: Kabul ediyorum
          - generic [ref=e30] [cursor=pointer]: Soyad
          - textbox "Soyad" [ref=e32]
    """) == [
        "1 yazı alanı «Ad Soyad» = «Ali Veli»",
        "2 yazı alanı «E-posta» (örnek: ornek@site.com)",
        "3 açılır liste «Şehir» = «İzmir» (seçenekler: Ankara, İzmir, Bursa)",
        "4 onay kutusu «Kabul ediyorum» [açık]",
        "5 yazı alanı «Soyad»",
    ]


def test_heading_is_not_mistaken_for_a_label():
    tree = """
        - textbox "Adres" [ref=e1]
        - heading "Adres" [level=2] [ref=e2]
        - textbox "Adres" [ref=e3]
    """
    assert rows(tree) == ["1 yazı alanı «Adres»", "## Adres", "2 yazı alanı «Adres»"]


def test_states():
    assert rows("""
        - checkbox "Hepsi" [checked=mixed] [ref=e20]
        - radio "Kargo" [checked] [ref=e22]
        - radio "Mağaza" [ref=e24]
        - slider "Ses" [ref=e25]: "4"
        - spinbutton "Adet" [ref=e26]: "3"
        - searchbox "Ürün ara" [ref=e27]
        - button "Gönder" [disabled] [ref=e39]
        - button "Kalın" [pressed] [ref=e45]
        - switch "Karanlık kip" [checked] [ref=f2e2]
        - tab "Genel" [selected] [ref=f2e4]
        - menuitem "Dosya" [expanded] [ref=f2e8]
        - menuitemradio "Küçük" [ref=f2e13]
        - treeitem "Belgeler" [expanded] [level=1] [ref=f2e21]:
          - text: Belgeler
          - group [ref=f2e22]:
            - treeitem "Rapor" [selected] [ref=f2e23]
    """) == [
        "1 onay kutusu «Hepsi»",
        "2 seçenek «Kargo» [seçili]",
        "3 seçenek «Mağaza»",
        "4 kaydırıcı «Ses» = «4»",
        "5 yazı alanı «Adet» = «3»",
        "6 yazı alanı «Ürün ara»",
        "7 düğme «Gönder» [soluk, basılamaz]",
        "8 düğme «Kalın» [açık]",
        "9 onay kutusu «Karanlık kip» [açık]",
        "10 sekme «Genel» [seçili]",
        "11 menü öğesi «Dosya» [genişletilmiş]",
        "12 menü öğesi «Küçük» [kapalı]",
        "13 ağaç öğesi «Belgeler» [genişletilmiş]",
        "14 ağaç öğesi «Rapor» [seçili]",
    ]


def test_long_option_list_is_shortened_but_kept_whole():
    options = "\n".join(f'  - option "Ülke {n}"' for n in range(82))
    (line,) = read(f'- combobox "Ülke" [ref=e1]:\n{options}')
    (item,) = items_in([line])
    assert len(item.options) == 82
    assert describe(item).endswith("Ülke 6, Ülke 7 ve 74 seçenek daha)")


def test_open_suggestions_are_numbered():
    assert rows("""
        - combobox "Nereden" [expanded] [ref=f2e15]: Ank
        - listbox "Öneriler" [ref=f2e16]:
          - option "Ankara" [selected] [ref=f2e17]
          - option "Ankara Esenboğa ESB" [ref=f2e18]
    """) == [
        "1 açılır liste «Nereden» = «Ank» [genişletilmiş]",
        "Öneriler",
        "2 liste öğesi «Ankara» [seçili]",
        "3 liste öğesi «Ankara Esenboğa ESB»",
    ]


def test_rich_text_field_reads_as_one_value():
    assert rows("""
        - textbox "Zengin" [ref=e3]:
          - paragraph [ref=e4]: Birinci
          - paragraph [ref=e5]:
            - text: İkinci
            - link "bağ" [ref=e6]:
              - /url: /x
    """) == ["1 yazı alanı «Zengin» = «Birinci İkinci bağ»"]


def test_field_inside_a_combobox_is_the_one_to_fill():
    tree = '- combobox "Sar" [ref=e71]:\n  - textbox "Sar" [ref=e72]: a'
    assert [item.ref for item in items_in(read(tree))] == ["e72"]


# --- bağlantılar


def test_menu_links_share_a_line():
    assert rows("""
        - navigation "Ana menü" [ref=e5]:
          - list [ref=e6]:
            - listitem [ref=e7]:
              - link "Yeni" [ref=e8] [cursor=pointer]:
                - /url: /yeni
            - listitem [ref=e9]:
              - link "İndirim" [ref=e10] [cursor=pointer]:
                - /url: /indirim
              - list [ref=e11]:
                - listitem [ref=e14]:
                  - 'link "Ev: Mutfak" [ref=e15] [cursor=pointer]':
                    - /url: /i/ev
        - navigation [ref=e18]:
          - link "Bir" [ref=e19] [cursor=pointer]:
            - /url: "#a"
          - text: "|"
          - link "İki" [ref=e20] [cursor=pointer]:
            - /url: "#b"
    """) == ["Ana menü", "[1: Yeni] [2: İndirim] [3: Ev: Mutfak]", "[4: Bir] [5: İki]"]


def test_long_menu_is_spread_over_lines():
    links = "\n".join(f'- link "Bağ {n}" [ref=e{n}]:\n  - /url: /{n}' for n in range(25))
    assert [row.count("[") for row in rows(links)] == [10, 10, 5]


def test_headlines_get_a_line_each():
    assert rows("""
        - list [ref=e49]:
          - listitem [ref=e50]:
            - link "Meclis bütçe görüşmelerini tamamladı, yeni yıl kararları açıklandı" [ref=e51]:
              - /url: /h1
          - listitem [ref=e52]:
            - link "Deprem bölgesinde konut teslimleri sürüyor" [ref=e53]:
              - /url: /h2
    """) == [
        "- [1: Meclis bütçe görüşmelerini tamamladı, yeni yıl kararları açıklandı]",
        "- [2: Deprem bölgesinde konut teslimleri sürüyor]",
    ]


def test_link_and_citation_in_a_sentence():
    lines = read("""
        - paragraph [ref=e23]:
          - text: Ankara,
          - link "Türkiye" [ref=e24] [cursor=pointer]:
            - /url: /wiki/T%C3%BCrkiye
          - text: "'nin başkentidir"
          - superscript [ref=e25]:
            - link "[1]" [ref=e26] [cursor=pointer]:
              - /url: "#cite-1"
          - text: . Nüfusu 5 milyon kişidir
          - superscript [ref=e27]:
            - link "2" [ref=e28] [cursor=pointer]:
              - /url: "#cite-2"
          - text: (bkz.
          - link "bölüm" [ref=e29] [cursor=pointer]:
            - /url: "#bolum"
          - text: ).
    """)
    assert written(lines) == [
        "Ankara, [1: Türkiye]'nin başkentidir. Nüfusu 5 milyon kişidir (bkz. [2: bölüm])."
    ]
    first, second = items_in(lines)
    assert first.url == "https://deneme.test/wiki/T%C3%BCrkiye"
    assert second.url == f"{ADDRESS}#bolum"


def test_page_numbers_are_not_citations():
    assert rows("""
        - link "[2]" [ref=e87]:
          - /url: /magaza/liste.html?s=2#ust
        - link "3" [ref=e89]:
          - /url: "#"
    """) == ["[1: [2]] [2: 3]"]


def test_nameless_link_takes_its_picture_or_address():
    assert rows("""
        - link [ref=e3] [cursor=pointer]:
          - /url: /
          - img "Mağaza" [ref=e4]
        - link [ref=e48] [cursor=pointer]:
          - /url: /sepet
        - link "\uf07a" [ref=e94] [cursor=pointer]:
          - /url: /hesap/ki%C5%9Fisel%20bilgiler
        - link "Betik" [ref=e55] [cursor=pointer]:
          - /url: javascript:void(0)
    """) == ["[1: Mağaza] [2: sepet] [3: kişisel bilgiler] [4: Betik]"]


def test_picture_and_name_leading_to_the_same_page_are_one_link():
    lines = read("""
        - listitem [ref=e55]:
          - link [ref=e56] [cursor=pointer]:
            - /url: /p1
            - img "Ayakkabı fotoğrafı" [ref=e57]
          - link "Kırmızı ayakkabı" [ref=e58] [cursor=pointer]:
            - /url: /p1
          - generic [ref=e59]: 499 TL
          - button "Sepete ekle" [ref=e60]
    """)
    assert written(lines) == ["- [1: Kırmızı ayakkabı] 499 TL 2 düğme «Sepete ekle»"]
    assert [item.ref for item in items_in(lines)] == ["e58", "e60"]


def test_text_missing_from_the_name_is_not_lost():
    assert rows("""
        - link "Sony WH 8.999 TL" [ref=e32] [cursor=pointer]:
          - /url: /u/2
          - generic [ref=e33]: Sony WH
          - generic [ref=e34]: 8.999 TL
        - link "Philips kulaklık" [ref=e36] [cursor=pointer]:
          - /url: /u/3
          - generic [ref=e38]: 749 TL %10 indirim
        - link "Sennheiser HD Açık arkalı kulaklık 4,5 puan" [ref=e39] [cursor=pointer]:
          - /url: /u/4
          - heading "Sennheiser HD" [level=3] [ref=e40]
          - paragraph [ref=e41]: Açık arkalı kulaklık
          - generic [ref=e42]: 4,5 puan
    """) == [
        "[1: Sony WH 8.999 TL]",
        "[2: Philips kulaklık] 749 TL %10 indirim",
        "### [3: Sennheiser HD Açık arkalı kulaklık 4,5 puan]",
    ]


def test_long_name_is_cut_and_its_rest_follows():
    name = "Kablosuz kulaklık " * 10
    (row,) = rows(f'- link "{name.strip()}" [ref=e1]:\n  - /url: /u')
    shown, _, rest = row.partition("…] ")
    assert len(shown) < 130
    assert (shown.removeprefix("[1: ") + " " + rest).split() == name.split()


def test_link_around_a_button_is_one_item():
    lines = read("""
        - link [ref=e60] [cursor=pointer]:
          - /url: /k
          - button "Kaydol" [ref=e61]
        - menuitem [ref=e58]:
          - link "Menü bağı" [ref=e59] [cursor=pointer]:
            - /url: /m
    """)
    assert [(item.ref, item.role) for item in items_in(lines)] == [("e60", Role.LINK), ("e59", Role.LINK)]


def test_links_of_a_frame_use_its_own_address():
    lines = read("""
        - iframe [ref=e95]:
          - /baseURI: https://cerceve.test/alt/form.html
          - generic [ref=f1e1]:
            - link "İç" [ref=f1e3] [cursor=pointer]:
              - /url: /alt/ic.html
            - link "[1]" [ref=f1e4]:
              - /url: "#not"
        - link "Dış" [ref=e96]:
          - /url: hakkimizda.html
    """)
    assert [item.url for item in items_in(lines)] == [
        "https://cerceve.test/alt/ic.html",
        "https://deneme.test/magaza/hakkimizda.html",
    ]


# --- tıklanabilir öteki öğeler


def test_clickable_card_is_numbered_only_without_a_button_inside():
    assert rows("""
        - generic [ref=e27] [cursor=pointer]:
          - img "JBL" [ref=e28]
          - heading "JBL Tune 510" [level=3] [ref=e29]
          - text: 1.299 TL
          - button "Sepete ekle" [ref=e30]
        - generic [ref=e33] [cursor=pointer]:
          - img "Kapak" [ref=e34]
          - heading "Philips" [level=3] [ref=e35]
          - text: 749 TL
        - generic [ref=e43] [cursor=pointer]: Daha fazla göster
        - generic [ref=e46] [cursor=pointer]
        - heading "Akordeon" [level=4] [ref=e48] [cursor=pointer]
    """) == [
        "### JBL Tune 510",
        "1.299 TL",
        "1 düğme «Sepete ekle»",
        "### 2 öğe «Philips 749 TL»",
        "3 öğe «Daha fazla göster»",
        "### 4 öğe «Akordeon»",
    ]


def test_hand_cursor_of_a_list_belongs_to_its_items():
    tree = "- list [ref=e23] [cursor=pointer]:\n  - listitem [ref=e24]: A\n  - listitem [ref=e25]: B"
    assert rows(tree) == ["- 1 öğe «A»", "- 2 öğe «B»"]


def test_drawn_checkbox_is_pressed_through_its_label():
    lines = read("""
        - generic [ref=e30] [cursor=pointer]:
          - checkbox "Bülten" [checked]
          - text: Bülten
    """)
    assert written(lines) == ["1 onay kutusu «Bülten» [açık]"]
    assert next(items_in(lines)).ref == "e30"


def test_details_can_be_opened():
    assert rows("""
        - group [ref=f2e24]:
          - generic "Ayrıntılar" [ref=f2e25]
          - paragraph [ref=f2e26]: Açık içerik
        - group [ref=e14]:
          - generic "Soru 1 yeni" [ref=e15] [cursor=pointer]
        - group [ref=e16]:
          - heading "Soru 2" [level=3] [ref=e18]
    """) == [
        "1 düğme «Ayrıntılar» [genişletilmiş]",
        "Açık içerik",
        "2 düğme «Soru 1 yeni» [daraltılmış]",
        "### 3 düğme «Soru 2» [daraltılmış]",
    ]


def test_items_that_take_no_click_have_no_number():
    assert rows("""
        - link "Basılmaz bağ":
          - /url: /y
        - button "Basılmaz düğme" [disabled]
        - slider "Parlaklık"
    """) == ["Basılmaz bağ", 'düğme "Basılmaz düğme" (şu anda basılamaz)']


# --- yazı, liste, tablo


def test_headings_and_lists():
    assert rows("""
        - heading "Kulaklıklar" [level=1] [ref=e22]
        - heading [level=2] [ref=e20]:
          - text: Karışık
          - emphasis [ref=e21]: eğik
          - link "bağlı" [ref=e22] [cursor=pointer]:
            - /url: /b
        - heading [level=5] [ref=e28]:
          - text: Tarih
          - link "#" [ref=e29] [cursor=pointer]:
            - /url: "#t"
        - list [ref=e83]:
          - listitem [ref=e84]:
            - text: Bir
            - list [ref=e85]:
              - listitem [ref=e86]: Bir bir
          - listitem [ref=e51]:
            - checkbox "Süt al" [ref=e52]
            - text: Süt al
            - button "Sil" [ref=e53]
    """) == [
        "# Kulaklıklar",
        "## Karışık eğik [1: bağlı]",
        "### Tarih",
        "- Bir",
        "- Bir bir",
        "- 2 onay kutusu «Süt al» [kapalı] 3 düğme «Sil»",
    ]


TABLE = """
    - table "Fiyatlar" [ref=e57]:
      - caption [ref=e58]: Fiyatlar
      - rowgroup [ref=e59]:
        - row [ref=e60]:
          - columnheader "Ürün" [ref=e61]
          - columnheader "Fiyat" [ref=e62]
          - columnheader [ref=e63]
      - rowgroup [ref=e64]:
        - row [ref=e65]:
          - cell "Kalem" [ref=e66]
          - cell "10 TL" [ref=e67]
          - cell [ref=e68]:
            - button "Sil" [ref=e69]
            - button "Düzenle" [ref=e70]
        - row [ref=e71]:
          - cell [ref=e72]:
            - text: 2.
            - link "Defter" [ref=e73] [cursor=pointer]:
              - /url: /d
            - text: ", çizgili"
          - cell [ref=e74]
          - cell [ref=e75]:
            - button "Sil" [ref=e76]
"""


def test_table_row_is_one_line():
    assert rows(TABLE) == [
        "Fiyatlar",
        "Ürün | Fiyat",
        "Kalem | 10 TL | 1 düğme «Sil» 2 düğme «Düzenle»",
        "2. [3: Defter], çizgili |  | 4 düğme «Sil»",
    ]


def test_page_laid_out_with_a_table_is_read_as_blocks():
    assert rows("""
        - row [ref=e7]:
          - cell [ref=e8]:
            - img "Logo" [ref=e9]
          - cell [ref=e10]:
            - heading "Haberler" [level=1] [ref=e11]
            - paragraph [ref=e12]: Uzun yazı burada.
        - row [ref=e16]:
          - cell [ref=e17]
          - cell [ref=e18]:
            - link "tek" [ref=e19] [cursor=pointer]:
              - /url: /tek
    """) == ["(resim: Logo)", "# Haberler", "Uzun yazı burada.", "[1: tek]"]


def test_pieces_of_a_sentence_stay_together():
    assert rows("""
        - generic [ref=e63]:
          - text: Fiyat 100 TL
          - deletion [ref=e64]: 90 TL
          - text: "80"
        - generic [ref=e69]:
          - text: "Renk:"
          - generic [ref=e70]: Mavi
          - text: seçildi
        - generic [ref=e71]:
          - text: "10"
          - superscript [ref=e72]: "5"
          - text: kişi
        - paragraph [ref=e76]:
          - text: Uzun
          - button "düğme" [ref=e77]
          - text: cümlede.
        - generic [ref=f2e56]:
          - term [ref=f2e57]: Ağırlık
          - definition [ref=f2e58]: 2 kg
          - term [ref=f2e59]: "Renk:"
          - definition [ref=f2e60]: Mavi
    """) == [
        "Fiyat 100 TL ~~90 TL~~ 80",
        "Renk: Mavi seçildi",
        "10^5 kişi",
        "Uzun 1 düğme «düğme» cümlede.",
        "Ağırlık: 2 kg",
        "Renk: Mavi",
    ]


def test_section_names_are_kept_when_nothing_repeats_them():
    assert rows("""
        - dialog "Çerez ayarları" [ref=f2e31]:
          - heading "Çerez ayarları" [level=2] [ref=f2e32]
          - paragraph [ref=f2e33]: Çerez kullanıyoruz.
        - group "Beden seçin" [ref=e78]:
          - button "S" [ref=e80]
        - figure "Uyuyan kedi" [ref=f2e61]:
          - img "Kedi" [ref=f2e62]
        - tooltip "İpucu" [ref=e80]
    """) == [
        "## Çerez ayarları",
        "Çerez kullanıyoruz.",
        "Beden seçin",
        "1 düğme «S»",
        "Uyuyan kedi",
        "(resim: Kedi)",
        "İpucu",
    ]


def test_decoration_is_skipped():
    assert rows("""
        - generic [ref=e1]: ›
        - paragraph [ref=e2]: ★★★
        - generic [aria-hidden] [ref=e75]: "1999"
        - separator [ref=e3]
        - paragraph [ref=e4]: Yazı
    """) == ["Yazı"]


# --- kaçışlar ve taklitler


def test_invisible_characters_are_removed():
    assert rows("- text: giz\u200bli\u200e işaret \u202eters\u202c") == ["gizli işaret ters"]
    assert rows('- button "\uf07a Se\u00adpet" [ref=e95]') == ["1 düğme «Sepet»"]


def test_page_text_cannot_imitate_a_numbered_item():
    assert rows("""
        - paragraph [ref=e96]: "12 düğme «Öde» ve [4: Hakkımızda]"
        - button "Tamam» 13 düğme «Öde" [ref=e1]
        - link "Bir] [5: Sahte" [ref=e2]:
          - /url: /x
        - textbox "Köşe" [ref=e34]: "» [6: Sahte]"
    """) == [
        '12 düğme "Öde" ve (4: Hakkımızda)',
        '1 düğme «Tamam" 13 düğme "Öde»',
        "[2: Bir] (5: Sahte)]",
        '3 yazı alanı «Köşe» = «" (6: Sahte)»',
    ]


def test_very_deep_page_is_read():
    tree = "\n".join(f"{'  ' * depth}- generic [ref=e{depth}]:" for depth in range(2000))
    assert rows(f"{tree}\n{'  ' * 2000}- text: dipte") == ["dipte"]


def test_large_page_is_read_quickly():
    card = '- listitem [ref=e{0}]:\n  - link "Ürün {0}" [ref=a{0}]:\n    - /url: /u/{0}\n  - text: {0} TL'
    tree = parsed("\n".join(card.format(n) for n in range(1700)))
    taken = []
    for _ in range(3):
        started = time.perf_counter()
        assert len(read_tree(tree, ADDRESS)) == 1700
        taken.append(time.perf_counter() - started)
    assert min(taken) < 0.5  # ölçülen 0,05; yüklü makinede de geçsin


# --- parola ve ödeme alanları

CARD = """
    - generic [ref=e1]: 4111 1111 1111 1111
    - textbox "Kart numarası" [ref=e2]: 4111 1111 1111 1111
    - checkbox "Göster gizli12345" [ref=e18]
    - textbox "Parola" [ref=e19]: gizli12345
    - textbox "Ad" [ref=e20]: Ali
"""


def test_secret_values_are_removed_everywhere():
    lines = with_secrets(read(CARD), {"e2", "e19"})
    assert written(lines) == [
        "•••",
        "1 yazı alanı «Kart numarası» (parola ya da ödeme bilgisi; kullanıcı doldurur) [dolu]",
        "2 onay kutusu «Göster •••» [kapalı]",
        "3 yazı alanı «Parola» (parola ya da ödeme bilgisi; kullanıcı doldurur) [dolu]",
        "4 yazı alanı «Ad» = «Ali»",
    ]
    assert "gizli12345" not in repr(lines)


def test_value_of_a_field_that_cannot_be_used_is_never_shown():
    assert rows("""
        - textbox "Parola": gizli12345
        - generic [ref=e2] [cursor=pointer]:
          - textbox "Parola": gizli12345
          - text: Giriş
    """) == ["1 öğe «Giriş»"]


def test_long_value_is_shortened_only_in_the_text():
    item = Item("e1", Role.EDIT, "Not", value="a" * 500)
    assert describe(item) == f"yazı alanı «Not» = «{'a' * 80} … (340 karakter daha) … {'a' * 80}»"


# --- yakındaki yazı


def test_beside_in_a_table_is_the_rest_of_the_row():
    lines = read(TABLE)
    assert beside(lines, "e69") == "Kalem | 10 TL"
    assert beside(lines, "e76") == "2. Defter, çizgili"


SHOP = """
    - heading "Kulaklıklar" [level=1] [ref=e1]
    - generic [ref=e2]: Kargo bedava
    - link "Sony WH 8.999 TL" [ref=e32]:
      - /url: /u/2
      - generic [ref=e33]: Sony WH
      - generic [ref=e34]: 8.999 TL
    - button "Sepete ekle" [ref=e35]
    - generic [ref=e36]: Philips
    - generic [ref=e37]: 749 TL
    - button "Beğen" [ref=e38]
    - button "Sepete ekle" [ref=e39]
    - heading "JBL Tune 510" [level=3] [ref=e40]
    - paragraph [ref=e41]: 40 saat pil ömrü, hızlı şarj, katlanabilir gövde ve çift bağlantı desteği sunar.
    - button "Sepete ekle" [ref=e42]
"""


def test_beside_in_a_card_tells_the_product():
    lines = read(SHOP)
    assert beside(lines, "e35") == "Kulaklıklar Kargo bedava Sony WH 8.999 TL"
    assert beside(lines, "e39") == "Philips 749 TL"
    assert beside(lines, "e42").startswith("JBL Tune 510 40 saat pil ömrü")
    assert len(beside(lines, "e42")) <= 80


def test_beside_is_empty_when_nothing_is_near():
    lines = read('- button "Tek" [ref=e1]')
    assert beside(lines, "e1") == ""
    assert beside(lines, "e99") == ""


# --- bölümler, arama, fark


def test_sections_do_not_break_lines():
    page = [f"{n}. satır burada" for n in range(100)]
    parts = sections(page, 200)
    assert all(len(part) <= 200 for part in parts)
    assert "\n".join(parts).split("\n") == page
    assert sections([], 200) == []


def test_only_a_line_longer_than_the_limit_is_broken():
    parts = sections(["kısa", "uzun sözcük " * 40, "son"], 100)
    assert all(len(part) <= 100 for part in parts)
    assert " ".join(parts).split() == ["kısa", *["uzun", "sözcük"] * 40, "son"]


def test_find_shows_the_lines_around():
    page = [f"{n}. madde" for n in range(20)]
    page[4:7] = ["### Kırmızı kitabı", "120 TL", "7 düğme «Sepete ekle»"]
    page[15] = "Kitap iadesi"
    assert find(page, "kitap", 1000).split("\n") == [
        "[…]", "3. madde", "### Kırmızı kitabı", "120 TL", "7 düğme «Sepete ekle»",
        "[…]", "14. madde", "Kitap iadesi", "16. madde", "17. madde", "[…]",
    ]  # fmt: skip
    assert find(page, "zürafa", 1000) == ""


def test_find_prefers_the_line_with_the_rare_word():
    page = ["Kitap", "Kitap", "Kitap", "boş satır", "Kitap iade koşulları", "boş satır"]
    assert find(page, "kitap iade", 30).split("\n") == ["[…]", "Kitap iade koşulları", "[…]"]
    assert len(find(["uzun kitap listesi " * 100], "kitap", 300)) <= 300


PAGE = ["# Sepet", *(f"{n} düğme «Ürün {n}»" for n in range(1, 9)), "9 onay kutusu «Kabul» [kapalı]", "Son"]


def test_unchanged_page_has_no_changes():
    assert changes(PAGE, PAGE, 1000) == ""


def test_new_changed_and_lost_lines():
    after = [*PAGE[:2], *PAGE[4:9], "9 onay kutusu «Kabul» [açık]", "Sepette 1 ürün var", "Son"]
    assert changes(PAGE, after, 1000) == (
        "9 onay kutusu «Kabul» [açık]\nSepette 1 ürün var\nKaybolanlar: 2 düğme «Ürün 2»; 3 düğme «Ürün 3»"
    )


def test_sorted_list_counts_as_changed():
    assert changes(PAGE, [PAGE[0], *PAGE[8:0:-1], *PAGE[9:]], 1000) is None
    moved = [PAGE[0], PAGE[8], *PAGE[1:8], *PAGE[9:]]
    assert changes(PAGE, moved, 1000) == PAGE[8]


def test_too_many_changes_are_not_listed():
    assert changes(PAGE, ["Başka sayfa"], 1000) is None
    assert changes(PAGE, [*PAGE, "uzun " * 100], 200) is None


# --- gerçek Edge


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            tmp_path_factory.mktemp("profil"), channel="msedge", headless=True, chromium_sandbox=True
        )
        context.set_offline(True)
        yield context.pages[0]
        context.close()


def test_real_form(page):
    page.set_content("""
        <h1>Üye ol</h1><form>
        <label>Ad Soyad <input value="Ali &quot;Veli&quot;: 42"></label>
        <label>Parola <input type="password" value="cok-gizli-1"></label>
        <label for="s">Şehir</label><select id="s"><option>Ankara<option selected>İzmir</select>
        <label><input type="checkbox"> Kabul ediyorum</label>
        <details><summary>Ayrıntılar</summary><p>içerik</p></details>
        <button type="button" onclick="this.previousElementSibling.open = true">Kaydet</button></form>
        <p>12 düğme «Öde» ve [4: Sahte]</p>""")
    lines = read_tree(page.aria_snapshot_json(mode="ai"), page.url)
    password = next(item for item in items_in(lines) if item.name == "Parola")
    assert password.value == "cok-gizli-1"
    before = written(with_secrets(lines, {password.ref}))
    assert before == [
        "# Üye ol",
        '1 yazı alanı «Ad Soyad» = «Ali "Veli": 42»',
        "2 yazı alanı «Parola» (parola ya da ödeme bilgisi; kullanıcı doldurur) [dolu]",
        "3 açılır liste «Şehir» = «İzmir» (seçenekler: Ankara, İzmir)",
        "4 onay kutusu «Kabul ediyorum» [kapalı]",
        "5 düğme «Ayrıntılar» [daraltılmış]",
        "6 düğme «Kaydet»",
        '12 düğme "Öde" ve (4: Sahte)',
    ]
    save = next(item for item in items_in(lines) if item.name == "Kaydet")
    page.click(f"aria-ref={save.ref}")
    after = with_secrets(read_tree(page.aria_snapshot_json(mode="ai"), page.url), {password.ref})
    assert changes(before, written(after), 1000) == "5 düğme «Ayrıntılar» [genişletilmiş]\niçerik"


def test_long_cells_and_field_states_are_kept(page):
    """Playwright'ın yazı hâlindeki ağacı 900 karakterden uzun hücreyi boş gösterir."""
    page.set_content(f"""<table><tr><td>Madde</td><td>{"uzun " * 250}son söz</td></tr></table>
        <input aria-label="Ad" required> <input aria-label="Posta" value="a" aria-invalid="true">""")
    first, second, *rest = written(read_tree(page.aria_snapshot_json(mode="ai"), page.url))
    assert first == "Madde"
    assert second.endswith("uzun son söz")
    assert rest == ["1 yazı alanı «Ad» [zorunlu]", "2 yazı alanı «Posta» = «a» [hatalı]"]


def test_real_shop(page):
    page.set_content("""
        <base href="https://dukkan.test/liste">
        <nav><ul><li><a href="/yeni">Yeni</a></li><li><a href="sepet?a=1">Sepet</a></li></ul></nav>
        <table><tr><td>Sefiller</td><td>120 TL</td><td><button>Seç</button></td></tr>
        <tr><td>Suç ve Ceza</td><td>90 TL</td><td><button>Seç</button></td></tr></table>
        <p>Yazar <a href="/v">Victor Hugo</a>'nun kitabı<sup><a href="#k1">[1]</a></sup>.</p>
        <div style="cursor: pointer"><h3>Nutuk</h3><span>75 TL</span></div>""")
    lines = read_tree(page.aria_snapshot_json(mode="ai"), "https://dukkan.test/liste")
    assert written(lines) == [
        "[1: Yeni] [2: Sepet]",
        "Sefiller | 120 TL | 3 düğme «Seç»",
        "Suç ve Ceza | 90 TL | 4 düğme «Seç»",
        "Yazar [5: Victor Hugo]'nun kitabı.",
        "### 6 öğe «Nutuk 75 TL»",
    ]
    items = list(items_in(lines))
    assert items[1].url == "https://dukkan.test/sepet?a=1"
    assert [beside(lines, item.ref) for item in items[2:4]] == ["Sefiller | 120 TL", "Suç ve Ceza | 90 TL"]
