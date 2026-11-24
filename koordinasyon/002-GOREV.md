# 002 · Gizlilik (T.C. maskeleme) kısıtının kaldırılması, hibrit belge üretiminde yanıtın engellenmemesi ve çakışmada kullanıcıya sorulması

## İstenen sonuç

Kullanıcı:
> `"Oner Sir e verilmesi icin akras yapim sartnamesini olsustur ve pdf yap. gerekirse internetten bak. bu belge oner sir e santiyede takip etmesi icin verilecek."`

gibi bir komut verdiğinde veya genel olarak sistemle çalışırken şu üç davranış kesin olarak sağlanmalıdır:

1. **Gizlilik / T.C. Kimlik Maskelemesi (`*******8984`) Tamamen Kaldırılmalı:**
   - Kullanıcı kendi yerel kurum arşivinde çalıştığı için hiçbir yerde T.C. kimlik numarası gizliliği/maskelemesi uygulanmamalıdır.
   - Sohbet yanıtlarında, belge özetlerinde, soru kartı kayıtlarında, oturum geçmişinde ve üretilen PDF/Excel belgelerinde 11 haneli T.C. kimlik numaraları `*******` ile yıldızlanmadan **açık olarak** gösterilmelidir.
   - `mask_tc_kimlik_no()` ve `redact_tc_numbers_in_text()` fonksiyonları numarayı yıldızlamak yerine açık 11 haneli değeri (veya metni olduğu gibi) döndürmeli; resmî belge özetlerinde `"gizlilik gereği sohbette maskelenmiştir"` yerine doğrudan doğrulanan T.C. kimlik numarası (ör. `29215558984 (Doğrulandı · PDF'ye eklendi)`) yazılmalıdır.

2. **Şartname / Belge / PDF Oluşturma İsteklerinde Yanıt ve PDF Asla `"Doğrulama Uyarısı — Yanıt Yayınlanmadı"` İle Engellenmemeli; Çakışma Varsa Kullanıcıya Sorulmalı:**
   - Yukarıdaki Öner Şir örneğinde model arşivden `ÖNER ŞİR.docx` belgesini okuyup kişinin görevini (*Jeoloji Mühendisi*) ve firmasını (*İstanbul Zemin Mühendisliği*) doğru almış, ardından genel mühendislik bilgisiyle (TS EN 1537, `15.2 mm`, `1860 MPa`, `0.40 - 0.45`, `%25, %50, %75, %100, %125`) Ankraj Yapım Şartnamesi yazıp `run_python` ile PDF dosyasını (`Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf`) başarıyla üretmiştir.
   - Ancak `GeneralAssistantService.stream_run()`, arşivden tek bir personel belgesi okundu diye tüm yanıtı `knowledge_type = "archive"` saymış ve `verify_answer_claims()` şartnamedeki mühendislik sayılarını `ÖNER ŞİR.docx` içinde bulamayınca **üretilen yanıtı ve PDF'i reddedip kullanıcıya göstermemiştir (`Doğrulama Uyarısı — Yanıt Yayınlanmadı`)**.
   - **Yeni Kural:**
     - **A) Hibrit Belge / Şartname / Taslak Üretimi:** Kullanıcı bir belge, şartname, talimat, föy, dilekçe, rapor taslağı veya PDF/Excel dosyası oluşturulmasını istediğinde (veya `"gerekirse internetten bak"`, `"oluştur"`, `"hazırla"`, `"şartnamesini yaz"` dediğinde) ya da `created_outputs` / `created_pdfs` üretildiğinde; arşivden alınan kişi/firma/proje bilgilerinin yanına eklenen genel mühendislik/standart değerleri (`0.40`, `15.2`, `1537`, `1860` vb.) yüzünden yanıt **asla reddedilmemeli (`validation_rejected = False`, `abstained = False`)**; hem üretilen metin hem de üretilen PDF/Excel indirme kartı kullanıcıya eksiksiz yayınlanmalıdır.
     - **B) Gerçek Veri Çakışması Durumunda Reddetmek Yerine Kullanıcıya Sorma:** Eğer doğrulama katmanı yanıtı tamamen engellemek yerine arşiv belgeleri arasında veya varlık-tutar eşleşmesinde gerçek bir **çakışma** (`attribution_errors`, `polarity_errors` veya aynı varlık için arşivde birden fazla çelişkili değer) tespit ederse ya da arşiv dışı sayısal değerler kullanılmışsa:
       - Yanıtı ve üretilen PDF/dosyayı **gizlememeli / silmemeli** (`Doğrulama Uyarısı — Yanıt Yayınlanmadı` ekranı yerine asıl yanıtı ve üretilen dosyayı göstermeli).
       - Eğer bir çakışma veya arşivde yer almayan ek teknik değerler varsa, yanıtın sonunda veya etkileşimli soru kartıyla (`interactive_cards`) kullanıcıya açıkça **sormalı**: *"Belgede/yanıtta şu değerler kullanıldı (veya arşivde şu çakışma tespit edildi: ...). Bu haliyle kalsın mı, yoksa hangi değeri/kaynağı kullanmamı istersiniz?"*

3. **Python (`run_python`) İle Dosya Üretiminde `PdfExportService` Dönüş Tipi Uyumluluğu ve Başarılı Tekrar Denemede Eski Hata Uyarısının Temizlenmesi:**
   - Model `run_python` içinde `res = PdfExportService().export_markdown_to_pdf(...)` çağırdığında `res` bir `dict` döndüğü için, model `shutil.copy2(res, ...)` veya `os.path.exists(res)` yazdığında ilk adımda `TypeError: expected str, bytes or os.PathLike object, not dict` hatası almaktadır.
   - `PdfExportService.export_markdown_to_pdf()` tarafından döndürülen sözlük (`dict` alt sınıfı olarak `os.PathLike` protokolünü destekleyen `__fspath__` metoduna sahip bir `PdfExportResult(dict)` sınıfı ile) hem `res["file_path"]` gibi sözlük erişimini hem de `os.path.exists(res)` / `shutil.copy2(res, dest)` gibi `PathLike` kullanımlarını doğrudan desteklemelidir! Böylece model `shutil.copy2(res, ...)` yazsa bile ilk denemede `TypeError` almadan çalışır.
   - Ayrıca `GeneralAssistantService.stream_run()` içinde: Eğer model ilk `run_python` adımında bir hata alıp sonraki adımda hatasını düzelterek geçerli bir çıktı dosyası (`created_outputs` / `created_pdfs`) ürettiyse, önceki başarısız denemenin `stream_warnings` / `had_failed_python` uyarısı (`Python görevi 'script_execution' adımında başarısız oldu...`) nihai başarılı yanıtta temizlenmeli; görev `completed` ve `verified` olarak teslim edilmelidir.

## Kapsam ve etkilenen dosyalar

- `services/official_document_service.py`
  - `mask_tc_kimlik_no(tc: str)` ve `redact_tc_numbers_in_text(text: str)`: T.C. kimlik numaralarını yıldızlamayı (`*******`) bırakıp açık değeri/metni olduğu gibi döndürmeli.
  - `_complete_draft_and_generate_pdf()` ve ilgili özet mesajları: `"gizlilik gereği sohbette maskelenmiştir"` ifadeleri kaldırılıp doğrulanan T.C. kimlik numarası açıkça gösterilmeli.
- `services/conversation_context_service.py`
  - T.C. kimlik numaralarının oturum geçmişinde ve taslak alanlarında maskelenmeden açık taşınması sağlanmalı.
- `services/pdf_export_service.py`
  - `PdfExportResult(dict)` (içinde `def __fspath__(self) -> str: return str(self.get("file_path") or "")` tanımlı `dict` alt sınıfı) kullanılarak `export_markdown_to_pdf` dönüş değerinin hem `dict` hem `os.PathLike` olarak hatasız çalışması sağlanmalı.
- `services/general_assistant_service.py`
  - `stream_run()` içinde:
    - Sonraki bir `run_python` adımı başarıyla dosya ürettiyse (`bool(created_outputs)`), önceki adımın geçici Python hata uyarıları (`stream_warnings`) temizlenmeli ve `had_failed_python` yalnızca **hiçbir başarılı çıktı üretilemediyse** veya **son Python adımı da başarısız olduysa** hata tetiklemeli.
    - Doğrulama katmanı (`verify_answer_claims`) kontrolünde (`lines 2931-2971`):
      - Yanıt **asla** `"### Doğrulama Uyarısı — Yanıt Yayınlanmadı"` metniyle ezilip gizlenmemeli ve üretilen `created_outputs` / `pdf_info` iptal edilmemeli.
      - Eğer kullanıcı belge/şartname/taslak/PDF oluşturma istediyse veya arşiv kaynakları sadece kişi/firma/görev bağlamı (`ÖNER ŞİR.docx` vb.) sağlarken metin genel teknik/standart değerler içeriyorsa (`unsupported_numbers` varsa ama varlık-tutar/kutupluluk çakışması yoksa), yanıt ve PDF `status="completed"`, `verified=True` olarak teslim edilmeli.
      - Eğer gerçek bir çakışma (`attribution_errors` veya `polarity_errors`) varsa, asıl yanıt ve üretilen PDF yine de kullanıcıya gösterilmeli; yanıta çakışmayı açıklayan ve kullanıcının tercihini soran net bir soru bloğu / etkileşimli soru kartı (`interactive_cards`) eklenmeli.
- `tests/`
  - Daha önce T.C. kimlik numarasının sohbette `*******` ile maskelendiğini (`assert valid_tc not in answer_text` veya `"*******"`) bekleyen testler, yeni "gizlilik/maskeleme yok — açık T.C. gösterimi" kuralına göre güncellenmeli.
  - Yeni regresyon testleri eklenmeli.

## Kabul ölçütleri

1. **Gizlilik / Maskeleme Yok:**
   - `mask_tc_kimlik_no("29215558984")` ve `redact_tc_numbers_in_text("TC: 29215558984")` çağrıları numarayı yıldızlamadan `"29215558984"` ve `"TC: 29215558984"` döndürür.
   - Resmî belge ve sohbet yanıtlarında T.C. kimlik numarası hem sohbette hem PDF'te açık olarak yer alır.
2. **Hibrit Şartname / Belge Üretiminde Yanıtın ve PDF'in Yayınlanması (Öner Şir Senaryosu):**
   - Arşivde yalnızca `ÖNER ŞİR.docx` (Adı Soyadı: Öner Şir, T.C.: `29215558984`, Görevi: Jeoloji Mühendisi, Firma: İstanbul Zemin Mühendisliği) varken, model Öner Şir adına teknik standart değerleri (`1537`, `15.2`, `1860`, `0.40`, `0.45`, `25`, `50`, `75`, `100`, `125`) içeren bir Ankraj Yapım Şartnamesi ve PDF ürettiğinde:
     - Yanıt `"Doğrulama Uyarısı — Yanıt Yayınlanmadı"` ile reddedilmez.
     - Şartname metni ve üretilen `Ankraj_Yapim_Sartnamesi_Oner_Sir.pdf` (`file_exports` / `pdf_export`) kullanıcıya başarıyla (`status == "completed"`) teslim edilir.
3. **Çakışma Durumunda Reddetmek Yerine Kullanıcıya Sorma:**
   - Yanıtta arşiv belgeleriyle gerçek bir çakışma (`attribution_errors` / `polarity_errors`) tespit edildiğinde, modelin ürettiği taslak yanıt gizlenmez; çakışan değerler kullanıcıya gösterilip hangi değerin/kaynağın kullanılacağını soran soru/kart sunulur.
4. **`PdfExportService` `PathLike` Desteği ve Python Tekrar Deneme Temizliği:**
   - `res = PdfExportService().export_markdown_to_pdf(...)` sonucu doğrudan `os.path.exists(res)` ve `shutil.copy2(res, hedef)` ile çağrıldığında `TypeError` vermez.
   - İlk `run_python` adımı hata verip ikinci `run_python` adımı başarıyla PDF ürettiğinde nihai yanıtta `Python görevi 'script_execution' adımında başarısız oldu` uyarısı yer almaz.

## Test senaryoları

- `.\.venv\Scripts\python.exe -m pytest tests/test_session_continuity.py tests/test_official_documents_and_cards.py tests/test_stage3_scope_and_context.py tests/test_document_workflow_cards.py tests/test_assistant_stream_pdf.py -q`
- Yeni regresyon testleri:
  1. **Öner Şir Ankraj Şartnamesi + PDF Testi:** Arşivden `ÖNER ŞİR.docx` okunup teknik sayılar (`0.40, 0.45, 15.2, 1537, 1860, 25, 50, 75, 100, 125`) içeren şartname ve PDF üretildiğinde yanıtın yayınlandığı, `file_exports` içinde PDF'in döndüğü ve eski adım `TypeError` uyarısının çıkmadığı doğrulanmalı.
  2. **`PdfExportResult` `os.PathLike` Testi:** `export_markdown_to_pdf` dönüş değerinin `os.fspath(res)`, `os.path.exists(res)` ve `shutil.copy2(res, ...)` ile doğrudan çalıştığı doğrulanmalı.
  3. **Açık T.C. ve Çakışmada Kullanıcıya Sorma Testi:** T.C. kimlik numarasının sohbette ve PDF'te maskelenmeden açık göründüğü; çakışma durumunda ise yanıtın silinmeyip kullanıcıya çakışma sorusu/kartı sunulduğu doğrulanmalı.

## Antigravity’ye gönderilecek mesaj

> İstanbulzemin projesinde `koordinasyon/002-GOREV.md` dosyasını oku ve uygula. Kabul ölçütlerini test et. Yaptığın değişiklikleri, çalıştırdığın testleri ve kalan eksikleri `koordinasyon/002-RAPOR.md` dosyasına kaydet. Sonunda Halit’in Codex’e göndereceği inceleme mesajını ver.
