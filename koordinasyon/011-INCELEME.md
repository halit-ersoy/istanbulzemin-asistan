# 011 kabul incelemesi

**Yeniden teslim için güncel mimari ölçüt.** Aşağıdaki üç bulgu geçerlidir. Çözüm, 011-GOREV.md içindeki “Mimari karar · Sohbeti seçili model yönetir” bölümüne göre uygulanacaktır. Önceki “alt soruya bağlayın” ve “kanıt yetersizse araştırın” ifadeleri istenen sonuçları anlatır. Alt soruyu, araştırma yolunu, arama terimlerini ve sonraki adımı seçili model üretir. Kod araç çağrısının yetkisini, parametrelerini ve kaynak bağlarını denetler. Statik niyet dallarına yeni kalıp eklemek bu görevi kapatmaz. Gerçek modelin normal sohbetten verdiği eylem ile yürütülen aracın eşleşmesi kabulde incelenecek.

Bağımsız izole regresyon sonucu: 9 paket, 89 passed, 2 warnings in 121.76s. 011’in dokuz kabul testi bu sayıya dahil. Uyarılar Starlette test istemcisi ve fitz bağımlılıklarından.

**Karar — Düzeltme gerekli.** Genel araştırma normal sohbet ucuna bağlanmış. Planlama, saat, kişi araştırması ve arşivden web'e geçiş için çalışan örnekler var. Aşağıdaki üç bulgu görevin kaynak seçimi, eksiksizlik ve kamusal terimlerle arama ölçütlerini etkiliyor.

## 1. Web sorgusu araç sınırında denetlenmiyor

Geçici katalog, kontrollü sağlayıcı ve çağrıları kaydeden sahte web aracı ile normal POST /api/assistant/stream üzerinden “Bursa Çınar Müzesi nerede ve bizim İÇ-ÖRNEK-77 kodlu teklifimizde bu yer için ne tutar yazıyor?” diye sordum. Sağlayıcı tüm kullanıcı mesajıyla web_search önerdi. Web aracına teklif kodu ve kurumsal alt soru dahil mesajın tamamı ulaştı. Deneyde dış istek yapılmadı. Bu, modelin olası bir araç tercihine karşı uygulamanın davranışını ölçer.

GeneralAssistantService._run_tool içindeki web_search kolu web izni ve archive_only kontrolünden sonra args.query değerini doğrudan web sağlayıcısına iletiyor. Otomatik arama dalında temiz bir sorgu kurmak, modelin seçtiği araç yoluna aynı güvenceyi sağlamıyor. Web'e giden her sorguyu izinli kamusal alt soruya bağlayın. Kurumsal alanlar ve arşiv alıntıları dışarı taşınmasın. Ölçüt: sahte sağlayıcı tam mesajı önerse bile web aracının aldığı sorguda yalnız kamusal hedef ve gerekli özellik bulunmalı. Kamusal alt soruyu araştırmaya devam edin. Yalnız arşiv isteklerinde çağrı sayısı sıfır kalmalı.

## 2. Hedef eşleşmesi, sorunun cevaplandığına kanıt sayılıyor

Bursa Çınar Müzesi sentetik bir test varlığıdır. Açılış yılı soruldu. Aynı isimli arşiv belgesinde envantere giriş tarihi 2022 idi ve açılış tarihinin bilinmediği açıkça yazıyordu. Kontrollü web kaynağında ise istenen açılış yılı vardı. Kontrollü sağlayıcı önce arşivi aradı, sonra “Açılış yılı hakkında yeterli kayıt bulamadım.” dedi. Sonuç completed, coverage.verified=True, web çağrısı sıfır. Ayrı boş arşiv deneyinde web aracının döndürdüğü aynı isimli sayfada yalnız kartpostal satışı vardı. Aynı çekimser cevap yine completed / verified=True oldu.

Karşılaştırma için aynı arşiv senaryosunu yerel Qwen ve kontrollü web ile de çalıştırdım. O koşumda model web aracını kendisi seçti, sentetik 1981 cevabını doğru verdi. Sonucun tek model kararına göre değişebilmesi, uygulamanın kanıt kontrolünü önemli kılıyor.

_sq_archive_sufficient tarih sorusunda herhangi bir yıl veya “tarih” sözcüğüyle yetinebiliyor. _matching_web_evidence_for_sq hedef sözcüklerini denetliyor ama sorulan alan ve olay türüne yanıt aramıyor. _resolve_sub_questions_and_verify içinde yeterlilik ve sonucu destekleyen kaynağı seçme ayrı gerçekleşiyor. Aynı iddiayı destekleyen pasajı hem karar hem son kaynak listesi için kullanın. Kaynak olayı açıklamıyorsa web açıkken eksik kamusal alt soruyu araştırın. Orada da yanıt yoksa partial/verified=False üretin. Modelin “bulamadım” yanıtıyla tamamlandı rozeti çelişmesin. Yeni kanıt gerçekten varsa soruyu o kanıtla yanıtlayın. Rapordaki Bornova örneğinde de yalnız nihai iddiaları destekleyen kayıtları kanıt listesine koyun.

## 3. Bir turdaki ikinci iş veya ikinci hedef kayboluyor

- “İstanbul’da şu an saat kaç ve Bursa Çınar Müzesi nerede?” → tek hedef Europe/Istanbul, yalnız saat/tarih yanıtı, completed ve verified=True. Müze için araç çağrısı veya eksik bildirimi yok.
- “Bursa Çınar Müzesi nerede ve Edirne Taş Müzesi hangi yıl açıldı?” → web araması yalnız “Bursa Çınar Müzesi nerede tarihçesi”. Edirne hedefli arama yok. Kontrollü web boş döndüğünde planda tek alt soru kaldı. Aynı isimli ama açılış hakkında bilgi vermeyen bir Bursa sayfasıyla ayrı koşumda genel durum completed/verified=True oldu.

QueryPlannerService._decompose_sub_questions saat tespitinde tüm istek için erken dönüyor. Ayrıca tümceler ortak target_entity alabiliyor. Araçları ve hedefleri **alt soru başına** çözün. Tek adımlı saat yolu yalnız istek bütünüyle saat/tarihse çalışsın. Son durum her istenen alt sonuca dayansın. Bir hedef yeterli kanıta ulaştığında diğerinin eksiği görünür kalsın.

## Yeniden teslim

Bu üç deneyi gerçek sohbet ucunda ve raporda paylaşın. Arama parametreleri, alt sorular, kullanılan pasajlar, yanıt ve rozet aynı izde görülsün. Pozitif kontroller de ekleyin: doğru açılış yılı arşivdeyse sıfır web çağrısı; doğru web kaynağıyla tam yanıt; iki ayrı hedefe iki bağımsız kanıt. Sentetik sağlayıcı ile gerçek yerel model sonuçlarını ayrı verin. Eğitim gereksinimi bu bulgulardan çıkarılamaz.

İnceleme deneyleri geçici SQLite/Qdrant üzerinde Python ro_guard etkin halde yürütüldü. Bu turda Antigravity'nin geçmiş canlı web sonuçları veya pilot dosyalarının önce/sonra bütünlüğü bağımsız olarak yeniden ölçülmedi. Rapordaki Qdrant dizin zaman damgası tek başına içeriğin birebir aynı kaldığının kanıtı değildir.

## Güncel kabul kararı · Bölüm 10 sonrası · 26 Kasım 2026

011 açık. Normal POST /api/assistant/stream üzerinden geçici SQLite ve Qdrant ile yapılan bağımsız incelemede kontrollü 011 paketi 19/19 geçti. Gerçek qwen3.5:4b paketi 19,50 saniyede 2/3 geçti. Önceki 99 testlik birleşik koşum bu incelemede tekrarlanmadı.

1. **Dosya sözcüğü kullanıcının isteğini değiştiriyor.** “PDF ne demek?” sorusuna kontrollü model ilk turda “Portable Document Format.” dedi. Model iki defa çağrıldı. İkinci istemde kullanıcı dosya istemiş gibi run_python ile dosya üretmesi söylendi. Bu deneyde dosya oluşmadı. GeneralAssistantService.stream_run içindeki user_wants_file sözcük taraması ve nudge_python_pdf bu davranışı üretiyor (services/general_assistant_service.py, satır 2664, 2714, 1063, 3442). Dosya hedefini açık UI seçimi veya modelin yapılandırılmış eylemiyle taşıyın. Bir dosyanın gerçekten üretildiğini doğrulama güvencesini koruyun. PDF/Excel hakkında soru, dosya istemeyen düzenleme ve gerçekten PDF üretme isteklerini ayrı sınayın. Doğrudan geçerli cevap veren model ilk iki durumda dosya üretim talimatı almamalı.
2. **Devredilen kişi araştırması karma isteği erken bitiriyor.** İki sentetik kişi ve saat sorusunda kontrollü model tek dizide sırasıyla research_person_profiles ve get_current_time istedi. Bir model turu gerçekleşti. Kişi servisi kısmi sonuç verdi, saat aracı hiç çalışmadı. Powered by model seçimi mevcut olsa da stream_run içindeki alt servisin done olayını ileten break/return kalan çağrıları ve nihai birleştirmeyi kesiyor (satır 2925–2934 ve 3382). Aynı erken çıkış biçimini kullanan toplu araştırma ve belge yollarını da denetleyin. Alt görev çıktısını, kaynakları ve bekleyen soru kartını koruyun. Bağımsız eylemleri bitirip sonuçları modele verin, dış akışta tek nihai sonuç yayımlayın. Her iki araç sırası, ayrı model turları, kısmi kişi sonucu ve devam kartında saat sonucunun korunması için normal uçtan test ekleyin. Araç yürütme izini gerçekten gerçekleşen işlemlerden üretin.
3. **Canlı karma kabul tekrarlanamadı.** IZ_RUN_LIVE_QWEN=1 ile test_live_qwen_multi_target_clock_and_archive, “SPT darbe sayısı” ifadesinde completed beklentisinde kaldı. Tek arşiv sorusu ve kontrollü web + saat testi geçti. Bu gözlem önceki 3/3 koşumunu geçersiz kılmaz, aynı ifade için değişkenlik gösterir. Aynı soruyu ve doğal eşanlamlısını sabit veriyle birkaç kez çalıştırıp araç argümanı, sonuç, model cevabı ve rozet gerekçesini eşleyin. Eksiklik modelde mi doğrulamada mı ayırın. SPT'ye özel rota eklemeyin. Güncel sürümde aynı oturumda canlı takip isteğini ve gerçek web aracıyla kamusal sorguyu da deneyip erişim sonucunu ayrıca belgeleyin.

Yeniden teslimde Bölüm 11'e önce/sonra izlerini, başarılı/başarısız koşum sayılarını ve kalan sınırları ekleyin. Kontrollü web, gerçek web ve Ollama sonuçlarını ayrı belirtin.

## Güncel kabul kararı · Bölüm 11 sonrası · 26 Kasım 2026

**011 açık.** Kontrollü 011 paketi bağımsız koşumda 23 geçti, 1 uyarı (12,15 sn). Önceki dosya anahtar sözcüğü ve karma kişi/saat yürütme deneyleri geçti. Geçici katalog ve iki sentetik özlük belgesi kullanılarak üretim sohbet girişinde aşağıdaki ayrı hata yeniden üretildi.

1. Her belgede tek kişinin adı ve yalnız kendisine ait sentetik TCKN var. İki koşumda da aynı soru soruldu ve kontrollü model aynı research_person_profiles çağrısını yaptı. İlk koşumda nihai yanıtta iki değer doğru kişilere yazıldı. İkinci koşumda yalnız modelin son cümlesinde iki numaranın yeri değiştirildi. Her iki durumda da POST /api/assistant/stream çıktısı completed, coverage.verified=True oldu. İkinci yanıtta her iki kişi de yanlış kimlikle gösterildi.
2. services/general_assistant_service.py içindeki delegated_results and not standalone_lookup_or_clock_ran dalı (inceleme sırasında satır 3916) alt servisin doğruladığı sonuçla modelin yeniden yazdığı kişi/değer eşleşmelerini karşılaştırmıyor. Alt servisin başarısını son metnin doğruluğu olarak devralıyor. Doğrulanmış satırları doğrudan gösterme veya son metindeki her kişi–alan–değer bağını ilgili kaynak satırına doğrulatma yollarından uygun olanını seçin. Yanlış eşleşmeyi kullanıcıya doğrulanmış bilgi olarak aktarmayın. Akış önizlemesini ve kalıcı sohbet metnini de kontrol edin.
3. Pozitif ve negatif eşli testi, iki sentetik kişi ve iki farklı değerle normal sohbet ucuna ekleyin. Sıra değişip aidiyet korunduğunda geçmeli. Sahipler değişince yanlış eşleşme doğrulanmamalı. Eksik kişi ve farklı kişilerin aynı turda saatle birlikte sorulması da bu güvenceyi korumalı. Kullanıcı kelimelerine özel yönlendirme eklemeyin.
4. Bölüm 12'de düzeltme öncesi/sonrası gerçek dış yanıt ve rozeti yazın. Canlı test için 32 passed toplamı ile üç canlı testin tekil sonucunu komut ve test adlarıyla ayırın. Son kodda gerçek Qwen ve gerçek web ile normal uçtan kamusal bir sorgu deneyin; yalnız web aracının sorguyu yanıtlaması uçtan uca kanıt sağlamıyor. Önceki geniş koşum iki başarısız ve bir dışlanan dosya içeriyor; tekil tekrarları ayrı raporlayın. Bu incelemede geniş paket tekrarlanmadı; 127.0.0.1:11434 bağlantıyı reddettiğinden canlı Qwen yeniden ölçülmedi.

## Güncel kabul kararı · Bölüm 12 sonrası · 26 Kasım 2026

011 açık. Geçici SQLite/Qdrant ve kontrollü sağlayıcıyla normal POST /api/assistant/stream yolunda 011 paketi bağımsız koşumda 26 geçti, 1 uyarı (16,88 sn). Beş ek deneyde aynı iki sentetik özlük belgesi, aynı soru, aynı kişi araştırması kullanıldı. Yalnız sağlayıcının nihai cevabı değiştirildi. Her deneyde token önizlemesi, done ve sohbet yeniden okunarak kaydedilmiş asistan mesajı kontrol edildi.

| Deney | Gözlenen sonuç |
|---|---|
| İki kişi ve doğru numaralar, düz metin | completed, verified=True |
| Aynı metinde numaralar yer değiştirdi | needs_clarification, verified=False. Yanlış metin üç çıktıda da engellendi. |
| İki kişi sütun başlıklarında, TCKN satırındaki değerler doğru | completed, verified=True |
| Aynı tablo başlıkları korundu, yalnız iki değer yer değiştirdi | completed, verified=True. Yanlış tablo üç çıktıda da aynen yer aldı. |
| İki kişinin de kaydı varken yalnız birinci kişinin doğru değeri verildi | completed, verified=True. Eksik cevap üç çıktıda da aynen yer aldı. |

**1. Tablo aidiyeti.** services/answer_validation.py içindeki detect_person_row_attribution_errors, başlığında iki kişi olan tablonun değer satırına sütun sahipliğini aktarmıyor. Sütunlarda kişi gösterimi uygulamanın mevcut bir kullanıcı çıktı biçimidir. Boş hücreler dahil konumu ve alanı koruyarak doğrulayın veya güvenilir yapılandırılmış kişi/alan satırlarından tabloyu üretin. Modelin özgürce seçtiği araştırma yolunu koruyun.

**2. İstek kapsamı.** Mevcut iddialardaki hataları aramak, istenen kişi–alan çiftlerinin cevaplanıp cevaplanmadığını ölçmüyor. Modelin araç isteğindeki ve görevdeki hedeflerle son kullanıcı çıktısını karşılaştırın. Doğrulanmış eksik satırı ekleyin veya tamamlanamayan hedefi açıkça kısmi gösterin. Gerçekten kanıtı olmayan kişiyi kayıp satırdan ayırın.

Bölüm 13 için yukarıdaki eşli deneyleri normal uçtan ekleyin. Farklı satır/sütun sırası, boş hücre ve eksik kişi durumunda yanlış rozet, önizleme veya kalıcı yanıt olmadığını doğrulayın. Son kodda canlı Qwen + gerçek web zincirini ayrıca ölçün. Bu incelemede 127.0.0.1:11434 bağlantıyı reddetti; canlı koşum veya geniş regresyon bağımsız olarak tekrarlanmadı.

## Güncel kabul kararı · Bölüm 13 sonrası · 27 Kasım 2026

011 açık. 011 paketi bağımsız koşumda 28 geçti, 1 uyarı (23,81 sn). Geçici katalog, iki sentetik kaynak ve kontrollü sağlayıcıyla normal sohbet ucunda beş ayrı oturum sınandı. Doğru tablo geçti, sahipleri ters çevrilen TCKN'ler engellendi, tamamen atlanan ikinci kişi partial üretti. Fazladan dayanaksız numara satırı olan tablo da engellendi.

**Açık bulgu — alan başlığı ile değer eşleşmesi.** Kişi sütunlarını sabit tuttuk. TCKN satırına iki kişinin kendi görevlerini, Görev satırına ise aynı kişilerin kendi TCKN'lerini yazdırdık. Bu tabloda iki kişi için de sorulan alan yanlış cevaplandı. API yine completed, coverage.verified=True, person_request_coverage.complete=True verdi. Hatalı tablo token önizlemesi, done ve GET /api/chats/{sid} içinde aynen yer aldı. services/answer_validation.py içinde sütun yolu _check_segment fonksiyonuna kişi ve hücreyi iletiyor; satırın alan başlığını iletmiyor. Kapsam denetimi ilgili kişinin tüm hücrelerini birleştirerek doğru değerin herhangi birinde bulunmasını yeterli sayabiliyor.

Bölüm 14 kabulü için yapılandırılmış kişi, alan ve değeri birlikte koruyun. Nihai kişisel veri tablosunu mümkünse doğrulanmış kayıtlardan üretin. Serbest tablo kabul ediliyorsa başlıkların tanımladığı kişi ve alanla her hücreyi eşleyin. İki eksende de satır/sütun sırasını değiştiren doğru tablolar geçmeli; sadece alan etiketlerinin takas edildiği tablo üç yayın yüzeyinde de engellenmeli. Bu davranışı kişi sütunlu ve kişi satırlı normal sohbet testleriyle gösterin.

**Canlı web kanıtının yorumu.** Bölüm 13 gerçek ağ ve model çağrısını belgeliyor. Kendi sınırlama notuna göre ana bina kaynağı gelmemiş, kütüphane ve başka yerlerin kesitleri kullanılmış. Completed/verified=True sonucunu ana binanın konumunun doğrulandığına kanıt saymayın. Tekrarlanabilir kontrollü deneyde yalnız ilişkili fakat farklı yer kaynakları sunulduğunda yeniden arama ya da partial, doğrudan hedef yer ve konumu desteklendiğinde completed bekleyin. Bu incelemede 134 testlik birleşik koşum ve canlı model koşumları yeniden çalıştırılmadı.

## Güncel kabul kararı · Bölüm 14 sonrası · 27 Kasım 2026

Kişi tablosunda TCKN ile görev etiketlerinin takası ve web aramasında yalnız ilişkili yer kaynaklarının dönmesi için Bölüm 14 düzeltmeleri kabul edildi. 011 paketi geçici katalogla bağımsız koşumda 30 geçti, 1 uyarı (26,23 sn). Görevin genel kapanışı için bir web doğrulama hatası açık.

Normal POST /api/assistant/stream üzerinden iki ayrı oturum açıldı. Saat 10:15, soru, araçlar, sorgu ve tek kontrollü kaynak sabit tutuldu. Kaynak İstanbul Atatürk Kültür Merkezi için Beyoğlu ilçesini ve Taksim Meydanı'nı açıkça veriyordu. Modelin son cümlesinde yalnız ilçe değiştirildi.

| Modelin bildirdiği ilçe | API durumu | Konum hedefi | Önizleme, son cevap ve kalıcı sohbet |
|---|---|---|---|
| Beyoğlu | completed, verified=True | verified=True | Doğru cümle üçünde de aynı |
| Kadıköy | completed, verified=True | verified=True | Kaynakla çelişen cümle üçünde de aynı |

Bölüm 15 için verify_question_grounding konum denetiminde nihai cevabın öne sürdüğü yer değerini aynı hedefe ait kanıt pasajıyla eşleştirin. Kaynak ile model farklı ilçe söylüyorsa kaynaktaki destekli değeri verin veya desteklenmeyen iddiayı çıkarıp konum hedefini kısmi gösterin. Doğru saat alt hedefini koruyun. Yalnız metnin bir yerinde yer adı geçmesi yeterli sayılmamalı. İsim veya ilçeye özgü yönlendirme eklemeyin. Aynı soruda ve farklı bir sentetik mekânda pozitif/negatif çiftleri, token, done ve GET /api/chats/{sid} üzerinden sınayın. Bu turda birleşik 136 test ve canlı Qwen/web koşumları bağımsız tekrarlanmadı.

## Güncel kabul kararı · Bölüm 15 sonrası · 27 Kasım 2026

011 açık. 011 paketi bağımsız koşumda 32 geçti, 1 uyarı (26,53 sn). Bölüm 14'teki düz cümle hatasının giderildiği doğrulandı. Aynı soruyu, aynı araçları, 10:15 saatini ve Beyoğlu diyen tek kontrollü kaynağı kullanarak dört ayrı sohbet oturumu açtım. Normal POST /api/assistant/stream ve GET /api/chats/{sid} üzerinden sonuçlar şöyleydi.

| Son konum ifadesi | Sonuç | İlçe önizleme / son yanıt / geçmişte |
|---|---|---|
| Atatürk Kültür Merkezi Beyoğlu ilçesindedir. | completed, verified=True | Üçünde var |
| Atatürk Kültür Merkezi Kadıköy ilçesindedir. | partial, verified=False | Üçünde de yanlış ilçe çıkarıldı |
| Atatürk Kültür Merkezi — İlçe: Beyoğlu. | completed, verified=True | Üçünde var |
| Atatürk Kültür Merkezi — İlçe: Kadıköy. | completed, verified=True | Üçünde de yanlış ilçe yayımlandı |

services/answer_validation.py içinde verify_question_grounding konum dalı (satır 5201 ve devamı), iddia çıkarımı boş döndüğünde cümleyi atlıyor. Ardından hiçbir uyuşmazlık kaydedilmemesini olumlu doğrulama olarak kabul edebiliyor. Hedefe ait kaynak bulunması, son metindeki ilçe değerinin karşılaştırıldığı anlamına gelmiyor.

Bölüm 16 için kabul koşulu: konum doğrulamasını açık olumlu eşleşmeye bağlayın. Doğrulanabilir konum değeri çıkarılamadığında kaynakla desteklenen konumu güvenilir biçimde yeniden üretin veya konum hedefini kısmi bırakıp denetlenmemiş iddiayı yayın metninden çıkarın. Saat alt hedefini koruyun. Yeni bir ilçe ya da tek bir noktalama işaretine özel kuralla yetinmeyin. Cümle, etiket/değer, tablo ve yalnız saatin yanıtlandığı biçimleri aynı kanıtla sınayın. Her biçim için doğru konum, yanlış konum ve eksik konumun önizleme, son yanıt ve kayıtlı sohbet sonuçlarını raporlayın. Bu incelemede birleşik 138 test ve canlı Ollama/web koşumları bağımsız olarak tekrarlanmadı.

## Kapanış kararı · Bölüm 16 sonrası · 27 Kasım 2026

**011 kabul edildi.** Bölüm 15 sonrasında açık kalan konum doğrulama bulgusu, kararlaştırılan kabul deneylerinde kapandı.

- Bağımsız koşumda 011 paketinin tamamı geçici katalog ve yazma korumasıyla 34 geçti, 1 uyarı (28,01 saniye). Uyarı FastAPI/Starlette test istemcisinin httpx bağımlılığıyla ilgilidir.
- Normal sohbet ucundaki iki mekânlı kabul deneyleri cümle, etiket/değer, Markdown tablo ve eksik konum biçimlerini kapsıyor. Önceki yanlış ilçe örneği önizleme, son cevap ve kaydedilmiş sohbetten çıkarılıyor. Doğru ilçede olumlu eşleşme geçiyor. Yalnız saat yanıtlandığında saat korunuyor ve konum hedefi doğrulanmış sayılmıyor.
- Bölüm 16 tesliminde 11 paketlik birleşik koşum 140 geçti, canlı Qwen paketi 3 geçti olarak raporlandı. Gerçek web+saat koşumunda desteklenmeyen şehir listesi çıkarıldı ve yanıt kısmi kaldı. Bu geniş ve canlı koşumlar bu incelemede yeniden çalıştırılmadı.
- Karar 011 görev ölçütleri içindir. HTML ve boşlukla hizalanmış tablolar bu kabul matrisinin dışında. Ayrı 20 soruluk canlı ürün değerlendirmesindeki Word/Excel/PDF üretimi, belge revizyonu ve takip sorunlarının durumu kendi örnekleriyle yeniden ölçülmelidir.
