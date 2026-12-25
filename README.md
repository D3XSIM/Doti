<p align="center"><img src="assets/neurox.png" width="96" alt=""></p>
<h1 align="center">NeuroX</h1>

Bilgisayarında çalışan yapay zekâ ajanı. Açık kaynak bir modeli (varsayılan: Qwen3.5 9B) kendi içinde
çalıştırır ve ona dosya, komut, internet, tarayıcı ve masaüstü araçları verir. İstersen ChatGPT, Gemini, Claude veya Grok'u
kendi API anahtarınla kullanabilirsin.

> **v3 geliştiriliyor.** Kullanıma hazır sürüm: [v2.1.0](https://github.com/D3XSIM/NEUROX/releases/tag/v2.1.0).

## Kullanım

```powershell
uv sync
uv run neurox
```

İlk açılışta ekran kartına uygun motoru ve modeli indirmek için sorar (yaklaşık 7 GB). Sonra yaz:
"masaüstüne notlar.txt aç, içine alışveriş listesi yaz". Çalışırken Ctrl+C işi durdurur, `/geri-al` son dosya
değişikliğini geri alır, `/yardım` öbür komutları gösterir. Tek bir istek için: `uv run neurox -p "isteğin"`.
Bu kullanımda soru sorulamadığı için izin isteyen işler reddedilir.

Bulut modeli kullanmak için (`openai`, `gemini`, `claude`, `grok`):

```powershell
uv run neurox anahtar ekle openai
uv run neurox --saglayici openai
```

Anahtar Windows Kimlik Bilgileri Yöneticisi'nde saklanır. Bulut modelinde yazdıkların ve okunan dosyalar o
şirkete gider, kullanım ayrıca ücretlendirilir. Yerel model hata verirse kendiliğinden buluta geçilmez.
OpenAI uyumlu başka bir sunucu için: `uv run neurox adres http://127.0.0.1:1234/v1 model-adı`

## İnternet

"Karadut budamasını araştır, masaüstüne rapor yaz" dersen NeuroX arar, uygun sayfaları okur ve kaynak
adresleriyle birlikte rapor yazar. Arama için anahtar gerekmez: sözcükler Bing'e, o cevap vermez ya da uygun
sonuç bulamazsa sırayla Tavily ve Wikipedia'ya gider. Bu servisler çok sık aramayı geçici olarak engelleyebilir. Kendi
[Tavily](https://tavily.com) anahtarını eklersen önce o kullanılır: `uv run neurox anahtar ekle tavily`

- İçeriğini JavaScript ile yükleyen ya da giriş isteyen sayfalar için aşağıdaki tarayıcı kullanılır.
- Yalnızca internetteki sayfalar açılır; modemin gibi yerel ağdaki adresler açılmaz.
- Sayfadaki yazı komut sayılmaz. Sohbete internetten içerik girince, "hep izin ver" dediğin komutlar yeniden
  sorulur.
- Bir dosya ya da komut çıktısı okunduktan, mesajına yazı yapıştırdıktan ya da telefon numarası gibi kişisel bir bilgi
  yazdıktan sonra yalnızca senin yazdığın adresler ve arama sonuçları sorulmadan açılır. Kötü niyetli bir yazı, hangi
  bağlantısının açıldığına bakarak okunan bilgiyi öğrenebildiği için sayfada ya da dosyada yazan bağlantılar her
  mesajında site başına bir kez, modelin kendi yazdığı adresler ise hep sorulur ("İzinleri atla" modu dışında).
- Arama sözcükleri sorulmaz: model okuduğu dosyadaki bir bilgiyi ararsa o bilgi arama servisine gider. İstemediğin
  klasörleri `local_only_dirs` listesine yaz; onlar okunduktan sonra internete giden her iş, her modda sorulur.

## Tarayıcı

"kitapci.com'a gir, Sefiller'in fiyatına bak", "şu formu doldur" ya da "faturayı indir" dersen NeuroX yüklü Edge'i
(yoksa Chrome'u) **ayrı bir profille** açar. Kendi Edge pencerelerine, yer imlerine ve oturumlarına dokunmaz. Sayfadaki
bağlantı, düğme ve alanları numarayla listeler, model numaraya basar.

- **Giriş:** parola, doğrulama kodu ve kart bilgisini NeuroX yazmaz, okuduğu sayfadan da çıkarır. O pencerede kendin
  giriş yapıp "devam et" yaz; giriş NeuroX'in profilinde kalır (`%LOCALAPPDATA%\NeuroX\v3\tarayici`). Robot
  doğrulamasını da sen yaparsın.
- **İzin:** sayfa ve bağlantı açmak serbesttir. Düğmeye basmak ve form doldurmak site başına sorulur; araya başka bir
  siteden ya da dosyadan içerik girerse yeniden sorulur. Satın alma ve ödeme düğmeleri her modda sorulur.
- **Oturumların:** tarayıcıda okunan sayfa, öteki sitelere karşı özel sayılır. Başka bir siteye giden bağlantı her
  mesajında site başına bir kez sorulur.
- **İndirme:** dosyalar İndirilenler'e, istersen başka klasöre kaydedilir. Var olan dosyanın üstüne yazılmaz, dosya
  internetten geldi diye işaretlenir, `/geri-al` ile silinir. Program olabilecek dosya her seferinde sorulur, sayfanın
  kendiliğinden başlattığı indirme durdurulur.
- **Yerel ağ:** bu pencerenin bütün trafiği NeuroX'ten geçer; modemin ve bilgisayarındaki programlar açılamaz.
- Siteye dosya yüklemeyi NeuroX yapmaz, dosyayı pencerede sen seçersin.

## Masaüstü

"Hesap makinesini aç, 47 ile 89'u çarp" ya da "Ayarlar'dan ekran çözünürlüğüme bak" dersen NeuroX açık programları
kullanır. Penceredeki düğmeleri ve alanları Windows'un erişilebilirlik bilgisinden numarayla listeler, model numaraya
basar. Orada görünmeyen yazıyı ekrandan tanır, en son çare olarak ekran görüntüsüne bakar.

- **Durdurma:** Ctrl+Alt+Esc her şeyi keser. Fareyi oynatırsan işlem yarıda kalır. Kısayol kurulamazsa fare ve klavye
  hiç kullanılmaz.
- **Oyun ve FACEIT:** bir oyun ya da hile koruması açıkken masaüstü araçları kapanır; hiçbir mod bunu aşmaz. Tanınmayan
  bir oyun oynuyorsan NeuroX'e masaüstü işi verme.
- **Parola ve ödeme:** bu alanları NeuroX doldurmaz, sana bırakır. Komut pencerelerine, yönetici olarak çalışan
  programlara ve kendi penceresine dokunmaz.
- **Açık belgelerin:** model, içi dolu bir belgene ilk dokunuşunda geri çevrilir; yeni bir metin istediysen boş belge
  açması söylenir. Aynı belgeyi gerçekten kastettiğini yineleyerek gösterirse ve sen izin verirsen değiştirir.
- **İzin:** tıklama ve yazma, program başına sorulur. Para harcatabilecek düğmeler ve geri dönüşümsüz silme her modda,
  dosya silme ve program çalıştırma gibi işler izin verdiğin programda da yeniden sorulur.
- **Gizlilik:** bulut modeli kullanıyorsan okunan pencerenin içeriği o şirkete gider. `local_only_dirs` listen doluysa
  her okumadan önce sorulur.

## İzinler

| Mod | Okuma, internette arama, sayfa açma | Dosya yazma, uygulama açma | Komut, silme, tıklama, form |
|---|---|---|---|
| Plan | serbest | kapalı | kapalı |
| Normal | serbest | sorar | sorar |
| Düzenlemeleri kabul et | serbest | Masaüstü, Belgeler, İndirilenler ve çalışma klasöründe serbest | sorar |
| İzinleri atla | serbest | serbest | serbest |

Mod Shift+Tab ya da `/mod` ile değişir. "İzinleri atla" yalnızca `/mod atla` ile ve onayınla açılır. O modda da dört
durumda sana sorulur: çok şey silebilecek komut ile silen ya da para harcatabilecek düğme, okunan bir metinden kaynaklanabilecek
ve isteğinde görünmeyen işte modelin ısrar etmesi, bunun için denetlenemeyecek kadar uzun komut, "yalnızca yerel" bir
klasör okunduktan sonra internete giden iş. Parola içerebilecek dosyalar öbür modlarda okunurken de sorulur. Disk
biçimlendirme ve kullanıcı klasörünü silme gibi işlemler her modda engellidir. Bu denetim bir emniyet kemeridir,
korumalı alan değildir: çalışan bir komut, senin hesabının yapabildiği her şeyi yapabilir.

Kalıcı kurallar `%LOCALAPPDATA%\NeuroX\v3\ayarlar.json` dosyasındadır:

```json
{
  "local_only_dirs": ["Belgeler/Özel"],
  "permissions": {
    "allow": ["Komut(git status)", "Komut[~/proje](npm test)", "Yaz(Masaüstü/**)"],
    "ask": ["Yaz(**/*.xlsx)"],
    "deny": ["Oku(Belgeler/Maaş)"]
  }
}
```

- Kural türleri: `Oku`, `Yaz`, `Sil`, `Komut`, `Uygulama`, `Ara`, `Kontrol`, `Ekran`. `deny` her modda üstündür.
- `Kontrol` fare, klavye ve web sayfasında tıklama, `Ekran` pencereyi okuma içindir: `Kontrol(notepad.exe: *)`,
  `Kontrol(kitapci.com: *)`, `Ekran(*banka*)`. Sayfa açma kuralı `Ara` ile yazılır: `Ara(https://kitapci.com/*)`.
- `*` klasör sınırını geçmez, `**` alt klasörleri de kapsar.
- `local_only_dirs` içindeki dosyalar bulut modellerine gönderilmez.
- Dosyada yazım hatası varsa NeuroX kuralları yok saymaz, hatayı gösterip açılmaz.

## Geliştirme

Windows 10/11 ve [uv](https://docs.astral.sh/uv/) gerekir.

Testler: `uv run ruff check .` ve `uv run pytest -q`

Gerçek modelle ölçüm: `uv run python evals/calistir.py`. Sonuçlar ve bilinen zayıflıklar:
[docs/olcumler.md](docs/olcumler.md)

## Lisans

[MIT](LICENSE)
