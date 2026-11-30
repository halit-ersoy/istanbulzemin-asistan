# 008 · Verilen kişi listesinden kaynaklı alan tablosu

## Hedef

Kullanıcı isimler ve belge kimlikleri verip bir alanı tablo istediğinde, listedeki her kişi için belirtilen belgeyi incele. Gerekirse aynı kişiye ait diğer erişilebilir kayıtlarda araştırmayı sürdür. Sonucu, kişi sırasını ve kanıtını koruyan bir tablo olarak sohbet ekranında sun. Bu olayda istenen alan T.C. kimlik numarasıdır. 007 dağıtım görevi ayrı kalır.

## 24 Kasım olayında doğrulananlar

Codex, geliştirme bilgisayarında `work/iz-test-eg2.db` dosyasını SQLite salt okunur bağlantıyla inceledi. Kullanıcı mesajı 218, asistan yanıtı 219, görev `task_20261124_135235_2dcba635`. Kişisel numaraları test verisine veya rapora kopyalamadan bu kayıtlarla karşılaştır.

- Kullanıcı mesajında 12 ayrı doc_id vardı. Görev izinde yalnız Ahmet Albayrak için `search_archive(top_k=1)` ve yalnız 2673 için `read_archive_document` bulunuyor. Hesaplama ve dosya üretimi atlanmış. `validate` sonucu verified=false, abstained=true; yayın durumu partial. Bu görev için bulk_research_plans kaydı yok.
- Kanıtların doc_id değerleri 553 ve 2673. 553 ayrılış PDF'si, 2673 eğitim sertifikası. Yanıtta 2673 işe giriş bildirgesi olarak etiketlenmiş. 553'ün dosya adındaki sayı, kaydedilen snippet, excerpt ve source_value alanlarında boşluklar kaldırılınca da bulunmuyor. Bu kontrol belgenin geri kalanında numara bulunmadığı anlamına gelmez. 383/383 karakter yalnız 2673 için kaydedilmiş.
- Kaydedilen bağlamda target_doc_ids önceki konuşmadan dokuz DOCX içeriyor. Bunların hiçbiri bu istekte verilen 12 kimlikten biri değil. “ben senden bunu istemedim. bana as” firma filtresi, 2026 da yıl filtresi olarak kaydedilmiş. Aynı istemde 2021 tarihli kayıtlar var. Bu filtrelerin her birinin arka uçta gerçekten uygulandığı kanıtlanmadı.
- Bugünkü kodda `is_bulk_research_request` hem saklanan özgün mesaja hem de bağlamla genişletilmiş sorguya False döndürüyor. Olayın geçmişteki kesin yürütme kanıtı görev adımlarıdır. Yalnız model boyutunu, bağlam penceresini veya genel kaynak limitini değiştirmek bu davranış için kabul sayılmaz.
- Ayrı bir okuma kontrolünde bugün indekslenmiş 18 ve 19 numaralı belgelerin metninde, kullanıcının ilgili kişi için verdiği sayı boşluklar kaldırılınca bulundu. Aynı dar kontrolde 21 için eşleşme çıkmadı. Bu gözlem alan türünü, kişinin kimliğini veya geçmişteki indeks durumunu doğrulamaz. Gerçek sayıları örnek yanıta sabitleme.

## Uygulama

1. Normal sohbet girişinde önce güncel mesajın açık liste, istenen alanlar, satıra bağlı doc_id, yerel tarihler ve çıktı biçimini çöz. Açık kapsam önceki görevin hedeflerini geçersiz kılmalı. İlgili takip isteklerinde bağlam devam etmeli. `services/conversation_context_service.py`, `services/general_assistant_service.py` ve `services/bulk_research_service.py` içindeki yönlendirmeyi birlikte incele. Mevcut iş kuyruğu, görev izleri ve soru kartlarını uygun oldukları yerde kullan. Açıkça verilen kişi listesini tüm arşivden personel keşfi isteğiyle karıştırma.
2. Her giriş satırına bir iş kaydı bağla. Verilen doc_id'yi tam olarak, erişim kurallarıyla ve yayımlanmış sürümden oku. doc_id ile version_id farklı olabilir. Belge adı, sayfa, satır, hücre veya metin aralığı ile fiilen okunan kapsamı sakla. Aynı dosyadaki farklı kişileri ayrı eşleştir. Arama adayına ulaşmakla belgeyi okuyup alanı kontrol etmek ayrı adımlar olsun.
3. Alanı kişinin adı ve alan etiketiyle birlikte doğrula. Satırlara bölünmüş rakamları yalnız aynı alanın sınırları içinde birleştir. SGK sicil, işyeri sicil ve referans numaralarını ayır. Belgede alanın TCKN ile eşdeğer olduğu açıkça yazıyorsa bu kanıtı kullan. Uzunluk, sağlama basamağı, kullanıcı girdisi veya dosya adı tek başına kişi ve alan eşleşmesini doğrulamaz. Metin katmanı eksikse mevcut sayfa/OCR yolunu değerlendir ve okumanın sınırını kaydet.
4. İlk belgede doğrulanamayan kişi için ad varyantları ve uygun belge türleriyle kişi bazında ara. Adayları oku, aranan kişi ve alanla bağını doğrula. Aynı isimli kişiler, farklı değerler veya okunamayan belge varsa durumu kaydet. Çakışmada mevcut etkileşimli karttan kaynak seçimi veya serbest yanıt al. Yanıt gelince aynı işten devam et, diğer satırların sonuçlarını koru. Kullanıcının verdiği değerin kaynağını “kullanıcı beyanı” olarak sakla.
5. Modelin satır sayısını, numaraları, belge türünü veya doğrulama durumunu serbestçe tamamlamasına izin verme. Tabloyu satır kayıtlarından üret. Her satırda kişi, istenen değer, durum ve o alanı destekleyen tıklanabilir kaynak yer alsın. İzinli kullanıcı doğrulanmış tam değeri görebilmeli. “Kontrol edilmedi”, “okunamadı”, “incelenen kaynaklarda bulunamadı”, “çelişkili”, “kullanıcı beyanı” ve “kaynakla doğrulandı” ayrımını koru. Kaynak sürümü, numaranın alındığı belge ve etiket birbiriyle uyuşmalı.
6. Tamamlanmayı istenen satır sayısına göre takip et. İşlem yarıda kaldığında tamamlanan satırları göster ve kalanları açık bırak. Arayüzde kaç kişinin kontrol edildiğini ve kaç değerin doğrulandığını ayrı göster. Tek belge karakter kapsamı ile kişi kapsamını ayır. Genel “çekimser” uyarısı geçerli satırları geçersiz kılmamalı; sayısal doğrulama bir kişinin değerini tüm satırlara taşımamalı. `coverage_json`, görev adımları ve `views/static/dashboard.js` aynı satır sonuçlarına dayanmalı.

## Kabul ve teslim

- Geçici katalogda sentetik 12 kişilik bir istek oluştur. Önceki sohbette dokuz farklı dosya ve reddedilmiş belge üretimi bulunsun. Asıl testi normal sohbet girişinden çalıştır. On iki hedefin doğru sırada korunduğunu, her birinin okuma sonucu veya açık hata durumu olduğunu, sonraki kişi için araştırmanın gerçekten başladığını görev izi ve nihai tabloyla doğrula.
- Testte sayı geçen dosya adı, SGK etiketli aday, satırlara bölünmüş TCKN, aynı isimli iki kişi, ikinci belgede bulunan değer, çelişkili kaynak çifti ve erişilemeyen belge kullan. Yanlış kişiye ait sayı, desteklenmeyen “doğrulandı”, yanlış belge türü ve yanlış “bulunamadı” sayısı sıfır olmalı.
- Kaynak seçimi ve serbest cevap sonrası aynı satırın güncellendiğini, kesinti sonrası diğer satırların kaybolmadığını ve tabloda kaynak bağlantısının doğru belge sürümünü açtığını test et. Tek kişi sorgusu, gerçekten önceki belgeye yönelen takip sorusu ve açık uçlu toplu liste/Excel akışının regresyonlarını çalıştır.
- Test sonuçları, kullanılan normal giriş noktası, kişi bazında beklenen/gerçekleşen sonuçlar, değişen dosyalar ve kalan sınırlar `koordinasyon/008-RAPOR.md` içinde yer alsın. Üretim pilotunda yazma veya yeniden indeksleme bu görev için gerekmiyor.

## Antigravity’ye iletilecek mesaj

İstanbulzemin projesinde koordinasyon/008-GOREV.md dosyasını oku ve uygula. 218–219 numaralı konuşmadaki yönlendirme ve kapsam hatasını sentetik arşivde normal sohbet girişinden yeniden üret. Kişi bazında okuma, alan doğrulama, kaynak seçimi, devam ve tablo gösterimini uçtan uca test et. Sonuçları koordinasyon/008-RAPOR.md dosyasına kaydet ve Halit'in Codex'e göndereceği inceleme mesajını ver.
