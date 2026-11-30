# Derin analiz için uygulama ve kabul görevi

## Ürün kararı

Varsayılan yerel yorumlayıcı qwen3.5:4b olsun. İçeriğin niteliğini, olayları, ilişkileri, olumsuzluğu ve özetini model belirlesin. Kod kaynakları eksiksiz taşısın, işi zamanlasın, kanıtı denetlesin ve sonuçları güvenle yayımlasın. Önceki DERIN-ANALIZ-PERFORMANS-VE-KALITE-INCELEMESI.md içindeki satır bazlı anlamsal eleme önerisini bu karar değiştirir. Önceki ölçümler karşılaştırma temelidir.

## Uygulama sırası

1. Mevcut yolu geçici katalogda yeniden üret. services/deep_index_service.py içinde _classify_deterministic_section ve bölümün model_generated olarak yazıldığı yolu, belge profillerinin bu duruma göre seçimini, model ayarlarının değiştirildiği HTTP ve CLI girişlerini izle. Gerçek çıkarıcıdan gelen başlık, gövde, tablo hücresi ve sayfa bilgisinden modele kadar girdiyi izle. Başlıkta anlamlı bilgi olup gövdenin boş olduğu durumu ayrıca incele.
2. Boşluklar dışında kullanıcıya ait hiçbir metin veya yapılandırılmış hücre değeri yoksa, çıkarım başarılıysa ve kaynak gerçekten boşsa boş kaydı işle. Model çağrısını burada atlamak güvenlidir. Okunamayan, OCR bekleyen ve çıkarımı başarısız dosyalar eksik olarak görünmeli. Sayısal satır, URL, başlık, madde işareti ya da içindekiler görünümü tek başına atlama sebebi olmasın. İşlenen her dolu kaynak aralığı ya modele ulaşmış, ya aynı girdinin geçerli model çıktısıyla karşılanmış ya da açıkça bekleyen/başarısız görünmüş olsun.
3. Modele özgün metni sınırlarıyla ver. Her kayıt belge sürümü, bölüm kimliği ve uygun olduğunda sayfa, hücre veya metin aralığı taşısın. Model aynı bölümde dizin ve araştırılabilir bulgu olduğunu ifade edebilsin. Tarih, tutar, birim, kişi, olay ve durum çıktıları için kısa kaynak alıntısı ve konumu istensin. Olmayan alan boş kalabilsin. Belge kartı, bölümlerin kaynakla desteklenen sonuçlarını birleştirsin. Eksik bölümlü belge kısmi görünmeli. Belgenin amacı alanı özgün belgenin amacını anlatmalı.
4. Kod alıntının kaynak sürümünde ve belirtilen konumda bulunduğunu, biçimi, kimliği ve sayısal değerlerin kaynağa uygunluğunu kontrol etsin. Bir sayının kaynakta bulunması tek başına ödeme, teklif veya kişinin aidiyetini kanıtlamaz. Modelin yorumunu ilgili pasajla birlikte sakla. Çelişki, geçersiz alan veya eksik yanıt olduğunda yalnız etkilenen alanı/bölümü sınırlı sayıda yeniden dene. Çözülmezse sebebiyle kısmi bırak, geçerli alanları koru. Tamamlanan iş, modelden geçen bölüm ve kanıtlı alan ayrı ölçülsün.
5. Analiz modelini sohbet seçiminden ayır. Başlangıç varsayılanını, açık analiz tercihini, model digest’ini ve istem sürümünü HTTP ve CLI boyunca tutarlı kullan. Devam eden işi aynı model kimliğiyle tamamla. İstem ve analiz yöntemini sürümle. Önbellek kimliği model digest’i, istem/şema sürümü ve modele verilen bütün bağlamı kapsasın. Aynı metin farklı kişiye veya sürüme aitse eski kaynak ilişkisinin taşınmasını önle. Eski kural kartları geçmiş model doğrulaması sayılmasın. Üretim yöntemini kesin çıkaramıyorsan “eski yöntem belirsiz” göster. Geçiş için etkilenen kayıt sayısını yazmasız önizle. Doğru eski sürüm, yenisi hazır olana kadar erişilebilir kalsın.
6. Hız için ilk çalışan sürümü bölüm başına tekil model çağrısıyla ölç. Ardından aynı belge sürümündeki kısa bölümleri gerçek girdi ve yanıt token bütçesine göre tek istekte grupla. Her bölüm için ayrı kimlikli sonuç bekle. Kayıp, tekrarlanan veya yabancı kimlik geldiğinde güvenle eşleşen kayıtları koru ve sorunlu bölümleri tekil yeniden dene. Uzun içerikte tüm aralıkları kapsayan bölme ve kanıtları koruyan birleştirme yap. Son sayfayı sessizce kırpma. Büyük bağlamı veya paralelliği ancak ölçüm desteklerse kullan.
7. Panelde tamamlanan/toplam bölüm ve belge, kaynak kapsaması, kısmi/başarısız işler, son etkinlik ve durdurma durumu ayrı görünsün. Model isteğinin henüz sürmesi ilerlemenin durduğu izlenimini vermesin. ETA için yeterli örnek birikmesini bekle, iş türü ve gerçek hızla hesapla. Windows CLI hazır olma kontrolünü yönlendirilmiş çıktıda da doğrula.

## Kabul deneyleri

| Deney | Beklenen gözlem |
|---|---|
| İçindekiler + ödenmemiş 12.500 TL teklif, tümü büyük harfli saha notu, yalnız başlıkta 28 m | Her anlamlı girdi modele ulaşır. Tutar, olay, olumsuzluk ve ölçüm doğru bölümde kanıtlanır. |
| Gerçek boş kaynak, salt rakamlı hücre, OCR başarısızlığı | Üçü ayrı izlenir. Sadece gerçek boşlukta sıfır çağrı beklenir, çıkarım hatası tam kapsama sayılmaz. |
| Aynı bölümde ölçüm tarihi + henüz yapılmamış ödeme | Ödeme durumu tarihler arasına girmez. Özet ve karttaki kaynak konumu tutarlıdır. |
| Aynı grupta iki kişinin aynı tutarı, farklı olay; eksik ve tekrarlı bölüm kimlikli yanıt | Kişiler ve olaylar karışmaz. Sorunlu kısım yeniden denenir. İki bölümün kanıtı doğru sürüm ve konumda açılır. |
| Bağlamı aşan dosyanın sonundaki kritik bulgu | Son aralık dâhil kapsama izlenir. Bulgu kaynağından bulunabilir. |
| Sohbet modelini değiştirme, durdurma, yeniden başlatma ve aynı girdiyi tekrar çalıştırma | Analiz modeli sabit kalır. Kayıp/çift yayın olmaz. Geçerli ve değişmemiş sonuç ikinci kez üretilmez. |
| Arama üzerinden son kullanıcı sorusu | Geçici arşive işlenen belgeden teklif ile ödemenin farkını sor. Normal sohbet ucunda doğru yanıtın doğru sürüm ve pasaja bağlandığını göster. |

## Ölçüm ve teslim

Aynı anonim veya sentetik dosya kümesinde bugünkü kodu, yeni tekil yolu ve gruplu yolu karşılaştır. Kümeye modele daha önce örnek olarak verilmemiş tablo, taranmış sayfa ve uzun belge koy. Elle belirlenmiş beklenen bulgularla doğru kişi/olay/değer oranını, kaçırılan kritik bilgileri, desteksiz iddiaları, doğrulanmış kart/saat, model çağrısı, tekrar, bellek ve süreyi raporla. Soğuk yüklemeyi ayrı ver. Isınmış ölçümü üç tur al. Hatalı aidiyet, kayıp kritik bulgu veya sessiz kırpma varsa daha hızlı ayarı varsayılan yapma. Sentetik sağlayıcı, gerçek Qwen ve gerçek uygulama sonuçlarını ayrı yaz.

Pilot SQLite/Qdrant ve 400 GB arşiv üzerinde yazma ya da toplu yeniden işleme yapma. Mevcut derin analiz, dayanıklılık, ilerleme/durdurma ve panel testlerini geçici ortamda çalıştır. Sonuçları koordinasyon/DERIN-ANALIZ-UYGULAMA-RAPORU.md dosyasına kaydet. Kod değişiklikleri, önce/sonra ölçümü, komutlar, kalan hatalar ve seçilen performans ayarının gerekçesi yer alsın. Donanımda ölçülemeyen sonucu açıkça belirt.

