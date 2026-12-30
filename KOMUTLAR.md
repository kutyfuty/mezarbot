# MezarBot v2 Komutları (Türkçe Profil)

MezarBot v2 yalnızca Türkçe (`MEZARBOT_PROFIL=mezarbot`) olarak çalışır; müzik komutlarının çoğu hem `/` (slash) hem `!` (önek, İngilizce takma adlar dahil) ile kullanılabilir. Tüm liste doğrudan `cogs/` komut ağacından üretilmiştir.

## Müzik (`cogs/muzik/`)

- **Ses Motoru:** Lavalink v4.3.0 (48 kHz Opus Quality 10, `100%` Zero-Transcode Opus Passthrough) + %100 çerezsiz yerel vekil & 3.2 GiB LRU Opus kasası.
- **Desteklenen Kaynaklar:** YouTube, YT Music, Spotify, Deezer, SoundCloud, Bandcamp, Twitch, Vimeo, TikTok, Instagram Reels, X/Twitter, Reddit, doğrudan MP3/MP4/HLS ve 320 kbps 7/24 canlı radyo.

| Slash Komut | Prefix Alias | Açıklama |
|---|---|---|
| `/cal <sarki>` | `!cal`, `!oynat`, `!play`, `!p` | Şarkı adı, playlist veya herhangi bir video/ses bağlantısı çalar (canlı otomatik tamamlama). |
| `/radyo <tur>` | `!radyo`, `!radio`, `!fm` | Sıfır-YouTube 7/24 canlı radyo (320k öncelikli): `lofi`, `synthwave`, `hiphop`, `pop`, `rock`, `jazz`. |
| `/724 [radyo]` | `!724`, `!247`, `!surekli` | Botun ses kanalında 7/24 kalmasını (ve isterse canlı radyo çalmasını) açar/kapatır. |
| `/muzik-ozet [donem] [uye]` | `!wrapped`, `!muzikozet`, `!topmuzik`, `!muzikstat` | Sunucu veya kişisel Music Wrapped kartı (`7g` / `30g` / `tum`, en çok çalınan şarkı/sanatçı/DJ). |
| `/sozler [sarki]` | `!sozler`, `!lyrics`, `!soz` | LRCLIB üzerinden çalan veya aranan şarkının sözlerini sohbeti kirletmeden (gizli) gösterir. |
| `/istek-kanal [kanal]` | — | Komut yazmadan doğrudan şarkı adı/link atılan özel istek kanalını ayarlar veya kapatır. |
| `/filtre <efekt>` | `!filtre`, `!filter`, `!efekt`, `!dsp`, `!fx`, `!bass` | Gerçek zamanlı DSP filtresi: `kapali`, `bass`, `nightcore`, `slowed`, `8d`, `vokal`. |
| `/sar <zaman>` | `!sar`, `!seek` | Şarkıda ileri/geri sarar (`1:30`, `90`, `+15`, `-10s`, `+2dk`). |
| `/simdi` | `!simdi`, `!np`, `!now`, `!nowplaying` | Şimdi Çalıyor kartını (`♥ Favori`, `Şarkı Sözleri`, `DSP Select`) sohbetin en altına taşır. |
| `/sira` | `!sira`, `!queue`, `!q` | Sayfalı (10+ parçada ◀/▶) çalma sırasını gösterir. |
| `/atla` | `!atla`, `!skip`, `!s`, `!gec` | Akıllı atlama: DJ/isteyen/1–3 kişilik oda anında; 4+ kişilik odada %50 oylamalı atlama. |
| `/duraklat` | `!duraklat`, `!pause` | Çalan parçayı duraklatır. |
| `/devam` | `!devam`, `!resume`, `!unpause` | Duraklatılan parçayı sürdürür. |
| `/durdur` | `!durdur`, `!stop` | Müziği, otomatik çalmayı, filtreyi ve sırayı sıfırlayıp durdurur. |
| `/cik` | `!cik`, `!leave`, `!dc`, `!ayril` | Botu ses kanalından çıkarır ve oturumu tamamen temizler. |
| `/kaldir <sira_no>` | `!kaldir`, `!rm`, `!remove` | Sıradaki belirtilen numaradaki parçayı siler. |
| `/basa-al <sira_no>` | `!basaal`, `!jump`, `!basa-al`, `!skipto` | Sıradaki parçaya hemen atlar. |
| `/sira-temizle` | `!siratemizle`, `!clearq`, `!clearqueue`, `!qclear` | Çalan parçayı durdurmadan sıradaki parçaları temizler. |
| `/karistir` | — | Sıradaki parçaları karıştırır. |
| `/tekrarla <mod>` | — | Tekrar modu: `Kapalı` / `Parça` / `Sıra`. |
| `/ses <seviye>` | `!ses`, `!vol`, `!volume` | Ses seviyesini `1–100` arasında ayarlar (`100` = Zero-Transcode Opus Passthrough). |
| `/otomatik` | `!otomatik`, `!autoplay`, `!auto`, `!oto` | Benzer şarkılarla otomatik çalmayı açar/kapatır. |
| `/dj-rol [rol]` | — | İsteğe bağlı DJ rolü ayarlar veya kısıtlamayı kaldırır. |
| — | `!favori`, `!fav`, `!begen` | Çalan parçayı tek tıkla kişisel `Favoriler` listesine kaydeder (kartta `♥ Favori` butonu da var). |
| `/calmalistesi kaydet <ad>` | — | Çalan parçayı ve sırayı kişisel çalma listesi olarak kaydeder. |
| `/calmalistesi oynat <ad>` | — | Kayıtlı kişisel çalma listesini sıraya ekler. |
| `/calmalistesi listele` | — | Kayıtlı kişisel çalma listelerini gösterir. |
| `/calmalistesi sil <ad>` | — | Kayıtlı kişisel çalma listesini siler. |

## Moderasyon ve Koruma (`cogs/yonetim.py` & `cogs/kayit.py`)

| Komut | Açıklama |
|---|---|
| `/uyar <uye> <sebep>` | Üyeye kayıtlı uyarı verir ve ceza merdivenini değerlendirir. |
| `/uyarilar <uye>` | Üyenin kayıtlı uyarı geçmişini listeler. |
| `/sustur <uye> <sure> [sebep]` | Üyeyi belirtilen süreyle susturur (28 güne kadar). |
| `/susturma-kaldir <uye>` | Üyenin susturmasını kaldırır. |
| `/at <uye> [sebep]` | Üyeyi sunucudan atar. |
| `/yasakla <uye> [sebep]` | Üyeyi sunucudan yasaklar. |
| `/yasak-kaldir <kullanici_id>` | Yasağı kaldırır. |
| `/temizle <adet>` | Kanaldan toplu mesaj siler. |
| `/kilitle [kanal] [sebep]` | Metin kanalını yazışmaya kapatır. |
| `/kilit-ac [kanal] [sebep]` | Kilitli metin kanalını tekrar açar. |
| `/mod-ayar` | Tek mesajlı moderasyon, ceza merdiveni ve AutoMod sihirbazı. |
| `/kayit` | Kapsamlı denetim kaydı (audit log) kanal ve olay ayarları. |
| Sağ-tık: `Uyar`, `10 dk Sustur` | Kullanıcı üzerinde hızlı bağlam menüsü işlemleri. |

## Sunucu, Özel Oda, Destek ve Etkileşim

| Komut | Açıklama |
|---|---|
| `/ozel-oda` | Geçici özel ses odası (hub + buton kontrol paneli) kurulum ve yönetimi. |
| `/destek kurulum` / `/destek panel` | Destek talebi (ticket) sistemi kurulumu ve panel yayını. |
| `/karsilama` | Karşılama/ayrılma kanalı ve mesajı canlı önizleme paneli. |
| `/otorol` | Otomatik giriş rolü ve kalıcı roller (sticky roles) ayarları. |
| `/rol-panel` | Butonlu veya açılır menülü rol seçim paneli oluşturur. |
| `/sabitle kur` / `/sabitle kaldir` | Kanalın en altında kalan yapışkan bilgi kartını yönetir. |
| `/cekilis baslat` / `/cekilis yeniden-cek` | Süreli çekiliş başlatır veya yeniden çeker. |
| `/hatirlat <sure> <mesaj>` | Kişisel hatırlatıcı kurar. |
| `/anket <soru> <secenekler>` | `|` ile ayrılmış 2–5 seçenekli buton anketi açar. |
| `/oneri <icerik>` | Oylamalı topluluk önerisi gönderir. |
| `/bilgi sunucu` / `uye` / `bot` / `avatar` | Sunucu, üye, bot (canlı Opus Kasası ve Lavalink telemetrisi) ve avatar bilgisi. |
| `/profil [uye]` | Reklamsız aktivite seviyesi, XP ve ses istatistikleri. |
| `/siralama` | Sunucu aktivite XP sıralaması. |
| `/seviye-rol ayarla` / `sil` / `liste` | Seviyeye bağlı otomatik rol ödülleri. |
| `/takip ekle` / `sil` / `liste` | YouTube, Twitch ve Kick yayın/video bildirim takibi. |
| `/eslestir`, `/oyuncu`, `/masa` | Mezar Café (Mezarpoly) hesap eşleme ve masa/oyuncu komutları. |
| `/sohbet-sifirla` | Yapay zeka sohbet bağlamını sıfırlar. |
| `/yardim` | Kategorili interaktif yardım kartı. |
