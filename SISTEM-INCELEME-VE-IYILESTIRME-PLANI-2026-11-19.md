# İstanbulzemin AI — Sistem İncelemesi ve Uygulama Yol Haritası

**Tarih:** 19 Kasım 2026  
**Proje:** `C:\Users\halit\IdeaProjects\istanbulzemin-asistan`  
**Amaç:** Antigravity sonrası bulunan doğruluk ve iş akışı sorunlarını gidermek; denetlenebilir, nitelikli raporlar üretmek; 3 GB pilot üzerinden 400 GB arşive kontrollü geçmek.

> Bu belge bir uygulama planıdır. Maddelerin yazılmış olması, düzeltmelerin uygulandığı veya kabul testlerinin geçtiği anlamına gelmez. İnceleme sırasında kaynak kodu değiştirilmemiştir.

## 1. Mevcut durum ve kapsam

İncelenen sürümde yerel anlamlandırma, SQLite/FTS5, Qdrant, araştırma, sohbet geçmişi, akışlı yanıt, web araması ve Python ile dosya üretimi bulunuyor. Önceki hesaplama, indeksleme ve geri yükleme düzeltmeleri korunuyor.

19 Kasım incelemesinin sonuçları:

- Mevcut test paketinde **251 test başarılı**; bir bağımlılık deprecation uyarısı var.
- Varsayılan ana SQLite kataloğunda bütünlük kontrolü başarılı, yabancı anahtar ihlali yok.
- Ayrı geçici verilerle kaynak dışı sayı kabulü, eksik belge okuma, başarısız işlemden yarım dosya yayımlama, masaüstündeki ilgisiz dosyayı çıktı sayma ve Excel formül adreslerinin bozulması yeniden üretildi.
- Varsayılan ana katalogda **6.627 aktif iş bekliyor**, **204 belge kartı ve 6.423 bölüm kartı taslak**, `analysis_runs` sayısı **0**.
- Bu sayılar inceleme anına aittir. Kullanıcının 3 GB denemesi başka katalogda olabilir; bütün kataloglar için genellenmemelidir.
- Canlı Gemini doğruluğu ve 400 GB performansı bu incelemede doğrulanmadı.

### Çalışma ilkeleri

1. Kullanıcının tam yetki ve bulut kullanım tercihini koru. Bu çalışma yetkileri tekrar sormak veya daraltmak için değil; doğru işlem, doğru dosya ve doğru sonuç üretmek içindir.
2. Aktif 3 GB denemesinin veritabanını, kuyruğunu ve Qdrant deposunu bakım amacıyla değiştirmeden önce hangi süreç/kataloğun çalıştığını belirle. Geliştirme testlerini ayrı geçici kataloglarda yap.
3. Ana arşiv belgelerini test sırasında değiştirme. İstenen çıktı üretimini görev klasöründe gerçekleştir.
4. Sayısal doğruluk, belge kapsamı ve kaynak doğruluğunu yalnızca model talimatına bırakma; uygulama koduyla denetle.
5. Hata veya belirsizliği başarı olarak sunma. Kısmi sonucu açıkça işaretle.
6. Her maddeyi ilgili kabul testleri ve kanıtı tamamlandığında kapat.

## 2. Bulgu listesi

| Kimlik | Öncelik | Bulgu | Etki | Başlangıç noktası |
|---|---|---|---|---|
| B01 | Yüksek | Genel asistan kaynak dışı tutarı ve kesilmiş yanıtı kabul edebiliyor | Yanlış bilgi nihai cevap olabilir | `services/general_assistant_service.py`, `models/provider_model.py` |
| B02 | Yüksek | Excel başlığı eklenirken formüller güncellenmiyor | Görsel olarak düzgün, matematiksel olarak yanlış rapor | `services/excel_formatter.py`, `style_worksheet` |
| B03 | Yüksek | Başarısız Python işleminin yarım dosyası yayımlanabiliyor | Bozuk/eksik dosya başarı gibi sunulur | `services/python_executor_service.py`, genel asistanın `run_python` dalı |
| B04 | Yüksek | Bütün masaüstündeki değişiklikler görev çıktısı sayılıyor | İlgisiz dosya kopyalanabilir veya biçimlendirilebilir | `PythonExecutorService.execute` |
| B05 | Orta | “Tam belge” aracı ilk 14.000 karakteri döndürüyor | Son hükümler ve ekler araştırmadan düşebilir | `GeneralAssistantService._run_tool`, `read_archive_document` |
| B06 | Orta | Yeni zorunlu bağımlılık listede yok | Temiz bilgisayarda uygulama açılamayabilir | `requirements.txt`, `services/pdf_export_service.py` |
| B07 | Orta | Sohbet geçmişi bütün yöntemlerde kullanılmıyor | Devam soruları bağlamsız yorumlanabilir | `viewmodels/query_viewmodel.py` |
| B08 | Orta | Web yönlendirmesi bağlantıdan sonra denetleniyor | İzin verilmeyen hedefe istek gönderilmiş olabilir | `services/web_search_service.py` |
| B09 | Tamamlanmamış | Varsayılan ana katalogda anlamlandırma bekliyor | Yerel anlam kartları hazır sanılabilir | `processing_jobs`, profil tabloları, `analysis_runs` |

### Yeniden üretilen örnekler

- **B01:** Kaynakta 100 TL varken model 999 TL döndürdü. Akış ayrıca kesilme hatası bildirdiği halde nihai sonuç `abstained=False` oldu.
- **B02:** Bir başlık satırı eklenince toplam hücresi aşağı taşındı; `=SUM(B2:B3)` formülü `=SUM(B3:B4)` olması gerekirken eski adresleri korudu.
- **B03:** Python kodu yarım ve geçersiz bir PDF yazıp hata verdi; dosya yine `created_outputs` içine girdi.
- **B04:** Başka bir masaüstü uygulamasının dosya değiştirmesi taklit edildi; değişen ilgisiz dosya görev çıktısı sayıldı.
- **B05:** Uzun kaynağın sonuna konulan hüküm araç yanıtında yoktu; kaynak etiketi yine “Tam belge” idi.

## 3. Önerilen uygulama sırası

Bu belgeye özgü iş paketleri kullanılmıştır; bunlar projenin önceki Faz 0–10 tanımlarının yerine geçmez.

| Sıra | İş paketi | Kapsam | Çıkış koşulu |
|---|---|---|---|
| 0 | Güvenli hazırlık | Çalışan katalog/süreç tespiti, kaynak yedeği, izole test ortamı | Aktif denemeye dokunmadan geliştirme yapılabiliyor |
| 1 | Yanıt doğruluğu | B01; ortak sonuç ve doğrulama katmanı | Kaynak dışı veya kesilmiş yanıt başarı olarak yayımlanmıyor |
| 2 | Dosya doğruluğu | B02, B03, B04 | Formüller doğru; yalnızca doğrulanmış görev dosyaları yayımlanıyor |
| 3 | Araştırma ve bağlam | B05, B07 | Kaynak kapsamı izleniyor; devam soruları tutarlı |
| 4 | Kurulum ve web | B06, B08 | Temiz kurulum ve yönlendirme kontrolleri geçiyor |
| 5 | Görev izleme ve pilot | B09; kalıcı görev kayıtları, gerçek soru değerlendirmesi | 3 GB pilotun kapsamı ve kalite sonuçları ölçülmüş |
| 6 | Kurumsal çıktılar | PDF, Excel, karşılaştırma ve sohbet şablonları | İçerik ve görsel çıktı kontrolleri geçiyor |
| 7 | Ölçekli geçiş | Kademeli yük testi, kurtarma provası, 400 GB kapasite planı | Ölçülmüş kapasite ve doğrulanmış geri dönüş planı var |

## 4. İş paketi 0 — Hazırlık

1. Çalışan uygulamanın mutlak SQLite yolunu, Qdrant konumunu, arşiv köklerini ve model adlarını belirle; gizli anahtarları rapora yazma.
2. 3 GB denemesinin varsayılan ana katalogla aynı olup olmadığını doğrula.
3. Kaynak kodun geri dönülebilir kopyasını al. Git varsa mevcut kullanıcı değişikliklerini koruyarak ayrı çalışma dalı kullan.
4. Mevcut testleri çalıştır ve sonuçlarını kaydet. Önceki 251 sonucunu yeni sürüm için otomatik olarak geçerli sayma.
5. Küçük sentetik PDF/metin/Excel belgeleri, uzun belge, formüllü Excel ve hata veren dosya üretim senaryoları hazırla.
6. Testlerde canlı bulut çağrılarını taklit et; gerçek kalite değerlendirmesini ayrı, açıkça etiketlenmiş koşuda yap.

**Kabul:** Test veritabanı ve çıktı yolları ana arşivden ayrıdır; çalışan iş kesilmemiştir; başlangıç sürümü ve test sonucu kayıtlıdır.

## 5. İş paketi 1 — Ortak yanıt doğrulaması / B01

### Adımlar

1. Normal arşiv sorgusu, planlı araştırma ve genel asistanın nihai cevap üreten noktalarını listele.
2. Ortak bir sonuç sözleşmesi tanımla. En az şu alanlar bulunsun:
   - `status`: `completed`, `partial`, `failed` veya `needs_clarification`.
   - `answer_text`, `citations`, `coverage`, `calculations`, `warnings`, `file_exports`.
   - Kaynak kaydında `doc_id`, `version_id`, dosya özeti/SHA ve mevcutsa sayfa, bölüm, karakter veya hücre konumu.
3. Her asistan yolunu ortak sonlandırıcıdan geçir. Mevcut istemci alanlarını geçiş süresince uyumlu tut.
4. Modelin hata, token sınırı veya eksik akışla bitmesini nihai duruma taşı. `error` olayı yalnızca not listesine eklenip unutulmasın.
5. Kaynağa bağlı iddiaları kaynak bloklarıyla, hesaplanan değerleri doğrulanmış hesaplama kayıtlarıyla kontrol et. Sadece sayıların kaynakta geçmesi yeterli doğrulama değildir: yanlış kişiye ait tutar veya tersine çevrilmiş koşul da hata sayılmalıdır.
6. Genel bilgi ile arşivden doğrulanan bilgiyi ayrı etiketle. Arşiv kaynağı gerektirmeyen genel bir soruyu sırf kaynak yok diye reddetme.
7. Akış sırasında gelen metni “taslak/üretiliyor” olarak göster; doğrulama sonucu gelmeden tamamlanmış cevap veya rapor olarak sunma.
8. Kaynak bulunamadığında ya da kanıt yetersiz olduğunda bunu açıkça bildir. Sabit `abstained=False` kullanımını kaldır.
9. Sistem istemindeki örnek kişi/kayıt/tutarların gerçek yanıt verisiyle karışmasını önle; örnekleri belirgin yer tutucularla değiştir.

### Kabul testleri

- Kaynak 100 TL iken 999 TL iddiası doğrulanmış sonuç olarak yayımlanmaz.
- Doğru hesaplamayla türetilmiş 100 + 200 = 300 sonucu, hesaplama kaydı varsa kabul edilir.
- Kaynakta bulunan bir tutarın yanlış belgeye/kişiye bağlanması yakalanır veya doğrulanmamış olarak işaretlenir.
- “İzin verilmemiştir” ifadesi “izin verilmiştir” diye doğrulanmış kabul edilmez.
- Kesilmiş akış `completed` olmaz; kaydedilen sohbet ve indirilen rapor aynı durumu gösterir.
- Kaynak bulunmayan arşiv sorusunda eksik kanıt açıkça görünür.

## 6. İş paketi 2A — Excel formülleri / B02

### Adımlar

1. `style_worksheet` içindeki satır ekleme işlemini formül kullanan çalışma kitaplarıyla yeniden üret.
2. Tercihen veri sayfasının koordinatlarını değiştirme: kapak/özet için ayrı sayfa kullan veya başlık alanını veriyi yerleştirmeden önce oluştur.
3. Mevcut satırları taşımak zorunluysa göreli, mutlak, karma ve başka sayfaya yapılan başvuruları değerlendiren bir dönüşüm uygula. Basit metin değiştirme kullanma.
4. Adlandırılmış aralıklar, tablolar, grafik veri aralıkları ve filtre aralıklarının etkilenip etkilenmediğini kontrol et.
5. Hesaplama gerektiren dosyada uygun bir hesaplama motoruyla yeniden hesaplama yap. `openpyxl` ile dosyayı kaydetmenin formülleri hesapladığını varsayma.
6. Yeniden hesaplama yapılamıyorsa bunu çıktı durumunda belirt; eski önbellek değerini doğrulanmış yeni sonuç gibi gösterme.

### Kabul testleri

- 100 ve 200 içeren tabloda başlık/alt başlık eklendikten sonra sonuç 300 kalır.
- `SUM`, yüzde, sayfalar arası başvuru, `$B$2`, `B$2` ve `$B2` örnekleri korunur.
- Görsel biçimlendirme ikinci kez uygulandığında veri/formül konumları tekrar değişmez.
- Kimlik, telefon ve kod sütunlarının baştaki sıfırları veya anlamlı metin biçimleri korunur.

## 7. İş paketi 2B — Doğrulanmış dosya yayımlama / B03 ve B04

### Adımlar

1. Her Python çalışması için benzersiz görev klasörü oluştur.
2. Modelin dosyalarını önce bu klasörde üretmesini sağla. Bütün masaüstünü tarayarak çıktı bulma yaklaşımını kaldır.
3. Çalıştırıcıya açık çıktı bildirimi ekle: dosyanın göreli yolu, türü, amacı ve beklenen içerik/şema.
4. Çıkış kodu sıfır değilse dosyaları başarısız görevin tanılama alanında tut; tamamlanmış indirme olarak yayımlama.
5. Çıkış kodu sıfır olsa bile dosya biçimini açarak doğrula:
   - PDF açılabiliyor mu, sayfa var mı, beklenen başlık/tablo mevcut mu?
   - XLSX açılabiliyor mu, beklenen sayfalar ve veri satırları var mı, formüller geçerli mi?
   - DOCX açılabiliyor mu, beklenen bölümler var mı?
   - CSV beklenen kodlama, kolonlar ve satır sayısıyla okunuyor mu?
6. İstenen dosya türü ile üretileni karşılaştır. İstenen Excel yerine üretilen ilgisiz metin dosyasını başarı sayma.
7. Doğrulanan çıktıyı kontrollü export klasörüne yayımla; masaüstüne kaydetme istendiyse benzersiz isimle son aşamada kopyala.
8. Dosya için görev kimliği, SHA, boyut, doğrulama sonucu ve kaynak manifesti sakla.
9. Zaman aşımı/iptalde alt süreçlerin ve kısmi dosyaların durumunu açıkça kaydet; eksik çıktı üzerinden yeniden denemeyi engelleme.

### Kabul testleri

- Geçersiz PDF yazıp hata veren kod “dosya hazır” sonucu üretmez.
- Başarılı bitip boş/yanlış tür dosya üreten kod doğrulamada reddedilir.
- Görev sürerken masaüstünde başka uygulamanın değiştirdiği dosya çıktılara girmez ve biçimlendirilmez.
- Eşzamanlı iki görev birbirinin dosyalarını sahiplenmez.
- Aynı isimli mevcut masaüstü dosyası yanlışlıkla üzerine yazılmaz.

## 8. İş paketi 3A — Gerçek belge kapsamı / B05

### Adımlar

1. `read_archive_document` içindeki sabit `[:14000]` kesmesini kapsam bilgisi olmayan davranış olarak kaldır.
2. Aracı sürüme bağlı, sayfalı okuma yapacak şekilde düzenle: `doc_id`, `version_id`, `offset`/bölüm, `limit`, `next_cursor`.
3. Her yanıtta toplam kapsam, dönen aralık ve devam bilgisi ver. Kısmi okuma “Tam belge” diye etiketlenmesin.
4. Kaynak snapshot'ını önceliklendir; parça birleştiriliyorsa örtüşen parçaların yinelenmesini ele al.
5. Soru belirli bir hükümle ilgiliyse ilgili bölümleri getir; belgenin tamamı isteniyorsa bütün aralıkları kapsayan işlem planı kullan.
6. Büyük belgede bölüm bölüm özetleme ve birleştirme uygulanacaksa her ara özetin özgün kaynak bağlantısını koru. Tek modele bütün belgeyi sıkıştırma.
7. Bütçe veya zaman yetmezse kapsamı kaydet, kısmi sonuç ver ve devam ettirilebilir görev oluştur.
8. Belgenin sayfası bilinmiyorsa otomatik “sayfa 1” yerine gerçek karakter/bölüm konumunu kullan.

### Kabul testleri

- İlk 14.000 karakterden sonra gelen kritik hüküm ilgili soruda bulunur.
- Belgenin sonundaki iptal/istisna maddesi özette kaybolmaz.
- Tam okuma iddiasında bütün kaynak aralıklarının kapsandığı kanıtlanır.
- Eski sohbetin kaynağı, belge güncellense bile cevap sırasında kullanılan sürüme açılır.

## 9. İş paketi 3B — Sohbet bağlamı / B07

1. Genel asistan, arşiv yanıtı ve araştırma modları için ortak konuşma bağlamı hazırlayıcı oluştur.
2. Önceki konuşmadan gerekli belge, kişi, dönem ve filtreleri çözümle. Önceki model yanıtını özgün kanıt yerine kullanma.
3. “Diğer belge”, “aynı yıl”, “sadece mühendisler” gibi ifadeleri açık bir araştırma sorusuna dönüştür; hangi bağlamın kullanıldığını kaydet.
4. Yeni kullanıcının açıkça değiştirdiği filtreleri eski bağlamla ezme.
5. Belirsiz referansı tahmin etmek yerine kısa açıklama iste.
6. Sohbetler arasında bağlam karışmasını ve eşzamanlı mesajların sıralama hatalarını test et.

**Kabul:** Aynı devam sorusu farklı arşiv çalışma yöntemlerinde tutarlı belge ve filtrelerle çalışır; başka sohbetten bilgi taşınmaz.

## 10. İş paketi 4 — Kurulum ve web / B06, B08

### Kurulum

1. Üretim modüllerinin doğrudan kullandığı paketleri çıkar; `PyMuPDF` dahil eksikleri bağımlılık listesine ekle.
2. Desteklenen Python sürümünü belirle ve belgede göster.
3. Test edilmiş bağımlılık sürümlerini kilitle; geliştirme, test ve isteğe bağlı OCR bağımlılıklarını ayır.
4. Temiz sanal ortamda yalnızca belgelenen kurulum komutlarıyla kurulumu dene.
5. Boş/geçici katalogla uygulama açılışı, bir arama ve PDF/Excel üretimini doğrula.

**Kabul:** Mevcut geliştirici ortamında önceden kurulu paketlere ihtiyaç olmadan kurulum tamamlanır.

### Web erişimi

1. Otomatik yönlendirme yerine sınırlı ve denetlenen yönlendirme döngüsü kullan.
2. İlk hedefi ve her `Location` hedefini bağlantıdan önce doğrula; göreli yönlendirmeleri doğru çözümle.
3. Alan adının çözümlendiği IPv4/IPv6 adreslerini de kontrol et; yalnızca URL metnindeki IP kontrolüne güvenme.
4. DNS çözümleme ile bağlantı arasındaki değişikliklerin kontrolü boşa çıkarmamasını sağla.
5. İndirme boyutu, süre ve yönlendirme sayısını sınırla.
6. Web içeriğine kaynak adresi ve erişim zamanı ekle; bunu arşiv kanıtından ayrı tut.

**Kabul:** Sahte HTTP/DNS yanıtlarıyla özel ağa yönlendirme, IPv6, yönlendirme döngüsü ve aşırı büyük yanıt testleri geçer. Bu testler gerçek iç ağ hedeflerine istek göndermemelidir.

## 11. İş paketi 5 — Kalıcı görev kaydı ve 3 GB pilot / B09

### Görev kaydı

1. Her araştırma/çıktı işi için `task_id`, durum, başlangıç/bitiş, model, kaynak sürümleri ve hata bilgisi sakla.
2. Alt adımları ayrı kaydet: arama, okuma, hesaplama, üretim, doğrulama, yayımlama.
3. Tamamlanan adımları koruyarak yeniden deneme ve kaldığı yerden devam etme ekle.
4. Kullanıcı iptalinde devam eden model isteği/Python sürecine iptal sinyali ilet; son durumu doğru göster.
5. Ölçülen süre ve kaynak tüketiminden ilerleme tahmini yap. Tahmin ölçülmediyse bunu belirt.

### 3 GB pilotun tamamlanması

1. Pilotun gerçek katalog yolunu ve veri kapsamını doğrula.
2. Model etiketlerini/digestlerini, embedding boyutunu, prompt ve çıkarım sürümlerini kaydet.
3. Kullanıcının devam eden işini izinsiz yeniden başlatmadan eksik, başarısız ve çalışan işleri ayır.
4. Derin anlamlandırmayı mevcut kalıcı kuyruk üzerinden tamamla; taslak kartları elle tamamlandı yapma.
5. Aktif belgeler için bölüm ve belge kartlarının durumunu, kaynak bağlantılarını ve Qdrant eşleşmesini doğrula.
6. En az 50 soruluk başlangıç değerlendirme kümesi oluştur; sonraki aşamada 100–200 gerçek soruya genişlet. Her soruya doğru belge/sürüm, beklenen cevap, sayısal tolerans ve kabul edilmeyen iddiaları ekle.
7. Aşağıdaki türleri kapsa: kesin belge/kod, kişi/proje, uzun belgenin son hükmü, çoklu belge karşılaştırması, filtreli hesaplama, bulunmayan bilgi, güncellenmiş sürüm, OCR kalitesi düşük belge, takip sorusu ve dosya üretimi.
8. Belge bulma doğruluğu, kaynak doğruluğu, sayısal doğruluk, eksik kanıtta doğru davranış, P50/P95 süre ve çıktı doğrulama oranını raporla.
9. Pilotun kabul eşiklerini sonuçlara bakmadan önce belirle. Bu belgede ölçülmemiş başarı oranı taahhüt edilmemektedir.

**Kabul:** Başarısız işler gizlenmemiş; taslak/eksik kapsam raporlanmış; beklenen cevaplı değerlendirme sonucu ve örnek raporlar incelenmiş olmalıdır.

## 12. İş paketi 6 — Daha iyi çıktı şablonları

### 12.1 Kurumsal PDF

Önerilen yapı:

1. Rapor adı, proje, tarih, sürüm ve görev kimliği.
2. Bir sayfalık yönetici özeti: amaç, temel bulgular, eksikler.
3. Konu bazlı bulgular ve karşılaştırmalar.
4. Hesaplama yöntemi, birimler ve kullanılan filtreler.
5. Kaynakça: dosya, sürüm, sayfa/bölüm/hücre; web kaynaklarında URL ve erişim tarihi.
6. Ekler: ayrıntılı tablolar ve ilgili özgün alıntılar.

Uygulama: Ortak kurumsal şablon kullan; geniş tabloda yatay sayfa veya tabloyu mantıksal bölme uygula; çok sayfalı tablolarda başlık tekrarı, alt bilgi ve sayfa numarası ekle. Türkçe karakter, uzun dosya adı, negatif tutar ve çok satırlı hücreleri kontrol et.

**Kabul:** Üretilen PDF sayfaları görüntüye çevrilip görsel olarak incelenir; kesik sütun, üst üste binen metin, okunamayan karakter ve boş taşma sayfası bulunmaz. Kritik değerler kaynak/hesaplama kayıtlarıyla karşılaştırılır.

### 12.2 Excel

Önerilen sayfalar:

| Sayfa | İçerik |
|---|---|
| Özet | Ana sonuçlar, uygun grafikler, kapsam ve filtreler |
| Veriler | Kaynaktan alınan değerler; satır bazlı kaynak kimliği |
| Hesaplamalar | Formüller, birimler, açıklamalar ve kontrol toplamları |
| Kaynaklar | Dosya/sürüm/sayfa/hücre eşleştirmesi |
| Kontroller | Eksik alanlar, tutarsızlıklar, doğrulama sonuçları |

Uygulama: Başlıkları sabitle; filtre ve okunaklı sayı biçimleri ekle; para birimini açık yaz; renklerin anlamını açıklayan küçük bir anahtar kullan. Kaynak verisini, varsayımı ve hesaplanan değeri ayrı göster. Belirsiz veriyi sessizce sıfırla doldurma.

**Kabul:** Dosya açılır, hesaplamalar doğrulanır, formül hataları yoktur; yazdırma ve ekran görünümünde temel tablolar okunur.

### 12.3 Belge karşılaştırma raporu

Sütunlar: **Konu | Belge A | Belge B | Fark | Kaynak | Doğrulama durumu**.

- Süre, bedel, kapsam, ödeme, ceza, istisna ve fesih gibi başlıkları belge türüne göre seç.
- Belgede bulunmayan hükmü “yok” yerine uygun olduğunda “incelenen kaynakta bulunamadı” diye belirt.
- Farkların aritmetiğini uygulama hesaplasın; yorum ile belge hükmünü ayır.
- Her önemli hücreden kaynak konumuna ulaşılabilsin.

### 12.4 Sohbet yanıtı

Önerilen sıra:

1. **Kısa cevap:** Kullanıcının sorusunun doğrudan karşılığı.
2. **Kanıtlar:** İddialarla eşleşen kaynak bağlantıları.
3. **Hesaplama:** İşlem, kullanılan satırlar, filtreler ve birim.
4. **Kapsam ve eksikler:** Okunan/okunmayan bölümler ve doğrulanamayan noktalar.
5. **İşlemler:** Kaynağı aç, PDF indir, Excel indir; yalnızca doğrulanmış çıktılar için.

Uzun teknik yürütme ayrıntılarını isteğe bağlı açılan bir alana taşı. Kullanıcıya yarayan işlem özeti, kaynak kapsamı ve hata durumunu görünür tut.

### 12.5 Doğrulanabilirlik

- Rapor manifesti ile dosyanın SHA'sını, görevini, kaynak sürümlerini ve hesaplama kayıtlarını ilişkilendir.
- “Doğrulandı” etiketi yalnızca hangi kontrolün geçtiği belli olduğunda kullanılsın; testlerin geçmesi tüm model iddialarının doğru olduğu anlamına gelmez.
- İçeriği doğrulanmamış bir sonucu yalnızca tasarımı güzel diye nihai rapor haline getirme.

## 13. İş paketi 7 — 400 GB'a geçiş

1. Önce 3 GB pilotun içerik doğruluğu ve kurtarma testlerini tamamla.
2. Dosya türleri, OCR oranı, ortalama sayfa sayısı ve donanım ölçümlerini çıkar. Ham GB değerini tek başına iş yükü ölçüsü sayma.
3. Temsilî ve giderek büyüyen veri alt kümeleriyle yükü artır; her aşamanın boyutunu ölçülen kapasiteye göre belirle.
4. Tarama, OCR, embedding ve anlamlandırmayı ayrı iş kuyrukları/bütçelerle yönet; RAM/VRAM ve disk kullanımını ölç.
5. Eşzamanlı kullanıcı sorgusu ile arka plan indeksleme sırasında gecikme, kilitlenme ve hata oranını kontrol et.
6. Süreç kesintisi, model erişim kaybı, disk sınırı ve bozuk dosya senaryolarında yeniden başlatmayı sınayarak kanıtla.
7. Yedeği ayrı ortama geri yükle; SQLite ve Qdrant sonrası aynı örnek soruların sonuçlarını doğrula.
8. Kaynak sürümü değişince hangi türetilmiş kayıtların yenileneceğini kontrol et; tüm arşivi gereksiz yere baştan anlamlandırma.
9. Tam geçiş için veri, model ve indeks sürümlerini kaydet; geri dönüş adımlarını hazır tut.
10. 400 GB alımını ölçülmüş partiler halinde yap; her partide başarısız/eksik dosya ve kapsam raporu üret.

**Geçiş koşulu:** Pilot kalite hedefleri, kapasite sınırları ve geri yükleme provası kanıtlanmadan yalnızca test sayısına dayanarak tam üretim kabulü verme.

## 14. Teslim kontrol listesi

- [ ] B01: Bütün yanıt yollarında ortak doğrulama ve doğru hata/kısmi sonuç durumu.
- [ ] B02: Başlık/biçimlendirme sonrası Excel formülleri ve sonuçları doğru.
- [ ] B03: Başarısız, bozuk, boş veya yanlış tür dosyalar nihai çıktı değil.
- [ ] B04: İlgisiz masaüstü dosyaları toplanmıyor/değiştirilmiyor.
- [ ] B05: Belge kapsamı ve devam bilgisi doğru; son hükümler erişilebilir.
- [ ] B06: Temiz ortam kurulumu ve örnek çıktı üretimi başarılı.
- [ ] B07: Çalışma yöntemleri arasında devam soruları tutarlı.
- [ ] B08: URL/DNS/yönlendirme ve indirme sınırı testleri başarılı.
- [ ] B09: Doğru pilot katalogda aktif işler ve kart durumları doğrulandı.
- [ ] Görev kaydı, yeniden deneme ve iptal davranışı doğrulandı.
- [ ] Gerçek sorularla pilot kalite raporu hazır.
- [ ] PDF/Excel örnekleri içerik ve görsel kontrolden geçti.
- [ ] Ayrı ortama geri yükleme provası başarılı.
- [ ] 400 GB kapasite planı ölçümlere dayanıyor.

## 15. Antigravity için uygulama talimatı

Bu belgeyi iş listesi olarak kullan. Önce iş paketi 0 ile mevcut durumu doğrula; ardından sırasıyla ilerle. Yeni bir özellik uğruna önceki kaynak doğrulama, sayısal kontrol veya hata bildirimlerini devre dışı bırakma.

Her iş paketi tesliminde şu bilgileri yaz:

1. Çözülen bulgu kimlikleri.
2. Değişen dosyalar ve davranışın önce/sonra örneği.
3. Çalıştırılan testler ve sonuçları.
4. Üretilen kanıt dosyaları/örnek raporlar.
5. Bilinen sınırlar ve açık kalan işler.
6. Devreye alma ve gerekiyorsa geri dönüş adımları.

Kabul kriteri karşılanmayan maddeyi tamamlandı olarak işaretleme. Yapılmamış canlı model, gerçek arşiv veya 400 GB testlerini yapılmış gibi raporlama.
