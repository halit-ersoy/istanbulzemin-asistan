# 006 kabul incelemesi · 25 Kasım 2026

## Nihai karar · Düzeltme Turu 4

**006 geliştirme ve pilot kabulü tamamlandı.** Son açık bulgu olan araştırma kanıtında belge sürümlerinin karışması kapandı. Önceki turlarda kabul edilen arşiv izleme, ilerleme, kalıcı kuyruk, kurtarma ve vektör sürümü yayımlama ölçütleriyle birlikte 006 için açık düzeltme kalmadı.

- **Kod incelemesi.** Bölümün komşu parçaları belge, bölüm ve sürüm kimliğiyle okunuyor. Derin okuma arama sonucundaki sürümü kanıt metnine ve alıntıya taşıyor. Profil üretimi ise işlenen sürümü açıkça geçiriyor. Böylece yayımlanmayı bekleyen sürümün profili hazırlanırken okur önceki sürümden yanıt alabiliyor.
- **Önceki hatanın bağımsız tekrarı.** Geçici SQLite kataloğu, gömülü Qdrant ve sentetik embedding ile iki sürüme farklı sözcükler yazdım. İkinci sürümün etkinleştirilmesinde zaman aşımı ürettim. Parça, bölüm ve belge düzeyinde dönen üç sonucun genişletilmiş metni yalnız v1 sözcüğünü içerdi ve hepsi sürüm 1 taşıdı. Bekleyen işi yeniden yürüttükten sonra dönen üç sonuç yalnız v2 sözcüğünü ve sürüm 2 kimliğini taşıdı.
- **Kabul koşumu.** Projenin sanal ortamında `python -X faulthandler -m pytest -q tests/test_archive_watcher_and_progress.py tests/test_faz9_dashboard.py tests/test_recovery.py --tb=line` sonucu **42 geçti, 1 bağımlılık uyarısı, 76,36 saniye**. Yeni derin okuma testi, aynı bölüm kimliğini paylaşan farklı komşu paragraflarla sağlayıcıya gönderilen kanıtı ve alıntıyı denetliyor. Kesintide ve yeniden açılışta v1, otomatik toparlanmadan sonra v2 doğrulandı. V2 profilinin kendi içeriğinden üretildiği de test edildi.
- **Kapsam.** 135 ek regresyon sonucu Antigravity'nin raporuna dayanıyor. Saha kurulumu, gerçek SMB paylaşımları ve 400 GB arşiv ölçümleri sonraki aşamada. Bu incelemede Yakup kurulumu veya 007 dağıtımı başlatılmadı.

## Önceki karar · Düzeltme Turu 3

**Qdrant yayın sırası kabul edildi. 006'nın genel kapanışı, araştırma yanıtında yayımlanmamış metnin kullanılabilmesi nedeniyle açık.**

Bağımsız koşumda arşiv izleyicisi, dashboard ve kurtarma testleri **41 geçti, 1 bağımlılık uyarısı, 73,77 saniye** sonucu verdi. İki yeni test, gerçek Qdrant etkinleştirmesinden sonra onay kaybını ve SQLite yayın commit hatasını ayrı ayrı uyguluyor. Kesinti ve yeniden açılışta önceki sürüm aranabiliyor. Test edilen çok parçalı belgede ilk sonuçla sınırlı sorgu da doğru sürümü buluyor. Otomatik toparlanmada yeni sürüm bulunuyor ve eski noktalar temizleniyor. Koddaki sıralama bu sonuca uygun: etkinleştirme eski noktaları koruyor, katalog aranabilir sürümü, FTS kayıtlarını ve temizlik aşamasını aynı SQLite işlemiyle yayımlıyor. 63 hedefli regresyon sonucu Antigravity raporuna ait. Bu inceleme geçici arşivlerle sınırlı.

**Açık bulgu.** Geçici arşivde aynı metin belgesinin iki sürümüne ayırt edilebilir sözcükler yazdım. İlk sürümü indeksledim, ikinci sürümün etkinleştirilmesinde zaman aşımı ürettim. Durum `activation_pending` iken gerçek çok seviyeli sorgu üç sonuç döndürdü. Bölüm ve parça sonuçları sürüm 1 etiketliydi ve yalnız yayımlanmış içeriği taşıyordu. Bu sonuçları araştırma servisinin kullandığı `_expand_section_context` yolundan geçirince her ikisinde de sürüm 1 ve sürüm 2 sözcükleri birlikte döndü. Deney model çağrısından önce, kanıt metni oluşturulurken yapıldı.

**Nedeni.** `services/research_service.py:1500` bölümün komşu parçalarını belge ve bölüm kimliğiyle getiriyor. `models/catalog_model.py:2162` içindeki `get_chunks_for_section` katalogda `is_active=1` olan sürümü seçiyor. Yayın beklerken bu sürüm 2, araştırma sonucunun sürümü ise 1. Aynı yardımcıyı belge profili üretimi de kullanıyor.

**Antigravity için görev.** Araştırma sonucunun sürüm kimliğini bölüm genişletme, aralık okuma, gerektiğinde belge özeti ve kaynak kaydı boyunca koru. Sürüm eksikse yayımlanmış sürümü bir kez çözümle. Profil oluştururken işlenen sürümü açıkça geçirerek yeni sürümün profilinin kendi parçalarından üretilmesini koru. İki sürümde aynı bölüm kimliği ve farklı komşu paragraf kullanarak kullanıcıya giden derin bölüm okuma yolunu test et. Kesinti ve yeniden açılışta kanıt metni ile alıntı yalnız v1 içermeli, otomatik toparlanınca yeni sorgu yalnız v2 vermeli. Modeli çağırmadan sağlayıcıya gönderilecek kanıtı ve yanıta eklenen kaynakları denetleyebilirsin. Sonuçları 006-RAPOR.md dosyasına ekle. Bu iş 006 kapsamında kalır.

## Düzeltme Turu 2 sonrası kapanış kararı

**006 açık. Tek engel, eski vektör sürümünün katalog yeni sürümü kalıcı olarak yayımlamadan önce devreden çıkarılması.** Kısmi erişim, işçi sahipliği ve kuyruk testine ilişkin önceki kabuller geçerli.

Bağımsız koşumda arşiv izleyicisi, dashboard ve kurtarma paketlerinin tamamı geçti (`39 passed, 1 warning in 73.29s`). Etkinleştirme çağrısının baştan başarısız olduğu güncellemede eski içerik ve alıntı korunuyor. İlk belgenin bekleme durumu, yeniden açılış ve otomatik toparlanma deneyleri de geçti. Profil geçişinde aranabilir sürüm eşitlemesi ve Windows izleyicisinde bekleyen G/Ç isteğini sonlandırma kodları mevcut. Hedefli 52 regresyon sonucu Antigravity'nin raporuna dayanıyor.

### Geçici katalog ve gömülü Qdrant ile iki bağımsız deney

| Enjekte edilen hata | Gözlenen durum |
|---|---|
| Gerçek `activate_doc_version` işlemini tamamladıktan sonra çağırana zaman aşımı döndürdüm. Bu, yazmanın gerçekleştiği fakat onayın ulaşmadığı durumu temsil ediyor. | Başlangıçta vektör sorgusu 1 sonuç verdi. Güncelleme sonrası durum `activation_pending`, SQLite aranabilir sürümü 1, Qdrant etkin nokta sayıları v1 için 0, v2 için 3 oldu. Eski ve yeni metinle vektör sorguları sıfır sonuç verdi. Bekleyen iş yeniden yürütülünce v2 bulundu. |
| Ayrı bir katalogda gerçek Qdrant etkinleştirmesini tamamladım ve yalnızca `mark_document_vector_activated` içindeki SQLite commit çağrısında disk dolu hatası benzettim. | SQLite aranabilir sürümü 1 olarak kaldı. Eski metnin vektör sorgusu sıfır sonuç verdi. Bekleyen işi tekrar çalıştırınca yeni metin bulundu. |

Her iki deneyde sentetik embedding kullanıldı. Ölçülen etki, yeniden denemeye kadar belgenin vektör aramasından kaybolmasıdır. Kaynak dosyada kalıcı kayıp gözlenmedi.

### Antigravity için son düzeltme ve doğrulama

1. `services/vector_store_service.py` içindeki `activate_doc_version` yeni noktaları etkinleştirip sayıyor, aynı çağrının sonunda eski noktaları pasifleştiriyor. Sıfır beklenen nokta dalı da eski noktaları erken pasifleştiriyor. Bu iki yolda eski noktaları SQLite yayın işlemi tamamlanana kadar sorgulanabilir tut.
2. `services/ingestion_service.py:510` ve yeniden deneme yolunda (380. satır civarı) aranabilir sürümü ve FTS görünümünü kalıcı olarak yayımla. Eski noktaları ancak bundan sonra, güncel sürümü koruyan ve tekrarlanabilen temizlik adımında kaldır. İki sürümün birlikte etkin olduğu kısa aralıkta vektör adaylarının sınırlandırılması eski sürümün sonuçlarını dışarı itmemeli. Aramanın yayımlanmış sürümü döndürdüğünü içerik ve sürüm kimliğiyle doğrula.
3. Her iki deney için ayrı regresyon ekle. Kesinti devam ederken ve süreç yeniden açıldığında eski sürüm bulunmalı, yeni sürüm sızmamalı. Otomatik toparlanma sonrası yeni sürüm bulunmalı ve eski noktalar temizlenmeli. Önceki ilk-belge ve API hazır durumu testlerini de çalıştır. Sonuçları 006-RAPOR.md'ye ekle. Çalışma, geçici arşivlerle ve 006 kapsamında kalmalı.

## Önceki karar · Düzeltme Turu 1 sonrası

**Dört düzeltmenin üçü kabul edildi. 006, vektör sürümünün yayımlanması için açık.**

| Önceki bulgu | Yeniden inceleme sonucu |
|---|---|
| Alt klasöre erişim kesildiğinde kaydın silinmesi | Kabul. Ortak yürüyüş listeleme ve stat hatalarını kaydediyor. Kısmi erişim, korunmuş kayıt, erişimin geri gelmesi ve gerçek silme senaryolarını kapsayan test geçti. |
| Katalog ve Qdrant sürüm tutarlılığı | Kısmi. Yarım yazım, SQLite commit hatası ve eski noktaların temizlenememesi testleri geçti. Yeni sürümün Qdrant'ta etkinleştirilmesi başarısız olduğunda vektör aramasında boşluk var. |
| Uzun kapanışta işçi kilidi ve çakışan istekler | Kabul. Uzun işlem, stopping durumu, 409 yanıtı, iki süreç, normal kapanış ve zorla sonlandırma deneyi geçti. |
| Deney 7 zamanlama yarışı | Kabul. Güncellenmiş test bağımsız birleşik koşumda geçti. Antigravity ayrıca üç tekrarlı koşum bildirdi. |

**Bağımsız doğrulama.** Projenin sanal ortamında `python -m pytest -q tests/test_archive_watcher_and_progress.py tests/test_faz9_dashboard.py tests/test_recovery.py --tb=line` sonucu 37 geçti, 1 bağımlılık uyarısı, 62,70 saniye. Geniş regresyonları bu turda yeniden çalıştırmadım. Rapordaki toplu koşumda bir zaman aşımı var, ilgili paketin daha sonraki ayrı koşumu geçmiş. Önceki revizyonda aynı fitz ithalatının bulunması bağımlılık hatasını destekliyor. PDF pilotunun eski revizyonda da başarısız olduğunu kesinleştirmek için o revizyondaki koşum sonucu gerekir.

**Ek deney.** Geçici SQLite ve gömülü Qdrant ile tek dosyanın ilk sürümünü indeksledim. Sentetik 8 boyutlu embedding kullandım. İlk sorgu bir sonuç verdi. Dosyayı güncelledim ve yalnızca `activate_doc_version` çağrısına hata verdirdim. Sonraki sorgularda Qdrant erişilebilirdi. Katalog sürüm 2'yi aktif gösterdi. Alım sonucu `vector_status=synced`, 3/3 nokta ve `cleanup_pending=True` döndürdü. Buna rağmen eski ve yeni metinle yapılan iki `search_vector` çağrısı da sıfır sonuç verdi. Bekleyen işi tekrar çalıştırınca yeni sürüm için sonuç sayısı bire döndü. Deney geçici bir aranabilirlik kaybını gösteriyor.

**Kodda nedeni.** `services/ingestion_service.py:319` civarında commit sonrası etkinleştirme istisnası yakalanıyor, ancak dönen senkronizasyon durumu başarılı kalıyor. Qdrant araması etkin noktaları seçiyor (`services/vector_store_service.py:782`), motor da eski sürümü SQLite'ın aktif sürümüyle karşılaştırıp eliyor (`models/engine_model.py:554`). Önceki temizlik testi yeni noktalar etkinleştirildikten sonra hata üretiyor. Bu iki hata penceresi farklı.

**Antigravity için kapanış ölçütü.** Yayımlanacak sürüm ile aramada kullanılabilen son sürümü açıkça izle. Etkinleştirme kesilirse önceki sürümün kaynaklı vektör aramasında bulunmasını sağla, yeni sürümü bekliyor göster ve kalıcı iş üzerinden otomatik yeniden dene. Önceki sürümü ancak yenisi sorgulanabilir olduğunda devreden çıkar. İlk kez indekslenen belgede önceki sürüm bulunmadığı için arayüz etkinleştirme beklediğini göstermeli. Ek deneyi otomatik teste al. Kesintiden hemen sonra, süreç yeniden açılıp etkinleştirme hâlâ başarısızken ve otomatik toparlanma sonrasında sonuç içeriğini, sürümü ve ekran/API durumunu doğrula. Sonuçları 006-RAPOR.md'ye ekle. Yakup ve 007 ertelenmiş durumda.

## Önceki karar · 24 Kasım 2026

**Karar: Düzeltme gerekli.** Arşiv işlemleri ekranı ve dosya izleme akışı geliştirme pilotunda kullanılabilir. İki kontrollü hata deneyinde mevcut belgenin katalog kaydı veya son sağlıklı vektörleri kayboldu. 400 GB arşive geçiş için kabul verilmedi.

## Düzeltme sırası ve kabul deneyleri

1. **Kısmi klasör erişiminde indeks kayıtlarını koru.** `services/archive_watcher_service.py:1708` alt dizinleri `os.walk` ile dolaşıyor. Bir alt dizinde listeleme hatası oluştuğunda hata varsayılan olarak atlanıyor, `walk_verified` doğru kalıyor ve 1805–1815 arasındaki kod görünmeyen dosyanın katalog kaydını kaldırıp vektörlerini siliyor. Geçici arşivde tek bir alt klasör için `os.scandir` çağrısına PermissionError verdim. Kök erişilebilirdi. Uzlaştırma öncesi katalogda 1 belge vardı, sonrasında 0 kaldı. Dosya diskte duruyordu ve silinenler listesine girdi. Listeleme ve stat hatalarını kaydet, eksik taramayı ekranda göster, ilgili kapsamda son sağlam envanteri koru. Polling ve manuel keşifte de aynı koşulu ele al. Testte erişim kesilince belge ve vektörleri aranabilmeli, erişim geri geldiğinde çift kayıt oluşmamalı, gerçekten silinen dosya başarılı tam taramadan sonra kaldırılmalı.
2. **Vektör sürümünü kesintiye dayanıklı yayımla.** `services/ingestion_service.py:469` SQLite işlemini açıyor. 511. satırdaki çağrı, katalog işlemi tamamlanmadan 196. satırda eski Qdrant noktalarını siliyor. Aynı erken temizlik sıfır nokta dalında da var (168). Geçici gömülü Qdrant ve sentetik embedding ile önce sürüm 1'i indeksledim. Sürüm 2 yazılırken gerçek eski sürüm temizliği döndüğü anda istisna ürettim. SQLite aktif sürümü 1'e döndürdü, Qdrant'ta yalnız sürüm 2 kaldı. Yeni noktaları sürüme özel kimlikle hazırla ve doğrula. Aktif sürümü kalıcı olarak yayımla, aramada yayımlanmış sürümü esas al. Önceki noktaları bundan sonra, tekrar çalıştırılabilir bir temizlik işiyle kaldır. Yarım yazım, katalog commit hatası ve yayımlama sonrası temizlik kesintisini ayrı ayrı test et. Her durumda yeniden başlatma öncesi ve sonrasında son yayımlanmış sürüm kaynaklı sorguda bulunabilmeli.
3. **İşçi gerçekten durana kadar sahipliği koru.** `services/archive_watcher_service.py:576` her iş parçacığını en fazla üç saniye bekliyor. Ardından canlılık kontrolü olmadan durumu stopped yapıp işletim sistemi kilidini bırakıyor. Uzun OCR veya embedding sırasında ikinci süreç kilidi alıp sürmekte olan işi kurtarmaya çalışabilir. Ayrıca 1527. satırdaki manuel tarama başlangıcı, start kilit çakışması döndürse bile keşif başlatabiliyor. Sahiplik çakışmasının API sonucunu tanımla. Kapanış sürerken durumu doğru bildir ve son yazıcı çıkana kadar sahipliği koru. Aynı SQLite üzerinde iki ayrı süreç, üç saniyeyi aşan işlem, normal kapanış ve zorla süreç sonlandırması ile göster.
4. **Qdrant hata testindeki zamanlama yarışını gider.** `tests/test_archive_watcher_and_progress.py:423–436` arka plan işçisini başlatıp aynı anda elle kuyruk tüketiyor. Keşfin bitmesi, işçinin hata durumunu kaydettiği anlamına gelmiyor. Bağımsız birleşik koşumda 436. satırda retry_wait beklenirken processing okundu. Tek başına tekrarında geçti. İşçiyi tek yoldan sür veya beklenen kalıcı durum geçişini süre sınırıyla bekle. Aynı düzeni yeniden deneme sonrası doğrulamalara da uygula. Tekil ve birleşik tekrarlı koşum sonuçlarını raporla.

## Kabul ölçütlerinin karşılığı

| Alan | İnceleme sonucu |
|---|---|
| Arşiv işlemleri, sayaçlar, ilerleme ve tekrar deneme | HTML paneli, JavaScript yenilemesi, arka plan taraması bağlantısı ve hedefli dashboard testleri mevcut. Kısmi yürüyüşte sıfır iş bulunan uzlaştırma tamamlandı görünebiliyor (1820–1830). Bu durum ilerleme bilgisini de etkiliyor. |
| Yeni dosya, yavaş kopyalama, yeniden adlandırma ve yinelenen olaylar | ReadDirectoryChangesW, polling ve kalıcı SQLite kuyruğu mevcut. İlgili sentetik deneyler birleşik koşumda geçti. Antigravity geçici yerel arşivde 0,261 sn algılama, 1,348 sn indeksleme ve hibrit aramada birincilik bildirdi. Bu süreler Antigravity ölçümüdür. |
| Kalıcı iş ve yeniden başlatma | Kurtarma testleri geçti. Uzun süren kapanışta süreçler arası kilit ömrü açık kaldı. |
| Ağ kaynağı, disk ve bağımlılık arızası | Kökün tamamen çevrimdışı olması için sentetik deney mevcut. Alt dizin erişim hatası ve iki depo arasında kesinti bağımsız deneylerde başarısız oldu. Gerçek SMB ve diskin dolması için saha doğrulaması açık. |
| Kurulum | 006-YAKUP-KURULUM.md disk düzenini, uygulama ve model aktarımını, pilot profili, UNC ve zamanlanmış görevi tarif ediyor. Yakup üzerinde kurulum, kaynak ölçümü ve 007 dağıtımı ayrı aşamada. |

## Test kaydı ve kapsam

Bağımsız koşum: `.\.venv\Scripts\python.exe -m pytest -q tests/test_archive_watcher_and_progress.py tests/test_faz9_dashboard.py tests/test_recovery.py --tb=line`. Sonuç **33 geçti, 1 başarısız**. Başarısız Deney 7 tek başına tekrar çalıştırıldığında geçti. Yukarıdaki iki ek hata deneyi ayrı geçici kataloglarda yapıldı. Gerçek şirket arşivi kullanılmadı.

Antigravity raporundaki geniş regresyonlar **78 geçti / 1 başarısız** ve **19 geçti / 1 başarısız**. Birincisi fitz bağımlılık denetimi, ikincisi PDF dışa aktarma pilotu. Bu iki paketin tamamı bu incelemede yeniden çalıştırılmadı. Hataların 006 öncesinden geldiği iddiasını ayırmak için aynı ortamda önceki revizyon sonucunu veya mevcut hata kaydını rapora iliştir.

## Antigravity’ye verilecek görev

006-INCELEME.md içindeki dört düzeltmeyi sırayla uygula. İki veri bütünlüğü hatasını önce geçici arşivde otomatik testle göster, sonra düzelt. Her deneyin beklenen ve gerçekleşen sonucunu, değişen dosyaları ve regresyon sonuçlarını koordinasyon/006-RAPOR.md dosyasına yeni bir düzeltme turu olarak ekle. Yakup kurulumu, 400 GB tarama ve 007 sonraki aşamada. Tamamladığında Codex için yeniden inceleme mesajı ver.
