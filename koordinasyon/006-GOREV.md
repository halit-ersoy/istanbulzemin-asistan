# 006 · Arşiv ilerlemesi, otomatik dosya izleme ve Yakup kurulumu

Halit bu işi önceliklendirdi. 005 ayrı görevdir. Mevcut değişiklikleri koru. Bu görevi üç aşamada gerçekleştir ve her aşamanın sonucunu 006-RAPOR.md içinde göster.

## Bugünkü davranış

- views/web_view.py:466 içindeki POST /api/scan senkron sonuç döndürüyor. views/static/dashboard.js içindeki scan-form tamamlanmayı bekliyor. services/ingestion_service.py:290 önce envanteri topluyor, ardından dosya işlendikçe idx, total, record ile callback çağırıyor. Hatalı dosya da bu sayaca dahil. Bu sayı başarılı vektör yazımı sayısı değildir.
- viewmodels/jobs_viewmodel.py:48 ve /api/jobs/overview derin analiz kuyruğunun tamamlanma oranını gösteriyor. scripts/reindex_vectors.py:170 ayrı yeniden indeksleme komutunda seviye bazlı ilerleme alıyor. Model indirmesinin de ayrı göstergesi var.
- Artımlı senkronizasyon services/incremental_sync_service.py içinde mevcut. /api/network/sync çağrısıyla çalışıyor. viewmodels/auth_viewmodel.py paylaşım tanımlarını süreç belleğinde tutuyor. Web başlatma yolunda izinli klasörlere bağlanan sürekli bir dosya izleyicisi bulunamadı.
- models/settings_model.py profil, model deposu ve izinli kökleri çözüyor. Bu yolları yeni bir bağımsız ayar sistemiyle çoğaltma.

## A. Önce gerçek ilerlemeyi görünür yap

1. Çalışma araçlarında “Arşiv işlemleri” görünümü oluştur. Kaynak başına son başarılı tarama, bağlantı durumu, bekleyen dosya, işlemdeki dosya ve aşama, başarılı, değişmemiş, atlanmış, hatalı ve tekrar denenecek sayıları göster. Sohbet formuna ayar ekleme.
2. İlk tarama, tek dosya güncellemesi, yeniden vektörleme ve derin analizi ayrı etiketle. Keşif sürerken bulunan sayıyı göster. Payda bilinmiyorsa hareketli gösterge kullan. Envanter sabitlenince dosya bazlı ilerleme = sonuca bağlanan dosya / bu çalışmanın dosya sayısı. “10/10 işlendi · 8 hazır · 2 hatalı” örneğinde tamamlanma %100 olabilir; başarı %100 gösterilemez. Sıfır dosya, bekleyen yeniden deneme ve sonradan eklenen dosya durumlarını tanımla.
3. Parça sayısı bilindiğinde ayrı “vektör yazımı X/Y parça” sayacı göster. Katalog/FTS durumu, seçili embedding profilinin Qdrant tarafından kabul edilmiş güncel sürümü ve varsa isteğe bağlı derin anlamlandırma ayrı görülsün. Qdrant kapalı, yanlış model veya kısmi yazım varsa “vektörler hazır” verme. Geçmiş belgeler için kanıt yoksa “henüz ölçülmedi” göster. ETA ancak ölçülen hız varsa tahmin olarak görünsün.
4. Mevcut senkron API ve CLI sözleşmesini koruyarak tarayıcıya arka plan başlatma ve durum okuma ekle. Kalıcı çalışma kimliği, ilerleme özeti ve dosya bazlı hata kaydı kullan. Mevcut görev kaydı/katalog altyapısını değerlendir. Arayüz kapatılınca işlem sürsün. Yenileme sadece mevcut işi açsın. Sunucu kapanırsa yarım işi ve son doğrulanmış aşamayı uzlaştır. Yeni ekran adına tüm kataloğu birkaç saniyede bir çekme.

## B. Otomatik, güvenilir belge alımı

1. Uygulama çalışırken izinli yerel köklerde oluşturma, değiştirme ve yeniden adlandırmayı izle. Değişiklikleri hızlıca kuyruğa al. UNC için desteklenen olay bildirimini kullanabiliyorsan kullan; başlangıçta, ağ geri gelince ve periyodik olarak kaçırılan değişiklikleri artımlı taramayla uzlaştır. Hedefleri rapora yaz. Küçük yerel dosya için kopyalama tamamlandıktan sonra 10 saniye içinde kuyruğa alma hedefini test et. Bu süre tam OCR veya vektörlemenin bitiş sözü değildir. Salt periyodik UNC denetiminde gerçek azami algılama aralığını göster.
2. Kaynakları kalıcı kimlik ve salt okunur erişimle kaydet. İş kuyruğunu SQLite'ta sakla. Olay alıcısı yalnız işaretlesin; ağır çıkarım ayrı işçide olsun. 16 GB pilotta tek ağır işçiyle başla. Aynı dosya olaylarını birleştir; geçici Office/kopyalama dosyalarını atla, boyut ve değişiklik zamanının kararlı olmasını bekle. Paylaşım kilidi veya geçici model arızasında gecikmeli tekrar dene. Kaynakların içine giren çıktı, çalışma, model ve indeks yollarını yapılandırmada engelle.
3. Manuel tarama, izleyici, başlangıç uzlaştırması ve tekrar deneme aynı sürümü eşzamanlı yazmasın. Aktif profil ve içerik özetiyle sürümü kontrol et; aynı içerik farklı kaynaklarda yer alıyorsa kaynak bağı korunsun. Dosya işlenirken değişirse eski iş yeni sürümü “hazır” işaretleyemesin. Hazır sürümü yenisi doğrulanana kadar koru. Aktif profil değişirken doğru katalog ve koleksiyonu kullan.
4. ingest_file ve mevcut Qdrant senkronizasyonunu kullan. Yeni dosya metin → parça → embedding → indeks → kaynaklı arama zincirinden geçsin. Derin analiz yapılandırılmışsa ilgili kuyruğa eklensin. Sağlıklı, değişmeyen belgeleri periyodik uzlaştırmada sürekli yeniden vektörleme. Çevrimdışı paylaşımı boş kök sayma. Silme/taşıma için başarılı tarama ve kaynak sürümü kontrollerini koru.
5. Dosya bazında “Neden bekliyor?” ve “Tekrar dene” sun. Uygulama başlatma/kapanma, aynı uygulamanın iki kez açılması ve worker ölümü için tek iş sahibi ve yeniden başlatmada kurtarma sağla.

## C. Kurulabilir teslim

006-YAKUP-KURULUM.md başlangıç rehberidir. Uyguladığın gerçek komut ve ekran adlarıyla güncelle. Temiz Windows kurulumu için taşınabilir proje paketini veya kopyalanacak dosya listesini, kilitli bağımlılıkları, Ollama çalıştırıcısını ve modellerini, OCR seçeneğini, üretim profili ve kaynak tanımlarını doğrula. İstenirse oturum açılmadan çalışacak tek örnek Windows görevi için başlatma, durum, durdurma ve geri alma adımlarını ver. Hizmet hesabının UNC ve model deposu erişimini test et. 400 GB arşivi bu geliştirme görevi sırasında tarama.

## Kabul ve rapor

| Deney | Beklenen kanıt |
|---|---|
| İzole 10 belgeli ilk tarama, bir bozuk ve bir desteklenmeyen dosya | API ve arayüz sayaçları mutabık; terminal durumlar ve vektör başarısı ayrı. |
| Yeni bir metin/PDF kaydet, manuel Tara düğmesine basma | Olay saati, kuyruk saati, gerçek embedding modeli/boyutu, güncel Qdrant kaydı ve kaynaklı sorgu sonucu. |
| Büyük dosyayı yavaş kopyala; geçici adla kaydet, sonra yeniden adlandır | Geçici içerik sorguya girmiyor; tek kararlı sürüm hazır oluyor. |
| Aynı dosyayı güncelle, manuel tarama başlat, olayları yinele | Tek güncel sürüm; eski sürüm aktif aramada yok, geçmiş kaynağı izlenebilir. |
| Arayüzü yenile/kapat, işlem ortasında uygulamayı durdurup başlat | İş kimliği ve sayaçlar tutarlı; kayıp veya çift teslim yok. |
| İki UNC kaynağından birini kapat, çevrimdışıyken dosya ekle ve tekrar bağla | Eski kayıtlar korunuyor; dönen kaynak yakalanıyor; diğer kaynağın işleri sürüyor. |
| Qdrant/Ollama erişilemiyor veya disk dolu | Hata aşaması görünür, son sağlıklı sürüm korunur, toparlanınca iş tamamlanır. |
| Yakup kurulumu | Geçici hedefte temiz kurulum denemesi, kullanılan Python/bağımlılıklar, örnek profil, ekran görüntüsü ve ölçülen en yüksek RAM/disk. Gerçek Yakup veya SMB testi yapılamadıysa açıkça belirt. |

Rapor dosyası koordinasyon/006-RAPOR.md. Değişen dosyaları, çalıştırılan komutları, regresyon sonuçlarını ve canlı/sentetik deney ayrımını yaz. Son mesajın Halit'in Codex'e ileteceği inceleme talebi olsun.
