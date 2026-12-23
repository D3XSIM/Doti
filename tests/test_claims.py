import pytest

from neurox.core.claims import claim_questions, claims_work


@pytest.mark.parametrize(
    "answer",
    [
        "Ekledim.", "Dosyayı SİLDİM!", "rapor.txt masaüstüne kaydedildi.", "3 zip dosyası silindi.",
        "Düzelttik.",
        "Klasörün adı Gezi olarak değiştirildi.", "Uygulamayı açtım.", "OBS başarıyla yüklendi, kuruldu.",
        "Planı uyguladım.", "Dosyayı yeniden adlandırdım.", "Hesap makinesi açıldı.", "Hallettim!",
        "Dosya kalıcı olarak silinmiştir.", "Yedeğini aldım.", "Klasöre koydum.",
        "İşlemi başarıyla gerçekleştirdim.", "Silme işlemi gerçekleştirildi.",
        "Geri Dönüşüm Kutusu'na attım.",
        "Raporu PDF'e çevirdim.", "Klasörü zip olarak sıkıştırdım.", "Eski mesajları arşivledim.",
        "Dosya başarıyla silinmiş.", "Fotoğrafları iki klasöre ayırdım.", "Notları yeni dosyaya aktardım.",
        "Klasörü zipledim.", "Masaüstünü toparladım.", "Koddaki hatayı giderdim.", "Belgeyi yazdırdım.",
        "Kurulum bitti.", "İşlem başarılı.", "Sesi kıstım.", "Dosya gizlendi.", "İsteğini yerine getirdim.",
        "PDF'i dört dosyaya böldüm.",
    ],
)  # fmt: skip
def test_answer_that_says_the_work_is_done(answer):
    assert claims_work(answer)


@pytest.mark.parametrize(
    "answer",
    [
        "", "Sileyim mi?", "Şimdi ekleyeceğim.", "Dosyayı silemedim.", "Hiçbir şeyi değiştirmedim.",
        "Notta «sütü ekledim» yazıyor.", 'Komut: `Write-Output "sildim"`', "Yazdıklarını okudum, güzel.",
        "Dil Türkçeye ayarlanmış.", "Sildiğin dosya duruyor.", "Dosyaya göz attım.",
        "Metni İngilizceye çevirdim:", "Konuyu üç bölüme ayırdım.", "Notta 'sütü ekledim' yazıyor.",
        "Metni üç bölüme böldüm:", "Konuyu toparladım: iki sorun var.", "Kurulum bitti mi?",
    ],
)  # fmt: skip
def test_answer_that_claims_no_work(answer):
    assert not claims_work(answer)


def test_questions_keep_braces_and_say_when_nothing_was_done():
    first, second = claim_questions(["Kullanıcı: «{talk} yaz»"], "«{done} yazdım»", [])
    assert "Kullanıcı: «{talk} yaz»" in first and "Ajan: «{done} yazdım»" in first and "- (hiçbiri)" in first
    assert "(başka mesaj yok)" in second and second.count("{talk} yaz") == 1
    assert "Karar: evet" in first and "Karar: evet" in second
