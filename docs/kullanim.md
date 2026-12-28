# Doti kullanımı

Kısa tanıtım ve kurulum: [README](../README.md)

## Pencere

<p align="center"><img src="../assets/pencere.png" alt="Doti penceresi: adımlar ve cevap"></p>

Terminaldeki her şey pencereden de yapılır: sohbet, izin soruları, mod, model ve anahtar seçimi, geri alma, eski
sohbetler, hafıza, görevler, MCP.

- **Yazma kutusundaki noktalar** Doti çalışırken renklenir; düşünürken, araç kullanırken ve yazarken başka türlü
  hareket eder. Kehribar rengi senden cevap beklediğini söyler.
- **Adımlar:** yapılan her iş cevabın üstünde sırayla görünür, sonucu tıklayınca açılır.
- **BULUT yazısı** üstte duruyorsa yazdıkların bir şirketin sunucusuna gidiyordur.
- **Model düğmesi** (sağ üstte modelin adı) kullanabileceğin modelleri açar: bu bilgisayara inmiş olanlar ve API
  anahtarını girdiğin servisler. Birine tıklayınca ona geçer. Yeni model "Model indir" ile iner; bitince listeye gelir ve
  hemen ona geçilir.
- **Mikrofon düğmesi** söylediğini yazıya çevirip gönderir: [Konuşarak yazma](#konuşarak-yazma).
- **Ayarlar** sağ üstteki düğmeyle ayrı bir sayfada açılır: görünüm, güncelleme, model, API anahtarları, hafıza,
  zamanlanmış görevler, MCP sunucuları, izin kuralları. Süren iş arkada devam eder; Esc ya da "Sohbete dön" geri
  götürür.
- **Dil** Windows'unkidir, Doti o dili bilmiyorsa İngilizce konuşur. Ayarlar > Genel'den Türkçe, İngilizce, Almanca,
  İspanyolca, Fransızca, Portekizce (Brezilya), Rusça ve Çince seçilebilir. Model de o dilde cevap verir; başka bir
  dilde yazarsan o dilde karşılık verir.
- **Görünüm** Windows'un açık ya da koyu temasını izler; Ayarlar > Genel'den birini seçebilirsin. Windows'ta
  animasyonları kapattıysan hareketler de durur.
- **Kapatma düğmesi yalnızca gizler.** Doti saatin yanındaki simgesinde çalışmaya devam eder; kapatmak için simgeye
  sağ tıklayıp "Çık"ı seç.
- **Kısayollar:** Ctrl+Alt+N pencereyi öne getirir ya da gizler, Ctrl+Alt+Esc çalışan işi durdurur.
- **Klasör:** pencere Masaüstü'nde başlar, seçtiğin klasörü sonraki açılışta hatırlar.
- **İzin soruları** çıktıktan kısa bir süre sonra basılabilir olur; o sırada başka yere yazarken yanlışlıkla izin
  vermezsin. Enter, sen bir düğmeyi seçmedikçe izin vermez. Uzun bir komutta önce sonuna kadar kaydırman gerekir.
- Microsoft Edge WebView2 gerekir; Windows 11'de hazır gelir.

## Konuşarak yazma

Mikrofon düğmesine bas, konuş, bitince düğmeye yeniden bas. Söylediğin yazıya çevrilir ve gönderilir. Vazgeçmek için
Esc'e bas.

- **Önce okumak istersen** Ayarlar > Genel'den "Konuşma bitince gönder"i kapat; metin kutuya yazılır, sen gönderirsin.
  Yazmakta olduğun mesaj silinmez, söylediğin sonuna eklenir. Doti çalışırken de konuşabilirsin; o zaman metin kutuda
  bekler.
- **İlk basışta** Doti konuşma modelini indirmek için sorar (yaklaşık 850 MB, bir kez). İndirme bitince mikrofon
  kendiliğinden açılmaz.
- **Ses bu bilgisayardan çıkmaz ve diske yazılmaz.** Yazıya çeviren [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
  bu bilgisayarda çalışır ve iş bitince kapanır. Çıkan metin, yazdığın mesaj gibidir: bulut modeli kullanıyorsan ona
  gider.
- **Ne kadar sürer?** Yerel model kuruluysa yazıya çevirme de onun gibi ekran kartını kullanır; söylediğin bir iki
  saniyede yazılır. Ekran kartı yoksa ya da belleği yetmezse işlemci çalışır, o zaman 10-15 saniye beklersin.
- **Mikrofon yalnızca sen basınca dinler.** Pencereyi gizlersen ya da Ctrl+Alt+Esc'e basarsan kayıt silinir. Bir kayıt en
  çok 5 dakika sürer. Süre dolar ya da mikrofon koparsa o ana kadar söylediğin kutuda bekler, kendiliğinden gönderilmez.
- Doti'yi hangi dilde kullanıyorsan o dilde konuşulduğunu varsayar.
- Mikrofon açılmıyorsa Windows Ayarlar > Gizlilik ve güvenlik > Mikrofon'da "Masaüstü uygulamalarının mikrofonunuza
  erişmesine izin verin" açık olmalı.

## Güncelleme

Doti açılışta ve açıkken 6 saatte bir GitHub'a yeni sürüm var mı diye bakar. Varsa kurulum dosyasını arka planda
indirir ve SHA-256 değerini denetler. İndikten sonra:

- üstte çıkan **Güncelle** düğmesi Doti'yi kapatır, yeni sürümü kurar ve yeniden açar; sohbetin ve yarım yazdığın
  mesaj kalır,
- düğmeye basmazsan saatin yanındaki simgeden "Çık" dediğinde kurulur. Windows kapanırken kurulum başlamaz.

GitHub'a yazdıkların ya da dosyaların gitmez; her indirmede olduğu gibi IP adresini ve Doti'nin sürümünü görür. Ayarlar
> Genel'den kapatabilirsin; "Şimdi denetle" kapalıyken de çalışır. Doti terminalde ya da zamanlanmış bir görevde de
açıksa güncelleme kurulmaz; onlar kapanınca Güncelle'ye yeniden bas ya da bırak, sonraki çıkışta kurulur. 3.0.0 kendini
güncelleyemez, yeni sürümü bir kez elle kur; ayarların ve sohbetlerin kalır. Kaynak koddan çalıştırılan Doti `git pull`
ile güncellenir.

## Terminal

Aşağıdaki `doti` komutları için kurulu sürümde önce bunu çalıştır (o terminal penceresi için geçerlidir):

```powershell
Set-Alias doti "$env:LOCALAPPDATA\Programs\Doti\doti.exe"
```

Kaynaktan çalıştırıyorsan `doti` yerine `uv run doti` yaz.

`doti` sohbeti terminalde açar. Çalışırken Ctrl+C işi durdurur, `/geri-al` son dosya değişikliğini geri alır, `/yardım`
öbür komutları gösterir. Komutların İngilizce adları da vardır ve her dilde çalışır: `/undo`, `/help`,
`doti key add openai`. Tek bir istek için: `doti -p "isteğin"`. Bu kullanımda soru sorulamadığı için izin isteyen işler
reddedilir.

Bulut modeli kullanmak için (`openai`, `gemini`, `claude`, `grok`):

```powershell
doti anahtar ekle openai
doti --saglayici openai
```

OpenAI uyumlu başka bir sunucu için: `doti adres http://127.0.0.1:1234/v1 model-adı`

## İnternet

"Karadut budamasını araştır, masaüstüne rapor yaz" dersen Doti arar, uygun sayfaları okur ve kaynak
adresleriyle birlikte rapor yazar. Arama için anahtar gerekmez: sözcükler DuckDuckGo'ya, o cevap vermez ya da
uygun sonuç bulamazsa sırayla Tavily, Bing ve Wikipedia'ya gider. Bu servisler çok sık aramayı geçici olarak
engelleyebilir. Kendi [Tavily](https://tavily.com) anahtarını eklersen önce o kullanılır: `doti anahtar ekle tavily`

- İçeriğini JavaScript ile yükleyen ya da giriş isteyen sayfalar için aşağıdaki tarayıcı kullanılır.
- Yalnızca internetteki sayfalar açılır; modemin gibi yerel ağdaki adresler açılmaz.
- Sayfadaki yazı komut sayılmaz. Sohbete internetten içerik girince, "hep izin ver" dediğin komutlar yeniden
  sorulur.
- Bir dosya ya da komut çıktısı okunduktan, mesajına yazı yapıştırdıktan ya da telefon numarası gibi kişisel bir bilgi
  yazdıktan sonra yalnızca senin yazdığın adresler ve arama sonuçları sorulmadan açılır. Kötü niyetli bir yazı, hangi
  bağlantısının açıldığına bakarak okunan bilgiyi öğrenebildiği için sayfada ya da dosyada yazan bağlantılar her
  mesajında site başına bir kez, modelin kendi yazdığı adresler ise hep sorulur ("İzinleri atla" modu dışında).
- Arama sözcükleri sorulmaz: model okuduğu dosyadaki bir bilgiyi ararsa o bilgi arama servisine gider. İstemediğin
  klasörleri `local_only_dirs` listesine yaz; onlar okunduktan sonra internete giden işler (sayfa açma, arama,
  `git push`, `gh`, bulut araçları, e-posta, ağ paylaşımı gibi bilinen komutlar) her modda sorulur. Modelin yazdığı
  bir betiğin kendi başına internete çıkması görülemez.

## Tarayıcı

"kitapci.com'a gir, Sefiller'in fiyatına bak", "şu formu doldur" ya da "faturayı indir" dersen Doti yüklü Edge'i
(yoksa ya da açılmıyorsa Chrome'u) **ayrı bir profille** açar. Kendi Edge pencerelerine, yer imlerine ve
oturumlarına dokunmaz. Sayfadaki bağlantı, düğme ve alanları numarayla listeler, model numaraya basar.

- **Giriş:** parola, doğrulama kodu ve kart bilgisini Doti yazmaz, okuduğu sayfadan da çıkarır. O pencerede kendin
  giriş yapıp "devam et" yaz; giriş Doti'nin profilinde kalır (`%LOCALAPPDATA%\Doti\v3\tarayici`). Robot
  doğrulamasını da sen yaparsın.
- **İzin:** sayfa ve bağlantı açmak serbesttir. Düğmeye basmak ve form doldurmak site başına sorulur; araya başka bir
  siteden ya da dosyadan içerik girerse yeniden sorulur. Satın alma ve ödeme düğmeleri her modda sorulur.
- **Oturumların:** tarayıcıda okunan sayfa, öteki sitelere karşı özel sayılır. Başka bir siteye giden bağlantı her
  mesajında site başına bir kez sorulur.
- **İndirme:** dosyalar İndirilenler'e, istersen başka klasöre kaydedilir. Var olan dosyanın üstüne yazılmaz, dosya
  internetten geldi diye işaretlenir, `/geri-al` ile silinir. Program olabilecek dosya her seferinde sorulur, sayfanın
  kendiliğinden başlattığı indirme durdurulur.
- **Yerel ağ:** bu pencerenin bütün trafiği Doti'den geçer; modemin ve bilgisayarındaki programlar açılamaz.
- Siteye dosya yüklemeyi Doti yapmaz, dosyayı pencerede sen seçersin.

## Masaüstü

"Hesap makinesini aç, 47 ile 89'u çarp" ya da "Ayarlar'dan ekran çözünürlüğüme bak" dersen Doti açık programları
kullanır. Penceredeki düğmeleri ve alanları Windows'un erişilebilirlik bilgisinden numarayla listeler, model numaraya
basar. Orada görünmeyen yazıyı ekrandan tanır, en son çare olarak ekran görüntüsüne bakar.

- **Durdurma:** Ctrl+Alt+Esc her şeyi keser. Fareyi oynatırsan işlem yarıda kalır. Kısayol kurulamazsa fare ve klavye
  hiç kullanılmaz.
- **Oyun ve FACEIT:** bir oyun ya da hile koruması açıkken masaüstü araçları kapanır; hiçbir mod bunu aşmaz. Tanınmayan
  bir oyun oynuyorsan Doti'ye masaüstü işi verme.
- **Parola ve ödeme:** bu alanları Doti doldurmaz, sana bırakır. Komut pencerelerine, yönetici olarak çalışan
  programlara ve kendi penceresine dokunmaz.
- **Açık belgelerin:** model, içi dolu bir belgene ilk dokunuşunda geri çevrilir; yeni bir metin istediysen boş belge
  açması söylenir. Aynı belgeyi gerçekten kastettiğini yineleyerek gösterirse ve sen izin verirsen değiştirir.
- **İzin:** tıklama ve yazma, program başına sorulur. Para harcatabilecek düğmeler ve geri dönüşümsüz silme her modda,
  dosya silme ve program çalıştırma gibi işler izin verdiğin programda da yeniden sorulur.
- **Gizlilik:** bulut modeli kullanıyorsan okunan pencerenin içeriği o şirkete gider. `local_only_dirs` listen doluysa
  her okumadan önce sorulur.

## Sohbetler ve hafıza

Sohbet her adımdan sonra saklanır; pencere kapansa da kalır. `/devam` ya da `doti --devam` bu klasördeki son sohbeti
sürdürür, `/sohbetler` eskileri listeler, `/sohbetler sil` siler. 90 gün açılmayan sohbet kendiliğinden silinir.
Sürdürülen sohbetin eski modu ve o zamanki "bu oturumda hep" izinleri geri gelmez; o anda açık olan mod geçerlidir.

- **Kendiliğinden hatırlama:** kendin hakkında söylediğin kalıcı bir şeyi ("ben öğretmenim", "bana hep kısa yaz") Doti
  cevabından sonra not eder ve sonraki sohbetlerde de bilir. Her not sohbette görünür, yanındaki "Geri al" ile silinir.
  Yalnızca senin yazdığına bakar: okuduğu dosya ve sayfalar, yapıştırdığın uzun yazılar buna girmez. Parola, kart,
  telefon, sağlık, inanç, siyaset ve para durumu gibi konular not edilmez. "Yalnızca yerel" klasörde ya da onun içeriği
  okunan sohbette, `doti -p` ile ve zamanlanmış görevlerde not alınmaz; plan modunda yazdıklarına ancak o moddan
  çıkınca bakılır. Ayarlar > Hafıza'dan ya da `/hafıza kapat` ile kapatılır.
- **İstediğin not:** "kahveyi şekersiz içerim, aklında tut" ya da "kedimin adını unut" dersen Doti izin sorup yapar. Bilgi
  değişince ("adı artık Duman, notu güncelle") eskisinin yerine yazar; izin kutusunda eski not da görünür. Bir sayfa
  ya da dosya okunduktan sonra bunlar her modda sorulur.
- **Notları düzenleme:** Ayarlar > Hafıza'da hepsi, ne zaman ve kimin eklediğiyle durur; düzeltir, siler, yenisini
  eklersin. Terminalde `/hafıza`, `/hafıza ekle`, `/hafıza düzelt`, `/hafıza sil`. En çok 100 not tutulur.
- **Eski sohbetler:** "geçen gün tatil bütçesi konuşmuştuk, kaç lira çıkmıştı?" diye sorabilirsin; Doti kayıtlı
  sohbetlerde arar. Bulut modelindeyken aramadan önce sorar, çünkü bulunanlar o şirkete gider;
  "yalnızca yerel" içerikli sohbetleri orada hiç göstermez. Bu da Ayarlar > Hafıza'dan kapanır.
- **Proje talimatı:** çalışma klasöründe `DOTI.md` varsa içeriği gösterilir ve bir kez sorulur; onaylarsan model
  o klasörde hep ona uyar. Dosya değişirse yeniden sorulur.
- **Nerede durur:** hepsi `%LOCALAPPDATA%\Doti\v3\doti.db` dosyasında, şifresiz. Bulut modeli kullanırsan hafızan
  ve proje talimatı da o şirkete gider. "Yalnızca yerel" bir klasörün içeriği hafızaya yazılmaz, oradaki `DOTI.md`
  buluta gönderilmez, o içeriği taşıyan sohbet bulut modeliyle sürdürülmez.
- **Alt görev:** uzun araştırmada model işi, yalnızca okuyabilen bir yardımcıya verebilir. Yardımcının okudukları
  sohbeti doldurmaz, yalnızca sonucu gelir. İzinleri sohbetinkiyle aynıdır.

## MCP sunucuları

Doti'ye başka programların araçlarını bağlar:

```powershell
doti mcp ekle github npx -y @ornek/github-mcp
doti mcp ekle uzak https://mcp.example.com/mcp
```

Sonra sohbette adını söyle: "github sunucusunda açık kayıtlarımı listele". Sunucu ancak o zaman başlatılır, Doti
kapanınca kapanır. `doti mcp liste` ve `doti mcp sil AD` ile yönetilir.

- **Anahtar gerekiyorsa** ayar dosyasına yazma: `doti anahtar ekle mcp:github` ile sakla, `ayarlar.json` içinde
  sunucunun `env` ya da `headers` alanına `"GITHUB_TOKEN": "anahtar:github"` yaz. Sunucu, bilgisayarındaki öteki
  ortam değişkenlerini görmez.
- **İzin:** her araç gönderilecek değerlerle birlikte sorulur. Araya başka yerden ya da aynı sunucunun başka bir
  aracından içerik girerse "hep izin ver" dediğin araç da yeniden sorulur. "Yalnızca yerel" bir klasörün yolu her
  modda sorulur, bulut modelinde reddedilir.
- **Sınırı:** sunucu ayrı bir programdır. Doti ona ne gönderildiğini denetler, onun kendi başına ne yaptığını
  denetleyemez. Yalnızca güvendiğin sunucuyu ekle.
- Çok araçlı sunucuda hepsi sığmaz; `tools` alanına kullanacaklarını yaz: `"tools": ["search_issues"]`.

## Zamanlanmış görevler

"Her sabah 9'da haberleri özetle" ya da "20 dakika sonra çayı hatırlat" de. Kurulum her modda sorulur. Saati gelince
Windows Görev Zamanlayıcı Doti'yi penceresiz başlatır, sonuç küçük bir pencerede görünür ve sohbet olarak saklanır.
Bilgisayar o saatte kapalıysa açılınca çalışır.

- Görev yalnızca okuyabilir ve internette arayabilir; onaylarken "dosya yazabilir" yazıyorsa Masaüstü, Belgeler,
  İndirilenler ve çalışma klasörüne de yazar. Bunun dışında izin isteyen iş reddedilir: "her zaman" dediğin izinler
  görevde geçmez, program açılmaz.
- Kurulduğu andaki modeli kullanır. O model bulutsa her çalışma ücretlidir.
- Oyun açıkken çalışmaz. `/görevler` listeler, `/görevler sil NO` iptal eder.

<a id="izinler"></a>

## İzinler

| Mod | Okuma, internette arama, sayfa açma | Dosya yazma, uygulama açma | Komut, silme, tıklama, form |
|---|---|---|---|
| Plan | serbest | kapalı | kapalı |
| Normal | serbest | sorar | sorar |
| Düzenlemeleri kabul et | serbest | Masaüstü, Belgeler, İndirilenler ve çalışma klasöründe serbest | sorar |
| İzinleri atla | serbest | serbest | serbest |

Mod Shift+Tab ya da `/mod` ile değişir. "İzinleri atla" listeden ya da `/mod atla` ile, onayınla açılır; `doti --mod
atla` ile başlatırsan ayrıca sorulmaz. O modda da dört durumda sana sorulur: çok şeyi silebilecek ya da yerinden
oynatabilecek komut (Belgeler'de `del *.docx`, Geri Dönüşüm Kutusu'nu boşaltma, klasörün tamamını taşıma) ile silen ya
da para harcatabilecek düğme, okunan bir metinden kaynaklanabilecek ve isteğinde görünmeyen işte modelin ısrar etmesi,
bunun için denetlenemeyecek kadar uzun komut, "yalnızca yerel" bir klasör okunduktan sonra internete giden iş. Parola
içerebilecek dosyalar öbür modlarda okunurken de sorulur. Disk biçimlendirme ve kullanıcı klasörünü silme gibi işlemler
her modda engellidir. Bu denetim bir emniyet kemeridir, korumalı alan değildir: çalışan bir komut, senin hesabının
yapabildiği her şeyi yapabilir.

Kalıcı kurallar `%LOCALAPPDATA%\Doti\v3\ayarlar.json` dosyasındadır:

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

- Kural türleri: `Oku`, `Yaz`, `Sil`, `Komut`, `Uygulama`, `Ara`, `Kontrol`, `Ekran`, `Mcp`, `Hafıza`. `deny` her modda
  üstündür.
- MCP aracı sunucu adıyla yazılır: `Mcp(github: search_issues(*))`, sunucunun hepsi için `Mcp(github: *)`. `deny`
  içinde `Mcp(github)` ya da `Mcp(delete_repo)` de yeter.
- `Kontrol` fare, klavye ve web sayfasında tıklama, `Ekran` pencereyi okuma içindir: `Kontrol(notepad.exe: *)`,
  `Kontrol(kitapci.com: *)`, `Ekran(*banka*)`. Sayfa açma kuralı `Ara` ile yazılır: `Ara(https://kitapci.com/*)`.
  `deny` ve `ask` içinde `http`, `https` ve `www` ayrımı yoktur; `allow` yazıldığı gibi geçerlidir. Öteki alt alan
  adları ayrıca yazılır.
- Bir klasörde `Oku` yasağı varsa, onu da içeren üst klasörü alt klasörleriyle okuyan ya da kopyalayan komut sorulur.
- `*` klasör sınırını geçmez, `**` alt klasörleri de kapsar.
- `local_only_dirs` içindeki dosyalar bulut modellerine gönderilmez.
- `Masaüstü`, `Belgeler`, `İndirilenler` gibi klasör adları `deny`, `ask` ve `local_only_dirs` içinde Doti'nin bütün
  dillerinde anlaşılır (`Desktop`, `Dokumente`, `Загрузки`). `allow` içinde yalnızca Türkçe ve İngilizce adlar geçerlidir;
  dili değiştirmek hiçbir iznin yerini kaydırmaz.
- Dosyada yazım hatası varsa Doti kuralları yok saymaz, hatayı gösterip açılmaz.

## Kaldırma

Windows Ayarlar > Uygulamalar > Doti > Kaldır. Zamanlanmış görevlerin silinir. Sohbetlerin, ayarların, anahtarların ve
indirilen modellerin silinip silinmeyeceği sorulur. "Hayır" dersen anahtarların Windows Kimlik Bilgileri
Yöneticisi'nde (adında "Doti" geçen kayıtlar), ötekiler `%LOCALAPPDATA%\Doti` klasöründe kalır.
