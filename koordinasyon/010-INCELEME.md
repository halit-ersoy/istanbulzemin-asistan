# 010 kabul incelemesi · 25 Kasım 2026

**Karar — Düzeltme gerekli.** Profil yönlendirmesi ve tarayıcıda devam deneyleri geçti. Normal sohbet ucunda başka kişiye ait iki alanı doğrulanmış gösteren ve metinden kimlik numarası üreten bir karşı örnek var. Büyük arşivlerde kişi bütçesinin dışında kalan bir başlangıç taraması da sürüyor.

## 1. Kimlik numarası olmayan belgeden TCKN üretiliyor

Geçici katalogda indekslenmiş tek sentetik satır kullandım. Sütunlar sırasıyla Personel = Deniz Kaya, Amir = Can Demir, Amir Doğum Yeri = TESTKENT, Amir Net Ücret = 8888 TL. Kimlik sütunu yok. Normal POST /api/assistant/stream isteğinde “deniz kaya ve can demir kimdir, bilgilerini alt alta yaz.” dedim. Deniz için “T.C. Kimlik No: TESTKENT” döndü. Genel durum partial olsa da Deniz satırı kaynakla doğrulanmış ve kapsamda bir kişi tam kanıtlı sayıldı.

- services/person_field_table_service.py içindeki _evaluate_person_row ilk mevcut profil iddiasını field_value olarak saklayabiliyor. render_markdown_profiles (yaklaşık satır 4211) tc_kimlik_no listesi boşken doğrulanmış satırın bu değerini TCKN olarak basıyor.
- Profilde her alanı kendi tipli ve kaynaklı değerinden üret. Tarih, yer, görev, SGK ve ücret kimlik alanına taşınamasın. Aynı ilkeyi kayıtlı işin devamında, sohbet metninde ve kapsam hesabında uygula. Alan doğrulamasında mevcut 008 TCKN kurallarını kullan.
- Kabul deneyi olarak yalnız görev içeren bir kayıt, yalnız ücret içeren bir kayıt, dokuz haneli SGK kaydı ve gerçekten doğrulanabilen kimlik içeren bir kayıt kullan. Her biri için kullanıcıya gösterilen alanı ve kapsamı denetle.

## 2. Aynı satırdaki ikinci kişinin bilgileri birinci kişiye bağlanıyor

Aynı deneyde Deniz için “Doğum Yeri: TESTKENT” ve “Bordro / Ücret: 8888 TL (Amir Net Ücret)” yazıldı. Amir rolündeki Can için kayıt gösterilmedi. Bu hata TCKN metnindeki hatadan bağımsız. TCKN satırını kaldırmak, ücret ve doğum yeri sızıntısını çözmez.

- _extract_profile_claims_from_doc ve _classify_profile_attribute_label içinde kişi + rol + alan + kaynak konumunu birlikte çöz. 008'deki sütun sahipliği mantığını profil alanlarına uygula. Metin, hücre ve metne dönüştürülmüş tablo yollarında aynı kaynak sınırlarını koru. Bir roldeki isim ile o role ait alan açıkça eşleşiyorsa doğru profile yaz. Belirsizse kullanıcıya belirsiz olarak bildir.
- services/answer_validation.py içindeki detect_person_profile_attribution_errors kaynakları topluca metne çeviriyor. Uzunluk ve baba adı denetimleri tek başına bordro satırının kime ait olduğunu veya SGK alanının kimlik olarak çevrildiğini kanıtlamıyor. İddia ve kaynak kişi/alan/konum eşleşmesini üretim ve son doğrulama boyunca koru. Reddedilen iddia, doğrulandı rozetini veya tam profil sayacını yükseltmesin.
- İki kişi, ters sütun sırası, aynı soyadı ve iki farklı döneme ait ücretlerle normal sohbet ucundan sınayın. Kaynak sayfası/hücre, değer ve kişi birlikte doğru olmalı. Senaryoyu açık TCKN tablosu regresyonuyla birlikte çalıştırın.

## 3. İlk kişinin araştırmasından önce tüm arşiv okunuyor

_build_run_index_cache (services/person_field_table_service.py, satır 3537) her iş için erişilebilen yayımlanmış belgeleri dolaşıyor. Her belge için tam kanonik metni ve ilk 500 hücreye kadar içeriği okuyor. Ham ve katlanmış metinleri bellekte tutuyor. stream_execute bu hazırlığı kişi işçisi ve onun periyodik akış bildirimlerinden önce çağırıyor. max_docs_per_person ve person_budget_seconds bu okuma maliyetini sınırlamıyor. Bu, saha zaman aşımı için somut bir risk. Paylaşılan eski istekte dört dakikanın hangi aşamada geçtiğini gösterecek iz bulunmuyor.

- Açık doc_id için doğrudan yayımlanmış sürümü aç. Diğer adayları indeksli kişi/ad aramasıyla getir, gerekli içerikleri aday seçildikçe oku. Ortak belgenin önbelleğini sürüme bağla ve bellek kullanımını sınırla. Her kişinin kendi aramasını, bütçesini ve tamamlanan işini koru.
- Aday keşfi dâhil uzun aşamalarda durumu bildir ve kesme isteğini işle. Kopma sonrası aynı işten devam, açık iptalde cancelled, çift devam isteğinde tek etkin işçi kuralları korunmalı.
- Yavaş ve alakasız çok sayıda belgeyle normal akışta ilk olay, ilk kişi ilerlemesi, en uzun olaysız süre, tam okunan belge sayısı ve iptal gecikmesini ölç. Doğrudan atanan bir belge için tüm ilgisiz belgelerin gövdesi açılmamalı. İlk kişideki kaynak çelişkisi kalan 11 kişiyi engellememeli.

## Neleri yeniden doğruladım?

- tests/test_multi_person_profile_010.py tek başına 5 passed (13,43 sn). Açık 008 tablo talebi ve tek kişilik ayrıştırma, çok satırlı/tek satırlı liste, kişi bütçesi, tarayıcıda kopma/yenileme/devam/iptal ve eşzamanlı devam korumasının mevcut senaryoları geçti.
- Kalan dokuz regresyon paketi ayrı koşumda 92 passed, 2 warnings (135,28 sn). Toplam 97 başarılı test var. Yukarıdaki karşı örnek mevcut testlerin dışında.
- test_03 ikinci turdan önce önceki kullanıcı ve asistan mesajlarını katalogdan elle ekliyor. Ayrıştırma için yararlı ama iki gerçek isteğin beraber çalıştığını göstermiyor. Aynı chat ID üzerinden önce iki kişilik gerçek profil isteğini, sonra “bu tarzda” ile 12 yeni kişilik gerçek isteği sırayla gönderin. İki liste biçimini deneyin. Önceki biçim korunsun, eski kişiler/değerler taşınmasın. Her yeni kişinin adı, doc_id ve kendi SGK/tarih ipuçları doğru satırda kalsın.

## Pilot dosyaları ve veri sınırı

İnceleme sırasında work/iz-test-eg2.db için gözlenen ana dosya boyutu 3.394.117.632 bayttan 3.394.318.336 bayta çıktı. Son yazma zamanı da değişti ve WAL dosyası mevcuttu. Yazan süreci bu ölçümle belirleyemedim. Bunu testlerin pilotu değiştirdiğinin kanıtı olarak sunamam. Aynı şekilde inceleme süresince “sıfır değişiklik” onayı da veremem. Gözlenen Qdrant storage.sqlite boyutu ve yazma zamanı aynı kaldı. Bu ölçüm koleksiyonun tamamının içerik karşılaştırması değildir.

Karşı örneğim geçici katalog ve sentetik değerlerle çalıştı. 010 testindeki ve raporundaki örneklerde olaydan alınmış gerçek kimlik numarası saptamadım. Bu inceleme tüm proje için kişisel veri envanteri değildir. Yeni deneyleri canlı pilot dizinlerine yazma erişimi bulunmayan izole bir test ortamında yürütün. SQLite, Qdrant ve alt süreçlerin çözümlenen yollarının geçici dizinlerde olduğunu raporlayın. Pilot açıkken dosya zamanına dayanarak testlerin sebep olduğu veya olmadığı sonucunu çıkarmayın.

## Teslim

Bu üç düzeltmeyi ve iki gerçek turlu kabul deneyini tamamlayın. Önce/sonra sonuçlarını, hata anındaki kişi ve alan durumlarını, kapsam sayaçlarını, akış sürelerini, izole yolları ve regresyon komutlarını koordinasyon/010-RAPOR.md sonuna ekleyin. Yeniden inceleme isteyin. 007 ve saha kurulumu kapsam dışıdır.

## Güncel kabul kararı · Bölüm 6 sonrası · 26 Kasım 2026

**010 açık.** İlk incelemedeki TESTKENT değerinin TCKN olarak gösterilmesi ve amire ait doğum yerinin personele verilmesi, özgün örnekte düzelmiş. Aynı oturuma iki gerçek POST gönderen test iki liste biçimini de kapsıyor. Belge gövdelerini peşinen yükleyen önbellek kaldırılmış. Aşağıdaki bulgular güncel sürümde ayrı sentetik deneylerden elde edildi.

### 1. Bordroda tutarın para birimi başka kişiden geliyor

Normal POST /api/assistant/stream üzerinden geçici katalogda iki kişinin profili istendi. Tek satırda Personel = Deniz Kaya, Amir = Can Demir, Personel Net Ücret = 1000, Personel Para Birimi = TL, Amir Net Ücret = 9000, Amir Para Birimi = EUR verildi. İki ücret de EUR olarak sunuldu. Deniz için beklenen 1000 TL. Yanıtta “kısmi kanıt” yazması hatalı para biriminin gösterilmesini engellemedi.

services/person_field_table_service.py içinde _extract_tabular_row_profile_claims her ücretin tutarını rolüne bağlıyor, ancak row_currency (satır 1609) satırdaki son para birimini bütün tutarlara ekliyor. Dönem de satır düzeyinde seçiliyor. Tutar, dönem ve para birimini ait olduğu ücret/sütun grubu ve kişiyle birlikte çözün. Açıkça ortak bir birim varsa kullanın. Birim belirsizse belgede görülen tutarı koruyup belirsizliği belirtin. İki rol ve iki para birimiyle sütunların her iki sırasını, farklı dönemleri ve kanıt hücrelerini normal sohbet çıktısı üzerinde doğrulayın.

### 2. Adı yalnızca hücrelerde geçen kişi Türkçe harfler nedeniyle kaçırılıyor

010 testlerindeki hücre kaydı oluşturma yardımcısıyla geçici katalogda Kayit1.xlsx adlı bir belgeye “Ad Soyad = Şükrü Çağlar, Görev = Teknisyen” eklendi. Dosya adında kişi adı, belgede aranabilir metin parçası yok. Normal iki kişilik profil isteğinde bu kişi için kapsam boş ve durum “incelenen kaynaklarda bulunamadı”. Aynı yayımlanmış belgeyi ID üzerinden okuyup profil çıkarıcısına verince görev alanı bulundu. Bu, aday keşfi ile alan çıkarımı arasındaki farkı gösteriyor.

_find_candidate_doc_ids_for_person aranan ismi _fold ile sukru/caglar biçimine getiriyor. CatalogModel.search_cells_doc_ids ise saklanan hücre üzerinde SQLite LOWER ve LIKE kullanıyor. Aynı sentetik katalogdaki katı hücre sorgusu boş döndü. Aranan ve indekslenen değere aynı Türkçe normalizasyonunu uygulayın. Geçmiş sürümlerle oluşturulmuş kataloglar için geçişi de sınayın. doc_id ve dosya adından yardım almadan, Türkçe ve ASCII yazılmış sorguların doğru kişi için aynı kanıta ulaştığını gösterin.

Bu sorgunun EXPLAIN QUERY PLAN çıktısında “SCAN cl USING INDEX idx_cells_doc_version” görüldü. Sorgudaki %sözcük% koşulu hücreleri kişi adına göre doğrudan bulmuyor. Rapordaki 36 alakasız belge deneyi tam gövde okumasını ölçüyor. Yoğun hücre tablolarında taranan SQL kayıtlarını veya sorgu sırasında iptal gecikmesini ölçmüyor. Türkçe ad düzeltmesini mevcut katalogda kullanılabilecek aranabilir bir indeksle ele alın. Çok sayıda alakasız hücre ve 12 kişiyle sorgu planını, ilk kişi süresini ve iptal gecikmesini raporlayın. Saha arşivinde performans ölçümü yapılmadı.

### 3. Kaynak konumunda Excel satırı bir fazla

Aynı normal sohbet çıktısında kaynak “Liste · Satır 3 (C2)” ve “Liste · Satır 3 (E2)” olarak gösterildi. models/extractor_model.py Excel ve CSV satırlarını 1'den sayıyor. Profil oluşturucu kaynak metnine r_idx + 1 yazıyor. Değerin bulunduğu hücre adresini esas alarak satırı gösterin. Geçerli hücre adresi bulunmayan kayıtlar için ilgili kaydın koordinat düzenini koruyun. Gerçek bir çalışma kitabının ikinci satırından alınan ücretin kaynak etiketini, reddedilen bir alanın konumunu ve 008 kimlik tablosu konumunu test edin.

### Yeniden teslim

İki yeni E2E örneği 010 test altyapısını kullanarak doğrudan normal sohbet ucunda çalıştırıldı. Belgeler sentetik, SQLite ve Qdrant geçici dizinde. Okuma deneylerinde canlı arşiv kullanılmadı. Yeni deneylerde, önceki raporda belirtilen Python yazma koruması etkinleştirildi. Koruma bir Python kancasıdır. Dosya sisteminin tamamı için bağımsız bir erişim denetimi anlamına gelmez.

Bu üç düzeltmenin önce/sonra yanıtlarını, arama planını, kaynak konumlarını ve izole regresyon sonucunu 010-RAPOR.md sonuna ekleyip yeniden inceleme isteyin.

### Bağımsız regresyon sonucu

10 paketi Python yazma koruması etkin halde birlikte çalıştırdım. 010'un sekiz testi geçti. Toplam sonuç 97 passed, 3 failed, 2 warnings (246,06 sn). Başarısız üç testi localhost için NO_PROXY ayarıyla ayrı çalıştırdım. Üçü de tekrar sunucu hazırlık aşamasında zaman aşımına uğradı (51,94 sn). Bunlar test_lock_shutdown_concurrency_009.py içindeki test_009_part4_windows_subprocess_single_double_ctrl_c_and_restart_recovery ile test_stream_hang_and_followup.py içindeki test_real_uvicorn_followup_after_failed_turn_and_asgi_security_headers ve test_client_disconnect_propagates_cancel_event_and_unblocks_followup testleri. Üçü de sınayacağı kapanış/takip davranışına ulaşamadı. Ortam etkisi ile ürün hatasını ayıracak veri henüz yok. İzole koşumda /api/status yanıt süresini, durum kodunu ve alt süreç çıktısını kaydederek rapordaki 100/100 ile farkı açıklayın.

## Güncel kabul kararı · Bölüm 7 sonrası · 26 Kasım 2026

**Bölüm 6 sonrasındaki üç bulgu düzeltildi. 010, bordro tutarının işareti ve baştaki para birimi için açık kalıyor.**

### Bağımsız doğrulama

On paketi geçici kataloglarla, rapordaki Python yazma koruması ve localhost için NO_PROXY ile birlikte çalıştırdım. Sonuç 103 passed, 2 warnings in 171.68s. Daha önce sunucunun hazır olmasını beklerken takılan üç test de geçti. Kapalı port için /api/status testi başarılı. Bu koşum geçmişteki Ollama sürecinin durumunu geriye dönük kanıtlamaz.

Kişi ve amir için farklı birim/dönem, ters sütun sırası, ortak ve belirsiz birim, Türkçe ve ASCII adla yalnız hücrelerden keşif, eski katalogda indeks doldurma, Excel satır adresi ve iki gerçek sohbet turu mevcut kabul örneklerinde geçti.

### Kalan bulgu · Bordroda kaynak tutarın anlamı değişiyor

1. Gerçek bir openpyxl dosyasında Liste sayfasına iki kişi ve sentetik kimlikleri yazıldı. C2 sayısal hücresinde -1000.5, D2'de TL, sonraki kişide ise 9000 ve EUR vardı. Ürünün ExtractorModel bileşeniyle dosyayı çıkarıp geçici kataloğa ekledim. Normal POST /api/assistant/stream ile iki kişiyi sorduğumda ilk satır **1000.5 TL** olarak basıldı. Kaynak adresi doğruydu (C2, D2). Sonuç completed, coverage.verified=True, profile_complete_count=2 oldu. Kaynakta bulunan eksi işaretinin kaybı doğrulama kapısından geçti.
2. Ayrı bir sentetik indeksli hücre deneyinde metin hücresi “-1.000,50 TL” yine pozitif gösterildi. “€9000” metni ise “9000 (Amir Net Ücret · para birimi belirsiz)” oldu. Birim kaynağın içinde açık.
3. services/person_field_table_service.py içindeki _clean_profile_value_for_field, bordro_ucret dalında sayıdan başlayan arama yapıyor ve sonrasındaki birimi yakalıyor. _extract_inline_currency ile son biçimlendirme aynı para değerini farklı kurallarla çözümlüyor. Kaynak hücresinin işaretini ve birimini kullanıcıya gösterilene kadar koruyun. Okunamayan veya çelişkili değer için doğrulandı sonucunu engelleyin.
4. Kabul deneyi için gerçek .xlsx içindeki negatif sayısal hücre + ayrı TL sütunu, negatif Türkçe biçimli metin, başta € bulunan tutar ve pozitif kontrol satırını aynı sohbet yolundan sınayın. Çıktının kişi, işaret, tutar, birim ve kanıt hücrelerini birlikte denetleyin. Doğru okunmuş negatif tutar da doğrulanabilmeli. Artıya çevrilmiş bir tutar doğrulamayı geçmemeli.

### Saha ölçeği için not

models/catalog_model.py içindeki _ensure_cells_search_index mevcut indekste eksik satır aramasını katalog açılışında atomic işlem içinde yürütüyor. İndeks eksiksizse bütün hücrelerin eşleşmesi denetleniyor. 5.760 hücrelik arama deneyi, büyük arşivde yeniden açılış sırasındaki yazıcı kilidi süresini ölçmüyor. Saha kurulumundan önce bu süreyi temsili bir kopyada ölçmek yerinde olur. 010 kapanışı için istenen düzeltme bordro tutarıdır.

### Antigravity teslimi

Bordro bulgusunu önce yeniden üretin, dar kapsamlı düzeltmeyi uygulayın ve normal sohbet çıktılarıyla önce/sonra farkını 010-RAPOR.md dosyasına ekleyin. Mevcut izole 10 paketlik koşumu ve yeni regresyonu raporlayıp yeniden inceleme isteyin.

## Güncel kabul kararı · Bölüm 8 sonrası · 26 Kasım 2026

**010 açık.** Bölüm 7 sonrasında bildirilen işaret ve baştaki para birimi gösterim hataları kabul örneklerinde düzelmiş. Tek kanıtlı negatif tutarın işareti değiştirilince yeni doğrulama testi bunu yakalıyor. Aynı kişi ve belgede eşit büyüklükte, ters işaretli iki dönem olduğunda son doğrulama yanlış iddiayı kabul ediyor.

### Bağımsız karşı örnek

Geçici SQLite ve Qdrant ile gerçek bir .xlsx oluşturdum. ExtractorModel ile çıkarılan parça ve hücreleri kataloğa yazdım. Aynı kişiye ve aynı ücret alanına ait Ocak için C2 = -1000.5 TL, Şubat için C3 = +1000.5 TL ekledim. İkinci kişiye +9000 EUR verdim. Normal POST /api/assistant/stream iki kişinin profilini çıkardı.

| Deney | Ocak C2 | Şubat C3 | Son durum | Tam profil |
|---|---:|---:|---|---:|
| Normal sohbet, değiştirilmemiş veri | -1000.5 TL | +1000.5 TL | completed, verified=True | 2/2 |
| Yalnızca Ocak iddiasındaki eksi işareti kaldırıldı | +1000.5 TL | +1000.5 TL | completed, verified=True | 2/2 |

İkinci deneyde normal akışın ürettiği satırları bellekte kopyaladım. Tek bir iddia değerini değiştirip ürünün _build_final_payload metodunu yeniden çağırdım. Kanıt metni, belge sürümü, kaynak hücreleri, dönemler ve asıl Excel dosyası aynı kaldı. Yanlış Ocak tutarı hâlâ C2'ye atıfla sunuldu. Gözlenen hata son doğrulama kapısında. Normal sohbet bu deneyde kendiliğinden işaret kaybetmedi.

### Neden ve kabul ölçütü

- services/answer_validation.py içinde detect_sign_inversions mutlak tutar için bütün kanıtlarda görülen işaretleri bir araya getiriyor. Profil doğrulaması kişi ve belge filtresi uygulasa da aynı belgenin satır ve dönemlerini ayırmadan destek arıyor. Şubat satırının pozitif değeri Ocak iddiasını doğrulayabiliyor. Aynı dosyada farklı hücrelere ait aynı büyüklükteki iki tutar normal bir bordro girdisidir.
- Yapılandırılmış profil iddiasını atıf yaptığı yayımlanmış sürüm, sayfa adı, ücret hücresi ve varsa dönem/birim hücreleriyle ilişkilendirin. İşareti ve tutarı kendi kaynak değerinden doğrulayın. Kaynak bağı korunmamışsa bu iddiayı tam doğrulanmış saymayın. Oluşturulan iddiadan yeniden “kanıt değeri” üretmeyin. Aynı belgenin doğru diğer dönemi ve diğer kişi güvenilirliğini korumalı.
- Mevcut tek satırlı deneyin yanına yukarıdaki iki dönemli gerçek çalışma kitabını ekleyin. Normal sohbetin doğru iki tutarla completed olduğunu doğrulayın. Sonra yalnızca Ocak iddiasını değiştirerek aynı nihai üretim yolunda partial, coverage.verified=False ve bu iki kişili örnekte profile_complete_count=1 bekleyin. İkinci kişinin satırı tam kalmalı. Aynı büyüklükteki tutarların bulunması başlı başına red nedeni olmamalı.
- Bu dar düzeltmenin önce/sonra çıktılarını ve izole regresyonu 010-RAPOR.md sonuna ekleyip yeniden inceleme isteyin.

## Güncel kabul kararı · Bölüm 9 sonrası

Bağımsız koşumda 10 regresyon paketi ve test_stage1_response_contract.py birlikte 112 passed, 2 warnings (180,53 sn) verdi. 010'un 13 testi de bu sayıya dahil. test_13 normal iki dönemi 2/2 kabul etti. Yalnızca Ocak eksisi kaldırıldığında aynı nihai üretim yolunda 1/2 ve partial döndü. Diğer kişi doğrulanmış kaldı.

**Ocak/Şubat işaret bulgusu kapandı. 010 genel kabulü, iki desteklenen kaynak biçiminde doğru bordro verisinin reddedilmesi nedeniyle açık.** Yeni bulgular normal sohbet ucundan geldi. Yanıtları veya üretilen iddiaları elle değiştirmedim.

### Karşılaştırmalı deney

openpyxl ile iki kişilik geçici bir bordro oluşturdum. Kimlik alanları sentetikti. Birinci kişide C2 = -1000.5, D2 = TL, ikinci kişide C3 = 9000, D3 = EUR vardı. Dosyayı ExtractorModel ile okuyup geçici kataloğa ekledim. Her deneyde aynı soruyu POST /api/assistant/stream üzerinden sordum.

| Kaynak | Beklenen | Gözlenen sonuç |
|---|---|---|
| Bordro.xlsx, olağan A1 adresleri | İki kişinin tutarı ve birimi doğrulanır | completed, verified=True, 2/2 |
| Bordro_2026-01.xlsx, aynı hücreler, ayrıca dönem sütunu yok | Dosya adından alınan dönemin dayanağı korunur | Ocak dönemi iki iddiaya eklendi, sonra ikisi de dönem uyuşmazlığı gerekçesiyle reddedildi. partial, verified=False, 0/2 |
| Bordro.xlsx, A1 adresi boş, sıfır tabanlı indeksler | Ücretle birlikte yan hücredeki birim de bulunur | Tutarlar doğru gösterildi. TL ve EUR için kaynak uyuşmazlığı, partial, 0/2 |
| Bordro.xlsx, A1 adresi boş, bir tabanlı indeksler | Aynı sonuç doğru satırdan doğrulanır | Kaynak satırında kişinin olmadığı bildirildi. partial, 0/2 |

Son iki deney eski katalog biçimini temsil etmek için çıkarılmış hücrelerin adres ve indeks düzeni geçici katalogda oluşturularak yapıldı. Canlı veri kullanılmadı.

### 1. Dosya adından türetilen dönem

Çıkarıcı dönem sütunu bulunmadığında dosya adındaki 2026-01 değerini kullanıyor. _verify_bordro_claim_against_published_source aynı kontrol için katalog kaydından name okuyor. Deneyde bu alan None, file_name ise Bordro_2026-01.xlsx idi. Son yanıt ayrıca 2026 sayısı için eksik kanıt uyarısı verdi. Dosya adı dönem için kullanılacaksa yayımlanmış belgeye ait bu metadata hem hücre doğrulamasına hem son yanıt doğrulamasına ulaşmalı. Kullanıcı kaynakta dönemin dosya adından geldiğini görebilmeli. Hücreye yazılmış açık dönem önceliğini korumalı.

### 2. A1 adresi bulunmayan eski hücrelerde satır ve yardımcı hücreler

get_cells_for_claim_verification ile _verify_bordro_claim_against_published_source R2C3 benzeri adresler için hem ilgili indeksi hem bir önceki indeksi aday kabul ediyor. Bir tabanlı örnekte önceki satır seçilebiliyor. Ayrıca doğrulama sırasında birim/dönem yardımcı hücrelerine erişim A1 adresleri üzerinden yürütülüyor. Sıfır tabanlı örnekte ücrette yalnız R2C3 kaynak gösterildi ve ayrı birim hücresinin bağı kayboldu. Üretim ve doğrulama aynı satır/sütun düzenini kullanmalı. Ücret ve yardımcı hücrelerin gerçek katalog kimliklerini veya kesin koordinatlarını birlikte taşıyın. Yanlış komşu satırı kabul ettirerek kısmi sonucu kaldırmayın.

### Teslim ölçütü

Tablonun dört satırını izole ortamda normal sohbet üzerinden doğrulayın. Kaynaktan gelen işaret, tutar, birim ve varsa dönem korunarak 2/2 elde edilmeli. Yanlış satır, değiştirilmiş işaret ve yanlış dönem için test_13'ün partial ve 1/2 güvencesi sürmeli. Önce/sonra çıktılarını ve regresyonu 010-RAPOR.md sonuna ekleyin.

## Güncel kabul kararı · Bölüm 10 sonrası

Bağımsız izole koşumda 11 paket birlikte 113 passed, 2 warnings (187,87 sn) verdi. 010'un 14 testi buna dahil. test_14 standart ve A1 adresi eksik iki koordinat düzeninde 2/2 sonucunu, yardımcı hücre bağlarını ve bozulmuş kayıtların reddini doğruladı. test_13 Ocak işareti değiştiğinde yalnız ilgili kişinin kısmi kaldığını doğruladı.

**Bölüm 9'daki iki bulgu kapandı. 010 kabulü için kalan bulgu, dosya adında birden fazla farklı dönem bulunması.** Böyle bir dosyada satırın dönemi ayırt edilemiyorsa asistan ilk ayı seçiyor ve doğrulanmış olarak gösteriyor.

### Normal sohbetten bağımsız deney

openpyxl ile üretilen gerçek çalışma kitaplarını ExtractorModel üzerinden geçici kataloglara yükledim. Her durumda aynı iki sentetik kişinin ücretini (−500 TL ve 800 EUR) normal POST /api/assistant/stream üzerinden sorguladım. İşaret, tutar, birim ve kişi hücreleri aynıydı.

| Dosya adındaki aylar | Hücredeki dönem | İki kişi için sonuç |
|---|---|---|
| Yalnız 2026-01 | Yok | Ocak, “dosya adından”, 2/2 doğru |
| Yalnız 2026-01 | 2026-02 | Şubat, açık hücre kanıtı, 2/2 doğru |
| 2026-01 ve 2026-02 | Yok | Her iki kişi de Ocak, completed, verified=True, 2/2, uyarı yok |
| 2026-02 ve 2026-01 | Yok | Her iki kişi de Şubat, completed, verified=True, 2/2, uyarı yok |
| 2026-02 ve 2026-01 | 2026-01 | Ocak, açık hücre kanıtı, 2/2 doğru |

İki aylı örnekte dosya adı Bordro_2026-01_2026-02.xlsx idi. Dosya adındaki sıra satırın hangi aya ait olduğunu kanıtlamıyor. Her iki yanlış sonuçta da tutarlar doğru kaldı.

### Neden ve dar kapsamlı teslim ölçütü

services/person_field_table_service.py içinde _extract_profile_claims_from_doc, _verify_bordro_claim_against_published_source ve _build_final_payload dosya adını ilk eşleşmeyi alan re.search ile yorumluyor. Üretim ve doğrulama aynı ilk ayı seçiyor.

Yayımlanmış dosya adından dönem adaylarını ortak bir yordamla çıkarıp normalize edin ve farklı ayları sayın. Tek farklı ay varsa mevcut “dosya adından” davranışını koruyun. Birden fazla farklı ay varsa hücre veya sütun başlığı satırın dönemini açıklıyorsa bu kanıtı kullanın. Açık satır kanıtı yoksa doğru tutarı, birimi ve kaynağını koruyun, dönem belirsizliğini kullanıcıya gösterin ve kişiyi tam kanıtlı saymayın. Başka bir kişinin açık dönemi ve doğrulanmış durumu korunmalı.

Kabul için iki aylı dosyayı her iki sırada normal sohbetten sınayın. Belirsiz iki satırda beklenen partial, verified=False, 0/2; biri hücreyle doğrulanmışsa 1/2. Aynı ayın iki kez yazıldığı dosyada tek farklı ay kuralı geçerli olmalı. Mevcut test_13 ve test_14 güvencelerini koruyun. Önce/sonra sonucu ile izole regresyonu 010-RAPOR.md sonuna ekleyin.

## Nihai kabul kararı · Bölüm 11 sonrası

**010 kabul edildi ve kapatıldı.** Bölüm 10 sonrasındaki son bulgu giderildi. Kod incelemesinde dosya adındaki dönemlerin ortak resolve_filename_period yordamıyla normalleştirilip tekilleştirildiği, profil üretimi ve son doğrulamanın bu bilgiyi kullandığı görüldü.

| Normal sohbet ucundan sınanan durum | Doğrulanan sonuç |
|---|---|
| İki farklı ay, satırda veya başlıkta dönem yok | Her iki ay sıralamasında da tutar, birim ve kaynak hücreleri korundu. İki kişi için “dönem belirsiz”, partial, verified=False ve 0/2. |
| İki farklı ay, yalnız bir kişinin dönem hücresi dolu | Açık dönemli kişi tam, diğer kişi kısmi. Toplam 1/2. |
| Aynı ay dosya adında iki kez | Tek dönem, “dosya adından”, completed ve 2/2. |
| İki farklı ay, ücret sütunu başlığı dönemi açıklıyor | Başlıktaki dönem kullanıldı. completed ve 2/2. |

Bağımsız koşumda geçici SQLite ve Qdrant ile, ro_guard ve yerel NO_PROXY ayarı altında 11 paket birlikte **114 passed, 2 warnings in 197.57s** verdi. 010'un 15 testi bu toplama dahil. test_13 ve test_14, işaret değişikliği ve yanlış komşu satır bağının reddini ve diğer kişinin korunmasını yeniden doğruladı. İki uyarı Starlette test istemcisi ve fitz bağımlılıklarından geldi.

Ek yordam deneyinde Aralık 2026 ve Ocak 2027 her iki sırada iki ayrı dönem olarak kaldı. Şubat_2026 ile 202602 ise her iki sırada aynı döneme indirgendi. Bu kabul, 010 görevindeki sentetik arşiv ve uygulama akışı ölçütlerini kapsar. Canlı 400 GB arşivde saha ölçümü yapılmadı. 011 ayrı görev olarak izlenir.
