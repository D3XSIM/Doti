<div align="center">

<img src="assets/doti.png" width="104" alt="">

# Doti

**Bilgisayarında çalışan, sana ait yapay zekâ ajanı.**

[Web sitesi](https://dotiagent.com/tr.html) · [İndir](https://github.com/D3XSIM/Doti/releases/latest) · [Kullanım](docs/kullanim.md) · [English](README.en.md)

<img src="assets/pencere.png" width="860" alt="Doti penceresi: yapılan işler adım adım, altında cevap">

</div>

Doti, açık kaynak bir modeli (Qwen3.5 9B) kendi içinde çalıştırır ve ona iş yaptırır. LM Studio ya da Ollama gerekmez.

- "Masaüstüne notlar.txt aç, içine alışveriş listesi yaz"
- "Karadut budamasını araştır, kaynaklarıyla birlikte rapor yaz"
- "Hesap makinesini aç, 47 ile 89'u çarp"
- "Her sabah 9'da haberleri özetle"

## Tanıtım videosu

https://github.com/user-attachments/assets/64499a60-8a5c-4907-8e66-a8bc8fcf62ee

<details>
<summary>Dikey sürüm (telefon için)</summary>

https://github.com/user-attachments/assets/9233b490-13db-46bb-a737-238633600dc3

</details>

Video sessiz başlar; sesi oynatıcıdaki hoparlörden aç.

Müzik: "Ethereal Pulse", [Surf House Productions](https://surf-house-productions.bandcamp.com),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), kısaltılıp düzenlendi.

## Kurulum

1. [Son sürümden](https://github.com/D3XSIM/Doti/releases/latest) adı `Doti-Kurulum` ile başlayan dosyayı indir ve
   çalıştır. Yönetici izni istemez.
2. Program imzalı olmadığı için Windows "bilinmeyen yayımcı" uyarısı gösterebilir: "Ek bilgi", sonra "Yine de çalıştır".
   Dosyanın doğru olduğunu sürüm sayfasındaki SHA-256 değeriyle denetleyebilirsin.
3. İlk açılışta bilgisayarına uygun model ve motor iner (3,5-7 GB). Yarıda kalırsa kaldığı yerden sürer.

Doti 3.1.0'dan sonra [kendini günceller](docs/kullanim.md#güncelleme).

**Gerekenler:** 64 bit Windows 10 (1809) ya da 11, 10 GB boş disk. Ekran kartında en az 8 GB bellek varsa Qwen3.5 9B, daha
azı varsa küçük model (Qwen3.5 4B) önerilir; sağ üstteki model düğmesinden değiştirebilirsin. Ekran kartı olmadan da çalışır ama yavaştır.

## Neler yapar

| | |
|---|---|
| **Dosya ve komut** | Dosya oluşturur, düzenler, taşır, siler (Geri Dönüşüm Kutusu'na), PowerShell komutu çalıştırır. Dosya değişikliği tek tıkla geri alınır. |
| **İnternet** | Arar, sayfaları okur, kaynak adresli rapor yazar. Arama için anahtar gerekmez. |
| **Tarayıcı** | Edge'i ayrı bir profille açar; gezer, form doldurur, dosya indirir. |
| **Masaüstü** | Açık programlardaki düğme ve alanları adıyla bulup kullanır. |
| **Hafıza** | Kendin hakkında söylediklerini not eder, sonraki sohbetlerde de bilir. Eski sohbetlerde arar. Notları görür, düzeltir, silersin. |
| **Mikrofon** | Söylediğini yazıya çevirip gönderir. Ses bilgisayarından çıkmaz. |
| **Görevler** | Belirlediğin saatte iş yapar. |
| **MCP** | Başka programların araçlarını bağlar. |

## Denetim sende

Doti bir şeyi değiştirmeden önce sorar. Ne kadar soracağını mod belirler:

| Mod | Okuma ve arama | Dosya yazma, uygulama açma | Komut, silme, tıklama |
|---|---|---|---|
| Plan | serbest | kapalı | kapalı |
| Normal | serbest | sorar | sorar |
| Düzenlemeleri kabul et | serbest | ana klasörlerinde serbest | sorar |
| İzinleri atla | serbest | serbest | serbest |

- **Ctrl+Alt+Esc** çalışan işi keser. Doti fareyi kullanırken sen oynatırsan durur.
- Disk biçimlendirme ve kullanıcı klasörünü silme gibi işlemler her modda engellidir. Bu bir emniyet kemeridir, korumalı alan
  değildir: izin verdiğin komut, senin hesabının yapabildiği her şeyi yapabilir.
- Parola, doğrulama kodu ve kart bilgisini Doti doldurmaz. Tanıdığı bir oyun ya da FACEIT açıkken fare ve klavyeye
  dokunmaz; tanınmayan bir oyun oynarken ona masaüstü işi verme.

## Gizlilik ve bulut modelleri

Yerel modelle yazdıkların ve dosyaların bir yapay zekâ şirketine gitmez. İnternete verdiğin iş gerektirirse ve yeni
sürüm var mı diye GitHub'a bakmak için (kapatılabilir) çıkar. Aranan sözcükler arama servisine, açılan adres ve
onayladığın form o siteye, onayladığın MCP işi o sunucuya gider. Model, okuduğu dosyadaki bir bilgiyi arama sözcüğü
yapabilir ve bu ayrıca sorulmaz; hassas klasörlerin için [`local_only_dirs`](docs/kullanim.md#izinler) ayarını kullan.

İstersen ChatGPT, Gemini, Claude veya Grok'u kendi API anahtarınla kullanabilirsin (Ayarlar). O zaman yazdıkların ve okunan
dosyalar o şirkete gider, pencerede sürekli **BULUT** yazar ve kullanım ayrıca ücretlendirilir. Yerel model hata verirse
Doti kendiliğinden buluta geçmez. Hafızadaki notlar da sohbetle birlikte o
şirkete gider; eski sohbetlerinde aramadan önce ise sorar. Anahtarlar Windows Kimlik Bilgileri Yöneticisi'nde saklanır.

## Bilinmesi gerekenler

- 9 milyar parametreli bir model hata yapar. Uzun ve çok adımlı işlerde sonucu denetle. Ölçülen başarı ve bilinen
  zayıflıklar: [docs/olcumler.md](docs/olcumler.md)
- Bulut bağlantıları sahte sunucularla sınandı, gerçek hesaplarla henüz denenmedi.
- Doti sekiz dil konuşur (Türkçe, İngilizce, Almanca, İspanyolca, Fransızca, Portekizce, Rusça, Çince) ve Windows'un
  dilini izler; Ayarlar > Genel'den değiştirebilirsin. Başarı en çok Türkçe görevlerle ölçüldü;
  öteki yedi dilde yalnızca küçük bir deneme var.

## Geliştirme

[uv](https://docs.astral.sh/uv/) gerekir.

```powershell
uv sync
uv run doti pencere
```

Terminalde sohbet için `uv run doti`. Testler: `uv run ruff check .` ve `uv run pytest -q`. Gerçek modelle ölçüm:
`uv run python evals/calistir.py`. Kurulum dosyası ([Inno Setup 6](https://jrsoftware.org/isinfo.php) gerekir):
`uv run --group paket python paket/yap.py`

v2 ve öncesi NeuroX adıyla yayımlandı: [v2.1.0](https://github.com/D3XSIM/Doti/releases/tag/v2.1.0). Doti onun verisine
dokunmaz, ikisi yan yana durabilir.

## Lisans

[MIT](LICENSE). Pakete giren kütüphanelerin lisansları kurulum klasöründeki `UCUNCU-TARAF-LISANSLARI.txt` dosyasındadır.
