# Üç bilgisayarlı arşiv için yerleşim planı

Mimari öneri. Örnek kapasite 400 + 20 + 20 = 440 GB. Üç bilgisayarın aynı güvenilir yerel ağdan erişilebilir olduğu varsayılmıştır.

| Yer | Sorumluluk |
|---|---|
| Ana bilgisayarın mevcut veri diski | 400 GB özgün belge yerinde okunur. |
| Ana bilgisayarın yeni 1,5 TB diski | Program, modeller, SQLite kataloğu, Qdrant, OCR önbelleği, geçici çalışma ve teslim dosyaları. Bu klasörler arşiv tarama kökleri dışında tutulur. |
| İkinci ve üçüncü bilgisayar | Her birinde seçili 20 GB klasör için salt okunur Windows paylaşımı. Belge normal çalışma yerinde düzenlenmeye devam eder. |

## İşletim

- Ana bilgisayar üç kaynağı ayrı kimliklerle tarar. Yerel çıkarım ve vektörleme tek merkezde yapılır. Sorguda kaynak bilgisayar, dosya yolu, sürüm ve sayfa/hücre gösterilir. Aynı dosya adı kaynakları birleştirmek için yeterli değildir.
- Paylaşımları sabit bilgisayar adıyla UNC yolundan aç. Örneğin `\\OFIS-02\Arsiv`. Ana bilgisayarda taramayı çalıştıran Windows hesabının hem paylaşım hem klasör için okuma yetkisini dene. [Microsoft'un Windows hizmetleri ve ağ yolları açıklaması](https://learn.microsoft.com/en-us/windows/win32/services/services-and-redirected-drives).
- Kaynak kapanır veya tarama yarıda kesilirse son başarılı sürüm saklanır. Son başarılı tarama zamanı gösterilir. Tekrar bağlandığında yeni/değişmiş dosyalar işlenir. Kaydın aktif aramadan çıkarılması tam ve başarılı bir taramada doğrulanır. Çevrimdışıyken asıl dosyayı açma gereksinimi varsa, yalnız o paylaşımlar için son doğrulanmış özgün dosyaların merkezde sürümlü kopyası ayrıca planlanır.
- Yeni diskin fiziksel disk mi aynı diskte ayrılmış bölüm mü olduğu doğrulanır. Kurtarma kopyası ayrı fiziksel depoda tutulur. Kapasite hesabında SQLite, Qdrant, modeller, OCR, geçici dosyalar, yeniden indeksleme sırasında iki indeksin eşzamanlı alanı ve büyüme payı ayrı ölçülür.

## Kodun bugünkü durumu

`models/settings_model.py` izinli kökleri ayarlardan okuyor. `viewmodels/auth_viewmodel.py:50` ağ paylaşım kayıtlarını süreç belleğinde tutuyor. `views/web_view.py` paylaşım kaydı ve senkronizasyon uçlarını sunuyor. `services/incremental_sync_service.py:91` çevrimiçi olmayan paylaşım için silme karşılaştırmasını atlıyor. `viewmodels/source_viewmodel.py:79` özgün belgeyi açarken dosya yolunu ve sürüm özetini kontrol ediyor. İzinli kök, kayıtlı paylaşım ve başarılı senkronizasyon ayrı durumlardır.

## Devreye alma sırası

1. Ana makinede kalıcı bilgisayar ve disk yollarını belirle. Mevcut pilot profili korunarak yeni üretim profili ve ayrı çıktı yolları tanımlanacak.
2. Bir uzak bilgisayarda küçük bir klasörü paylaş. Erişimi taramayı yapacak hesapla dene.
3. Paylaşım kaydını kalıcı hâle getir. Kaynak bazında zamanlama, son başarılı tarama, hata ve tekrar deneme durumunu izlenebilir yap.
4. Üç kaynaktan PDF, taranmış PDF, Word ve Excel içeren temsilî bir örnek işle. Kaynaklara ve belge türlerine göre süre, indeks boyutu, tepe disk alanı ve geçici alanı ölç. Aynı ada sahip iki farklı dosyayı, ağ kesintisini, geri bağlanmayı ve yeniden başlatmayı dene.
5. Sonuçlar yeterliyse önce iki küçük kaynağı, sonra 400 GB ana arşivi klasör gruplarıyla ekle. Her grupta dosya sayısı, işlenen, okunamayan, bekleyen ve kullanılan disk alanı mutabakatını yap.

## Yakup bilgisayarında donanım pilotu

Ekranda i7-11700, 16 GB RAM ve Windows 10 Pro x64 görünüyor. GPU/VRAM, disk türü, boş alan ve Windows derlemesi görünmüyor. Bu makine üç kaynağın merkezi olarak pilot için uygun bir aday. Yerel OCR, embedding ve sohbeti eşzamanlı çalıştırmanın kapasitesi ölçülmeli. Önce temsilî 3 GB veriyi tek indeksleme işçisiyle işle. Geçen süreyi, işlenen sayfayı, en yüksek RAM kullanımını, diske bellek sayfalamasını ve diskteki büyümeyi kaydet. Ardından arama ve sohbet gecikmesini boşta ve indeksleme sürerken karşılaştır. Tam geçiş kararında yeniden indeksleme için geçici alanı da hesaba kat.

Windows için Ollama 22H2 veya üstünü istiyor. Windows 10 Pro standart desteği 14 Ekim 2025'te sona erdi. Üretimden önce işletim sisteminin güncelleme durumunu doğrula. [Ollama gereksinimleri](https://docs.ollama.com/windows) · [Microsoft yaşam döngüsü](https://learn.microsoft.com/en-us/lifecycle/products/windows-10-home-and-pro)

## Antigravity'ye iletilecek ön inceleme mesajı

> `koordinasyon/UC-BILGISAYAR-ARSIV-PLANI.md` dosyasını oku. Mevcut kodda üç kaynağın tanımı, yeniden başlatma sonrası paylaşım kaydı, eksik taramada silme davranışı, senkronizasyon zamanlaması ve üretim profili yollarını doğrula. Bulgularını dosya ve işlev adıyla `koordinasyon/UC-BILGISAYAR-ALTYAPI-RAPORU.md` dosyasına yaz. Bu adım yalnızca incelemedir. Sonunda Halit'in Codex'e göndereceği mesajı ekle.
