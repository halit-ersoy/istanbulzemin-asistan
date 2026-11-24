# İstanbulzemin proje koordinasyonu

Halit öncelikleri belirler ve iki asistan arasındaki mesajları iletir. Codex görev tanımını yazar, uygulamayı inceler ve kabul kararını kaydeder. Antigravity kodu uygular, test eder ve uygulama raporunu yazar.

## Bir görev nasıl ilerler?

1. Halit bir talep ilettiğinde Codex mevcut kodu ve ilgili kayıtları inceler. Bu klasörde sıradaki numarayla bir görev açar. İlk görev için dosya adları aşağıdaki gibidir.
   - `001-GOREV.md` — İstenen sonuç, kapsam, etkilenen akışlar, kabul ölçütleri, test senaryoları ve Antigravity’ye iletilecek hazır mesaj.
   - `001-RAPOR.md` — Antigravity’nin yaptığı değişiklikler, değişen dosyalar, çalıştırdığı komutlar ve sonuçları, açık kalan noktalar ve Halit’in Codex’e ileteceği hazır mesaj.
   - `001-INCELEME.md` — Codex’in kod ve çıktı üzerinden bağımsız kontrolü, her kabul ölçütünün sonucu ve karar.
2. Halit görev mesajını Antigravity’ye verir. Antigravity görev dosyasını okur, uygular ve raporu aynı klasöre kaydeder. Son cevabında Codex’e gönderilecek mesajı verir.
3. Halit dönüş mesajını Codex’e verir. Codex rapordaki iddiaları gerçek kod, test ve gerektiğinde kullanıcı arayüzü üzerinden kontrol eder. İnceleme sonucu **Kabul edildi** veya **Düzeltme gerekli** olur. Doğrulanamayan maddeler gerekçesiyle belirtilir.
4. Düzeltme gerekiyorsa Codex aynı görev numarasıyla takip talimatını ve hazır mesajı yazar. Antigravity rapora, Codex incelemeye tarihli yeni bir tur ekler. Böylece önceki bulgular korunur.

## Devir mesajları

Codex’in her yeni görevde dolduracağı mesaj:

> İstanbulzemin projesinde `koordinasyon/001-GOREV.md` dosyasını oku ve uygula. Kabul ölçütlerini test et. Yaptığın değişiklikleri, çalıştırdığın testleri ve kalan eksikleri `koordinasyon/001-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Codex’e göndereceği inceleme mesajını ver.

Antigravity’nin rapor sonunda dolduracağı mesaj:

> `koordinasyon/001-GOREV.md` ve `koordinasyon/001-RAPOR.md` hazır. Değişiklikleri kod ve test çıktılarıyla karşılaştır, kabul ölçütlerini kontrol et ve kararını `koordinasyon/001-INCELEME.md` dosyasına kaydet. Düzeltme gerekiyorsa Antigravity’ye ileteceğim mesajı yaz.
