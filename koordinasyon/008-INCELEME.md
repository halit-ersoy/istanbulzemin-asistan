# 008 kabul incelemesi · 25 Kasım 2026

## Nihai karar · Bölüm 10 sonrası

**008 kabul edildi ve kapatıldı.** Son açık bulgu olan niteleyicili kimlik sütununun yanlış kişiye atanması için önceki turda belirlenen kabul ölçütleri karşılandı.

- Kod incelemesinde genel kimlik başlıklarının izin verilen sözcüklerle sınırlandığı, niteleyicili sütunların eşleşen tek kişi grubuna bağlandığı ve isim sütunu eksikse yabancı değerin personele aktarılmadığı görüldü.
- Üç ayrı geçici katalogda gerçek XLSX dosyalarıyla normal sohbet girişini kullandım. Önceki kefil örneğinde numara yalnız kefil Can için doğrulandı. Yeni bir “Sponsor” rolünde, kimlik sütununu ilk sıraya taşıdığımda da değer yalnız sponsor için doğrulandı. Sponsorun isim sütununu kaldırdığımda hiçbir kişiye numara yazılmadı. Sonuçları kalıcı tablo satırlarından kontrol ettim.
- Bağımsız altı paket koşumu **52 geçti, 2 bağımlılık uyarısı, 50,01 saniye** sonucunu verdi. Bu koşum 008'in 13 testini, çekimli rol adlarını, metin tablolarını, eksik sahiplikte belirsizlik kaydını ve önceki turların regresyonlarını içeriyor.

Kabul, 008'in kişi listesinden kaynaklı tablo üretme kapsamı içindir. Bu turda canlı arşiv ve pilot veritabanı üzerinde işlem yapılmadı. 007 ve Yakup kurulumu ayrı aşamalardır.

## Önceki karar · Bölüm 9 sonrası

**008 açık.** Önceki personel–amir örneği kabul edildi. Sahibi başlıkta belirtilen ancak sınıflandırıcının tanımadığı bir kimlik sütunu hâlâ personele ait sayılabiliyor.

**Doğrulama.** Altı paketin bağımsız sonucu 51 geçti, 2 bağımlılık uyarısı, 49,06 saniye. Ek olarak iki ayrı geçici katalogda gerçek XLSX ve normal `POST /api/assistant/stream` yolunu kullandım. Her deneyde aynı dosya için Deniz Aslan ve Can Demir'i sordum ve kalıcı sonuç satırlarını okudum.

| Excel başlıkları ve içerik | Gözlem |
|---|---|
| Personel = Deniz, T.C. Kimlik No = sentetik değer, Amir = Can | Değer yalnız Deniz için doğrulandı. Önceki hata düzeldi. |
| Personel = Deniz, Kefil = Can, Kefil T.C. Kimlik No = sentetik değer | Can için “incelenen kaynaklarda bulunamadı” döndü. Kefilin numarası Deniz için “kaynakla doğrulandı” olarak kaydedildi. Personel için kaynakta kimlik alanı yoktu. |

**Nedeni.** `services/person_field_table_service.py` içindeki `_classify_tc_column_owner`, kabul edilen kimlik etiketinde tanıdığı bir rol bulamazsa `generic` döndürüyor. `_bind_table_columns` da bu alanı tek personel sütununa bağlıyor. Böylece “Kefil” nitelemesi kayboluyor.

**Kapanış ölçütü.** Genel kimlik başlığını, kabul edilen yalın alan adı ve biçim varyantlarıyla pozitif olarak tanı. Başlıkta açıklanmamış sahiplik belirteci kalırsa personele varsayılan bağ kurma. Niteleyicinin karşılık geldiği isim sütunu güvenle eşleştirilebiliyorsa o kişiyi kullan; eşleşme kurulamıyorsa belirsizliği kaydet. Yalnızca “kefil” kelimesini listeye eklemek aynı hata sınıfını açık bırakır. Gerçek Excel ve metne dönüştürülmüş tablo için yukarıdaki örneği, ikinci bir tanınmayan niteleyiciyi ve karşılık gelen isim sütununun bulunmadığı durumu normal sohbet yolundan sına. Ana kişinin satırında yabancı değer hiçbir koşulda yayımlanmamalı. Mevcut yalın ve açık amir başlıklarının testleri de geçmeli. Sonuçları 008-RAPOR.md'ye ekle.

## Önceki karar · Bölüm 8 sonrası

**008 açık.** Önceki düz metin örneği düzeldi. Bir Excel satırında farklı rollerde iki kişi bulununca personelin numarası amire de “kaynakla doğrulandı” olarak atanıyor.

**Kabul edilenler.** Altı paketi bağımsız çalıştırdım: 48 geçti, 2 bağımlılık uyarısı, 45,52 saniye. Deniz/Can düz metin ayrımı, yayımlanmış sürüm ve OCR özeti denetimi, mesaj düzeni ve gerçek Chromium kaynak bağlantısı testleri geçti. Özgün 218 mesajını salt okunur bağlantıyla tekrar ayrıştırdım: 12 kişi, 12 doc_id ve ilgili üç satırda doğru tarih. 18 ve 19'un indeks metinlerinde çıkarıcı kişiyi buldu ve her biri için kullanıcının ipucuyla eşleşen tek bir aday çıkardı. 21'in incelenen metninde kişi veya aday çıkmadı. Bu kontrol yalnızca o metinleri kapsar.

**Tekrarlanan hata.** Geçici katalogda üç sütunlu ve tek kayıtlı bir Excel belgesi oluşturdum. “Personel” hücresinde Deniz Aslan, “T.C. Kimlik No” hücresinde sentetik test değeri, “Amir” hücresinde Can Demir vardı. İki kişiyi de aynı belge kimliğiyle normal POST /api/assistant/stream akışına verdim. Kalıcı sonuç tablosunda ikisi için de aynı numara ve “kaynakla doğrulandı” yazıldı. Can için bu numarayı destekleyen alan yoktu.

**Kod ve kabul ölçütü.** services/person_field_table_service.py:927 kişi adının herhangi bir hücrede bulunmasını yeterli sayıyor. Markdown tablosunda 730–731 ve düz sütunlu metinde 767 de satır genelinde arıyor. Önce isim sütununun rolü ile kimlik sütununun sahibini belirle. Amir, veli, tanık, imzacı veya açıklama alanında isim geçmesi personele ait değeri o kişiye bağlamasın. Birden fazla olası sahip ve belirsiz başlık varsa değeri doğrulanmış sayma. Kişi sütunlarını ayırt etmek için yalnız örnekteki adlara veya tek bir sütun sırasına bağımlı kural yazma. Aynı deneyi Excel ve metne dönüştürülmüş tablo için normal sohbet girişinden test et: personel doğru değeri almalı, amir için ayrı kanıt yoksa personelin değeri hiç gösterilmemeli. Rolü açık şekilde etiketlenmiş ayrı amir kimlik sütunuyla olumlu örneği de denetle. Altı paket sonucunu 008-RAPOR.md'ye ekle.

## Önceki karar

**Karar: Düzeltme gerekli.** Normal sohbet yönlendirmesi, kalıcı satırlar, soru kartı ve devam akışı için testler geçti. Asıl kullanıcı girdisinin ayrıştırılması, numaranın kişiye bağlanması ve yayımlanmış sürüm şartında kabul hataları var.

## Bağımsız doğrulama

008-RAPOR.md'deki altı paketi projenin sanal ortamında yeniden çalıştırdım. Sonuç **44 geçti, 2 bağımlılık uyarısı, 44,27 saniye**. Özgün mesajı ve indeks metinlerini yalnız SQLite salt okunur bağlantısıyla inceledim. Yazma ve HTTP deneylerinde ayrı bir geçici katalog kullandım.

1. **Yanlış kişiye doğrulanmış numara veriliyor.** Tek sentetik belgeye sırasıyla “Ad Soyad: Deniz Aslan”, Deniz'e ait etiketli bir TCKN, “Ad Soyad: Can Demir” ve kimlik numarası içermeyen bir eğitim notu koydum. Can için normal `POST /api/assistant/stream` isteği, Deniz'in numarasını Can'ın satırına “kaynakla doğrulandı” olarak kaydetti. `_extract_candidates_from_text_block` Can'ın adından geriye doğru tararken önceki kişiye ait alanı kapsıyor. Kişi/rol sınırlarını alan eşleştirmesinden önce kur. Aidiyet belirsizse doğrulanmış değer üretme. İki kişi için ayrı sorgularla ve aynı istekte iki kişiyle test et; adlardan önce alan yazılan formları da kapsa.
2. **Yayımlanmamış sürüm kullanıcıya gösteriliyor.** Geçici katalogda ikinci belgenin `vector_status=activation_pending` ve `searchable_version_id=NULL` durumunu oluşturdum. Katalog aranabilir sürüm için None döndürürken aynı sohbet isteği bu belgenin numarasını kaynak sürümüyle “kaynakla doğrulandı” olarak döndürdü. `_read_document_complete` ve `_find_candidate_doc_ids_for_person` aranabilir sürüm yoksa aktif sürüme geçiyor. Her iki yolda yayımlanmış sürüm kuralını uygula. OCR için fiziksel dosya okunuyorsa içeriğin atıf yapılan sürümle eşleşmesini de doğrula. İlk yayın beklerken, eski yayımlanmış sürüm bulunurken ve toparlanma sonrasında tabloyu test et.
3. **Özgün 12 kişi 15 satıra dönüşüyor.** Sohbet kaydındaki 218 numaralı mesajı mevcut `parse_explicit_person_field_request` ile çalıştırdım. 12 belge kimliği çıkarıldı, fakat “İşe Giriş Bildirgesi Tarihleri” üç kez kişi olarak eklendi. Mevcut 12 kişilik testin daha düzenli girdi biçimi bunu yakalamıyor. Alan etiketlerini isim adayı üretmeden önce önceki satıra bağla. Özgün düzeni, boş satırları, Türkçe karakterleri ve çok satırlı SGK/tarih alanlarını koruyan sentetik kopyayı sohbet girişinden çalıştır. İstenen sırada tam 12 kayıt, üç doğru tarih ve doğru kişi kapsamı beklenir.
4. **Gerçek bildirge düzeni için kabul kanıtı eksik.** 18, 19 ve 21 numaralı belgelerin indekslenmiş parça metinleri üzerinde mevcut metin çıkarıcısı üçünde de `person_seen=False` ve sıfır aday döndürdü. Bu ölçüm yalnız metin çıkarıcısına aittir; diğer kaynaklarda araştırmanın nihai sonucunu göstermez. Önceki incelemede 18 ve 19'da kullanıcı girdisindeki rakamlar boşluklar kaldırıldığında bulunmuştu. Ad/soyad ile numarayı farklı satırlara yerleştiren form düzenini kişisel verisiz bir örnekte koru. Etiket, kişi bloğu ve alan sınırı destekliyorsa değeri çıkar; desteklemiyorsa neden doğrulanamadığını belirt. Bütün sayfadan rakam birleştirme.

## Düzeltme turu

Önce yanlış kişiye veya sürüme ait değerin yayımlanmasını engelle. Ardından özgün girdi ve bildirge düzenini düzelt. Dört senaryoyu geçici arşivde regresyona ekle. Her tabloda durum, kaynak sürümü ve gerçekten okunan alanı doğrula. Arayüz testinin yalnız JavaScript dosyasındaki dizeleri kontrol ettiğini raporda ayır; örnek satırın kaynak bağlantısına tarayıcıda tıklayıp doğru sürümün açıldığını da göster. Altı paketi yeniden çalıştır, sonuçları 008-RAPOR.md dosyasına ekle ve Codex'e yeniden inceleme mesajı ver. 007 ve saha kurulumu ayrı kalır.
