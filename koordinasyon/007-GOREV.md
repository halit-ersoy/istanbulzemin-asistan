# 007 · Yakup bilgisayarında işaretli GitHub sürümüne otomatik geçiş

## Beklenen kullanıcı deneyimi

Halit normal commit ve push yapmaya devam eder. Yakup, kurulumda belirlenen tek yayın dalını örneğin beş dakikada bir kontrol eder. O dalın ana geçmişinde başlığı ayrı sözcük olarak küçük harfli `-live-` içeren en yeni commit dağıtım adayıdır. Örnek başlık: `-live- Arşiv ilerleme ekranı`. Bu sürüm o commit'e kadar birikmiş değişiklikleri içerir. Ardından push edilen işaretsiz commit'ler bir sonraki işarete kadar bekler.

## Uygulama

1. Ön kurulum ve Windows zamanlanmış görevi için rehber ve tekrar çalıştırılabilir kurma/kaldırma komutları yaz. Depo ve yayın dalını açıkça yapılandır. İncelenen yerel dal `fix/iyilestirme-plani`, remote adı `origin`. Hedef dalı bunlardan tahmin etme. İlk bağlamada kurulu SHA'yı başlangıç noktası olarak doğrula; boş makinede ilk sürümü açıkça seçtir. Güncelleyici Yakup'tan GitHub'a çıkış yapsın. Özel depoda tek depoya salt okunur kimlik kullan; anahtar ve makine ayarlarını deponun dışında tut. Dağıtımı kimin tetikleyebileceği yayın dalına yazma/birleştirme yetkisiyle belirlenir.
2. Git fetch sonrası son başarılı SHA ile yayın dalının yeni ucu arasındaki first-parent geçmişini kontrol et. Çoklu push ve çevrimdışı aralığında en son işaretli SHA'yı seç. Merge veya squash kullanılıyorsa işaretin yayın dalına giren commit başlığında olması gerektiğini belgele. Aynı SHA tekrar uygulanmasın. Dal geçmişi yeniden yazılmışsa otomatik geçişi durdur ve nedeni kaydet. Commit başlığını komut olarak çalıştırma.
3. Adayı SHA'ya özel klasörde ve kendi Python ortamında hazırla. Kilitli bağımlılıklar, gerekli sürüm dosyaları ve izole başlangıç duman testi geçmeden çalışan hizmeti durdurma. Mevcut Baslat.bat etkileşimlidir; otomasyonda main.py --no-browser için başlatıcıyı ve yalnız kendi uygulama sürecini yöneten durdurma yolunu kullan. Üretim dizininde git pull veya dosya üzerine yazma yapma.
4. 006 ile birlikte çalışan indeks işçisine bakım isteği ver. Yeni ağır işleri beklet, aktif dosyanın doğrulanmış aşamasını bitirip kuyruğu kalıcılaştır. Bakım durumuna geçilemiyorsa güncellemeyi ertele. Yeni sürüm sağlıklı başlayınca aynı kuyruğu devam ettir. Görev kilidi ve kalıcı durum kaydıyla çakışan iki denetimi ve yeniden başlatmayı yönet.
5. SQLite, Qdrant, paylaşımlar, modeller, OCR önbelleği, iş kuyruğu, dışa aktarılan belgeler ve günlükleri sürüm klasörlerinden bağımsız konumlandır. models/settings_model.py göreli profil yollarını proje köküne çözüyor; dağıtım öncesi gerçek mutlak yolları doğrula. Aynı canlı kataloğa iki sürümü birden bağlama. Güncelleme sırf kod değişti diye yeniden vektörleme başlatmamalı.
6. Yeni sürecin beklenen SHA, profil ve kuyrukla hazır olduğunu doğrula; yalnız portun açık olması yeterli değildir. Başarısızsa önceki sağlıklı sürümü tekrar başlat; geri uyumsuz veri şeması veya embedding profili değişiminde doğrulanmış bir veri geçişi/geri dönüş planı yoksa otomatik dağıtımı önceden beklet. Günlükte kurulu SHA, bekleyen SHA, son kontrol, hata ve geri dönüş sonucu görülsün. Aynı arızalı sürümü her beş dakikada bir yeniden devreye alma.

## Kabul ve teslim

Geçici bir Git deposu ve geçici uygulama/veri dizinleriyle normal push, işaretli commit'in arkasından işaretsiz commit, tek seferde iki işaret, başka dalda işaret, çevrimdışı kalıp geri gelme, aynı SHA'yı ikinci kez görme, aktif indeksleme, başarısız hazırlık ve başarısız açılış senaryolarını test et. Başarı ve geri dönüş durumlarında etkin SHA'yı, mevcut belgeyi ve kuyruk durumunu kontrol et. Canlı repo veya Yakup üzerinde yayın tetikleme. Gerçek kurulum ve ilk yayın Halit'in seçtiği depo/dal ve sürümle ayrı yapılacak.

006-YAKUP-KURULUM.md rehberine ilk kurulum, güncelleme denetimi ve otomasyonu kapatma bölümünü ekle. Test sonuçlarını ve gerçek makinede doğrulanmayı bekleyen maddeleri 007-RAPOR.md dosyasına yaz. Son yanıtında Halit'in Codex'e göndereceği inceleme mesajını ver.
