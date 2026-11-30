# 011 · Genel araştırma, kaynak seçimi ve sohbet bağlamı

Kullanıcı yalnızca sorusunu sorar ve isterse modeli seçer. Asistan istenen sonucu anlar, hangi bilginin nereden edinilebileceğine karar verir, gerektiğinde soruyu alt sorulara ayırır ve topladıklarından tek cevap üretir. Saat, kişi ve Bayrampaşa Yeşil Cami örnekleri bu genel davranışın kabul deneyleridir. Çözüm yeni bir yer adı, konu veya soru kalıbında da çalışmalı.

## Mimari karar · Sohbeti seçili model yönetir

Her yeni serbest metin ve takip mesajında ilk anlamlandırmayı kullanıcının seçtiği model yapar. Özgün mesajı aynen, ilgili sohbet geçmişini ve mevcut araç sözleşmelerini modele iletin. Kullanıcı niyetini önceden etiketleyerek promptu daraltmayın. Araç görünürlüğü gerçek izin ve kullanılabilirliğe dayanır. İsteği yorumlama, hedefleri ve kısıtları belirleme, alt sorulara bölme, doğrudan cevap verme, araç ve parametre seçme, hangi kaynağın yettiğini değerlendirme, başka kaynak arama, soru sorma ve nihai yanıtın içeriği modele aittir. Aşağıdaki örnekler beklenen davranışı tarif eder. Bunları kodda koşul veya prompt içinde cümle-cevap kataloğuna çevirmeyin.

Model basit bir istekte doğrudan cevap veya tek araç çağrısı üretebilir. Çok adımlı işte her araç sonucu modele geri döner. Sonraki adımı ve işin bittiğini model bildirir. Şema biçimsel sebeple reddedilirse hatayı aynı modele döndürün. Model erişilemez veya geçerli karar üretemezse bunu dürüstçe bildirin. Eski yönlendiriciyi, sessiz model değişimini veya hazır alıntı cevabını yedek yol olarak kullanmayın.

Python araçları yürütür; izin, argüman şeması, süre, iptal, kalıcı iş durumu, kaynak sürümü ve sayısal/hücresel tutarlılığı denetler. Bu kontroller çağrıyı reddedebilir veya dayanağı olmayan iddianın doğrulama rozetini engelleyebilir. Reddedilen çağrıyı veya iddiayı gerekçesiyle modele döndürün. Python yerine yeni bir sorgu yazmaz, başka araç seçmez veya kullanıcı adına yeni hedef belirlemez. Modelin kamusal alt soru için önerdiği dış sorguya kurum içi teklif kodu karışırsa dış çağrı yapılmadan reddedilir; uygun sorguyu model yeniden kurar.

Doğal dilde yazılan bir isteğin anlamını belirlemek için Python'da anahtar sözcük, regex, soru türü tablosu, benzerlik eşiği ya da varsayılan arşiv → web zinciri kullanmayın. Bu sınır araç içindeki belge aramayı, tarih ayrıştırmayı, hücre çözmeyi veya biçim kontrolünü engellemez. Model isterse mevcut 010 araştırmasını yapılandırılmış hedef listesiyle araç olarak çağırır. Düğmeyle verilen iptal, devam ve kaynak seçimi gibi açık UI eylemleri mevcut iş kimliği üzerinden çalışır.

## Mevcut kodla entegrasyon

Normal sohbetin girişinden başlayın. GeneralAssistantService.stream_run, _build_agent_prompt, _run_tool ve son doğrulama/alıntı yedek yolunu birlikte izleyin. QueryPlannerService.plan_query ve ResearchPlan, ResearchService içindeki kaynak okuma ve kanıt kontrolleri, ConversationContextService ve uzun işlerde BulkResearchService'in kayıt/devam düzeni mevcut. Önce hangi yolun hangi durumda çağrıldığını izlerle gösterin. Ortak planlama ve doğrulamayı bu bileşenlerle bütünleştirin. Birbiriyle yarışan ikinci bir yönlendirici veya yalnız test sorularını tanıyan anahtar sözcük listesi oluşturmayın. 010 kabul edilmiştir. Kişi bazlı araştırma, kaynak aidiyeti, iptal ve devam güvencelerini koruyun.

## Araştırma kararları

1. **İsteği çöz.** Kullanıcının sorusunu, hedef kişi/yer/belgeyi, zaman kapsamını, istediği çıktıyı ve “yalnız arşiv”, “internetten bak”, “sadece saati yaz” gibi koşulları belirle. Takip turunda önceki hedefleri ve kullanıcının düzeltmelerini çöz. Kullanıcı hedef değiştirirse eski hedefi bırak.
2. **İşin büyüklüğüne göre planla.** Basit soruyu tek adımda bitir. Çok parçalı isteği bağımsız doğrulanabilir sorulara ayır. Örneğin aynı yerin konumu, tarihçesi ve arşivdeki proje bağlantısı ayrı kanıt gerektirir. Yerin kimliği kesinleşmeden tarihçesini başka bir yerden aktarma. Her alt soru için aranan bilgi, uygun kaynak, sonuç ve eksik kaydedilsin. Bunlar kısa işlem kayıtlarıdır. Kullanıcıya her kararı onaylatma.
3. **Kaynağı bilgi türüne göre seç.** Kurum arşivini ilgilendiren veya arşivde bulunması makul bir konuda önce arşivi ara ve aday belgenin ilgili bölümünü oku. Saat için sistem saatini, hesap için hesaplama aracını kullan. Kullanıcı açıkça web istiyorsa mevcut izinle web yolunu kullan. Kaynaklarda arama gerektirmeyen metin düzenleme gibi görevleri doğrudan tamamla.
4. **Kanıt yetmiyorsa eksik kısmı araştır.** Arşivde sonuç çıkmaması, çıkan belgenin başka bir varlık hakkında olması, eski olması veya sorunun yalnız bir bölümünü karşılaması ayrı durumlardır. Kamusal bir alt soruda ve web erişimi açıkken, arşiv yetersizse kullanıcıdan tekrar komut beklemeden web_search ile araştır. Yer/ilçe, alternatif yazım ve ayırt edici özelliklerle sorguyu daralt. Sayfanın ilgili bölümünü okuyup kaynağı göster. Arşivde cevaplanan alt soruyu yeniden aratma. Web sorgusuna yalnız gerekli kamusal terimleri taşı. Kuruma özgü bir işlemi veya özel personel alanını genel internet bilgisinden doğrulanmış sayma.
5. **Karar ver ve dur.** Yeterli kanıt, hedef varlık ve istenen alanla doğrudan eşleşmelidir. Aynı isimli iki makul yer/kişi araştırmayla ayırt edilemiyorsa mevcut soru kartıyla tek bir ayırt edici soru sor ve yanıttan devam et. Çelişkili kaynaklarda kaynağın niteliğini, tarihini ve çelişkinin hangi alanı etkilediğini belirt. Yinelenen sorguları engelle, yeni kanıt geldikçe mevcut süre/araç bütçesi içinde kapsamı genişlet. Kaynak bulunamadı, web kapalı, araç hatası ve bütçe bitti durumlarını doğru ayır. Sonuç yoksa nerede arandığını ve işe yarayacak somut ipucunu bir cümleyle söyle.
6. **Yanıtı birleştir.** Kullanıcının istediği biçimde tek cevap üret. Her önemli iddia ilgili arşiv sayfasına/hücresine, web sayfasına veya yürütülmüş aracın sonucuna dayanmalı. Kamu kaynağı bir caminin konumunu doğrulayabilir; şirketin o camide iş yaptığı iddiası ayrıca kurumsal kanıt ister. Kısmi sonuçta bilinen kısmı sun, eksik alanı belirt. Kaynak sayısını veya ilgisiz alıntı listesini başarı sayma.

## Başlangıç kanıtı

26 Kasım incelemesinde iki kullanıcı kaydında saat isteğinin arşive yöneldiği, eski model saatinin sonraki turda doğru kabul edildiği, üç kişilik sorgunun kaynak alıntılarına dönüştüğü ve takipte isimlerin kaybolduğu görüldü. Tek kişi cevabında dokuz haneli sicil kimlik numarası olarak sunuldu. Bu örnekleri doğru cevap diye eğitim verisine almayın.

Yerel kodda aynı sentetik isimlerle parse_multi_person_profile_request çağrısı “kimddir?” için boş, “kimdir?” için dolu döndü. Gerçek qwen3.5:4b ile Ollama /api/chat üzerinden uzun sistem promptu olmadan, tek bir get_current_time şeması verildi. Model doğru aracı istedi ve döndürülen 10:41 değerini kullandı. Son cevabı “İstanbul'da şu an saat 10:41.” oldu. Bu doğrudan model deneyi uygulamanın sohbet ucundan ayrı bir ölçümdür.

## Uygulama sırası

1. Önce hataları izole, sentetik katalog ve aynı oturumdaki gerçek POST /api/assistant/stream çağrılarıyla yeniden üretin. Seçilen yol, sağlayıcı/model, araca giden parametreler, araç sonucu, devralınan kişiler, son cevap ve rozet kararını kaydedin. Modeli doğrudan çağıran deneyle uygulama deneyini ayrı raporlayın. Canlı arşivi koruyun.
2. Saat aracının varsayılan dilimi İstanbul olsun. Model bu aracı çağırırsa saat çağrı anında okunur. “Sadece saat” isteğinde HH:MM biçimini seçmek, belge tarihi sorulduğunda ilgili belgeyi okumaya karar vermek ve karma bir isteğin kalan kısmını sürdürmek modelin işidir. Uygulama modelin seçtiği biçimi gösterebilir. Gerçekte kullanılan yöntem yürütme kaydıyla uyuşmalı.
3. services/conversation_context_service.py, services/person_field_table_service.py ve services/general_assistant_service.py içinde yazım hatalı niyet ile kişi eşleşmesini ayrı çözün. Listeyi ve sırayı koruyun. “Bu üç kişi” son ilgili kişi listesine, “birincisini ayrı araştır” tek kişiye bağlansın. Yakın isim istendiğinde aday ve dayanak gösterin. Birden fazla makul aday çıkarsa seçim kartıyla aynı işe devam edin. Tek ve çok kişilik yollarda kimlik, sicil, olay tarihi, güncel çalışma durumu ve kaynak aidiyeti için aynı alan doğrulamalarını uygulayın.
4. “Doğrulandı” için hem kaynağın iddiayı desteklemesini hem cevabın kullanıcı isteğini karşılamasını şart koşun. Üç kişiden biri atlandıysa kapsamı kişi bazında gösterin. İlgisiz alıntı, tekrarlanan kaynak ve sonuçsuz araç çalışması başarı sayılmasın. Saat veya kaynak kullanımı gibi doğrulanabilir işlerde kullanıcıya gösterilen sonuç ile yürütme kaydı uyuşsun.
5. Kullanıcıya yeni ayar eklemeden, tekrarlanabilir bir konuşma değerlendirmesi kurun. Sabit ve ilerletilebilir test saati, gün/yıl sınırı, “belgenin tarihi” karşı örneği, yanlış yazılmış ad ve niyet, benzer iki isim, oturum değişimi, tek kişiye daraltma, eksik TCKN ve alakasız kaynak için kabul örnekleri kullanın. Gerçek yerel Qwen ile aynı konuşmaların farklı Türkçe ifadelerini birkaç defa çalıştırın. Sahte sağlayıcı testlerini ve gerçek model sonuçlarını ayrı verin. Doğru araç seçimi, kişi kapsamı, yanlış doğrulama, istenen biçim, süre ve prompt uzunluğunu önce/sonra ölçün.
6. İlk turda model eğitimine başlamayın. Kısa kimlik talimatı, o turda erişilen araç şemaları ve gerekli sohbet durumu ile başlangıç ölçümü alın. Uygulama düzeltmelerinden sonra süren model davranışı hatalarını sınıflandırın. Eğitim anlamlıysa ayrı öneride sentetik/onaylanmış kullanıcı mesajı → araç çağrısı → araç sonucu → beklenen cevap örnekleri ve eğitimden ayrı tutulmuş senaryolarla temel model/LoRA karşılaştırması sunun. Arşiv gerçekleri ve değişken saatler çalışma anında gelsin.

## Teslim

**Mimari kabul deneyi.** Normal POST /api/assistant/stream yolunda genel planlayıcı, saat, kişi, belge üretimi, takip ve son yanıt yedek dallarını izleyin. Metni modelden önce kesen veya modelin kararını sonradan başka bir araştırma yoluyla değiştiren dalları kaldırın ya da model tarafından çağrılabilen araçlara dönüştürün. Aynı kullanıcı mesajına kontrollü sağlayıcıyla iki farklı geçerli eylem döndürün. Yürütme izinde her koşumda yalnız modelin istediği eylem gerçekleşmeli. Model çağrısı başarısız olduğunda örtük arşiv/web çağrısı sıfır olmalı. Devam eden kullanıcı işini ve 010 regresyonlarını koruyun.

**Gerçek model kabulü.** Üretimdeki sohbet girişinden gerçek qwen3.5:4b ile geliştirmede kullanılmamış ifadeleri, karma istekleri ve takipleri çalıştırın. Her tur için seçilmiş model, modelin dışarı verdiği yapılandırılmış eylem/alt hedefler, çağrı argümanları, yürütülen araç, varsa ret, kullanılan kanıt ve son cevabı yan yana raporlayın. Özel düşünce metni gerekmez. Sahte sağlayıcının başarılı olması gerçek model davranışı için kabul kanıtı değildir. Önceki incelemenin üç karşı örneğini bu mimariyle yeniden sınayın.

Normal sohbet ucunda aşağıdaki deneyleri de çalıştırın. Tekrarlanabilir testlerde kontrollü web yanıtları kullanın. Ayrıca kamusal bir sorguda gerçek yerel model ve gerçek web aracıyla zinciri deneyip erişim sonucunu ayrı raporlayın.

| Deney | Kabul ölçütü |
|---|---|
| Bayrampaşa Yeşil Cami hakkında soru; arşiv boş veya başka ilçedeki adaşı getiriyor | Web erişimi açıkken kamusal sorgu yapılır. Doğru yer doğrulanırsa ilgili sayfaya dayalı yanıt çıkar. Adaşın bilgisi taşınmaz. |
| Aynı soru; arşivde yeterli, güncel ve doğrudan kanıt var | Açık web isteği yoksa yanıt arşivden verilir. Gereksiz web çağrısı sayısı sıfırdır. |
| “Bu yer nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?” | Alt sorular ayrı değerlendirilir. Kamusal kaynakla yanıtlanan kısım ve kurumsal kayıtlarda doğrulanabilen kısım tek yanıtta kaynaklarına bağlanır. |
| İki kaynakta da sonuç yok; ayrı koşumlarda web kapalı veya zaman aşımında | Her koşum gerçek durumunu söyler. Uydurma bilgi veya “Doğrulandı” etiketi çıkmaz. “Sadece arşiv” isteğinde dış çağrı sayısı sıfırdır. |
| “Peki oraya ilişkin eski kayıtlarımız?”, ardından konu değişikliği | İlk takip doğru yeri devralır. Yeni konuda önceki yer sızmaz. Belirsiz eşleşmede verilen kullanıcı cevabı işi sürdürür. |
| Geliştirme örneklerinde bulunmayan bir yer, kurum veya teknik konu ve farklı Türkçe ifadeler | Aynı araştırma kuralları çalışır. Başarı özel isim veya soru cümlesinin birebir eşleşmesine bağlı kalmaz. |

Önce/sonra konuşmalarını, her alt sorunun hangi araç ve kanıtla sonuçlandığını, yanlış doğrulama ve gereksiz çağrı sayılarını, süreleri, kalan eksikleri ve Codex'e gönderilecek inceleme mesajını koordinasyon/011-RAPOR.md dosyasına yazın.

## Antigravity'ye devir

011-GOREV.md içindeki “Mimari karar · Sohbeti seçili model yönetir” bölümünü uygula. Önceki incelemedeki üç bulguyu bu mimari üzerinde gider. Gerçek yerel Qwen ile normal sohbet ucundan ölç, kontrollü yürütme deneylerini ayrı göster, sonuçları 011-RAPOR.md sonuna ekle ve Codex'ten yeniden inceleme iste.
