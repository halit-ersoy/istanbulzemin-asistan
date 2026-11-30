# 009 kabul incelemesi · 25 Kasım 2026

## Nihai karar · Bölüm 8 sonrası

**009 kabul edildi ve kapatıldı.** Önceki incelemenin iki açık bulgusu için kodu ve normal kurtarma yollarını kontrol ettim. Rapordaki sekiz paketi tek koşumda yeniden çalıştırdım. Sonuç **91 geçti, 2 bağımlılık uyarısı, 93,29 saniye**.

- **Silinen sohbet.** İki bağımsız bağlantıda hem silme önce hem geciken mesaj yazımı önce olduğunda başarılı silme sonrası aynı oturum için sohbet ve mesaj sayıları sıfır kaldı. Ham SQL ile yeniden ekleme tetikleyici tarafından engellendi. Diğer oturuma yazma ve kısa/kalıcı kilitteki HTTP davranışları korundu.
- **Çökme sonrası vektör temizliği.** İlk belge ve revizyon için gerçek alt süreç kesintisi, Qdrant kapalıyken kurtarma, sonraki açılışta temizlik ve tekrarlanan açılış testleri geçti. SQLite hazırlık sürümünü kaldırırken belge, sürüm ve koleksiyon kimliğini kalıcı temizlik işine yazıyor.
- **Ek hata deneyi.** Geçici disk tabanlı katalog ve gömülü Qdrant üzerinde v2 hazırlık noktaları yazıldıktan sonra akışı kestim. Etkin Qdrant istemcisinin silme çağrısına zaman aşımı enjekte ettim. İlk kurtarmadan sonra bir iş beklemede kaldı, v1 ve v2 için üçer nokta vardı. Erişim düzelip iş tekrar yürütülünce yalnız v2 sıfıra indi. V1'in üç noktası ve katalogdaki aranabilir sürüm 1 korundu. Kaynak dosya yeniden indekslenmedi.

Windows sinyal kapsamı önceki incelemede belirtilen CTRL_BREAK_EVENT deneyleridir. Canlı arşiv ve koleksiyon bu kabul deneylerinin dışında kaldı.

## Önceki inceleme kararı

**Karar: Düzeltme gerekli.** Arşiv durum uçları, yavaş indeksleme sırasında yazıcı kilidinin kısalması ve geçici kilitte sohbet silme yanıtları için testler geçti. İki ek deneyde sohbetin silindikten sonra yeniden oluştuğu ve zorla kapanıştan sonra Qdrant'ta sahipsiz noktaların kaldığı görüldü.

## Kabul kayıtları

Raporun sekiz paketini iki koşumda yeniden çalıştırdım. 009 paketi 9/9 (13,54 sn), diğer yedi paket 80/80 (66,71 sn) geçti. Deneyler geçici katalog ve vektör depolarıyla yapıldı.

- Harici BEGIN IMMEDIATE altında durum uçlarının SQL yazmadan 200 dönmesi, çoklu yoklama sırasında işin ilerlemesi ve yavaş vektör yazımı sırasında eşzamanlı sohbet silme testleri geçti. Rapordaki milisaniye değerleri uygulayıcının ölçümleridir. Arayüz testinde JS sözleşmesi denetleniyor; bu incelemede ayrıca tarayıcıda yük deneyi yapılmadı.
- Kısa kilit, kalıcı kilitte 503 ve Retry-After, kilit dışı hatada 500 ve yinelenen silmede 404 testleri geçti. Gecikmiş yazının silmeden sonra başladığı senaryo korunuyor. Silmeyle örtüşen iki bağlantılı yazma aşağıda açık.
- Windows alt süreçlerinde tek ve çift CTRL_BREAK_EVENT ile kapanış testleri geçti. Fiziksel Ctrl+C/SIGINT için ayrı bir terminal deneyi bu koşumda yok. Qdrant kapasitesi ayrı raporlanmış; canlı koleksiyon boyutu yeniden ölçülmedi.

## 1. Silinen sohbetin geciken yazıyla geri gelmesi

Tek geçici SQLite dosyasına bağlı iki gerçek CatalogModel örneğiyle aynı oturumu kullandım. İlk bağlantıda append_chat_message silinme kaydını kontrol ettikten hemen sonra, oturumu okuyacağı SELECT öncesinde SQL izleme geri çağrısıyla beklettim. İkinci bağlantıdaki delete_chat_session başarıyla tamamlandı. İlk yazmayı serbest bırakınca asistan mesajı kaydedildi. Son sayım aynı kimlikle **1 silinme kaydı, 1 sohbet, 1 mesaj** verdi.

models/catalog_model.py içindeki append_chat_message ve açık kimlikle create_chat_session yollarında kontrol ve yazma arasını bağlantıya özel kilit koruyor. Veritabanı düzeyinde kontrol, gerekirse oturum oluşturma ve mesaj yazma aynı kısa yazma işlemi kapsamında olmalı veya eşdeğer bir veritabanı kısıtı uygulanmalı. Doğrulama iki bağımsız bağlantı ve belirlenmiş adım sırasıyla yapılsın. İki olası sıralamada da başarılı silme sonrasında sohbet ve mesaj sayıları 0 kalmalı. Diğer oturumlar yazılabilmeli.

## 2. Çökme sonrası SQLite temizlenirken Qdrant noktalarının kalması

Üç ayrı Python süreci ve aynı geçici disk tabanlı katalog/Qdrant ile sınadım. İlk süreç v1'i yayımladı. İkinci süreç v2 için gerçek Qdrant staging yazımı döndüğü anda, katalogdaki ikinci commit başlamadan os._exit(42) ile sonlandı. Üçüncü süreç depoları yeniden açtı ve recover_interrupted_archive_runs_and_queue çağırdı. Kurtarma **1 hazırlık sürümünü temizledi** bildirdi. SQLite'ta v2 satırı 0 oldu; Qdrant'ta v2'nin 3 noktası ve yayımlanmış v1'in 3 noktası hâlâ vardı. Bu deneyde v1 kaybı veya v2'nin kullanıcıya gösterilmesi gözlenmedi. Sorun, iki depoda temizliğin ayrışması ve sonraki denemeler için silinecek sürüm bilgisinin kaybedilmesi.

models/catalog_model.py içindeki kurtarma staging satırlarını temizliyor. Eski sürümlerin hazırlanan sürüme karışmaması için sürüme ve koleksiyona özgü silme bilgisini kalıcı olarak koru. Qdrant erişilebilir olduğunda temizliği tekrar yürüt, yayımlanmış sürümü koru. Çözüm yalnız aynı dosyanın ileride tekrar indekslenmesine bağlı kalmamalı. İlk belge ve revizyon için gerçek alt süreç kesintisi, Qdrant erişilemiyorken ilk kurtarma ve ikinci açılışta başarılı/idempotent temizlik deneylerini ekle.

## Yeniden inceleme için

İki hatayı ayrı regresyonlarla kapat. Önce/sonra kayıt ve nokta sayılarını, kısa kilit davranışının korunduğunu ve sekiz paket sonucunu 009-RAPOR.md'ye ekle. Canlı sohbet, arşiv ve Qdrant koleksiyonu bu deneylerin dışında kalmalı.
