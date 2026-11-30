# IntelliJ Code Analysis · tam envanter ve Antigravity düzeltme görevi

30 Kasım 2026. Açık IntelliJ IDEA 2026.2.1 Code Analysis ağacının tüm dalları genişletilip dosya başlıkları ve konumlu kayıtlar dışa aktarıldı. Çalışma ağacında HEAD 066c8e7. 68 dosyada 1688 bulgu (26 hata, 1662 uyarı) var. Her kaydın kimliği, IDE seviyesi, dosyası, satırı, sütunu ve özgün mesajı aşağıdadır. İlk analizin kapsam seçimi panelde belirtilmiyor. Sonuçları güncel proje genelindeki yeniden taramayla karşılaştır.

## Antigravity uygulama sırası

1. Aynı Python SDK ve Project Default profiliyle güncel bir başlangıç taraması al. Satır kaydıysa özgün mesaj ve çevreleyen sembolle eşleştir. Her IA kimliğinin kapanışını izle.
2. Önce 26 kırmızı kaydı incele. Test kodunda 25 çözümlenemeyen referans var. Diğer hata IA-1520 olup Markdown raporunda kapanmamış görünen details öğesiyle ilgilidir. Örnek etiket metni amaçlandıysa kod biçiminde göster, HTML amaçlandıysa etiketi doğru kapat. test_assistant_stream_pdf.py satır 1114 içindeki re.search çağrısını ve test_general_research_routing_011.py satır 2924 içindeki Sequence açıklamasını çöz. Test dalını gerçekten çalıştır. Diğer kırmızıların çoğu mock veya monkeypatch hedeflerinde. Üyenin gerçek sınıfını ve testin hangi nesneyi değiştirdiğini kontrol et. Test yanlış üyeyi hedefliyorsa doğru nesneyi bağla.
3. Atama öncesi erişim, ulaşılamayan dal, çağrı imzası, olası None, bytes/metin anahtarı ve taban sınıf imzası bulgularına öncelik ver. Başarısızlık, boş sonuç, iptal ve Windows yollarını kapsa. Aynı veri yapısı çok sayıda çağrıda yanlış çıkarılıyorsa üreticinin gerçek dönüş tipini düzelt. Kör tür dönüşümlerinden kaçın.
4. SQL lehçesine ilişkin 877 uyarı var. SQL kullanan yerlerde sürücüyü doğrula. sqlite3/FTS5 kapsamına IntelliJ proje düzeyinde SQLite lehçesini ata. IDE önerisindeki farklı veritabanı adlarını değiştirme talimatı olarak yorumlama. Gerçek sorguları geçici katalogla sına.
5. Kullanılmayan importların yan etkilerini ve yeniden dışa aktarımları denetle. Regex düzenlemelerinde yakalama gruplarını ve eşleşme davranışını koru. Tekrarlanan jQuery seçimlerinde dinamik DOM değişikliklerini hesaba kat. Arayüzü yeniden çizdikten sonra seçimler ve olaylar çalışmalı. Markdown bağlantılarında uygulama içi kaynak adresleri ile belge içi bağlantıların davranışını ayrı doğrula.
6. Her kayıt için yapılan değişikliği, ilgili testi ve son IDE durumunu raporla. Bir kök nedenin kapattığı tüm kimlikleri birlikte yazabilirsin. Kanıtlanmış yanlış pozitif varsa en dar kapsamda gerekçesini göster. Denetimleri genel olarak kapatma, seviyelerini düşürme veya kaynakları topluca kapsam dışı bırakma.
7. Geçici test verisiyle etkilenen testleri ve birleşik regresyonu çalıştır. Sonra tüm proje kaynak ve testlerini aynı profille yeniden tara. Yeni ortaya çıkan kayıtları da çöz veya açıkça listele. Önce/sonra sayımı, kalan kimlikler, komutlar ve kanıtlarla koordinasyon/INTELLIJ-CODE-ANALYSIS-UYGULAMA-RAPORU.md dosyasını hazırla. Canlı arşiv ve saha kurulumu bu görevin dışındadır.

## Dosya ve konum bazında tam liste

Konumlar satır:sütun biçimindedir. Aynı mesajın farklı oluşumları ayrı kayıtlardır.

### tests/test_stage3_scope_and_context.py

- **IA-0001** · Warning · 7:1 · <code>Unused import statement &#39;from unittest.mock import MagicMock&#39;</code>
- **IA-0002** · Warning · 250:39 · <code>SQL dialect is not configured.</code>
- **IA-0003** · Warning · 251:39 · <code>SQL dialect is not configured.</code>
- **IA-0004** · Warning · 253:14 · <code>SQL dialect is not configured.</code>
- **IA-0005** · Warning · 257:14 · <code>SQL dialect is not configured.</code>
- **IA-0006** · Warning · 304:42 · <code>SQL dialect is not configured.</code>

### models/schemas.py

- **IA-0007** · Warning · 6:1 · <code>Unused import statement &#39;from datetime import datetime&#39;</code>

### main.py

- **IA-0008** · Warning · 6:32 · <code>Unused import statement &#39;timezone&#39;</code>

### tests/test_python_recovery_and_deps.py

- **IA-0009** · Warning · 6:1 · <code>Unused import statement &#39;import subprocess&#39;</code>
- **IA-0010** · Warning · 329:13 · <code>This code is unreachable</code>

### tests/test_github_live_updater.py

- **IA-0011** · Warning · 9:1 · <code>Unused import statement &#39;import sys&#39;</code>
- **IA-0012** · Warning · 14:70 · <code>Unused import statement &#39;run_git&#39;</code>

### tests/test_deep_analysis_model_driven.py

- **IA-0013** · Warning · 12:1 · <code>Unused import statement &#39;import pytest&#39;</code>
- **IA-0014** · Warning · 13:1 · <code>Unused import statement &#39;from fastapi.testclient import TestClient&#39;</code>
- **IA-0015** · Warning · 17:5 · <code>Unused import statement &#39;ConfidentialityLevel&#39;</code>
- **IA-0016** · Warning · 18:5 · <code>Unused import statement &#39;ExtractedChunk&#39;</code>
- **IA-0017** · Warning · 19:5 · <code>Unused import statement &#39;FileCategory&#39;</code>
- **IA-0018** · Warning · 20:5 · <code>Unused import statement &#39;FileHealthStatus&#39;</code>
- **IA-0019** · Warning · 21:5 · <code>Unused import statement &#39;FileInventoryRecord&#39;</code>
- **IA-0020** · Warning · 22:5 · <code>Unused import statement &#39;JobStatus&#39;</code>
- **IA-0021** · Warning · 23:5 · <code>Unused import statement &#39;JobType&#39;</code>
- **IA-0022** · Warning · 24:5 · <code>Unused import statement &#39;ProcessingJobRecord&#39;</code>
- **IA-0023** · Warning · 27:57 · <code>Unused import statement &#39;DeepIndexService&#39;</code>
- **IA-0024** · Warning · 29:1 · <code>Unused import statement &#39;from views.web_view import create_app&#39;</code>
- **IA-0025** · Warning · 149:28 · <code>SQL dialect is not configured.</code>
- **IA-0026** · Warning · 152:14 · <code>SQL dialect is not configured.</code>
- **IA-0027** · Warning · 153:14 · <code>SQL dialect is not configured.</code>
- **IA-0028** · Warning · 157:20 · <code>SQL dialect is not configured.</code>
- **IA-0029** · Warning · 200:14 · <code>SQL dialect is not configured.</code>
- **IA-0030** · Warning · 249:39 · <code>SQL dialect is not configured.</code>
- **IA-0031** · Warning · 346:47 · <code>SQL dialect is not configured.</code>
- **IA-0032** · Warning · 351:14 · <code>SQL dialect is not configured.</code>
- **IA-0033** · Warning · 410:41 · <code>SQL dialect is not configured.</code>

### tests/test_pdf_date_policy.py

- **IA-0034** · Warning · 11:1 · <code>Unused import statement &#39;import services.pdf_export_service as pdf_mod&#39;</code>

### tests/test_pdf_layout_modes.py

- **IA-0035** · Warning · 12:1 · <code>Unused import statement &#39;from models.engine_model import EngineModel&#39;</code>
- **IA-0036** · Warning · 13:1 · <code>Unused import statement &#39;from models.schemas import SecurityPolicy&#39;</code>

### views/templates/index.html

- **IA-0037** · Warning · 3:224 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0038** · Warning · 3:231 · <code>Cannot resolve file &#39;app.webmanifest&#39;</code>
- **IA-0039** · Warning · 3:272 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0040** · Warning · 3:279 · <code>Cannot resolve file &#39;app-192.png&#39;</code>
- **IA-0041** · Warning · 3:328 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0042** · Warning · 3:335 · <code>Cannot resolve file &#39;app-192.png&#39;</code>
- **IA-0043** · Warning · 3:362 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0044** · Warning · 3:369 · <code>Cannot resolve file &#39;install.js&#39;</code>
- **IA-0045** · Warning · 3:426 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0046** · Warning · 3:433 · <code>Cannot resolve file &#39;dashboard.css&#39;</code>
- **IA-0047** · Warning · 3:462 · <code>Cannot resolve directory &#39;static&#39;</code>
- **IA-0048** · Warning · 3:469 · <code>Cannot resolve file &#39;dashboard.js&#39;</code>

### tests/test_archive_watcher_and_progress.py

- **IA-0049** · Warning · 13:1 · <code>Unused import statement &#39;from zipfile import ZipFile&#39;</code>
- **IA-0050** · Warning · 20:1 · <code>Unused import statement &#39;from models.ollama_model import OllamaModel&#39;</code>
- **IA-0051** · Warning · 23:46 · <code>Unused import statement &#39;ArchiveWatcherService&#39;</code>
- **IA-0052** · Warning · 509:39 · <code>SQL dialect is not configured.</code>
- **IA-0053** · Warning · 1215:22 · <code>Local variable &#39;ops&#39; might be referenced before assignment</code>
- **IA-0054** · Warning · 1574:22 · <code>Local variable &#39;ops&#39; might be referenced before assignment</code>
- **IA-0055** · Warning · 1758:22 · <code>Local variable &#39;ops&#39; might be referenced before assignment</code>
- **IA-0056** · Warning · 1996:14 · <code>SQL dialect is not configured.</code>
- **IA-0057** · Warning · 2005:18 · <code>SQL dialect is not configured.</code>

### tests/test_bulk_research_and_verified_excel.py

- **IA-0058** · Warning · 11:1 · <code>Unused import statement &#39;import time&#39;</code>
- **IA-0059** · Warning · 167:32 · <code>SQL dialect is not configured.</code>
- **IA-0060** · Warning · 200:35 · <code>Cannot find reference &#39;utils&#39; in &#39;openpyxl&#39;</code>
- **IA-0061** · Warning · 441:20 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (bool | float | int | Decimal | str | CellRichText | datetime | date | time | timedelta | DataTableFormula | ArrayFormula | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>

### tests/test_stage5_tasks_and_pilot.py

- **IA-0062** · Warning · 13:1 · <code>Unused import statement &#39;import pytest&#39;</code>
- **IA-0063** · Warning · 16:1 · <code>Unused import statement &#39;from models.engine_model import EngineModel&#39;</code>
- **IA-0064** · Warning · 17:1 · <code>Unused import statement &#39;from models.schemas import ( ProcessingJobRecord, JobStatus, JobType, ResearchPlan, ...&#39;</code>
- **IA-0065** · Warning · 25:42 · <code>Unused import statement &#39;audit_pilot_catalog&#39;</code>
- **IA-0066** · Error · 152:41 · <code>Unresolved reference &#39;search_hybrid_rrf&#39;</code>

### tests/test_deep_analysis_progress_and_stop.py

- **IA-0067** · Warning · 15:28 · <code>Unused import statement &#39;JobStatus&#39;</code>
- **IA-0068** · Error · 126:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0069** · Warning · 169:9 · <code>Local variable &#39;release_doc2_seg2&#39; might be referenced before assignment</code>
- **IA-0070** · Warning · 182:52 · <code>SQL dialect is not configured.</code>
- **IA-0071** · Error · 185:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0072** · Error · 186:48 · <code>Unresolved reference &#39;_fetch_tags&#39;</code>
- **IA-0073** · Error · 190:14 · <code>Unresolved reference &#39;readiness&#39;</code>
- **IA-0074** · Error · 234:37 · <code>Unresolved reference &#39;stream&#39;</code>
- **IA-0075** · Warning · 262:54 · <code>SQL dialect is not configured.</code>
- **IA-0076** · Warning · 264:56 · <code>SQL dialect is not configured.</code>
- **IA-0077** · Error · 283:37 · <code>Unresolved reference &#39;stream&#39;</code>
- **IA-0078** · Error · 310:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0079** · Error · 317:48 · <code>Unresolved reference &#39;readiness&#39;</code>
- **IA-0080** · Error · 353:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0081** · Error · 356:14 · <code>Unresolved reference &#39;readiness&#39;</code>
- **IA-0082** · Warning · 369:53 · <code>SQL dialect is not configured.</code>
- **IA-0083** · Warning · 387:14 · <code>SQL dialect is not configured.</code>
- **IA-0084** · Error · 445:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0085** · Error · 446:48 · <code>Unresolved reference &#39;_fetch_tags&#39;</code>
- **IA-0086** · Error · 450:14 · <code>Unresolved reference &#39;readiness&#39;</code>
- **IA-0087** · Error · 480:37 · <code>Unresolved reference &#39;stream&#39;</code>
- **IA-0088** · Warning · 508:5 · <code>Unused import statement &#39;from models.schemas import ExtractionResult, FileHealthStatus&#39;</code>
- **IA-0089** · Warning · 533:14 · <code>SQL dialect is not configured.</code>
- **IA-0090** · Warning · 564:14 · <code>SQL dialect is not configured.</code>
- **IA-0091** · Warning · 571:14 · <code>SQL dialect is not configured.</code>
- **IA-0092** · Error · 617:33 · <code>Unresolved reference &#39;post&#39;</code>

### viewmodels/archive_ops_viewmodel.py

- **IA-0093** · Warning · 11:86 · <code>Unused import statement &#39;WorkerLockConflictError&#39;</code>
- **IA-0094** · Warning · 113:14 · <code>SQL dialect is not configured.</code>
- **IA-0095** · Warning · 137:14 · <code>SQL dialect is not configured.</code>
- **IA-0096** · Warning · 187:14 · <code>SQL dialect is not configured.</code>
- **IA-0097** · Warning · 210:14 · <code>SQL dialect is not configured.</code>
- **IA-0098** · Warning · 215:14 · <code>SQL dialect is not configured.</code>
- **IA-0099** · Warning · 223:16 · <code>SQL dialect is not configured.</code>
- **IA-0100** · Warning · 277:20 · <code>SQL dialect is not configured.</code>
- **IA-0101** · Warning · 302:16 · <code>SQL dialect is not configured.</code>

### tests/test_document_workflow_cards.py

- **IA-0102** · Warning · 10:1 · <code>Unused import statement &#39;from datetime import datetime&#39;</code>
- **IA-0103** · Warning · 87:10 · <code>SQL dialect is not configured.</code>
- **IA-0104** · Warning · 91:10 · <code>SQL dialect is not configured.</code>
- **IA-0105** · Warning · 97:16 · <code>SQL dialect is not configured.</code>
- **IA-0106** · Warning · 119:20 · <code>SQL dialect is not configured.</code>

### tests/test_lock_shutdown_concurrency_009.py

- **IA-0107** · Warning · 21:34 · <code>Unused import statement &#39;CatalogBusyError&#39;</code>
- **IA-0108** · Error · 302:49 · <code>Unresolved reference &#39;upsert_points&#39;</code>
- **IA-0109** · Warning · 311:14 · <code>SQL dialect is not configured.</code>
- **IA-0110** · Error · 403:41 · <code>Unresolved reference &#39;delete_chat_session&#39;</code>
- **IA-0111** · Warning · 670:16 · <code>SQL dialect is not configured.</code>
- **IA-0112** · Warning · 827:37 · <code>SQL dialect is not configured.</code>
- **IA-0113** · Warning · 828:37 · <code>SQL dialect is not configured.</code>
- **IA-0114** · Warning · 829:37 · <code>SQL dialect is not configured.</code>
- **IA-0115** · Warning · 833:22 · <code>SQL dialect is not configured.</code>
- **IA-0116** · Warning · 838:22 · <code>SQL dialect is not configured.</code>

### services/document_profile_service.py

- **IA-0117** · Warning · 13:1 · <code>Unused import statement &#39;from pathlib import Path&#39;</code>
- **IA-0118** · Warning · 189:16 · <code>SQL dialect is not configured.</code>

### tests/test_general_research_routing_011.py

- **IA-0119** · Warning · 17:28 · <code>Unused import statement &#39;ConfidentialityLevel&#39;</code>
- **IA-0120** · Warning · 25:5 · <code>Unused import statement &#39;_DummyOllama&#39;</code>
- **IA-0121** · Warning · 28:5 · <code>Unused import statement &#39;_extract_done_payload&#39;</code>
- **IA-0122** · Warning · 68:39 · <code>Signature of method &#39;_CountingFakeWebSearch.search_and_extract_with_status()&#39; does not match signature of the base method in class &#39;WebSearchService&#39;</code>
- **IA-0123** · Warning · 172:63 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0124** · Warning · 172:73 · <code>Redundant character escape &#39;\}&#39; in RegExp</code>
- **IA-0125** · Error · 2924:31 · <code>Unresolved reference &#39;Sequence&#39;</code>

### viewmodels/jobs_viewmodel.py

- **IA-0126** · Warning · 19:1 · <code>Unused import statement &#39;from workers.indexing_worker import IndexingWorker&#39;</code>
- **IA-0127** · Warning · 171:14 · <code>SQL dialect is not configured.</code>
- **IA-0128** · Warning · 199:53 · <code>&#39;&gt;&#39; is not supported between &#39;str | list[Unknown]&#39; and &#39;Literal[0]&#39;</code>
- **IA-0129** · Warning · 200:28 · <code>Expected type &#39;str | Buffer | SupportsFloat | SupportsIndex&#39;, got &#39;str | list[Unknown] | Unknown&#39; instead</code>
- **IA-0130** · Warning · 207:40 · <code>&#39;&gt;&#39; is not supported between &#39;str | list[Unknown]&#39; and &#39;Literal[0]&#39;</code>
- **IA-0131** · Warning · 208:28 · <code>Expected type &#39;str | Buffer | SupportsFloat | SupportsIndex&#39;, got &#39;str | list[Unknown] | Unknown&#39; instead</code>
- **IA-0132** · Warning · 266:25 · <code>SQL dialect is not configured.</code>
- **IA-0133** · Warning · 267:67 · <code>SQL dialect is not configured.</code>
- **IA-0134** · Warning · 558:16 · <code>SQL dialect is not configured.</code>
- **IA-0135** · Warning · 582:14 · <code>SQL dialect is not configured.</code>
- **IA-0136** · Warning · 583:14 · <code>SQL dialect is not configured.</code>
- **IA-0137** · Warning · 584:14 · <code>SQL dialect is not configured.</code>

### tests/test_phase3_completion.py

- **IA-0138** · Warning · 27:16 · <code>SQL dialect is not configured.</code>
- **IA-0139** · Warning · 30:23 · <code>SQL dialect is not configured.</code>
- **IA-0140** · Warning · 34:23 · <code>SQL dialect is not configured.</code>
- **IA-0141** · Warning · 39:16 · <code>SQL dialect is not configured.</code>
- **IA-0142** · Warning · 41:23 · <code>SQL dialect is not configured.</code>
- **IA-0143** · Error · 60:33 · <code>Unresolved reference &#39;post&#39;</code>
- **IA-0144** · Warning · 72:42 · <code>SQL dialect is not configured.</code>
- **IA-0145** · Warning · 79:45 · <code>SQL dialect is not configured.</code>
- **IA-0146** · Warning · 80:16 · <code>SQL dialect is not configured.</code>
- **IA-0147** · Warning · 86:53 · <code>SQL dialect is not configured.</code>
- **IA-0148** · Warning · 91:16 · <code>SQL dialect is not configured.</code>
- **IA-0149** · Warning · 99:23 · <code>SQL dialect is not configured.</code>
- **IA-0150** · Warning · 100:23 · <code>SQL dialect is not configured.</code>
- **IA-0151** · Warning · 105:27 · <code>SQL dialect is not configured.</code>
- **IA-0152** · Error · 107:53 · <code>Unresolved reference &#39;_record_run&#39;</code>
- **IA-0153** · Warning · 109:48 · <code>SQL dialect is not configured.</code>
- **IA-0154** · Warning · 122:42 · <code>SQL dialect is not configured.</code>
- **IA-0155** · Warning · 131:16 · <code>SQL dialect is not configured.</code>
- **IA-0156** · Warning · 132:16 · <code>SQL dialect is not configured.</code>
- **IA-0157** · Warning · 139:23 · <code>SQL dialect is not configured.</code>
- **IA-0158** · Warning · 148:26 · <code>SQL dialect is not configured.</code>
- **IA-0159** · Warning · 149:16 · <code>SQL dialect is not configured.</code>
- **IA-0160** · Warning · 150:16 · <code>SQL dialect is not configured.</code>
- **IA-0161** · Warning · 151:33 · <code>SQL dialect is not configured.</code>
- **IA-0162** · Warning · 153:16 · <code>SQL dialect is not configured.</code>
- **IA-0163** · Warning · 162:23 · <code>SQL dialect is not configured.</code>
- **IA-0164** · Warning · 171:26 · <code>SQL dialect is not configured.</code>
- **IA-0165** · Warning · 172:16 · <code>SQL dialect is not configured.</code>
- **IA-0166** · Warning · 173:16 · <code>SQL dialect is not configured.</code>
- **IA-0167** · Warning · 174:33 · <code>SQL dialect is not configured.</code>
- **IA-0168** · Warning · 176:16 · <code>SQL dialect is not configured.</code>
- **IA-0169** · Warning · 189:21 · <code>SQL dialect is not configured.</code>
- **IA-0170** · Warning · 193:23 · <code>SQL dialect is not configured.</code>
- **IA-0171** · Warning · 205:16 · <code>SQL dialect is not configured.</code>
- **IA-0172** · Warning · 219:16 · <code>SQL dialect is not configured.</code>
- **IA-0173** · Warning · 226:23 · <code>SQL dialect is not configured.</code>
- **IA-0174** · Warning · 234:16 · <code>SQL dialect is not configured.</code>
- **IA-0175** · Warning · 239:10 · <code>SQL dialect is not configured.</code>
- **IA-0176** · Warning · 277:14 · <code>SQL dialect is not configured.</code>
- **IA-0177** · Warning · 287:14 · <code>SQL dialect is not configured.</code>
- **IA-0178** · Warning · 325:14 · <code>SQL dialect is not configured.</code>
- **IA-0179** · Warning · 329:20 · <code>SQL dialect is not configured.</code>
- **IA-0180** · Warning · 342:30 · <code>SQL dialect is not configured.</code>
- **IA-0181** · Warning · 350:16 · <code>SQL dialect is not configured.</code>
- **IA-0182** · Warning · 374:26 · <code>SQL dialect is not configured.</code>
- **IA-0183** · Warning · 378:26 · <code>SQL dialect is not configured.</code>
- **IA-0184** · Error · 389:48 · <code>Unresolved reference &#39;is_available&#39;</code>
- **IA-0185** · Error · 390:48 · <code>Unresolved reference &#39;readiness&#39;</code>
- **IA-0186** · Error · 397:49 · <code>Unresolved reference &#39;run_worker_cycle&#39;</code>
- **IA-0187** · Warning · 441:39 · <code>SQL dialect is not configured.</code>
- **IA-0188** · Warning · 483:14 · <code>SQL dialect is not configured.</code>

### services/task_registry_service.py

- **IA-0189** · Warning · 16:1 · <code>Unused import statement &#39;import time&#39;</code>
- **IA-0190** · Warning · 57:13 · <code>This code is unreachable</code>
- **IA-0191** · Warning · 188:20 · <code>SQL dialect is not configured.</code>
- **IA-0192** · Warning · 211:24 · <code>SQL dialect is not configured. SQLite, DuckDB match best.</code>
- **IA-0193** · Warning · 223:14 · <code>SQL dialect is not configured.</code>
- **IA-0194** · Warning · 229:14 · <code>SQL dialect is not configured.</code>
- **IA-0195** · Warning · 233:16 · <code>SQL dialect is not configured. SQLite, DuckDB match best.</code>
- **IA-0196** · Warning · 254:20 · <code>SQL dialect is not configured.</code>
- **IA-0197** · Warning · 273:18 · <code>SQL dialect is not configured.</code>
- **IA-0198** · Warning · 291:18 · <code>SQL dialect is not configured.</code>
- **IA-0199** · Warning · 301:20 · <code>SQL dialect is not configured.</code>
- **IA-0200** · Warning · 324:22 · <code>SQL dialect is not configured.</code>
- **IA-0201** · Warning · 330:22 · <code>SQL dialect is not configured.</code>
- **IA-0202** · Warning · 335:22 · <code>SQL dialect is not configured.</code>
- **IA-0203** · Warning · 344:20 · <code>SQL dialect is not configured.</code>
- **IA-0204** · Warning · 370:18 · <code>SQL dialect is not configured.</code>
- **IA-0205** · Warning · 380:20 · <code>SQL dialect is not configured.</code>
- **IA-0206** · Warning · 404:18 · <code>SQL dialect is not configured.</code>
- **IA-0207** · Warning · 424:18 · <code>SQL dialect is not configured.</code>
- **IA-0208** · Warning · 438:20 · <code>SQL dialect is not configured.</code>
- **IA-0209** · Warning · 470:18 · <code>SQL dialect is not configured.</code>
- **IA-0210** · Warning · 476:18 · <code>SQL dialect is not configured.</code>
- **IA-0211** · Warning · 489:28 · <code>SQL dialect is not configured.</code>
- **IA-0212** · Warning · 499:20 · <code>SQL dialect is not configured.</code>
- **IA-0213** · Warning · 532:18 · <code>SQL dialect is not configured.</code>
- **IA-0214** · Warning · 538:20 · <code>SQL dialect is not configured.</code>
- **IA-0215** · Warning · 550:20 · <code>SQL dialect is not configured.</code>
- **IA-0216** · Warning · 567:14 · <code>SQL dialect is not configured.</code>
- **IA-0217** · Warning · 593:14 · <code>SQL dialect is not configured.</code>
- **IA-0218** · Warning · 605:14 · <code>SQL dialect is not configured.</code>
- **IA-0219** · Warning · 641:16 · <code>SQL dialect is not configured.</code>
- **IA-0220** · Warning · 692:14 · <code>SQL dialect is not configured.</code>
- **IA-0221** · Warning · 698:14 · <code>SQL dialect is not configured.</code>
- **IA-0222** · Warning · 755:15 · <code>SQL dialect is not configured.</code>
- **IA-0223** · Warning · 755:52 · <code>SQL dialect is not configured.</code>

### models/catalog_model.py

- **IA-0224** · Warning · 29:5 · <code>Unused import statement &#39;ConfidentialityLevel&#39;</code>
- **IA-0225** · Warning · 33:5 · <code>Unused import statement &#39;DocumentVersionRecord&#39;</code>
- **IA-0226** · Warning · 37:5 · <code>Unused import statement &#39;FactType&#39;</code>
- **IA-0227** · Warning · 38:5 · <code>Unused import statement &#39;FileCategory&#39;</code>
- **IA-0228** · Warning · 41:5 · <code>Unused import statement &#39;IndexVersionRecord&#39;</code>
- **IA-0229** · Warning · 43:5 · <code>Unused import statement &#39;JobType&#39;</code>
- **IA-0230** · Warning · 89:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0231** · Warning · 94:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0232** · Warning · 99:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0233** · Warning · 104:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0234** · Warning · 109:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0235** · Warning · 114:30 · <code>Unresolved attribute reference &#39;operation_lock&#39; for class &#39;Connection&#39;</code>
- **IA-0236** · Warning · 126:15 · <code>Signature of method &#39;CatalogConnection.cursor()&#39; does not match signature of the base method in class &#39;Connection&#39;</code>
- **IA-0237** · Warning · 126:30 · <code>Expected type &#39;None&#39;, got &#39;type[CatalogCursor]&#39; instead</code>
- **IA-0238** · Warning · 478:33 · <code>SQL dialect is not configured.</code>
- **IA-0239** · Warning · 482:38 · <code>SQL dialect is not configured.</code>
- **IA-0240** · Warning · 482:57 · <code>SQL dialect is not configured.</code>
- **IA-0241** · Warning · 483:38 · <code>SQL dialect is not configured.</code>
- **IA-0242** · Warning · 483:52 · <code>SQL dialect is not configured.</code>
- **IA-0243** · Warning · 483:126 · <code>SQL dialect is not configured.</code>
- **IA-0244** · Warning · 484:34 · <code>SQL dialect is not configured.</code>
- **IA-0245** · Warning · 484:72 · <code>SQL dialect is not configured.</code>
- **IA-0246** · Warning · 484:91 · <code>SQL dialect is not configured.</code>
- **IA-0247** · Warning · 488:38 · <code>SQL dialect is not configured.</code>
- **IA-0248** · Warning · 488:73 · <code>SQL dialect is not configured.</code>
- **IA-0249** · Warning · 492:38 · <code>SQL dialect is not configured.</code>
- **IA-0250** · Warning · 492:57 · <code>SQL dialect is not configured.</code>
- **IA-0251** · Warning · 493:38 · <code>SQL dialect is not configured.</code>
- **IA-0252** · Warning · 493:52 · <code>SQL dialect is not configured.</code>
- **IA-0253** · Warning · 505:42 · <code>SQL dialect is not configured.</code>
- **IA-0254** · Warning · 505:61 · <code>SQL dialect is not configured.</code>
- **IA-0255** · Warning · 505:83 · <code>SQL dialect is not configured.</code>
- **IA-0256** · Warning · 508:23 · <code>SQL dialect is not configured.</code>
- **IA-0257** · Warning · 508:37 · <code>SQL dialect is not configured.</code>
- **IA-0258** · Warning · 519:38 · <code>SQL dialect is not configured.</code>
- **IA-0259** · Warning · 519:87 · <code>SQL dialect is not configured.</code>
- **IA-0260** · Warning · 520:29 · <code>SQL dialect is not configured.</code>
- **IA-0261** · Warning · 524:38 · <code>SQL dialect is not configured.</code>
- **IA-0262** · Warning · 524:57 · <code>SQL dialect is not configured.</code>
- **IA-0263** · Warning · 526:38 · <code>SQL dialect is not configured.</code>
- **IA-0264** · Warning · 526:57 · <code>SQL dialect is not configured.</code>
- **IA-0265** · Warning · 535:38 · <code>SQL dialect is not configured.</code>
- **IA-0266** · Warning · 535:86 · <code>SQL dialect is not configured.</code>
- **IA-0267** · Warning · 545:38 · <code>SQL dialect is not configured.</code>
- **IA-0268** · Warning · 545:85 · <code>SQL dialect is not configured.</code>
- **IA-0269** · Warning · 552:38 · <code>SQL dialect is not configured.</code>
- **IA-0270** · Warning · 552:85 · <code>SQL dialect is not configured.</code>
- **IA-0271** · Warning · 861:38 · <code>SQL dialect is not configured.</code>
- **IA-0272** · Warning · 861:98 · <code>SQL dialect is not configured.</code>
- **IA-0273** · Warning · 881:38 · <code>SQL dialect is not configured.</code>
- **IA-0274** · Warning · 881:81 · <code>SQL dialect is not configured.</code>
- **IA-0275** · Warning · 884:20 · <code>SQL dialect is not configured.</code>
- **IA-0276** · Warning · 898:14 · <code>SQL dialect is not configured.</code>
- **IA-0277** · Warning · 917:38 · <code>SQL dialect is not configured.</code>
- **IA-0278** · Warning · 917:89 · <code>SQL dialect is not configured.</code>
- **IA-0279** · Warning · 919:37 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0280** · Warning · 1080:38 · <code>SQL dialect is not configured.</code>
- **IA-0281** · Warning · 1080:91 · <code>SQL dialect is not configured.</code>
- **IA-0282** · Warning · 1089:16 · <code>Expected type &#39;CatalogModel&#39;, got &#39;Self@CatalogModel | CatalogModel | None | Unknown&#39; instead</code>
- **IA-0283** · Warning · 1237:35 · <code>SQL dialect is not configured.</code>
- **IA-0284** · Warning · 1244:19 · <code>SQL dialect is not configured.</code>
- **IA-0285** · Warning · 1244:40 · <code>SQL dialect is not configured.</code>
- **IA-0286** · Warning · 1249:14 · <code>SQL dialect is not configured.</code>
- **IA-0287** · Warning · 1325:18 · <code>SQL dialect is not configured.</code>
- **IA-0288** · Warning · 1353:18 · <code>SQL dialect is not configured.</code>
- **IA-0289** · Warning · 1360:18 · <code>SQL dialect is not configured.</code>
- **IA-0290** · Warning · 1367:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;full_text&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0291** · Warning · 1371:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;extraction_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0292** · Warning · 1378:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;chunk_index&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0293** · Warning · 1379:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;char_start&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0294** · Warning · 1380:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;char_end&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0295** · Warning · 1381:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;page_number&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0296** · Warning · 1382:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;section_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0297** · Warning · 1383:44 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;section_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0298** · Warning · 1727:14 · <code>SQL dialect is not configured.</code>
- **IA-0299** · Warning · 1733:22 · <code>SQL dialect is not configured.</code>
- **IA-0300** · Warning · 1735:16 · <code>SQL dialect is not configured.</code>
- **IA-0301** · Warning · 1752:20 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0302** · Warning · 1758:14 · <code>SQL dialect is not configured.</code>
- **IA-0303** · Warning · 1774:14 · <code>SQL dialect is not configured.</code>
- **IA-0304** · Warning · 1781:33 · <code>SQL dialect is not configured.</code>
- **IA-0305** · Warning · 1784:26 · <code>SQL dialect is not configured.</code>
- **IA-0306** · Warning · 1787:16 · <code>SQL dialect is not configured.</code>
- **IA-0307** · Warning · 1801:20 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0308** · Warning · 1836:14 · <code>SQL dialect is not configured.</code>
- **IA-0309** · Warning · 1842:18 · <code>SQL dialect is not configured.</code>
- **IA-0310** · Warning · 1850:26 · <code>SQL dialect is not configured.</code>
- **IA-0311** · Warning · 1856:26 · <code>SQL dialect is not configured.</code>
- **IA-0312** · Warning · 1857:38 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Unknown | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0313** · Warning · 1862:51 · <code>SQL dialect is not configured.</code>
- **IA-0314** · Warning · 1867:31 · <code>SQL dialect is not configured.</code>
- **IA-0315** · Warning · 1867:84 · <code>SQL dialect is not configured.</code>
- **IA-0316** · Warning · 1869:26 · <code>SQL dialect is not configured.</code>
- **IA-0317** · Warning · 1870:26 · <code>SQL dialect is not configured.</code>
- **IA-0318** · Warning · 1872:20 · <code>SQL dialect is not configured.</code>
- **IA-0319** · Warning · 1905:20 · <code>SQL dialect is not configured.</code>
- **IA-0320** · Warning · 1932:26 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0321** · Warning · 1942:14 · <code>SQL dialect is not configured.</code>
- **IA-0322** · Warning · 1949:24 · <code>SQL dialect is not configured.</code>
- **IA-0323** · Warning · 1983:24 · <code>SQL dialect is not configured.</code>
- **IA-0324** · Warning · 2010:32 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0325** · Warning · 2012:24 · <code>SQL dialect is not configured.</code>
- **IA-0326** · Warning · 2027:24 · <code>SQL dialect is not configured.</code>
- **IA-0327** · Warning · 2081:14 · <code>SQL dialect is not configured.</code>
- **IA-0328** · Warning · 2095:18 · <code>SQL dialect is not configured.</code>
- **IA-0329** · Warning · 2099:18 · <code>SQL dialect is not configured.</code>
- **IA-0330** · Warning · 2115:22 · <code>SQL dialect is not configured.</code>
- **IA-0331** · Warning · 2121:20 · <code>SQL dialect is not configured.</code>
- **IA-0332** · Warning · 2144:26 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0333** · Warning · 2148:16 · <code>SQL dialect is not configured.</code>
- **IA-0334** · Warning · 2165:26 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0335** · Warning · 2170:24 · <code>SQL dialect is not configured.</code>
- **IA-0336** · Warning · 2226:24 · <code>SQL dialect is not configured.</code>
- **IA-0337** · Warning · 2239:24 · <code>SQL dialect is not configured.</code>
- **IA-0338** · Warning · 2290:14 · <code>SQL dialect is not configured.</code>
- **IA-0339** · Warning · 2298:22 · <code>SQL dialect is not configured.</code>
- **IA-0340** · Warning · 2299:39 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Unknown | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0341** · Warning · 2306:22 · <code>SQL dialect is not configured.</code>
- **IA-0342** · Warning · 2313:27 · <code>SQL dialect is not configured.</code>
- **IA-0343** · Warning · 2313:80 · <code>SQL dialect is not configured.</code>
- **IA-0344** · Warning · 2316:14 · <code>SQL dialect is not configured.</code>
- **IA-0345** · Warning · 2319:22 · <code>SQL dialect is not configured.</code>
- **IA-0346** · Warning · 2322:16 · <code>SQL dialect is not configured.</code>
- **IA-0347** · Warning · 2355:22 · <code>SQL dialect is not configured.</code>
- **IA-0348** · Warning · 2357:14 · <code>SQL dialect is not configured.</code>
- **IA-0349** · Warning · 2363:20 · <code>SQL dialect is not configured.</code>
- **IA-0350** · Warning · 2383:22 · <code>SQL dialect is not configured.</code>
- **IA-0351** · Warning · 2421:16 · <code>SQL dialect is not configured.</code>
- **IA-0352** · Warning · 2448:14 · <code>SQL dialect is not configured.</code>
- **IA-0353** · Warning · 2464:18 · <code>SQL dialect is not configured.</code>
- **IA-0354** · Warning · 2471:27 · <code>SQL dialect is not configured.</code>
- **IA-0355** · Warning · 2471:70 · <code>SQL dialect is not configured.</code>
- **IA-0356** · Warning · 2472:22 · <code>SQL dialect is not configured.</code>
- **IA-0357** · Warning · 2473:22 · <code>SQL dialect is not configured.</code>
- **IA-0358** · Warning · 2474:22 · <code>SQL dialect is not configured.</code>
- **IA-0359** · Warning · 2475:22 · <code>SQL dialect is not configured.</code>
- **IA-0360** · Warning · 2476:22 · <code>SQL dialect is not configured.</code>
- **IA-0361** · Warning · 2477:22 · <code>SQL dialect is not configured.</code>
- **IA-0362** · Warning · 2478:22 · <code>SQL dialect is not configured.</code>
- **IA-0363** · Warning · 2479:22 · <code>SQL dialect is not configured.</code>
- **IA-0364** · Warning · 2481:14 · <code>SQL dialect is not configured.</code>
- **IA-0365** · Warning · 2484:28 · <code>SQL dialect is not configured.</code>
- **IA-0366** · Warning · 2487:18 · <code>SQL dialect is not configured.</code>
- **IA-0367** · Warning · 2571:25 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0368** · Warning · 2589:36 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0369** · Warning · 2616:18 · <code>SQL dialect is not configured.</code>
- **IA-0370** · Warning · 2639:25 · <code>SQL dialect is not configured.</code>
- **IA-0371** · Warning · 2656:36 · <code>SQL dialect is not configured.</code>
- **IA-0372** · Warning · 2733:16 · <code>SQL dialect is not configured.</code>
- **IA-0373** · Warning · 2768:35 · <code>SQL dialect is not configured.</code>
- **IA-0374** · Warning · 2780:14 · <code>SQL dialect is not configured.</code>
- **IA-0375** · Warning · 2787:14 · <code>SQL dialect is not configured.</code>
- **IA-0376** · Warning · 2800:18 · <code>SQL dialect is not configured.</code>
- **IA-0377** · Warning · 2815:17 · <code>SQL dialect is not configured.</code>
- **IA-0378** · Warning · 2827:53 · <code>SQL dialect is not configured.</code>
- **IA-0379** · Warning · 2840:16 · <code>SQL dialect is not configured.</code>
- **IA-0380** · Warning · 2874:14 · <code>SQL dialect is not configured.</code>
- **IA-0381** · Warning · 2889:21 · <code>SQL dialect is not configured.</code>
- **IA-0382** · Warning · 2892:93 · <code>SQL dialect is not configured.</code>
- **IA-0383** · Warning · 2899:21 · <code>SQL dialect is not configured.</code>
- **IA-0384** · Warning · 2902:71 · <code>SQL dialect is not configured.</code>
- **IA-0385** · Warning · 2912:14 · <code>SQL dialect is not configured.</code>
- **IA-0386** · Warning · 3006:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (str). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0387** · Warning · 3032:20 · <code>SQL dialect is not configured.</code>
- **IA-0388** · Warning · 3078:24 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0389** · Warning · 3100:20 · <code>SQL dialect is not configured.</code>
- **IA-0390** · Warning · 3140:24 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0391** · Warning · 3157:16 · <code>SQL dialect is not configured.</code>
- **IA-0392** · Warning · 3182:17 · <code>SQL dialect is not configured.</code>
- **IA-0393** · Warning · 3185:49 · <code>SQL dialect is not configured.</code>
- **IA-0394** · Warning · 3197:17 · <code>SQL dialect is not configured.</code>
- **IA-0395** · Warning · 3200:49 · <code>SQL dialect is not configured.</code>
- **IA-0396** · Warning · 3216:46 · <code>SQL dialect is not configured.</code>
- **IA-0397** · Warning · 3226:42 · <code>SQL dialect is not configured.</code>
- **IA-0398** · Warning · 3226:59 · <code>SQL dialect is not configured.</code>
- **IA-0399** · Warning · 3226:101 · <code>SQL dialect is not configured.</code>
- **IA-0400** · Warning · 3226:114 · <code>SQL dialect is not configured.</code>
- **IA-0401** · Warning · 3227:38 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0402** · Warning · 3227:72 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0403** · Warning · 3227:99 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0404** · Warning · 3227:123 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0405** · Warning · 3227:169 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0406** · Warning · 3228:38 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0407** · Warning · 3228:72 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0408** · Warning · 3228:99 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0409** · Warning · 3228:123 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0410** · Warning · 3228:161 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0411** · Warning · 3228:207 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0412** · Warning · 3229:38 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0413** · Warning · 3229:72 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0414** · Warning · 3229:99 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0415** · Warning · 3229:123 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0416** · Warning · 3230:38 · <code>SQL dialect is not configured.</code>
- **IA-0417** · Warning · 3230:76 · <code>SQL dialect is not configured.</code>
- **IA-0418** · Warning · 3230:95 · <code>SQL dialect is not configured.</code>
- **IA-0419** · Warning · 3249:18 · <code>SQL dialect is not configured.</code>
- **IA-0420** · Warning · 3256:25 · <code>SQL dialect is not configured.</code>
- **IA-0421** · Warning · 3258:51 · <code>SQL dialect is not configured.</code>
- **IA-0422** · Warning · 3258:69 · <code>SQL dialect is not configured.</code>
- **IA-0423** · Warning · 3264:24 · <code>SQL dialect is not configured.</code>
- **IA-0424** · Warning · 3272:29 · <code>SQL dialect is not configured.</code>
- **IA-0425** · Warning · 3274:55 · <code>SQL dialect is not configured.</code>
- **IA-0426** · Warning · 3274:73 · <code>SQL dialect is not configured.</code>
- **IA-0427** · Warning · 3280:21 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0428** · Warning · 3284:54 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0429** · Warning · 3284:73 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0430** · Warning · 3289:21 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0431** · Warning · 3294:54 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0432** · Warning · 3294:73 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0433** · Warning · 3299:20 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0434** · Warning · 3317:43 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0435** · Warning · 3318:39 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0436** · Warning · 3318:52 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0437** · Warning · 3318:68 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0438** · Warning · 3320:28 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0439** · Warning · 3320:50 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0440** · Warning · 3321:31 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-0441** · Warning · 3324:18 · <code>SQL dialect is not configured.</code>
- **IA-0442** · Warning · 3324:83 · <code>SQL dialect is not configured.</code>
- **IA-0443** · Warning · 3324:181 · <code>SQL dialect is not configured.</code>
- **IA-0444** · Warning · 3349:16 · <code>SQL dialect is not configured.</code>
- **IA-0445** · Warning · 3363:16 · <code>SQL dialect is not configured.</code>
- **IA-0446** · Warning · 3390:23 · <code>SQL dialect is not configured.</code>
- **IA-0447** · Warning · 3390:37 · <code>SQL dialect is not configured.</code>
- **IA-0448** · Warning · 3396:23 · <code>SQL dialect is not configured.</code>
- **IA-0449** · Warning · 3396:37 · <code>SQL dialect is not configured.</code>
- **IA-0450** · Warning · 3413:18 · <code>SQL dialect is not configured.</code>
- **IA-0451** · Warning · 3417:20 · <code>SQL dialect is not configured.</code>
- **IA-0452** · Warning · 3441:16 · <code>SQL dialect is not configured.</code>
- **IA-0453** · Warning · 3455:16 · <code>SQL dialect is not configured.</code>
- **IA-0454** · Warning · 3463:16 · <code>SQL dialect is not configured.</code>
- **IA-0455** · Warning · 3484:20 · <code>SQL dialect is not configured.</code>
- **IA-0456** · Warning · 3529:16 · <code>SQL dialect is not configured.</code>
- **IA-0457** · Warning · 3540:20 · <code>SQL dialect is not configured.</code>
- **IA-0458** · Warning · 3562:38 · <code>SQL dialect is not configured.</code>
- **IA-0459** · Warning · 3565:24 · <code>SQL dialect is not configured.</code>
- **IA-0460** · Warning · 3575:24 · <code>SQL dialect is not configured.</code>
- **IA-0461** · Warning · 3586:24 · <code>SQL dialect is not configured.</code>
- **IA-0462** · Warning · 3597:38 · <code>SQL dialect is not configured.</code>
- **IA-0463** · Warning · 3600:24 · <code>SQL dialect is not configured.</code>
- **IA-0464** · Warning · 3610:24 · <code>SQL dialect is not configured.</code>
- **IA-0465** · Warning · 3621:24 · <code>SQL dialect is not configured.</code>
- **IA-0466** · Warning · 3632:38 · <code>SQL dialect is not configured.</code>
- **IA-0467** · Warning · 3635:24 · <code>SQL dialect is not configured.</code>
- **IA-0468** · Warning · 3645:24 · <code>SQL dialect is not configured.</code>
- **IA-0469** · Warning · 3656:24 · <code>SQL dialect is not configured.</code>
- **IA-0470** · Warning · 3702:24 · <code>SQL dialect is not configured.</code>
- **IA-0471** · Warning · 3715:24 · <code>SQL dialect is not configured.</code>
- **IA-0472** · Warning · 3728:24 · <code>SQL dialect is not configured.</code>
- **IA-0473** · Warning · 3753:14 · <code>SQL dialect is not configured.</code>
- **IA-0474** · Warning · 3781:20 · <code>SQL dialect is not configured.</code>
- **IA-0475** · Warning · 3889:20 · <code>SQL dialect is not configured.</code>
- **IA-0476** · Warning · 3920:24 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0477** · Warning · 3930:20 · <code>SQL dialect is not configured.</code>
- **IA-0478** · Warning · 3941:20 · <code>SQL dialect is not configured.</code>
- **IA-0479** · Warning · 3962:24 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0480** · Warning · 3984:24 · <code>SQL dialect is not configured.</code>
- **IA-0481** · Warning · 3996:24 · <code>SQL dialect is not configured.</code>
- **IA-0482** · Warning · 4030:17 · <code>SQL dialect is not configured.</code>
- **IA-0483** · Warning · 4033:30 · <code>SQL dialect is not configured.</code>
- **IA-0484** · Warning · 4062:28 · <code>SQL dialect is not configured.</code>
- **IA-0485** · Warning · 4081:15 · <code>SQL dialect is not configured.</code>
- **IA-0486** · Warning · 4081:74 · <code>SQL dialect is not configured.</code>
- **IA-0487** · Warning · 4099:15 · <code>SQL dialect is not configured.</code>
- **IA-0488** · Warning · 4099:84 · <code>SQL dialect is not configured.</code>
- **IA-0489** · Warning · 4117:17 · <code>SQL dialect is not configured.</code>
- **IA-0490** · Warning · 4138:71 · <code>SQL dialect is not configured.</code>
- **IA-0491** · Warning · 4146:17 · <code>SQL dialect is not configured.</code>
- **IA-0492** · Warning · 4150:55 · <code>SQL dialect is not configured.</code>
- **IA-0493** · Warning · 4252:18 · <code>SQL dialect is not configured.</code>
- **IA-0494** · Warning · 4257:16 · <code>SQL dialect is not configured.</code>
- **IA-0495** · Warning · 4273:16 · <code>SQL dialect is not configured.</code>
- **IA-0496** · Warning · 4304:36 · <code>SQL dialect is not configured.</code>
- **IA-0497** · Warning · 4362:37 · <code>SQL dialect is not configured.</code>
- **IA-0498** · Warning · 4371:14 · <code>SQL dialect is not configured.</code>
- **IA-0499** · Warning · 4378:20 · <code>SQL dialect is not configured.</code>
- **IA-0500** · Warning · 4389:20 · <code>SQL dialect is not configured.</code>
- **IA-0501** · Warning · 4402:24 · <code>SQL dialect is not configured.</code>
- **IA-0502** · Warning · 4414:24 · <code>SQL dialect is not configured.</code>
- **IA-0503** · Warning · 4426:20 · <code>SQL dialect is not configured.</code>
- **IA-0504** · Warning · 4503:20 · <code>SQL dialect is not configured.</code>
- **IA-0505** · Warning · 4551:14 · <code>SQL dialect is not configured.</code>
- **IA-0506** · Warning · 4557:61 · <code>No overload of &#39;pop&#39; matches the arguments. Argument types: (Literal[&quot;scope_summary_json&quot;], Literal[&quot;{}&quot;]). Expected one of: (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0507** · Warning · 4558:61 · <code>No overload of &#39;pop&#39; matches the arguments. Argument types: (Literal[&quot;rollback_plan_json&quot;], Literal[&quot;[]&quot;]). Expected one of: (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0508** · Warning · 4566:16 · <code>SQL dialect is not configured.</code>
- **IA-0509** · Warning · 4583:19 · <code>SQL dialect is not configured.</code>
- **IA-0510** · Warning · 4583:148 · <code>SQL dialect is not configured.</code>
- **IA-0511** · Warning · 4609:16 · <code>SQL dialect is not configured.</code>
- **IA-0512** · Warning · 4623:14 · <code>SQL dialect is not configured.</code>
- **IA-0513** · Warning · 4637:13 · <code>Expected type &#39;int&#39;, got &#39;str | bytes | Literal[0] | Unknown&#39; instead</code>
- **IA-0514** · Warning · 4638:13 · <code>Expected type &#39;int&#39;, got &#39;str | bytes | Literal[0] | Unknown&#39; instead</code>
- **IA-0515** · Warning · 4650:16 · <code>SQL dialect is not configured.</code>
- **IA-0516** · Warning · 4693:16 · <code>SQL dialect is not configured.</code>
- **IA-0517** · Warning · 4710:18 · <code>SQL dialect is not configured.</code>
- **IA-0518** · Warning · 4735:35 · <code>SQL dialect is not configured.</code>
- **IA-0519** · Warning · 4736:37 · <code>SQL dialect is not configured.</code>
- **IA-0520** · Warning · 4738:39 · <code>SQL dialect is not configured.</code>
- **IA-0521** · Warning · 4739:39 · <code>SQL dialect is not configured.</code>
- **IA-0522** · Warning · 4740:47 · <code>SQL dialect is not configured.</code>
- **IA-0523** · Warning · 4741:43 · <code>SQL dialect is not configured.</code>
- **IA-0524** · Warning · 4742:36 · <code>SQL dialect is not configured.</code>
- **IA-0525** · Warning · 4743:35 · <code>SQL dialect is not configured.</code>
- **IA-0526** · Warning · 4744:37 · <code>SQL dialect is not configured.</code>
- **IA-0527** · Warning · 4745:36 · <code>SQL dialect is not configured.</code>
- **IA-0528** · Warning · 4746:40 · <code>SQL dialect is not configured.</code>
- **IA-0529** · Warning · 4750:18 · <code>SQL dialect is not configured.</code>
- **IA-0530** · Warning · 4766:43 · <code>SQL dialect is not configured.</code>
- **IA-0531** · Warning · 4767:42 · <code>SQL dialect is not configured.</code>
- **IA-0532** · Warning · 4771:72 · <code>Expected type &#39;int&#39;, got &#39;None&#39; instead</code>
- **IA-0533** · Warning · 4786:16 · <code>SQL dialect is not configured.</code>
- **IA-0534** · Warning · 4808:22 · <code>SQL dialect is not configured.</code>
- **IA-0535** · Warning · 4816:16 · <code>SQL dialect is not configured.</code>
- **IA-0536** · Warning · 4834:20 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0537** · Warning · 4840:16 · <code>SQL dialect is not configured.</code>
- **IA-0538** · Warning · 4857:16 · <code>SQL dialect is not configured.</code>
- **IA-0539** · Warning · 4872:29 · <code>SQL dialect is not configured.</code>
- **IA-0540** · Warning · 4883:16 · <code>SQL dialect is not configured.</code>
- **IA-0541** · Warning · 4917:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0542** · Warning · 4921:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_indexed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0543** · Warning · 4922:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;searchable_version_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0544** · Warning · 4931:33 · <code>SQL dialect is not configured.</code>
- **IA-0545** · Warning · 4933:37 · <code>SQL dialect is not configured.</code>
- **IA-0546** · Warning · 4934:30 · <code>SQL dialect is not configured.</code>
- **IA-0547** · Warning · 4935:26 · <code>SQL dialect is not configured.</code>
- **IA-0548** · Warning · 4936:26 · <code>SQL dialect is not configured.</code>
- **IA-0549** · Warning · 4937:26 · <code>SQL dialect is not configured.</code>
- **IA-0550** · Warning · 4938:26 · <code>SQL dialect is not configured.</code>
- **IA-0551** · Warning · 4944:28 · <code>SQL dialect is not configured.</code>
- **IA-0552** · Warning · 5073:30 · <code>SQL dialect is not configured.</code>
- **IA-0553** · Warning · 5078:52 · <code>SQL dialect is not configured.</code>
- **IA-0554** · Warning · 5081:62 · <code>Expected type &#39;str&#39;, got &#39;Literal[0]&#39; instead</code>
- **IA-0555** · Warning · 5082:45 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;preview&quot;]&#39; instead</code>
- **IA-0556** · Warning · 5082:56 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;&quot;]&#39; instead</code>
- **IA-0557** · Warning · 5085:28 · <code>SQL dialect is not configured.</code>
- **IA-0558** · Warning · 5117:16 · <code>SQL dialect is not configured.</code>
- **IA-0559** · Warning · 5132:44 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;title_locked&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0560** · Warning · 5133:41 · <code>No overload of &#39;pop&#39; matches the arguments. Argument types: (Literal[&quot;last_content&quot;], Literal[&quot;&quot;]). Expected one of: (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0561** · Warning · 5142:35 · <code>SQL dialect is not configured.</code>
- **IA-0562** · Warning · 5146:52 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;title_locked&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0563** · Warning · 5147:28 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;title_source&quot;]&#39; instead</code>
- **IA-0564** · Warning · 5147:44 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;provisional&quot;]&#39; instead</code>
- **IA-0565** · Warning · 5149:14 · <code>SQL dialect is not configured.</code>
- **IA-0566** · Warning · 5198:22 · <code>SQL dialect is not configured.</code>
- **IA-0567** · Warning · 5243:22 · <code>SQL dialect is not configured.</code>
- **IA-0568** · Warning · 5252:26 · <code>SQL dialect is not configured.</code>
- **IA-0569** · Warning · 5269:14 · <code>SQL dialect is not configured.</code>
- **IA-0570** · Warning · 5296:55 · <code>SQL dialect is not configured.</code>
- **IA-0571** · Warning · 5301:40 · <code>SQL dialect is not configured.</code>
- **IA-0572** · Warning · 5309:40 · <code>SQL dialect is not configured.</code>
- **IA-0573** · Warning · 5415:26 · <code>SQL dialect is not configured.</code>
- **IA-0574** · Warning · 5421:26 · <code>SQL dialect is not configured.</code>
- **IA-0575** · Warning · 5427:30 · <code>SQL dialect is not configured.</code>
- **IA-0576** · Warning · 5440:30 · <code>SQL dialect is not configured.</code>
- **IA-0577** · Warning · 5444:28 · <code>SQL dialect is not configured.</code>
- **IA-0578** · Warning · 5471:34 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0579** · Warning · 5535:26 · <code>SQL dialect is not configured.</code>
- **IA-0580** · Warning · 5540:26 · <code>SQL dialect is not configured.</code>
- **IA-0581** · Warning · 5553:14 · <code>SQL dialect is not configured.</code>
- **IA-0582** · Warning · 5569:20 · <code>SQL dialect is not configured.</code>
- **IA-0583** · Warning · 5582:20 · <code>SQL dialect is not configured.</code>
- **IA-0584** · Warning · 5617:14 · <code>SQL dialect is not configured.</code>
- **IA-0585** · Warning · 5628:14 · <code>SQL dialect is not configured.</code>
- **IA-0586** · Warning · 5653:14 · <code>SQL dialect is not configured.</code>
- **IA-0587** · Warning · 5659:14 · <code>SQL dialect is not configured.</code>
- **IA-0588** · Warning · 5700:37 · <code>SQL dialect is not configured.</code>
- **IA-0589** · Warning · 5702:20 · <code>SQL dialect is not configured.</code>
- **IA-0590** · Warning · 5720:23 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0591** · Warning · 5770:37 · <code>SQL dialect is not configured.</code>
- **IA-0592** · Warning · 5772:20 · <code>SQL dialect is not configured.</code>
- **IA-0593** · Warning · 5801:39 · <code>SQL dialect is not configured.</code>
- **IA-0594** · Warning · 5906:20 · <code>SQL dialect is not configured.</code>
- **IA-0595** · Warning · 5936:14 · <code>SQL dialect is not configured.</code>
- **IA-0596** · Warning · 5984:20 · <code>SQL dialect is not configured.</code>
- **IA-0597** · Warning · 6059:20 · <code>SQL dialect is not configured.</code>
- **IA-0598** · Warning · 6087:14 · <code>SQL dialect is not configured.</code>
- **IA-0599** · Warning · 6094:14 · <code>SQL dialect is not configured.</code>
- **IA-0600** · Warning · 6141:20 · <code>SQL dialect is not configured.</code>
- **IA-0601** · Warning · 6174:14 · <code>SQL dialect is not configured.</code>
- **IA-0602** · Warning · 6186:16 · <code>SQL dialect is not configured.</code>
- **IA-0603** · Warning · 6227:20 · <code>SQL dialect is not configured.</code>
- **IA-0604** · Warning · 6238:21 · <code>SQL dialect is not configured.</code>
- **IA-0605** · Warning · 6244:33 · <code>SQL dialect is not configured.</code>
- **IA-0606** · Warning · 6264:20 · <code>SQL dialect is not configured.</code>
- **IA-0607** · Warning · 6275:21 · <code>SQL dialect is not configured.</code>
- **IA-0608** · Warning · 6281:33 · <code>SQL dialect is not configured.</code>
- **IA-0609** · Warning · 6293:18 · <code>SQL dialect is not configured.</code>
- **IA-0610** · Warning · 6298:18 · <code>SQL dialect is not configured.</code>
- **IA-0611** · Warning · 6319:17 · <code>SQL dialect is not configured.</code>
- **IA-0612** · Warning · 6322:46 · <code>SQL dialect is not configured.</code>
- **IA-0613** · Warning · 6364:21 · <code>SQL dialect is not configured.</code>
- **IA-0614** · Warning · 6366:50 · <code>SQL dialect is not configured.</code>
- **IA-0615** · Warning · 6366:85 · <code>SQL dialect is not configured.</code>
- **IA-0616** · Warning · 6378:21 · <code>SQL dialect is not configured.</code>
- **IA-0617** · Warning · 6380:50 · <code>SQL dialect is not configured.</code>
- **IA-0618** · Warning · 6380:102 · <code>SQL dialect is not configured.</code>
- **IA-0619** · Warning · 6387:21 · <code>SQL dialect is not configured.</code>
- **IA-0620** · Warning · 6389:50 · <code>SQL dialect is not configured.</code>
- **IA-0621** · Warning · 6409:25 · <code>SQL dialect is not configured.</code>
- **IA-0622** · Warning · 6411:54 · <code>SQL dialect is not configured.</code>
- **IA-0623** · Warning · 6421:17 · <code>SQL dialect is not configured.</code>
- **IA-0624** · Warning · 6423:46 · <code>SQL dialect is not configured.</code>
- **IA-0625** · Warning · 6423:90 · <code>SQL dialect is not configured.</code>
- **IA-0626** · Warning · 6446:17 · <code>SQL dialect is not configured.</code>
- **IA-0627** · Warning · 6449:46 · <code>SQL dialect is not configured.</code>
- **IA-0628** · Warning · 6457:17 · <code>SQL dialect is not configured.</code>
- **IA-0629** · Warning · 6459:46 · <code>SQL dialect is not configured.</code>
- **IA-0630** · Warning · 6515:25 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0631** · Warning · 6528:37 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0632** · Warning · 6581:23 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0633** · Warning · 6594:33 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0634** · Warning · 6597:36 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0635** · Warning · 6604:19 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0636** · Warning · 6617:29 · <code>SQL dialect is not configured. CockroachDB, DuckDB, PostgreSQL match best.</code>
- **IA-0637** · Warning · 6695:17 · <code>SQL dialect is not configured.</code>
- **IA-0638** · Warning · 6699:40 · <code>SQL dialect is not configured.</code>
- **IA-0639** · Warning · 6705:16 · <code>Expected type &#39;dict[int, float | int]&#39;, got &#39;dict[int, float]&#39; instead</code>
- **IA-0640** · Warning · 6724:16 · <code>Expected type &#39;dict[str, Any]&#39;, got &#39;dict[slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None] | str, Any]&#39; instead</code>
- **IA-0641** · Warning · 6767:20 · <code>SQL dialect is not configured.</code>
- **IA-0642** · Warning · 6812:14 · <code>SQL dialect is not configured.</code>
- **IA-0643** · Warning · 6868:19 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0644** · Warning · 6868:63 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0645** · Warning · 6888:24 · <code>SQL dialect is not configured.</code>
- **IA-0646** · Warning · 6966:19 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0647** · Warning · 6966:63 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0648** · Warning · 6978:20 · <code>SQL dialect is not configured.</code>
- **IA-0649** · Warning · 6987:20 · <code>SQL dialect is not configured.</code>
- **IA-0650** · Warning · 7028:20 · <code>SQL dialect is not configured.</code>
- **IA-0651** · Warning · 7063:14 · <code>SQL dialect is not configured.</code>
- **IA-0652** · Warning · 7070:48 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;fields_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0653** · Warning · 7130:20 · <code>SQL dialect is not configured.</code>
- **IA-0654** · Warning · 7177:20 · <code>SQL dialect is not configured.</code>
- **IA-0655** · Warning · 7186:20 · <code>SQL dialect is not configured.</code>
- **IA-0656** · Warning · 7196:22 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_signed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0657** · Warning · 7198:52 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_template_or_blank&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0658** · Warning · 7210:20 · <code>SQL dialect is not configured.</code>
- **IA-0659** · Warning · 7218:20 · <code>SQL dialect is not configured.</code>
- **IA-0660** · Warning · 7245:14 · <code>SQL dialect is not configured.</code>
- **IA-0661** · Warning · 7280:14 · <code>SQL dialect is not configured.</code>
- **IA-0662** · Warning · 7286:20 · <code>SQL dialect is not configured.</code>
- **IA-0663** · Warning · 7311:20 · <code>SQL dialect is not configured.</code>
- **IA-0664** · Warning · 7334:35 · <code>SQL dialect is not configured.</code>
- **IA-0665** · Warning · 7370:15 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0666** · Warning · 7370:62 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0667** · Warning · 7377:37 · <code>SQL dialect is not configured.</code>
- **IA-0668** · Warning · 7377:74 · <code>SQL dialect is not configured.</code>
- **IA-0669** · Warning · 7395:16 · <code>SQL dialect is not configured.</code>
- **IA-0670** · Warning · 7421:20 · <code>SQL dialect is not configured.</code>
- **IA-0671** · Warning · 7459:20 · <code>SQL dialect is not configured.</code>
- **IA-0672** · Warning · 7470:20 · <code>SQL dialect is not configured.</code>
- **IA-0673** · Warning · 7482:22 · <code>SQL dialect is not configured.</code>
- **IA-0674** · Warning · 7489:38 · <code>SQL dialect is not configured.</code>
- **IA-0675** · Warning · 7489:81 · <code>SQL dialect is not configured.</code>
- **IA-0676** · Warning · 7490:43 · <code>SQL dialect is not configured.</code>
- **IA-0677** · Warning · 7493:20 · <code>SQL dialect is not configured.</code>
- **IA-0678** · Warning · 7502:47 · <code>SQL dialect is not configured.</code>
- **IA-0679** · Warning · 7505:26 · <code>SQL dialect is not configured.</code>
- **IA-0680** · Warning · 7516:20 · <code>SQL dialect is not configured.</code>
- **IA-0681** · Warning · 7538:20 · <code>SQL dialect is not configured.</code>
- **IA-0682** · Warning · 7548:24 · <code>SQL dialect is not configured.</code>
- **IA-0683** · Warning · 7570:16 · <code>SQL dialect is not configured.</code>
- **IA-0684** · Warning · 7713:16 · <code>SQL dialect is not configured.</code>
- **IA-0685** · Warning · 7763:30 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0686** · Warning · 7763:74 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0687** · Warning · 7787:16 · <code>SQL dialect is not configured.</code>
- **IA-0688** · Warning · 7829:16 · <code>SQL dialect is not configured.</code>
- **IA-0689** · Warning · 7864:35 · <code>SQL dialect is not configured.</code>
- **IA-0690** · Warning · 7868:46 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;discovery_complete&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0691** · Warning · 7869:40 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;eta_measured&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0692** · Warning · 7870:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;qdrant_verified&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0693** · Warning · 7872:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;roots_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0694** · Warning · 7876:45 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;summary_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0695** · Warning · 7879:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;total_files&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0696** · Warning · 7880:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;processed_files&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0697** · Warning · 7881:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;succeeded_files&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0698** · Warning · 7881:64 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;unchanged_files&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0699** · Warning · 7882:133 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0700** · Warning · 7886:18 · <code>SQL dialect is not configured.</code>
- **IA-0701** · Warning · 7894:14 · <code>SQL dialect is not configured.</code>
- **IA-0702** · Warning · 7911:20 · <code>SQL dialect is not configured.</code>
- **IA-0703** · Warning · 7921:18 · <code>SQL dialect is not configured.</code>
- **IA-0704** · Warning · 7937:21 · <code>SQL dialect is not configured.</code>
- **IA-0705** · Warning · 7939:78 · <code>SQL dialect is not configured.</code>
- **IA-0706** · Warning · 7947:21 · <code>SQL dialect is not configured.</code>
- **IA-0707** · Warning · 7949:63 · <code>SQL dialect is not configured.</code>
- **IA-0708** · Warning · 7960:20 · <code>SQL dialect is not configured.</code>
- **IA-0709** · Warning · 7988:20 · <code>SQL dialect is not configured.</code>
- **IA-0710** · Warning · 8036:22 · <code>SQL dialect is not configured.</code>
- **IA-0711** · Warning · 8040:22 · <code>SQL dialect is not configured.</code>
- **IA-0712** · Warning · 8074:18 · <code>SQL dialect is not configured.</code>
- **IA-0713** · Warning · 8086:20 · <code>SQL dialect is not configured.</code>
- **IA-0714** · Warning · 8098:20 · <code>SQL dialect is not configured.</code>
- **IA-0715** · Warning · 8110:18 · <code>SQL dialect is not configured.</code>
- **IA-0716** · Warning · 8119:28 · <code>SQL dialect is not configured.</code>
- **IA-0717** · Warning · 8134:28 · <code>SQL dialect is not configured.</code>
- **IA-0718** · Warning · 8144:32 · <code>SQL dialect is not configured.</code>
- **IA-0719** · Warning · 8160:28 · <code>SQL dialect is not configured.</code>
- **IA-0720** · Warning · 8200:18 · <code>SQL dialect is not configured.</code>
- **IA-0721** · Warning · 8210:24 · <code>SQL dialect is not configured.</code>
- **IA-0722** · Warning · 8247:24 · <code>SQL dialect is not configured.</code>
- **IA-0723** · Warning · 8272:27 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0724** · Warning · 8273:35 · <code>SQL dialect is not configured.</code>
- **IA-0725** · Warning · 8280:19 · <code>SQL dialect is not configured.</code>
- **IA-0726** · Warning · 8280:78 · <code>SQL dialect is not configured.</code>
- **IA-0727** · Warning · 8285:20 · <code>SQL dialect is not configured.</code>
- **IA-0728** · Warning · 8306:24 · <code>SQL dialect is not configured.</code>
- **IA-0729** · Warning · 8322:20 · <code>SQL dialect is not configured.</code>
- **IA-0730** · Warning · 8350:20 · <code>SQL dialect is not configured.</code>
- **IA-0731** · Warning · 8371:18 · <code>SQL dialect is not configured.</code>
- **IA-0732** · Warning · 8388:21 · <code>SQL dialect is not configured.</code>
- **IA-0733** · Warning · 8390:78 · <code>SQL dialect is not configured.</code>
- **IA-0734** · Warning · 8398:21 · <code>SQL dialect is not configured.</code>
- **IA-0735** · Warning · 8400:63 · <code>SQL dialect is not configured.</code>
- **IA-0736** · Warning · 8411:20 · <code>SQL dialect is not configured.</code>
- **IA-0737** · Warning · 8427:20 · <code>SQL dialect is not configured.</code>
- **IA-0738** · Warning · 8457:20 · <code>SQL dialect is not configured.</code>
- **IA-0739** · Warning · 8475:17 · <code>SQL dialect is not configured.</code>
- **IA-0740** · Warning · 8479:79 · <code>SQL dialect is not configured.</code>
- **IA-0741** · Warning · 8506:20 · <code>SQL dialect is not configured.</code>
- **IA-0742** · Warning · 8537:14 · <code>SQL dialect is not configured.</code>
- **IA-0743** · Warning · 8544:45 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;payload_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0744** · Warning · 8582:19 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0745** · Warning · 8582:74 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0746** · Warning · 8592:24 · <code>SQL dialect is not configured.</code>
- **IA-0747** · Warning · 8635:14 · <code>SQL dialect is not configured.</code>
- **IA-0748** · Warning · 8647:41 · <code>Expected type &#39;str | bytes | bytearray&#39;, got &#39;Literal[&quot;[]&quot;, &quot;{}&quot;] | UnsafeUnion[Unknown | None, str | None, bytes | None]&#39; instead</code>
- **IA-0749** · Warning · 8690:19 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0750** · Warning · 8690:74 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0751** · Warning · 8694:14 · <code>SQL dialect is not configured.</code>
- **IA-0752** · Warning · 8706:37 · <code>Expected type &#39;str | bytes | bytearray&#39;, got &#39;Literal[&quot;[]&quot;, &quot;{}&quot;] | UnsafeUnion[Unknown | None, str | None, bytes | None]&#39; instead</code>

### services/web_search_service.py

- **IA-0753** · Warning · 23:1 · <code>Unused import statement &#39;import httpcore&#39;</code>
- **IA-0754** · Warning · 73:9 · <code>This code is unreachable</code>
- **IA-0755** · Warning · 77:33 · <code>Expected type &#39;str | IPv4Address | IPv6Address&#39;, got &#39;IPv4Address | None&#39; instead</code>
- **IA-0756** · Warning · 79:33 · <code>Expected type &#39;str | IPv4Address | IPv6Address&#39;, got &#39;IPv4Address | None&#39; instead</code>
- **IA-0757** · Warning · 234:29 · <code>Expected type &#39;Mapping[type[Exception], type[Exception]]&#39;, got &#39;dict[type[TimeoutError | OSError], type[ConnectTimeout | ConnectError]]&#39; instead</code>
- **IA-0758** · Warning · 331:10 · <code>Expected type &#39;dict[str, Any]&#39;, got &#39;None | dict[str, bool | int | str | UnsafeUnion[dict[Unknown, Unknown], dict[str, Unknown], dict[str, str], dict[bytes, bytes]]] | dict[str, bool | int | str | dict[Unknown, Unknown]]&#39; instead</code>

### tests/test_faz9_dashboard.py

- **IA-0759** · Warning · 18:1 · <code>Unused import statement &#39;from models.catalog_model import CatalogModel&#39;</code>
- **IA-0760** · Warning · 436:5 · <code>Unused import statement &#39;import httpx&#39;</code>
- **IA-0761** · Warning · 748:20 · <code>SQL dialect is not configured.</code>
- **IA-0762** · Warning · 750:33 · <code>SQL dialect is not configured.</code>
- **IA-0763** · Warning · 761:27 · <code>SQL dialect is not configured.</code>

### services/archive_watcher_service.py

- **IA-0764** · Warning · 25:1 · <code>Unused import statement &#39;import uuid&#39;</code>
- **IA-0765** · Warning · 30:46 · <code>Unused import statement &#39;SecurityPolicy&#39;</code>
- **IA-0766** · Warning · 32:5 · <code>Unused import statement &#39;archive_roots&#39;</code>
- **IA-0767** · Warning · 34:5 · <code>Unused import statement &#39;resolve_runtime_profile&#39;</code>
- **IA-0768** · Warning · 37:1 · <code>Unused import statement &#39;from services.vector_store_service import VectorStoreService&#39;</code>
- **IA-0769** · Warning · 785:25 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Any | None | Literal[1] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0770** · Warning · 786:25 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Any | None | Literal[1] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0771** · Warning · 1057:16 · <code>SQL dialect is not configured.</code>
- **IA-0772** · Warning · 1073:26 · <code>SQL dialect is not configured.</code>
- **IA-0773** · Warning · 1271:24 · <code>SQL dialect is not configured.</code>
- **IA-0774** · Warning · 1299:22 · <code>SQL dialect is not configured.</code>
- **IA-0775** · Warning · 1307:24 · <code>SQL dialect is not configured.</code>
- **IA-0776** · Warning · 1336:24 · <code>SQL dialect is not configured.</code>
- **IA-0777** · Warning · 1347:20 · <code>SQL dialect is not configured.</code>
- **IA-0778** · Warning · 1364:16 · <code>SQL dialect is not configured.</code>
- **IA-0779** · Warning · 1439:22 · <code>SQL dialect is not configured.</code>
- **IA-0780** · Warning · 1452:20 · <code>SQL dialect is not configured.</code>
- **IA-0781** · Warning · 1494:20 · <code>SQL dialect is not configured.</code>
- **IA-0782** · Warning · 1551:33 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0783** · Warning · 1551:85 · <code>SQL dialect is not configured. Azure SQL Database, Microsoft SQL Server match best.</code>
- **IA-0784** · Warning · 1585:42 · <code>SQL dialect is not configured.</code>
- **IA-0785** · Warning · 1595:24 · <code>SQL dialect is not configured.</code>
- **IA-0786** · Warning · 1639:20 · <code>SQL dialect is not configured.</code>
- **IA-0787** · Warning · 1700:24 · <code>SQL dialect is not configured.</code>
- **IA-0788** · Warning · 1724:24 · <code>SQL dialect is not configured.</code>
- **IA-0789** · Warning · 1763:14 · <code>SQL dialect is not configured.</code>
- **IA-0790** · Warning · 2165:40 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>

### tests/test_person_list_field_table_008.py

- **IA-0791** · Warning · 40:5 · <code>Unused import statement &#39;PersonFieldTableService&#39;</code>
- **IA-0792** · Warning · 194:32 · <code>SQL dialect is not configured.</code>
- **IA-0793** · Warning · 230:35 · <code>Cannot find reference &#39;utils&#39; in &#39;openpyxl&#39;</code>
- **IA-0794** · Warning · 1120:14 · <code>SQL dialect is not configured.</code>
- **IA-0795** · Warning · 1135:14 · <code>SQL dialect is not configured.</code>
- **IA-0796** · Warning · 1151:14 · <code>SQL dialect is not configured.</code>
- **IA-0797** · Warning · 1228:14 · <code>SQL dialect is not configured.</code>
- **IA-0798** · Warning · 1232:14 · <code>SQL dialect is not configured.</code>

### tests/test_document_generation_and_chat_titles.py

- **IA-0799** · Warning · 25:1 · <code>Unused import statement &#39;import pytest&#39;</code>
- **IA-0800** · Warning · 37:5 · <code>Unused import statement &#39;ChatTitleService&#39;</code>
- **IA-0801** · Warning · 43:5 · <code>Unused import statement &#39;OfficialDocumentService&#39;</code>
- **IA-0802** · Warning · 44:5 · <code>Unused import statement &#39;extract_official_document_fields&#39;</code>
- **IA-0803** · Warning · 219:16 · <code>SQL dialect is not configured.</code>
- **IA-0804** · Warning · 236:19 · <code>SQL dialect is not configured.</code>
- **IA-0805** · Warning · 860:23 · <code>&#39;not in&#39; is not supported between &#39;str&#39; and &#39;None&#39;</code>
- **IA-0806** · Warning · 862:16 · <code>&#39;not in&#39; is not supported between &#39;Literal[&quot;&quot;&quot;]&#39; and &#39;None&#39;</code>

### services/person_field_table_service.py

- **IA-0807** · Warning · 23:1 · <code>Unused import statement &#39;import os&#39;</code>
- **IA-0808** · Warning · 106:7 · <code>Unnecessary non-capturing group &#39;(?:t\.?\s*c\.?\s*kimlik\s*(?:numaras[ıi]|numarasi|no\.?)?|t\.?\s*c\.?\s*k\.?\s*n\.?o?|tckn|tckno|t\.?\s*c\.?\s*(?:kimlik)?\s*(?:no\.?|numaras[ıi]|numarasi)?|kimlik\s*(?:numaras[ıi]|numarasi|no\.?))&#39;</code>
- **IA-0809** · Warning · 123:7 · <code>Unnecessary non-capturing group &#39;(?:i[şs]yeri\s+sicil|vergi\s*(?:kimlik|no)|mersis|ticaret\s+sicil|referans\s*(?:no|numaras[ıi]|kodu)|belge\s*(?:no|numaras[ıi]|kodu)|sertifika\s*(?:no|numaras[ıi]|kodu)|evrak\s*(?:no|numaras[ıi]|say[ıi])|telefon|gsm|cep|iban|hesap\s*no)&#39;</code>
- **IA-0810** · Warning · 136:18 · <code>Unnecessary non-capturing group &#39;(?:[u&#252;])&#39;</code>
- **IA-0811** · Warning · 137:28 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-0812** · Warning · 139:18 · <code>Unnecessary non-capturing group &#39;(?:[ıi])&#39;</code>
- **IA-0813** · Warning · 362:37 · <code>Unnecessary non-capturing group &#39;(?:\s+(?:sgk|sicil|e[ğg]itim|i[şs]e\s+giri[şs]|i[şs]ten|doc_id|belge_id)\b)&#39;</code>
- **IA-0814** · Warning · 1115:29 · <code>Single character alternation in RegExp</code>
- **IA-0815** · Warning · 1167:23 · <code>Unnecessary non-capturing group &#39;(?:baba\s*ad[ıi])&#39;</code>
- **IA-0816** · Warning · 1180:45 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0817** · Warning · 1183:30 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0818** · Warning · 1397:47 · <code>Unnecessary non-capturing group &#39;(?:adi\s*/\s*ismi|ad\s*/\s*soyad)&#39;</code>
- **IA-0819** · Warning · 1447:52 · <code>Duplicate branch in alternation</code>
- **IA-0820** · Warning · 1451:22 · <code>Duplicate branch in alternation</code>
- **IA-0821** · Warning · 1465:7 · <code>Unnecessary non-capturing group &#39;(?:[₺€$]|(?&lt;![A-Za-z&#199;Ğİ&#214;Ş&#220;&#231;ğı&#246;ş&#252;])(?:TL|TRY|EUR|EURO|USD|DOLAR)(?![A-Za-z&#199;Ğİ&#214;Ş&#220;&#231;ğı&#246;ş&#252;]))&#39;</code>
- **IA-0822** · Warning · 1561:29 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-0823** · Warning · 1704:27 · <code>Unnecessary non-capturing group &#39;(?:birim|kur)&#39;</code>
- **IA-0824** · Warning · 1715:31 · <code>Unnecessary non-capturing group &#39;(?:ay|ayi)&#39;</code>
- **IA-0825** · Warning · 2567:23 · <code>No overload of &#39;sub&#39; matches the arguments. Argument types: (Literal[&quot;\D+&quot;], Literal[&quot;&quot;], str | None). Expected one of: (pattern: str | Pattern[str], repl: str | (Match[str]) -&gt; str, string: str, count: int, flags: int | RegexFlag), (pattern: bytes | Pattern[bytes], repl: Buffer | (Match[bytes]) -&gt; Buffer, string: Buffer, count: int, flags: int | RegexFlag)</code>
- **IA-0826** · Warning · 2593:23 · <code>No overload of &#39;sub&#39; matches the arguments. Argument types: (Literal[&quot;\D+&quot;], Literal[&quot;&quot;], str | None). Expected one of: (pattern: str | Pattern[str], repl: str | (Match[str]) -&gt; str, string: str, count: int, flags: int | RegexFlag), (pattern: bytes | Pattern[bytes], repl: Buffer | (Match[bytes]) -&gt; Buffer, string: Buffer, count: int, flags: int | RegexFlag)</code>
- **IA-0827** · Warning · 2606:7 · <code>Unnecessary non-capturing group &#39;(?:(?:t\.?\s*c\.?\s*kimlik\s*(?:numarasi|no\.?)?|t\.?\s*c\.?\s*k\.?\s*n\.?o?|tckn|tckno|t\.?\s*c\.?\s*(?:kimlik)?\s*(?:no\.?|numarasi)|kimlik\s*(?:numarasi|no\.?))\.?|(?:amir(?:i|inin)?|yonetici(?:si)?|mudur(?:u)?|ekip\s*basi|sef(?:i)?|sorumlu(?:su)?|ustabasi|veli(?:si)?|vasi(?:si)?|tanik|tanigi|sahit|egitimi\s+veren|egitmen|egitici)(?:\s+(?:adi?\s*(?:ve\s*)?soyadi?|adi|soyadi?))?|yedek\s+(?:personel|kisi|calisan)|kisi\s*[12]|diger\s+(?:kisi|personel)|imzaci|imzalayan|imzasi|imza|onaylayan|adi?\s*(?:ve\s*)?soyadi?|isim\s*(?:ve\s*)?soyisim|personel|calisan|katilimci|sigortali|kursiyer|ogrenci|stajyer|adi|soyadi?|soyisim|sgk\s*(?:sicil\s*)?(?:numarasi|no\.?)|sicil(?:\s*(?:no\.?|numarasi))?|isi|gorevi?|bolumu?|birimi?|santiye|proje|firma|sirket|aciklama(?:lar)?|not(?:lar)?|tarih(?:i)?|dogum\s+tarihi?|baba\s+adi?|ana\s+adi?|unvani?|telefon\w*|sira(?:\s*no\.?)?)&#39;</code>
- **IA-0828** · Warning · 2609:47 · <code>Unnecessary non-capturing group &#39;(?:u)&#39;</code>
- **IA-0829** · Warning · 2609:69 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-0830** · Warning · 2618:41 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-0831** · Warning · 2798:50 · <code>Unnecessary non-capturing group &#39;(?:(?:t\.?\s*c\.?\s*)?(?:kimlik\s*)?(?:numara\w*|no\.?)\s*[):\-]*\s*)&#39;</code>
- **IA-0832** · Warning · 2806:54 · <code>Unnecessary non-capturing group &#39;(?:(?:kimlik\s*)?(?:numara\w*|no\.?)\s*[):\-]*\s*)&#39;</code>
- **IA-0833** · Warning · 3062:25 · <code>Expected type &#39;dict[int, tuple[str, str | None]]&#39;, got &#39;dict[int, tuple[str, None]]&#39; instead</code>
- **IA-0834** · Warning · 3173:21 · <code>Expected type &#39;dict[int, tuple[str, str | None]]&#39;, got &#39;dict[int, tuple[str | Unknown, None]]&#39; instead</code>
- **IA-0835** · Warning · 3331:34 · <code>Unnecessary non-capturing group &#39;(?:SİGORTALI\s+İŞE\s+GİRİŞ\s+BİLDİRGESİ|İŞTEN\s+AYRILIŞ\s+BİLDİRGESİ)&#39;</code>
- **IA-0836** · Warning · 3598:35 · <code>Local variable &#39;val&#39; might be referenced before assignment</code>
- **IA-0837** · Warning · 3805:32 · <code>Unnecessary non-capturing group &#39;(?:donem\w*|period|ayi|ay)&#39;</code>
- **IA-0838** · Warning · 3836:29 · <code>Unnecessary non-capturing group &#39;(?:\[B&#246;l&#252;m:[^&gt;\]]*&gt;\s*)&#39;</code>
- **IA-0839** · Warning · 3843:60 · <code>Unnecessary non-capturing group &#39;(?:tl|try|usd|eur|gbp|₺|\$|€)&#39;</code>
- **IA-0840** · Warning · 3858:33 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-0841** · Warning · 3897:26 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Any | None | Literal[-1]). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0842** · Warning · 3898:26 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Any | None | Literal[-1]). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0843** · Warning · 4238:39 · <code>Expected type &#39;dict[int, tuple[str, str | None]]&#39;, got &#39;dict[int, tuple[str, None]]&#39; instead</code>
- **IA-0844** · Warning · 4361:38 · <code>Unnecessary non-capturing group &#39;(?:SİGORTALI\s+İŞE\s+GİRİŞ\s+BİLDİRGESİ|İŞTEN\s+AYRILIŞ\s+BİLDİRGESİ|N&#220;FUS\s+KAYIT|PERSONEL\s+KARTI)&#39;</code>
- **IA-0845** · Warning · 4740:26 · <code>No overload of &#39;update&#39; matches the arguments. Argument types: (dict[Literal[&quot;doc_id&quot;, &quot;version_id&quot;, &quot;file_name&quot;, &quot;location_label&quot;], Any | None]). Expected one of: (m: SupportsKeysAndGetItem[str, str]), (m: SupportsKeysAndGetItem[str, str], **kwargs: dict[str, str]), (m: Iterable[tuple[str, str]]), (m: Iterable[tuple[str, str]], **kwargs: dict[str, str])</code>
- **IA-0846** · Warning · 4749:26 · <code>No overload of &#39;update&#39; matches the arguments. Argument types: (dict[Literal[&quot;doc_id&quot;, &quot;version_id&quot;, &quot;file_name&quot;, &quot;location_label&quot;], Any | None]). Expected one of: (m: SupportsKeysAndGetItem[str, str]), (m: SupportsKeysAndGetItem[str, str], **kwargs: dict[str, str]), (m: Iterable[tuple[str, str]]), (m: Iterable[tuple[str, str]], **kwargs: dict[str, str])</code>
- **IA-0847** · Warning · 4758:26 · <code>No overload of &#39;update&#39; matches the arguments. Argument types: (dict[Literal[&quot;doc_id&quot;, &quot;version_id&quot;, &quot;file_name&quot;, &quot;location_label&quot;], Any | None]). Expected one of: (m: SupportsKeysAndGetItem[str, str]), (m: SupportsKeysAndGetItem[str, str], **kwargs: dict[str, str]), (m: Iterable[tuple[str, str]]), (m: Iterable[tuple[str, str]], **kwargs: dict[str, str])</code>
- **IA-0848** · Warning · 4768:30 · <code>No overload of &#39;update&#39; matches the arguments. Argument types: (dict[Literal[&quot;doc_id&quot;, &quot;version_id&quot;, &quot;file_name&quot;, &quot;location_label&quot;], Any | None]). Expected one of: (m: SupportsKeysAndGetItem[str, str]), (m: SupportsKeysAndGetItem[str, str], **kwargs: dict[str, str]), (m: Iterable[tuple[str, str]]), (m: Iterable[tuple[str, str]], **kwargs: dict[str, str])</code>
- **IA-0849** · Warning · 5323:23 · <code>Unnecessary non-capturing group &#39;(?:ozluk|kimlik|nufus|isegiris|giris|ayrilis|egitim|sertifika|bordro|maas|sgk|sicil|kart|sozlesme|personel)&#39;</code>
- **IA-0850** · Warning · 6847:41 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-0851** · Warning · 7063:50 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0852** · Warning · 7063:54 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0853** · Warning · 7303:40 · <code>Expected type &#39;str&#39;, got &#39;int&#39; instead</code>
- **IA-0854** · Warning · 7304:26 · <code>No overload of &#39;dict&#39; matches the arguments. Argument types: (UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | dict[Unknown, Unknown]). Expected one of: (map: SupportsKeysAndGetItem[_KT, _VT]), (map: SupportsKeysAndGetItem[str, _VT], **kwargs: dict[str, _VT]), (iterable: Iterable[tuple[_KT, _VT]]), (iterable: Iterable[tuple[str, _VT]], **kwargs: dict[str, _VT]), (iterable: Iterable[list[str]]), (iterable: Iterable[list[bytes]])</code>
- **IA-0855** · Warning · 7304:33 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;hints&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0856** · Warning · 7305:23 · <code>No overload of &#39;dict&#39; matches the arguments. Argument types: (UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | dict[Unknown, Unknown]). Expected one of: (map: SupportsKeysAndGetItem[_KT, _VT]), (map: SupportsKeysAndGetItem[str, _VT], **kwargs: dict[str, _VT]), (iterable: Iterable[tuple[_KT, _VT]]), (iterable: Iterable[tuple[str, _VT]], **kwargs: dict[str, _VT]), (iterable: Iterable[list[str]]), (iterable: Iterable[list[bytes]])</code>
- **IA-0857** · Warning · 7305:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;read_scope&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0858** · Warning · 7308:47 · <code>Expected type &#39;str&#39;, got &#39;list[Unknown]&#39; instead</code>
- **IA-0859** · Warning · 7309:45 · <code>Expected type &#39;str&#39;, got &#39;list[Unknown]&#39; instead</code>
- **IA-0860** · Warning · 7858:42 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>

### tests/test_multi_person_profile_010.py

- **IA-0861** · Warning · 42:5 · <code>Unused import statement &#39;STATUS_CONFLICT&#39;</code>
- **IA-0862** · Warning · 247:35 · <code>Cannot find reference &#39;utils&#39; in &#39;openpyxl&#39;</code>
- **IA-0863** · Warning · 986:22 · <code>SQL dialect is not configured.</code>
- **IA-0864** · Warning · 1972:23 · <code>SQL dialect is not configured.</code>

### tests/test_research.py

- **IA-0865** · Warning · 41:1 · <code>Unused import statement &#39;from services.research_service import ResearchService&#39;</code>
- **IA-0866** · Warning · 240:36 · <code>Expected type &#39;QueryPlannerService&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0867** · Warning · 252:36 · <code>Expected type &#39;QueryPlannerService&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0868** · Warning · 262:36 · <code>Expected type &#39;QueryPlannerService&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0869** · Warning · 272:36 · <code>Expected type &#39;QueryPlannerService&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0870** · Warning · 283:36 · <code>Expected type &#39;QueryPlannerService&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0871** · Warning · 293:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0872** · Warning · 306:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0873** · Warning · 319:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0874** · Warning · 329:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>
- **IA-0875** · Warning · 341:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;QueryPlannerService | EngineModel | CatalogModel | Unknown&#39; instead</code>

### tests/test_deep_index_resilience.py

- **IA-0876** · Warning · 31:1 · <code>Unused import statement &#39;from workers.indexing_worker import IndexingWorker&#39;</code>
- **IA-0877** · Warning · 80:33 · <code>Expected type &#39;DeepIndexService&#39;, got &#39;Path | EngineModel | Unknown&#39; instead</code>
- **IA-0878** · Warning · 84:10 · <code>SQL dialect is not configured.</code>
- **IA-0879** · Warning · 103:33 · <code>Expected type &#39;DeepIndexService&#39;, got &#39;Path | EngineModel | Unknown&#39; instead</code>
- **IA-0880** · Warning · 118:33 · <code>Expected type &#39;DeepIndexService&#39;, got &#39;Path | EngineModel | Unknown&#39; instead</code>
- **IA-0881** · Warning · 121:38 · <code>SQL dialect is not configured.</code>
- **IA-0882** · Warning · 138:28 · <code>SQL dialect is not configured.</code>
- **IA-0883** · Warning · 147:37 · <code>SQL dialect is not configured.</code>
- **IA-0884** · Warning · 153:37 · <code>SQL dialect is not configured.</code>
- **IA-0885** · Warning · 162:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;Path | EngineModel | Unknown&#39; instead</code>
- **IA-0886** · Warning · 167:10 · <code>SQL dialect is not configured.</code>

### models/provider_model.py

- **IA-0887** · Warning · 37:17 · <code>No overload of &#39;sub&#39; matches the arguments. Argument types: (Literal[&quot;(?:(?&lt;=\n)|^)(\d{1,2})(?:\r?\n(\d{1,2})){5,}(?=\r?\n|$)&quot;], (m: Match[str]) -&gt; LiteralString | (m: Match[bytes]) -&gt; LiteralString, str). Expected one of: (pattern: str | Pattern[str], repl: str | (Match[str]) -&gt; str, string: str, count: int, flags: int | RegexFlag), (pattern: bytes | Pattern[bytes], repl: Buffer | (Match[bytes]) -&gt; Buffer, string: Buffer, count: int, flags: int | RegexFlag)</code>
- **IA-0888** · Warning · 614:51 · <code>Redundant character escape &#39;\}&#39; in RegExp</code>

### tests/test_live_qwen_011.py

- **IA-0889** · Warning · 48:39 · <code>Signature of method &#39;_FakePublicWeb.search_and_extract_with_status()&#39; does not match signature of the base method in class &#39;WebSearchService&#39;</code>

### models/engine_model.py

- **IA-0890** · Warning · 39:5 · <code>Unused import statement &#39;FileHealthStatus&#39;</code>
- **IA-0891** · Warning · 41:5 · <code>Unused import statement &#39;ResearchPlan&#39;</code>
- **IA-0892** · Warning · 157:44 · <code>SQL dialect is not configured.</code>
- **IA-0893** · Warning · 334:20 · <code>Expected type &#39;dict[str, Any] | None&#39;, got &#39;object&#39; instead</code>
- **IA-0894** · Warning · 401:40 · <code>Expected type &#39;list[str]&#39;, got &#39;list[*tuple[Unknown, ...] | *tuple[str, ...]]&#39; instead</code>
- **IA-0895** · Warning · 403:41 · <code>Expected type &#39;list[str]&#39;, got &#39;list[*tuple[str, ...] | *tuple[Unknown, ...]]&#39; instead</code>
- **IA-0896** · Warning · 575:21 · <code>SQL dialect is not configured.</code>
- **IA-0897** · Warning · 580:46 · <code>SQL dialect is not configured.</code>
- **IA-0898** · Warning · 581:39 · <code>SQL dialect is not configured.</code>
- **IA-0899** · Warning · 602:25 · <code>Expected type &#39;int | None&#39;, got &#39;str | bytes | Unknown&#39; instead</code>
- **IA-0900** · Warning · 603:25 · <code>Expected type &#39;str | None&#39;, got &#39;str | bytes | Unknown&#39; instead</code>
- **IA-0901** · Warning · 604:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;section_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0902** · Warning · 605:66 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;version_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0903** · Warning · 615:65 · <code>SQL dialect is not configured.</code>
- **IA-0904** · Warning · 618:54 · <code>SQL dialect is not configured.</code>
- **IA-0905** · Warning · 656:29 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;embedding_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0906** · Warning · 659:13 · <code>This code is unreachable</code>
- **IA-0907** · Warning · 660:13 · <code>This code is unreachable</code>
- **IA-0908** · Warning · 661:13 · <code>This code is unreachable</code>
- **IA-0909** · Warning · 988:25 · <code>SQL dialect is not configured.</code>
- **IA-0910** · Warning · 994:43 · <code>SQL dialect is not configured.</code>
- **IA-0911** · Warning · 1139:25 · <code>SQL dialect is not configured.</code>
- **IA-0912** · Warning · 1143:64 · <code>SQL dialect is not configured.</code>
- **IA-0913** · Warning · 1151:25 · <code>SQL dialect is not configured.</code>
- **IA-0914** · Warning · 1155:43 · <code>SQL dialect is not configured.</code>
- **IA-0915** · Warning · 1177:29 · <code>SQL dialect is not configured.</code>
- **IA-0916** · Warning · 1181:68 · <code>SQL dialect is not configured.</code>
- **IA-0917** · Warning · 1189:29 · <code>SQL dialect is not configured.</code>
- **IA-0918** · Warning · 1193:47 · <code>SQL dialect is not configured.</code>
- **IA-0919** · Warning · 1252:21 · <code>SQL dialect is not configured.</code>
- **IA-0920** · Warning · 1256:77 · <code>SQL dialect is not configured.</code>
- **IA-0921** · Warning · 1705:51 · <code>Expected type &#39;Sequence[dict[str, Any]]&#39;, got &#39;UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | list[dict[str, Any]]&#39; instead</code>
- **IA-0922** · Warning · 1705:57 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;citations&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0923** · Warning · 1706:28 · <code>No overload of &#39;dict&#39; matches the arguments. Argument types: (UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | dict[Unknown, Unknown]). Expected one of: (map: SupportsKeysAndGetItem[_KT, _VT]), (map: SupportsKeysAndGetItem[str, _VT], **kwargs: dict[str, _VT]), (iterable: Iterable[tuple[_KT, _VT]]), (iterable: Iterable[tuple[str, _VT]], **kwargs: dict[str, _VT]), (iterable: Iterable[list[str]]), (iterable: Iterable[list[bytes]])</code>
- **IA-0924** · Warning · 1706:34 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;coverage&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-0925** · Warning · 1713:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;warnings&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>

### services/bulk_research_service.py

- **IA-0926** · Warning · 28:25 · <code>Unused import statement &#39;Callable&#39;</code>
- **IA-0927** · Warning · 28:55 · <code>Unused import statement &#39;Sequence&#39;</code>

### services/deep_index_service.py

- **IA-0928** · Warning · 33:5 · <code>Unused import statement &#39;DocumentProfileCard&#39;</code>
- **IA-0929** · Warning · 38:5 · <code>Unused import statement &#39;ProcessingJobRecord&#39;</code>
- **IA-0930** · Warning · 39:5 · <code>Unused import statement &#39;SectionProfileCard&#39;</code>
- **IA-0931** · Warning · 56:7 · <code>Unnecessary non-capturing group &#39;(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\b(?:19|20)\d{2}\b|\b\d+(?:[.,]\d+)?\s*(?:g&#252;n|gun|ay|yıl|yil|hafta|saat|dakika|dk|d&#246;nem|donem|vade)\b|\b(?:ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|ağustos|agustos|eyl&#252;l|eylul|ekim|kasım|kasim|aralık|aralik)\b|\b(?:bir|iki|&#252;&#231;|uc|d&#246;rt|dort|beş|bes|altı|alti|yedi|sekiz|dokuz|on|yirmi|otuz|kırk|kirk|elli)\s+(?:g&#252;n|gun|ay|yıl|yil|hafta|hesap\s+d&#246;nemi|hesap\s+donemi|d&#246;nem|donem)\b|\b(?:yıllık|yillik|aylık|aylik|haftalık|haftalik|g&#252;nl&#252;k|gunluk)\b)&#39;</code>
- **IA-0932** · Warning · 73:7 · <code>Unnecessary non-capturing group &#39;(?:b&#246;l&#252;mleri\s+&#246;zetle|bolumleri\s+ozetle|arşiv\s+analiz|arsiv\s+analiz|anlam\s+kartı\s+oluştur|anlam\s+karti\s+olustur|section\s+profile|document\s+profile)&#39;</code>
- **IA-0933** · Warning · 178:16 · <code>SQL dialect is not configured.</code>
- **IA-0934** · Warning · 185:16 · <code>SQL dialect is not configured.</code>
- **IA-0935** · Warning · 217:32 · <code>SQL dialect is not configured.</code>
- **IA-0936** · Warning · 217:79 · <code>SQL dialect is not configured.</code>
- **IA-0937** · Warning · 219:16 · <code>SQL dialect is not configured.</code>
- **IA-0938** · Warning · 290:14 · <code>SQL dialect is not configured.</code>
- **IA-0939** · Warning · 291:14 · <code>SQL dialect is not configured.</code>
- **IA-0940** · Warning · 304:16 · <code>SQL dialect is not configured.</code>
- **IA-0941** · Warning · 515:16 · <code>SQL dialect is not configured.</code>
- **IA-0942** · Warning · 636:22 · <code>SQL dialect is not configured.</code>
- **IA-0943** · Warning · 641:26 · <code>SQL dialect is not configured.</code>
- **IA-0944** · Warning · 646:30 · <code>SQL dialect is not configured.</code>
- **IA-0945** · Warning · 662:22 · <code>SQL dialect is not configured.</code>
- **IA-0946** · Warning · 695:18 · <code>SQL dialect is not configured.</code>
- **IA-0947** · Warning · 719:26 · <code>SQL dialect is not configured.</code>
- **IA-0948** · Warning · 723:20 · <code>SQL dialect is not configured.</code>
- **IA-0949** · Warning · 767:20 · <code>SQL dialect is not configured.</code>
- **IA-0950** · Warning · 807:20 · <code>SQL dialect is not configured.</code>
- **IA-0951** · Warning · 831:20 · <code>SQL dialect is not configured.</code>
- **IA-0952** · Warning · 910:35 · <code>&#39;+&#39; is not supported between &#39;Any | None&#39; and &#39;Literal[&quot;!&quot;]&#39;</code>
- **IA-0953** · Warning · 1236:20 · <code>SQL dialect is not configured.</code>
- **IA-0954** · Warning · 1321:32 · <code>SQL dialect is not configured.</code>
- **IA-0955** · Warning · 1326:32 · <code>SQL dialect is not configured.</code>
- **IA-0956** · Warning · 1414:18 · <code>SQL dialect is not configured.</code>
- **IA-0957** · Warning · 1524:14 · <code>SQL dialect is not configured.</code>
- **IA-0958** · Warning · 1543:18 · <code>SQL dialect is not configured.</code>
- **IA-0959** · Warning · 1612:18 · <code>SQL dialect is not configured.</code>
- **IA-0960** · Warning · 1613:18 · <code>SQL dialect is not configured.</code>
- **IA-0961** · Warning · 1614:18 · <code>SQL dialect is not configured.</code>
- **IA-0962** · Warning · 1640:22 · <code>SQL dialect is not configured.</code>
- **IA-0963** · Warning · 1751:22 · <code>SQL dialect is not configured.</code>
- **IA-0964** · Warning · 1833:26 · <code>SQL dialect is not configured.</code>
- **IA-0965** · Warning · 1884:21 · <code>This code is unreachable</code>
- **IA-0966** · Warning · 1897:22 · <code>SQL dialect is not configured.</code>
- **IA-0967** · Warning · 1938:22 · <code>SQL dialect is not configured.</code>
- **IA-0968** · Warning · 1939:22 · <code>SQL dialect is not configured.</code>
- **IA-0969** · Warning · 1940:22 · <code>SQL dialect is not configured.</code>
- **IA-0970** · Warning · 1952:26 · <code>SQL dialect is not configured.</code>
- **IA-0971** · Warning · 2036:26 · <code>SQL dialect is not configured.</code>
- **IA-0972** · Warning · 2107:16 · <code>SQL dialect is not configured.</code>
- **IA-0973** · Warning · 2123:20 · <code>SQL dialect is not configured.</code>
- **IA-0974** · Warning · 2133:16 · <code>SQL dialect is not configured.</code>
- **IA-0975** · Warning · 2157:24 · <code>SQL dialect is not configured.</code>
- **IA-0976** · Warning · 2348:14 · <code>SQL dialect is not configured.</code>
- **IA-0977** · Warning · 2359:20 · <code>SQL dialect is not configured.</code>

### services/response_contract.py

- **IA-0978** · Warning · 45:21 · <code>SQL dialect is not configured.</code>
- **IA-0979** · Warning · 55:46 · <code>SQL dialect is not configured.</code>
- **IA-0980** · Warning · 70:19 · <code>SQL dialect is not configured.</code>
- **IA-0981** · Warning · 70:97 · <code>SQL dialect is not configured.</code>
- **IA-0982** · Warning · 93:21 · <code>SQL dialect is not configured.</code>
- **IA-0983** · Warning · 98:50 · <code>SQL dialect is not configured.</code>
- **IA-0984** · Warning · 100:39 · <code>SQL dialect is not configured.</code>
- **IA-0985** · Warning · 122:24 · <code>SQL dialect is not configured.</code>
- **IA-0986** · Warning · 351:13 · <code>This code is unreachable</code>
- **IA-0987** · Warning · 373:13 · <code>This code is unreachable</code>

### services/general_assistant_service.py

- **IA-0988** · Warning · 41:5 · <code>Unused import statement &#39;ConversationContextService&#39;</code>
- **IA-0989** · Warning · 42:5 · <code>Unused import statement &#39;_split_clean_paragraphs&#39;</code>
- **IA-0990** · Warning · 60:5 · <code>Unused import statement &#39;parse_multi_person_profile_request&#39;</code>
- **IA-0991** · Warning · 145:32 · <code>Member &#39;None&#39; of &#39;(...) -&gt; datetime | None&#39; is not callable</code>
- **IA-0992** · Warning · 164:20 · <code>SQL dialect is not configured.</code>
- **IA-0993** · Warning · 527:20 · <code>SQL dialect is not configured.</code>
- **IA-0994** · Warning · 598:44 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Unknown | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-0995** · Warning · 754:51 · <code>Redundant character escape &#39;\}&#39; in RegExp</code>
- **IA-0996** · Warning · 757:55 · <code>Redundant character escape &#39;\}&#39; in RegExp</code>
- **IA-0997** · Warning · 800:56 · <code>Redundant character escape &#39;\}&#39; in RegExp</code>
- **IA-0998** · Warning · 855:59 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-0999** · Warning · 931:33 · <code>This code is unreachable</code>
- **IA-1000** · Warning · 1210:36 · <code>Expected type &#39;AnyStr ≤: str | bytes&#39;, got &#39;str | None&#39; instead</code>
- **IA-1001** · Warning · 1213:30 · <code>No overload of &#39;sub&#39; matches the arguments. Argument types: (Literal[&quot;\s+(?:A\.?\s*Ş\.?|A\.?\s*S\.?|Ltd\.?\s*Şti\.?|Ltd\.?\s*Sti\.?|Limited\s+Şirketi|Anonim\s+Şirketi)\s*$&quot;], Literal[&quot;&quot;], str | None, flags=Literal[RegexFlag.I]). Expected one of: (pattern: str | Pattern[str], repl: str | (Match[str]) -&gt; str, string: str, count: int, flags: int | RegexFlag), (pattern: bytes | Pattern[bytes], repl: Buffer | (Match[bytes]) -&gt; Buffer, string: Buffer, count: int, flags: int | RegexFlag)</code>
- **IA-1002** · Warning · 1584:84 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Unknown | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1003** · Warning · 1628:82 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (Unknown | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1004** · Warning · 2784:25 · <code>This code is unreachable</code>
- **IA-1005** · Warning · 3101:38 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>
- **IA-1006** · Warning · 3105:48 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>
- **IA-1007** · Warning · 3108:30 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>
- **IA-1008** · Warning · 3110:40 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>
- **IA-1009** · Warning · 3545:45 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;provider_used&quot;]&#39; instead</code>
- **IA-1010** · Warning · 3545:62 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;official_document_workflow&quot;]&#39; instead</code>
- **IA-1011** · Warning · 3547:29 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;document_type&quot;]&#39; instead</code>
- **IA-1012** · Warning · 3548:29 · <code>Expected type &#39;bytes&#39;, got &#39;Literal[&quot;plain&quot;] | Unknown&#39; instead</code>
- **IA-1013** · Warning · 3548:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;pdf_export&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1014** · Warning · 3564:41 · <code>Expected type &#39;Sized&#39;, got &#39;Any | bool | int | str | list[Unknown]&#39; instead</code>
- **IA-1015** · Warning · 3575:39 · <code>Expected type &#39;collections.Iterable&#39;, got &#39;Any | bool | int | str | list[Unknown]&#39; instead</code>
- **IA-1016** · Warning · 3604:61 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;Any | bool | int | str | list[Unknown]&#39; instead</code>
- **IA-1017** · Warning · 3612:50 · <code>No overload of &#39;join&#39; matches the arguments. Argument types: (Any | bool | int | str | list[str]). Expected one of: (iterable: Iterable[LiteralString]), (iterable: Iterable[str])</code>
- **IA-1018** · Warning · 3617:71 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;Any | bool | int | str | list[Unknown]&#39; instead</code>
- **IA-1019** · Warning · 3978:30 · <code>Local variable &#39;turn_error&#39; might be referenced before assignment</code>
- **IA-1020** · Warning · 4618:40 · <code>Expected type &#39;dict[str, Any]&#39;, got &#39;dict[str, Any] | None&#39; instead</code>

### services/official_document_service.py

- **IA-1021** · Warning · 34:5 · <code>Unused import statement &#39;has_date_suppression_preference&#39;</code>
- **IA-1022** · Warning · 755:15 · <code>Unnecessary non-capturing group &#39;(?:pdf\s*(?:olarak\s*)?(?:kaydet|ver|yap|hazirla)|once\s+bana\s+sor|tarihsiz\s*olsun|tarih\s*ekleme|bos\s+birak\w*|eksikleri\s+bos\s+birak\w*|ayrintili\s+(?:bir\s+)?yazi\s+olsun|detayli\s+(?:bir\s+)?yazi\s+olsun)&#39;</code>
- **IA-1023** · Warning · 917:14 · <code>Redundant character escape &#39;\.&#39; in RegExp</code>
- **IA-1024** · Warning · 917:16 · <code>Redundant character escape &#39;\)&#39; in RegExp</code>
- **IA-1025** · Warning · 926:7 · <code>Unnecessary non-capturing group &#39;(?:t\.?\s*c\.?|tckn|kimlik\s*(?:no|numara))&#39;</code>
- **IA-1026** · Warning · 937:30 · <code>Redundant character escape &#39;\.&#39; in RegExp</code>
- **IA-1027** · Warning · 937:32 · <code>Redundant character escape &#39;\)&#39; in RegExp</code>
- **IA-1028** · Warning · 1137:34 · <code>Unnecessary non-capturing group &#39;(?:missing_value)&#39;</code>
- **IA-1029** · Warning · 2018:16 · <code>SQL dialect is not configured.</code>
- **IA-1030** · Warning · 2054:20 · <code>SQL dialect is not configured.</code>
- **IA-1031** · Warning · 2135:20 · <code>SQL dialect is not configured.</code>
- **IA-1032** · Warning · 2661:64 · <code>No overload of &#39;join&#39; matches the arguments. Argument types: (list[Any | None]). Expected one of: (iterable: Iterable[LiteralString]), (iterable: Iterable[str])</code>
- **IA-1033** · Warning · 2896:20 · <code>SQL dialect is not configured.</code>
- **IA-1034** · Warning · 2924:20 · <code>SQL dialect is not configured.</code>
- **IA-1035** · Warning · 2977:105 · <code>Parameter &#39;text&#39; unfilled</code>
- **IA-1036** · Warning · 3096:40 · <code>Expected an iterable, got &#39;Unknown | None&#39;</code>
- **IA-1037** · Warning · 3097:40 · <code>Expected an iterable, got &#39;Unknown | None&#39;</code>
- **IA-1038** · Warning · 4028:17 · <code>This code is unreachable</code>
- **IA-1039** · Warning · 4180:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1040** · Warning · 4181:61 · <code>Expected type &#39;str&#39;, got &#39;str | bytes | Unknown&#39; instead</code>
- **IA-1041** · Warning · 4317:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;archive_tc_sources&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1042** · Warning · 4366:57 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;tc_kimlik_no&quot;]&#39; instead</code>
- **IA-1043** · Warning · 4368:36 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;tc_kimlik_no&quot;]&#39; instead</code>
- **IA-1044** · Warning · 4381:36 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;label&quot;]&#39; instead</code>
- **IA-1045** · Warning · 4394:49 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;label&quot;]&#39; instead</code>
- **IA-1046** · Warning · 4450:64 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;label&quot;]&#39; instead</code>
- **IA-1047** · Warning · 4462:84 · <code>Expected type &#39;list[dict[str, Any]]&#39;, got &#39;list[int | str]&#39; instead</code>
- **IA-1048** · Warning · 4536:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_name&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1049** · Warning · 4542:55 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;candidate_firms&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1050** · Warning · 4544:39 · <code>Expected type &#39;dict[str, Any] | None&#39;, got &#39;int | str | None&#39; instead</code>
- **IA-1051** · Warning · 4555:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_name&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1052** · Warning · 4562:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1053** · Warning · 4569:84 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1054** · Warning · 4591:54 · <code>Single character alternation in RegExp</code>
- **IA-1055** · Warning · 4609:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_name&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1056** · Warning · 4614:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1057** · Warning · 4619:82 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1058** · Warning · 4628:40 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1059** · Warning · 4629:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;has_conflicting_tc_sources&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1060** · Warning · 4665:35 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1061** · Warning · 4673:53 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;candidate_persons&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1062** · Warning · 4712:58 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;person_name&quot;]&#39; instead</code>
- **IA-1063** · Warning · 4714:34 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;person_name&quot;]&#39; instead</code>
- **IA-1064** · Warning · 4725:54 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1065** · Warning · 4726:59 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;tc_kimlik_no&quot;]&#39; instead</code>
- **IA-1066** · Warning · 4728:38 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;tc_kimlik_no&quot;]&#39; instead</code>
- **IA-1067** · Warning · 4740:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;issuing_company&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1068** · Warning · 4740:115 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;firm_ambiguous&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1069** · Warning · 4741:62 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;company_name&quot;]&#39; instead</code>
- **IA-1070** · Warning · 4743:38 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;company_name&quot;]&#39; instead</code>
- **IA-1071** · Warning · 4749:47 · <code>Expected type &#39;SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]&#39;, got &#39;Literal[&quot;label&quot;]&#39; instead</code>
- **IA-1072** · Warning · 4952:45 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;date_pref&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1073** · Warning · 4965:64 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;custom_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1074** · Warning · 4998:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;date_pref&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1075** · Warning · 5003:60 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;custom_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1076** · Warning · 5122:17 · <code>Expected type &#39;str | None&#39;, got &#39;Literal[&quot;Belgede boş bırakıldı&quot;, &quot;Numarayı kendim gireceğim&quot;, &quot;PDF&#39;de boş bırakıldı&quot;, &quot;&quot;, &quot;T&#252;rk&#231;e&quot;, &quot;İngilizce&quot;, &quot;Diğer&quot;, &quot;Resm&#238;&quot;, &quot;Sade&quot;, &quot;Ekle&quot;, &quot;Ekleme&quot;, &quot;Bug&#252;n&quot;, &quot;G&#252;n ve ay boş&quot;, &quot;Tarihsiz&quot;, &quot;Kendim yazacağım&quot;, &quot;Boş şablon&quot;, &quot;T&#252;m İSG personel kayıtları&quot;, &quot;Yalnız eğitim katılımı belgelenenler&quot;, &quot;Taslak değerleriyle kalsın&quot;, &quot;Arşiv belgesindeki değer/h&#252;k&#252;m esas alınsın&quot;] | str | Any | LiteralString | Unknown | bytes&#39; instead</code>
- **IA-1077** · Warning · 5143:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;conflict_resolution&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1078** · Warning · 5143:94 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;evidence_excerpt&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1079** · Warning · 5213:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;bulk_task_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1080** · Warning · 5214:40 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;bulk_task_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1081** · Warning · 5219:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;inclusion_criterion&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1082** · Warning · 5220:53 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;save_to_desktop&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1083** · Warning · 5672:13 · <code>Expected type &#39;str | Path&#39;, got &#39;UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | Literal[&quot;&quot;]&#39; instead</code>
- **IA-1084** · Warning · 5672:25 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;file_path&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1085** · Warning · 5696:51 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;document_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1086** · Warning · 5699:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;document_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1087** · Warning · 5833:44 · <code>Unresolved attribute reference &#39;list_official_document_drafts&#39; for class &#39;CatalogModel&#39;</code>
- **IA-1088** · Warning · 6445:79 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1089** · Warning · 6446:43 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;revised_draft_markdown&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1090** · Warning · 6449:37 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1091** · Warning · 6450:41 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;assigned_person&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1092** · Warning · 6463:44 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;visible_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1093** · Warning · 6464:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;assigned_person&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1094** · Warning · 6475:44 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;visible_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1095** · Warning · 6476:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;assigned_person&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1096** · Warning · 6491:57 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;date_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1097** · Warning · 6491:93 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;document_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1098** · Warning · 6492:56 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;date_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1099** · Warning · 6520:35 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;issuing_company&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1100** · Warning · 6521:34 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;assigned_person&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1101** · Warning · 6522:35 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;project_or_site&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1102** · Warning · 6523:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;role_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1103** · Warning · 6526:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;date_suppressed&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1104** · Warning · 6529:31 · <code>No overload of &#39;join&#39; matches the arguments. Argument types: (Generator[str | bytes | Unknown, Unknown, None]). Expected one of: (iterable: Iterable[LiteralString]), (iterable: Iterable[str])</code>
- **IA-1105** · Warning · 6529:54 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_name&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1106** · Warning · 6529:84 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;signatory_title&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1107** · Warning · 6532:42 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1108** · Warning · 6542:58 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;target_version_tag&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1109** · Warning · 6552:49 · <code>Expected type &#39;str&#39;, got &#39;UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | Literal[&quot;şantiye şefi&quot;]&#39; instead</code>
- **IA-1110** · Warning · 6557:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;start_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1111** · Warning · 6559:27 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;delivery_date&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1112** · Warning · 6562:46 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;tc_kimlik_no&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>

### services/conversation_context_service.py

- **IA-1113** · Warning · 30:1 · <code>Unused import statement &#39;from services.clock_service import infer_requested_timezone&#39;</code>
- **IA-1114** · Warning · 1075:47 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;int | str | list[dict] | Any | None | bool&#39; instead</code>

### services/migration_scale_service.py

- **IA-1115** · Warning · 34:1 · <code>Unused import statement &#39;from models.extractor_model import ExtractorModel&#39;</code>
- **IA-1116** · Warning · 46:1 · <code>Unused import statement &#39;from services.document_structure_service import DocumentStructureService&#39;</code>
- **IA-1117** · Warning · 49:63 · <code>Unused import statement &#39;sync_catalog_vectors&#39;</code>
- **IA-1118** · Warning · 315:18 · <code>SQL dialect is not configured.</code>
- **IA-1119** · Warning · 316:18 · <code>SQL dialect is not configured.</code>
- **IA-1120** · Warning · 528:21 · <code>Expected type &#39;str | PathLike[str]&#39;, got &#39;Path | None&#39; instead</code>
- **IA-1121** · Warning · 743:46 · <code>SQL dialect is not configured.</code>
- **IA-1122** · Warning · 749:46 · <code>SQL dialect is not configured.</code>
- **IA-1123** · Warning · 826:14 · <code>SQL dialect is not configured.</code>
- **IA-1124** · Warning · 1036:14 · <code>SQL dialect is not configured.</code>
- **IA-1125** · Warning · 1042:18 · <code>SQL dialect is not configured.</code>
- **IA-1126** · Warning · 1049:18 · <code>SQL dialect is not configured.</code>
- **IA-1127** · Warning · 1055:18 · <code>SQL dialect is not configured.</code>
- **IA-1128** · Warning · 1099:14 · <code>SQL dialect is not configured.</code>
- **IA-1129** · Warning · 1105:18 · <code>SQL dialect is not configured.</code>

### services/ingestion_service.py

- **IA-1130** · Warning · 67:14 · <code>SQL dialect is not configured.</code>
- **IA-1131** · Warning · 91:14 · <code>SQL dialect is not configured.</code>
- **IA-1132** · Warning · 114:14 · <code>SQL dialect is not configured.</code>
- **IA-1133** · Warning · 362:32 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1134** · Warning · 363:47 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1135** · Warning · 365:31 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1136** · Warning · 366:32 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1137** · Warning · 367:32 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;int | list[Unknown] | Unknown&#39; instead</code>
- **IA-1138** · Warning · 376:47 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1139** · Warning · 377:32 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;int | list[Unknown] | Unknown&#39; instead</code>
- **IA-1140** · Warning · 381:23 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1141** · Warning · 383:22 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1142** · Warning · 384:34 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;int | list[Unknown] | Unknown&#39; instead</code>
- **IA-1143** · Warning · 393:22 · <code>SQL dialect is not configured.</code>
- **IA-1144** · Warning · 450:28 · <code>SQL dialect is not configured.</code>
- **IA-1145** · Warning · 470:43 · <code>Local variable &#39;sqlite_published&#39; might be referenced before assignment</code>
- **IA-1146** · Warning · 494:26 · <code>SQL dialect is not configured.</code>
- **IA-1147** · Warning · 515:43 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | list[Unknown] | Literal[0] | Unknown). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1148** · Warning · 652:14 · <code>SQL dialect is not configured.</code>
- **IA-1149** · Warning · 695:47 · <code>SQL dialect is not configured.</code>
- **IA-1150** · Warning · 714:26 · <code>SQL dialect is not configured.</code>
- **IA-1151** · Warning · 719:56 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1152** · Warning · 725:53 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_points_expected&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1153** · Warning · 726:52 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_points_written&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1154** · Warning · 729:59 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_model&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1155** · Warning · 730:57 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_dim&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1156** · Warning · 731:60 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_digest&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1157** · Warning · 739:53 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_points_expected&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1158** · Warning · 740:52 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_points_written&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1159** · Warning · 756:67 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_model&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1160** · Warning · 757:65 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_dim&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1161** · Warning · 758:68 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;vector_digest&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1162** · Warning · 940:26 · <code>SQL dialect is not configured.</code>
- **IA-1163** · Warning · 972:35 · <code>SQL dialect is not configured.</code>
- **IA-1164** · Warning · 972:86 · <code>SQL dialect is not configured.</code>
- **IA-1165** · Warning · 984:87 · <code>Expected type &#39;int&#39;, got &#39;int | None&#39; instead</code>
- **IA-1166** · Warning · 989:21 · <code>Expected type &#39;int&#39;, got &#39;int | None&#39; instead</code>
- **IA-1167** · Warning · 1045:73 · <code>Expected type &#39;int&#39;, got &#39;int | None&#39; instead</code>
- **IA-1168** · Warning · 1058:14 · <code>SQL dialect is not configured.</code>
- **IA-1169** · Warning · 1088:56 · <code>Expected type &#39;FileInventoryRecord&#39;, got &#39;bool | FileInventoryRecord | dict[str, str | UnsafeUnion[Unknown | None, str | None, bytes | None, bytes, bytes | Unknown] | int | None | Unknown] | dict[str, Any] | dict[str, str | int] | int | None | Unknown&#39; instead</code>

### models/settings_model.py

- **IA-1170** · Warning · 54:41 · <code>Expected type &#39;list[Path | str]&#39;, got &#39;list[Path]&#39; instead</code>
- **IA-1171** · Warning · 69:14 · <code>Expected type &#39;str | PathLike[str]&#39;, got &#39;str | None&#39; instead</code>
- **IA-1172** · Warning · 74:14 · <code>Expected type &#39;str | PathLike[str]&#39;, got &#39;str | None&#39; instead</code>

### services/document_structure_service.py

- **IA-1173** · Warning · 64:16 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1174** · Warning · 70:34 · <code>Unnecessary non-capturing group &#39;(?:\.{4,}|…{2,}|\.\s\.\s\.)&#39;</code>
- **IA-1175** · Warning · 284:33 · <code>Unresolved attribute reference &#39;content&#39; for class &#39;None&#39;</code>
- **IA-1176** · Warning · 285:21 · <code>Unresolved attribute reference &#39;content&#39; for class &#39;None&#39;</code>
- **IA-1177** · Warning · 286:21 · <code>Unresolved attribute reference &#39;page_spans&#39; for class &#39;None&#39;</code>
- **IA-1178** · Warning · 286:75 · <code>Unresolved attribute reference &#39;content&#39; for class &#39;None&#39;</code>
- **IA-1179** · Warning · 287:21 · <code>Unresolved attribute reference &#39;page_end&#39; for class &#39;None&#39;</code>
- **IA-1180** · Warning · 288:63 · <code>Unresolved attribute reference &#39;section_id&#39; for class &#39;None&#39;</code>
- **IA-1181** · Warning · 316:45 · <code>Unresolved attribute reference &#39;content&#39; for class &#39;None&#39;</code>
- **IA-1182** · Warning · 321:48 · <code>Unresolved attribute reference &#39;section_id&#39; for class &#39;None&#39;</code>
- **IA-1183** · Warning · 562:55 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;Document | Unknown&#39; instead</code>
- **IA-1184** · Warning · 707:103 · <code>Expected type &#39;Iterable[_T]&#39;, got &#39;Document&#39; instead</code>

### tests/test_official_documents_and_cards.py

- **IA-1185** · Warning · 76:12 · <code>SQL dialect is not configured.</code>
- **IA-1186** · Warning · 88:20 · <code>SQL dialect is not configured.</code>

### services/answer_validation.py

- **IA-1187** · Warning · 74:50 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1188** · Warning · 101:13 · <code>This code is unreachable</code>
- **IA-1189** · Warning · 218:86 · <code>Single character alternation in RegExp</code>
- **IA-1190** · Warning · 265:52 · <code>Unnecessary non-capturing group &#39;(?:\(?0?\d{3}\)?[\s.-]+)&#39;</code>
- **IA-1191** · Warning · 442:34 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1192** · Warning · 573:36 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1193** · Warning · 574:36 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1194** · Warning · 593:45 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1195** · Warning · 594:47 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1196** · Warning · 787:169 · <code>Unnecessary non-capturing group &#39;(?:\*{0,2})&#39;</code>
- **IA-1197** · Warning · 838:34 · <code>Unnecessary non-capturing group &#39;(?:baba\s*ad[ıi])&#39;</code>
- **IA-1198** · Warning · 838:62 · <code>Unnecessary non-capturing group &#39;(?:\*{0,2})&#39;</code>
- **IA-1199** · Warning · 878:52 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1200** · Warning · 878:56 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1201** · Warning · 939:43 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-1202** · Warning · 989:63 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-1203** · Warning · 1017:65 · <code>Unnecessary non-capturing group &#39;(?:o)&#39;</code>
- **IA-1204** · Warning · 1388:13 · <code>This code is unreachable</code>
- **IA-1205** · Warning · 1496:37 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1206** · Warning · 1496:41 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1207** · Warning · 1497:31 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1208** · Warning · 1497:36 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1209** · Warning · 1498:56 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1210** · Warning · 1904:11 · <code>Unnecessary non-capturing group &#39;(?:\b(?:t\.?\s*c\.?\s*kimlik|tckn|kimlik|kimdir|kimlerdir|g[o&#246;]rev\w*|[u&#252;]nvan\w*|bilgi\w*|profil\w*|bordro\w*|maa[şs]\w*|[&#252;u]cret\w*|hakk[ıi]nda|nedir|nelerdir|ka[&#231;c]t[ıi]r)\b)&#39;</code>
- **IA-1211** · Warning · 2119:37 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1212** · Warning · 2119:41 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1213** · Warning · 2120:31 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1214** · Warning · 2120:36 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1215** · Warning · 2121:56 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1216** · Warning · 2423:33 · <code>Expected type &#39;set[str]&#39;, got &#39;tuple[()]&#39; instead</code>
- **IA-1217** · Warning · 2740:31 · <code>Unnecessary non-capturing group &#39;(?:[A-Za-z]{1,3}\d+|R\d+C\d+)&#39;</code>
- **IA-1218** · Warning · 2769:41 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1219** · Warning · 2769:45 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1220** · Warning · 2907:79 · <code>Expected type &#39;set[str]&#39;, got &#39;set[Never]&#39; instead</code>
- **IA-1221** · Warning · 2983:46 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1222** · Warning · 2983:50 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1223** · Warning · 2984:65 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1224** · Warning · 3300:20 · <code>SQL dialect is not configured.</code>
- **IA-1225** · Warning · 3350:18 · <code>SQL dialect is not configured.</code>
- **IA-1226** · Warning · 3396:16 · <code>SQL dialect is not configured.</code>
- **IA-1227** · Warning · 3410:16 · <code>SQL dialect is not configured.</code>
- **IA-1228** · Warning · 3426:16 · <code>SQL dialect is not configured.</code>
- **IA-1229** · Warning · 3447:18 · <code>SQL dialect is not configured.</code>
- **IA-1230** · Warning · 3459:18 · <code>SQL dialect is not configured.</code>
- **IA-1231** · Warning · 3465:22 · <code>SQL dialect is not configured.</code>
- **IA-1232** · Warning · 3478:18 · <code>SQL dialect is not configured.</code>
- **IA-1233** · Warning · 3569:19 · <code>SQL dialect is not configured.</code>
- **IA-1234** · Warning · 3569:55 · <code>SQL dialect is not configured.</code>
- **IA-1235** · Warning · 3632:18 · <code>SQL dialect is not configured.</code>
- **IA-1236** · Warning · 3819:27 · <code>SQL dialect is not configured.</code>
- **IA-1237** · Warning · 3819:55 · <code>SQL dialect is not configured.</code>
- **IA-1238** · Warning · 4043:7 · <code>Unnecessary non-capturing group &#39;(?:bilinmiyor|bilinmemektedir|yer\s+almiyor|belirtilmemis|bulunamadi|bulamadim|yoktur|mevcut\s+degil|tespit\s+edilemedi)&#39;</code>
- **IA-1239** · Warning · 4177:80 · <code>Unnecessary backslash in the expression</code>
- **IA-1240** · Warning · 4186:7 · <code>Unnecessary non-capturing group &#39;(?:[A-Z&#199;Ğİ&#214;Ş&#220;][A-Za-z&#199;Ğİ&#214;Ş&#220;&#231;ğı&#246;ş&#252;0-9&#39;’-]{1,28}(?:\s+(?:[A-Z&#199;Ğİ&#214;Ş&#220;][A-Za-z&#199;Ğİ&#214;Ş&#220;&#231;ğı&#246;ş&#252;0-9&#39;’-]{1,28}|ve)){0,5})&#39;</code>
- **IA-1241** · Warning · 4293:29 · <code>Single character alternation in RegExp</code>
- **IA-1242** · Warning · 4579:39 · <code>Unnecessary non-capturing group &#39;(?:u)&#39;</code>
- **IA-1243** · Warning · 4579:51 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1244** · Warning · 4579:97 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1245** · Warning · 4579:125 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1246** · Warning · 4579:134 · <code>Unnecessary non-capturing group &#39;(?:i)&#39;</code>
- **IA-1247** · Warning · 4593:45 · <code>Unnecessary non-capturing group &#39;(?:n?[dt][ae](?:ki)?(?:d[ıiu&#252;]r)?)&#39;</code>
- **IA-1248** · Warning · 4727:44 · <code>Unnecessary non-capturing group &#39;(?:;|\bolup\b|\bve\b(?=\s+[A-Z&#199;Ğİ&#214;Ş&#220;])|\bayrıca\b)&#39;</code>
- **IA-1249** · Warning · 4773:89 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1250** · Warning · 4773:93 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>

### views/static/dashboard.js

- **IA-1251** · Warning · 84:39 · <code>Duplicated jQuery selector</code>
- **IA-1252** · Warning · 84:71 · <code>Duplicated jQuery selector</code>
- **IA-1253** · Warning · 84:122 · <code>Duplicated jQuery selector</code>
- **IA-1254** · Warning · 131:5 · <code>Duplicated jQuery selector</code>
- **IA-1255** · Warning · 142:15 · <code>Duplicated jQuery selector</code>
- **IA-1256** · Warning · 153:5 · <code>Duplicated jQuery selector</code>
- **IA-1257** · Warning · 154:5 · <code>Duplicated jQuery selector</code>
- **IA-1258** · Warning · 154:29 · <code>Duplicated jQuery selector</code>
- **IA-1259** · Warning · 154:92 · <code>Duplicated jQuery selector</code>
- **IA-1260** · Warning · 155:5 · <code>Duplicated jQuery selector</code>
- **IA-1261** · Warning · 156:5 · <code>Duplicated jQuery selector</code>
- **IA-1262** · Warning · 157:5 · <code>Duplicated jQuery selector</code>
- **IA-1263** · Warning · 269:14 · <code>&#39;throw&#39; of exception caught locally</code>
- **IA-1264** · Warning · 320:6 · <code>Duplicated jQuery selector</code>
- **IA-1265** · Warning · 403:5 · <code>Duplicated jQuery selector</code>
- **IA-1266** · Warning · 404:5 · <code>Duplicated jQuery selector</code>
- **IA-1267** · Warning · 405:5 · <code>Duplicated jQuery selector</code>
- **IA-1268** · Warning · 427:5 · <code>Duplicated jQuery selector</code>
- **IA-1269** · Warning · 431:5 · <code>Duplicated jQuery selector</code>
- **IA-1270** · Warning · 434:5 · <code>Duplicated jQuery selector</code>
- **IA-1271** · Warning · 506:5 · <code>Duplicated jQuery selector</code>
- **IA-1272** · Warning · 518:5 · <code>Duplicated jQuery selector</code>
- **IA-1273** · Warning · 520:3 · <code>Duplicated jQuery selector</code>
- **IA-1274** · Warning · 521:3 · <code>Duplicated jQuery selector</code>
- **IA-1275** · Warning · 523:5 · <code>Duplicated jQuery selector</code>
- **IA-1276** · Warning · 650:5 · <code>Duplicated jQuery selector</code>
- **IA-1277** · Warning · 718:6 · <code>Duplicated jQuery selector</code>
- **IA-1278** · Warning · 718:24 · <code>Duplicated jQuery selector</code>
- **IA-1279** · Warning · 753:26 · <code>Duplicated jQuery selector</code>
- **IA-1280** · Warning · 757:63 · <code>Duplicated jQuery selector</code>
- **IA-1281** · Warning · 757:1569 · <code>Duplicated jQuery selector</code>
- **IA-1282** · Warning · 757:1705 · <code>Duplicated jQuery selector</code>
- **IA-1283** · Warning · 757:2181 · <code>Duplicated jQuery selector</code>
- **IA-1284** · Warning · 757:2495 · <code>Duplicated jQuery selector</code>
- **IA-1285** · Warning · 757:2588 · <code>Duplicated jQuery selector</code>
- **IA-1286** · Warning · 757:2769 · <code>Duplicated jQuery selector</code>
- **IA-1287** · Warning · 757:2793 · <code>Duplicated jQuery selector</code>
- **IA-1288** · Warning · 757:2905 · <code>Duplicated jQuery selector</code>
- **IA-1289** · Warning · 757:2985 · <code>Duplicated jQuery selector</code>
- **IA-1290** · Warning · 757:3021 · <code>Duplicated jQuery selector</code>
- **IA-1291** · Warning · 757:3134 · <code>Duplicated jQuery selector</code>
- **IA-1292** · Warning · 757:3177 · <code>Duplicated jQuery selector</code>
- **IA-1293** · Warning · 757:3352 · <code>Duplicated jQuery selector</code>
- **IA-1294** · Warning · 757:3398 · <code>Duplicated jQuery selector</code>
- **IA-1295** · Warning · 758:129 · <code>Duplicated jQuery selector</code>
- **IA-1296** · Warning · 776:119 · <code>&#39;throw&#39; of exception caught locally</code>
- **IA-1297** · Warning · 929:26 · <code>&#39;throw&#39; of exception caught locally</code>
- **IA-1298** · Warning · 1012:42 · <code>&#39;throw&#39; of exception caught locally</code>
- **IA-1299** · Warning · 1023:5 · <code>&#39;throw&#39; of exception caught locally</code>
- **IA-1300** · Warning · 1077:25 · <code>Duplicated jQuery selector</code>
- **IA-1301** · Warning · 1455:5 · <code>Duplicated jQuery selector</code>
- **IA-1302** · Warning · 1456:5 · <code>Duplicated jQuery selector</code>
- **IA-1303** · Warning · 1457:5 · <code>Duplicated jQuery selector</code>
- **IA-1304** · Warning · 1458:5 · <code>Duplicated jQuery selector</code>
- **IA-1305** · Warning · 1459:5 · <code>Duplicated jQuery selector</code>
- **IA-1306** · Warning · 1460:5 · <code>Duplicated jQuery selector</code>
- **IA-1307** · Warning · 1461:5 · <code>Duplicated jQuery selector</code>
- **IA-1308** · Warning · 1462:5 · <code>Duplicated jQuery selector</code>
- **IA-1309** · Warning · 1463:5 · <code>Duplicated jQuery selector</code>
- **IA-1310** · Warning · 1491:7 · <code>Duplicated jQuery selector</code>
- **IA-1311** · Warning · 1492:7 · <code>Duplicated jQuery selector</code>
- **IA-1312** · Warning · 1493:7 · <code>Duplicated jQuery selector</code>
- **IA-1313** · Warning · 1494:7 · <code>Duplicated jQuery selector</code>
- **IA-1314** · Warning · 1495:7 · <code>Duplicated jQuery selector</code>
- **IA-1315** · Warning · 1496:7 · <code>Duplicated jQuery selector</code>
- **IA-1316** · Warning · 1497:7 · <code>Duplicated jQuery selector</code>
- **IA-1317** · Warning · 1498:7 · <code>Duplicated jQuery selector</code>
- **IA-1318** · Warning · 1499:7 · <code>Duplicated jQuery selector</code>
- **IA-1319** · Warning · 1500:7 · <code>Duplicated jQuery selector</code>
- **IA-1320** · Warning · 1541:6 · <code>Duplicated jQuery selector</code>
- **IA-1321** · Warning · 1541:31 · <code>Duplicated jQuery selector</code>
- **IA-1322** · Warning · 1551:6 · <code>Duplicated jQuery selector</code>
- **IA-1323** · Warning · 1555:6 · <code>Duplicated jQuery selector</code>
- **IA-1324** · Warning · 1576:16 · <code>Duplicated jQuery selector</code>
- **IA-1325** · Warning · 1576:33 · <code>Duplicated jQuery selector</code>
- **IA-1326** · Warning · 1621:6 · <code>Duplicated jQuery selector</code>
- **IA-1327** · Warning · 1739:6 · <code>Duplicated jQuery selector</code>
- **IA-1328** · Warning · 1742:13 · <code>Duplicated jQuery selector</code>
- **IA-1329** · Warning · 1746:18 · <code>Duplicated jQuery selector</code>
- **IA-1330** · Warning · 1746:42 · <code>Duplicated jQuery selector</code>
- **IA-1331** · Warning · 2169:64 · <code>Duplicated jQuery selector</code>
- **IA-1332** · Warning · 2169:88 · <code>Duplicated jQuery selector</code>
- **IA-1333** · Warning · 2284:11 · <code>Duplicated jQuery selector</code>
- **IA-1334** · Warning · 2356:20 · <code>Duplicated jQuery selector</code>
- **IA-1335** · Warning · 2357:10 · <code>Duplicated jQuery selector</code>
- **IA-1336** · Warning · 2412:26 · <code>Can be simplified to null</code>
- **IA-1337** · Warning · 2421:26 · <code>Can be simplified to null</code>
- **IA-1338** · Warning · 2424:9 · <code>If statement can be simplified</code>
- **IA-1339** · Warning · 2436:8 · <code>If statement can be simplified</code>
- **IA-1340** · Warning · 2440:25 · <code>Can be simplified to null</code>
- **IA-1341** · Warning · 2442:8 · <code>If statement can be simplified</code>
- **IA-1342** · Warning · 2507:1 · <code>Duplicated jQuery selector</code>
- **IA-1343** · Warning · 2508:74 · <code>Duplicated jQuery selector</code>
- **IA-1344** · Warning · 2508:164 · <code>Duplicated jQuery selector</code>
- **IA-1345** · Warning · 2509:1 · <code>Duplicated jQuery selector</code>
- **IA-1346** · Warning · 2510:4 · <code>Duplicated jQuery selector</code>
- **IA-1347** · Warning · 2511:4 · <code>Duplicated jQuery selector</code>
- **IA-1348** · Warning · 2512:4 · <code>Duplicated jQuery selector</code>
- **IA-1349** · Warning · 2513:1 · <code>Duplicated jQuery selector</code>
- **IA-1350** · Warning · 2517:1 · <code>Duplicated jQuery selector</code>
- **IA-1351** · Warning · 2518:1 · <code>Duplicated jQuery selector</code>
- **IA-1352** · Warning · 2518:81 · <code>Duplicated jQuery selector</code>
- **IA-1353** · Warning · 2518:164 · <code>Duplicated jQuery selector</code>
- **IA-1354** · Warning · 2518:243 · <code>Duplicated jQuery selector</code>
- **IA-1355** · Warning · 2519:1 · <code>Duplicated jQuery selector</code>
- **IA-1356** · Warning · 2520:1 · <code>Duplicated jQuery selector</code>
- **IA-1357** · Warning · 2521:106 · <code>Duplicated jQuery selector</code>
- **IA-1358** · Warning · 2522:4 · <code>Duplicated jQuery selector</code>
- **IA-1359** · Warning · 2523:4 · <code>Duplicated jQuery selector</code>
- **IA-1360** · Warning · 2525:4 · <code>Duplicated jQuery selector</code>
- **IA-1361** · Warning · 2526:4 · <code>Duplicated jQuery selector</code>
- **IA-1362** · Warning · 2527:4 · <code>Duplicated jQuery selector</code>
- **IA-1363** · Warning · 2528:4 · <code>Duplicated jQuery selector</code>
- **IA-1364** · Warning · 2534:6 · <code>Duplicated jQuery selector</code>
- **IA-1365** · Warning · 2534:22 · <code>Duplicated jQuery selector</code>
- **IA-1366** · Warning · 2534:64 · <code>Duplicated jQuery selector</code>
- **IA-1367** · Warning · 2537:42 · <code>Duplicated jQuery selector</code>
- **IA-1368** · Warning · 2537:66 · <code>Duplicated jQuery selector</code>
- **IA-1369** · Warning · 2537:121 · <code>Duplicated jQuery selector</code>
- **IA-1370** · Warning · 2537:152 · <code>Duplicated jQuery selector</code>
- **IA-1371** · Warning · 2553:4 · <code>Duplicated jQuery selector</code>
- **IA-1372** · Warning · 2553:111 · <code>Duplicated jQuery selector</code>
- **IA-1373** · Warning · 2553:132 · <code>Duplicated jQuery selector</code>
- **IA-1374** · Warning · 2554:4 · <code>Duplicated jQuery selector</code>
- **IA-1375** · Warning · 2555:364 · <code>Duplicated jQuery selector</code>
- **IA-1376** · Warning · 2556:4 · <code>Duplicated jQuery selector</code>
- **IA-1377** · Warning · 2620:6 · <code>Duplicated jQuery selector</code>
- **IA-1378** · Warning · 2621:6 · <code>Duplicated jQuery selector</code>
- **IA-1379** · Warning · 2623:6 · <code>Duplicated jQuery selector</code>
- **IA-1380** · Warning · 2624:6 · <code>Duplicated jQuery selector</code>
- **IA-1381** · Warning · 2629:6 · <code>Duplicated jQuery selector</code>
- **IA-1382** · Warning · 2630:6 · <code>Duplicated jQuery selector</code>
- **IA-1383** · Warning · 2703:6 · <code>Duplicated jQuery selector</code>
- **IA-1384** · Warning · 2704:6 · <code>Duplicated jQuery selector</code>
- **IA-1385** · Warning · 2705:4 · <code>Duplicated jQuery selector</code>
- **IA-1386** · Warning · 2865:4 · <code>Duplicated jQuery selector</code>
- **IA-1387** · Warning · 2866:4 · <code>Duplicated jQuery selector</code>
- **IA-1388** · Warning · 2867:4 · <code>Duplicated jQuery selector</code>
- **IA-1389** · Warning · 2868:4 · <code>Duplicated jQuery selector</code>
- **IA-1390** · Warning · 2890:6 · <code>Duplicated jQuery selector</code>
- **IA-1391** · Warning · 2891:2 · <code>Duplicated jQuery selector</code>
- **IA-1392** · Warning · 2893:2 · <code>Duplicated jQuery selector</code>
- **IA-1393** · Warning · 2900:2 · <code>Duplicated jQuery selector</code>
- **IA-1394** · Warning · 2900:51 · <code>Duplicated jQuery selector</code>
- **IA-1395** · Warning · 2900:84 · <code>Duplicated jQuery selector</code>
- **IA-1396** · Warning · 2900:137 · <code>Duplicated jQuery selector</code>
- **IA-1397** · Warning · 2903:46 · <code>Duplicated jQuery selector</code>
- **IA-1398** · Warning · 2903:85 · <code>Duplicated jQuery selector</code>
- **IA-1399** · Warning · 2904:2 · <code>Duplicated jQuery selector</code>
- **IA-1400** · Warning · 2904:45 · <code>Duplicated jQuery selector</code>
- **IA-1401** · Warning · 2906:27 · <code>Duplicated jQuery selector</code>
- **IA-1402** · Warning · 2912:2 · <code>Duplicated jQuery selector</code>
- **IA-1403** · Warning · 2915:178 · <code>Duplicated jQuery selector</code>
- **IA-1404** · Warning · 2920:5 · <code>Duplicated jQuery selector</code>
- **IA-1405** · Warning · 2926:1 · <code>Duplicated jQuery selector</code>
- **IA-1406** · Warning · 2927:4 · <code>Duplicated jQuery selector</code>
- **IA-1407** · Warning · 2934:1 · <code>Duplicated jQuery selector</code>
- **IA-1408** · Warning · 2940:27 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1409** · Warning · 2940:70 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1410** · Warning · 2943:36 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1411** · Warning · 2955:36 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>

### scripts/run_deep_index.py

- **IA-1412** · Warning · 82:17 · <code>Expected type &#39;str | None&#39;, got &#39;Any | None | bool&#39; instead</code>
- **IA-1413** · Warning · 85:67 · <code>SQL dialect is not configured.</code>
- **IA-1414** · Warning · 86:67 · <code>SQL dialect is not configured.</code>

### services/relation_service.py

- **IA-1415** · Warning · 101:31 · <code>Redundant character escape &#39;\.&#39; in RegExp</code>
- **IA-1416** · Warning · 175:18 · <code>SQL dialect is not configured.</code>

### services/query_planner_service.py

- **IA-1417** · Warning · 86:7 · <code>Unnecessary non-capturing group &#39;(?:\b[\w\-.]+\.(?:txt|md|pdf|docx?|xlsx?|csv)\b|\b(?:belge\w*|dosya\w*|tutanak\w*|tutana[gğ]\w*|sozlesme\w*|rapor\w*|fatura\w*|bildirge\w*|dilekce\w*|yaz[ıi](?:s[ıi]|y[ıi]|da|dan|na|lar\w*|n[ıi]n)?|form\w*|ek\w*|teblig\w*)\b)&#39;</code>
- **IA-1418** · Warning · 331:15 · <code>Unnecessary non-capturing group &#39;(?:[A-Z&#199;Ğİ&#214;Ş&#220;][a-z&#231;ğı&#246;ş&#252;0-9&#39;’-]+(?:\s+(?:ve|ile|de|da)?\s*[A-Z&#199;Ğİ&#214;Ş&#220;][a-z&#231;ğı&#246;ş&#252;0-9&#39;’-]+)*)&#39;</code>

### tests/_mock_model_helpers.py

- **IA-1419** · Warning · 98:40 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1420** · Warning · 116:65 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1421** · Warning · 121:57 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1422** · Warning · 121:61 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1423** · Warning · 124:55 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>
- **IA-1424** · Warning · 124:59 · <code>Redundant character escape &#39;\]&#39; in RegExp</code>

### tests/test_browser_question_cards_e2e.py

- **IA-1425** · Warning · 127:28 · <code>Expected type &#39;str&#39;, got &#39;str | None&#39; instead</code>
- **IA-1426** · Warning · 204:30 · <code>Expected type &#39;str&#39;, got &#39;Unknown | None&#39; instead</code>
- **IA-1427** · Warning · 315:10 · <code>SQL dialect is not configured.</code>
- **IA-1428** · Warning · 318:19 · <code>SQL dialect is not configured.</code>
- **IA-1429** · Warning · 322:16 · <code>SQL dialect is not configured.</code>
- **IA-1430** · Warning · 810:22 · <code>SQL dialect is not configured.</code>

### services/pilot_audit_service.py

- **IA-1431** · Warning · 120:55 · <code>SQL dialect is not configured.</code>
- **IA-1432** · Warning · 151:12 · <code>SQL dialect is not configured.</code>
- **IA-1433** · Warning · 161:12 · <code>SQL dialect is not configured.</code>
- **IA-1434** · Warning · 171:12 · <code>SQL dialect is not configured.</code>
- **IA-1435** · Warning · 182:75 · <code>SQL dialect is not configured.</code>
- **IA-1436** · Warning · 229:27 · <code>SQL dialect is not configured.</code>
- **IA-1437** · Warning · 240:20 · <code>SQL dialect is not configured. SQLite matches best.</code>
- **IA-1438** · Warning · 289:41 · <code>SQL dialect is not configured.</code>
- **IA-1439** · Warning · 292:39 · <code>SQL dialect is not configured.</code>
- **IA-1440** · Warning · 293:41 · <code>SQL dialect is not configured.</code>
- **IA-1441** · Warning · 296:27 · <code>SQL dialect is not configured.</code>
- **IA-1442** · Warning · 302:18 · <code>SQL dialect is not configured.</code>
- **IA-1443** · Warning · 308:18 · <code>SQL dialect is not configured.</code>
- **IA-1444** · Warning · 314:18 · <code>SQL dialect is not configured.</code>
- **IA-1445** · Warning · 320:24 · <code>SQL dialect is not configured.</code>
- **IA-1446** · Warning · 335:20 · <code>SQL dialect is not configured.</code>
- **IA-1447** · Warning · 345:20 · <code>SQL dialect is not configured.</code>
- **IA-1448** · Warning · 353:41 · <code>SQL dialect is not configured.</code>
- **IA-1449** · Warning · 355:31 · <code>SQL dialect is not configured.</code>
- **IA-1450** · Warning · 364:20 · <code>SQL dialect is not configured.</code>
- **IA-1451** · Warning · 377:22 · <code>SQL dialect is not configured.</code>
- **IA-1452** · Warning · 389:24 · <code>SQL dialect is not configured.</code>
- **IA-1453** · Warning · 409:24 · <code>SQL dialect is not configured.</code>
- **IA-1454** · Warning · 422:24 · <code>SQL dialect is not configured.</code>
- **IA-1455** · Warning · 439:31 · <code>SQL dialect is not configured.</code>
- **IA-1456** · Warning · 444:45 · <code>SQL dialect is not configured.</code>
- **IA-1457** · Warning · 453:40 · <code>SQL dialect is not configured.</code>
- **IA-1458** · Warning · 459:18 · <code>SQL dialect is not configured.</code>

### services/vector_store_service.py

- **IA-1459** · Warning · 121:60 · <code>Expected type &#39;int | None&#39;, got &#39;float&#39; instead</code>
- **IA-1460** · Warning · 438:48 · <code>Expected type &#39;list[FieldCondition | IsEmptyCondition | IsNullCondition | HasIdCondition | HasVectorCondition | SliceCondition | NestedCondition | Filter] | FieldCondition | IsEmptyCondition | IsNullCondition | HasIdCondition | HasVectorCondition | SliceCondition | NestedCondition | Filter | None&#39;, got &#39;list[FieldCondition]&#39; instead</code>
- **IA-1461** · Warning · 618:21 · <code>Expected type &#39;list[float | int] | list[list[float | int]] | dict[str, list[float | int] | SparseVector | list[list[float | int]] | Document | Image | InferenceObject] | Document | Image | InferenceObject&#39;, got &#39;list[float]&#39; instead</code>
- **IA-1462** · Warning · 788:57 · <code>Expected type &#39;list[int | str | UUID]&#39;, got &#39;list[str]&#39; instead</code>
- **IA-1463** · Warning · 858:17 · <code>Expected type &#39;int | str | UUID | PointId | list[float | int] | list[list[float | int]] | SparseVector | NearestQuery | RecommendQuery | DiscoverQuery | ContextQuery | OrderByQuery | FusionQuery | RrfQuery | FormulaQuery | SampleQuery | RelevanceFeedbackQuery | TextQuery | ndarray[tuple[Any, ...], dtype[bool | signedinteger[_8Bit] | signedinteger[_16Bit] | signedinteger[_32Bit] | signedinteger[_64Bit] | unsignedinteger[_8Bit] | unsignedinteger[_16Bit] | unsignedinteger[_32Bit] | unsignedinteger[_64Bit] | signedinteger[_32Bit | _64Bit] | unsignedinteger[_32Bit | _64Bit] | floating[_16Bit] | floating[_32Bit] | float64 | floating[_64Bit | _96Bit | _128Bit]]] | Document | Image | InferenceObject | None&#39;, got &#39;list[float]&#39; instead</code>
- **IA-1464** · Warning · 1215:16 · <code>SQL dialect is not configured.</code>
- **IA-1465** · Warning · 1571:42 · <code>Expected type &#39;bool | int&#39;, got &#39;Literal[&quot;document&quot;]&#39; instead</code>
- **IA-1466** · Warning · 1572:38 · <code>Expected type &#39;bool | int&#39;, got &#39;list[str | None]&#39; instead</code>

### services/research_service.py

- **IA-1467** · Warning · 122:19 · <code>SQL dialect is not configured.</code>
- **IA-1468** · Warning · 122:70 · <code>SQL dialect is not configured.</code>
- **IA-1469** · Warning · 717:20 · <code>SQL dialect is not configured.</code>
- **IA-1470** · Warning · 735:21 · <code>SQL dialect is not configured.</code>
- **IA-1471** · Warning · 740:39 · <code>SQL dialect is not configured.</code>
- **IA-1472** · Warning · 755:14 · <code>SQL dialect is not configured.</code>
- **IA-1473** · Warning · 972:52 · <code>Expected type &#39;int&#39;, got &#39;int | None&#39; instead</code>
- **IA-1474** · Warning · 992:13 · <code>Expected type &#39;int&#39;, got &#39;int | None&#39; instead</code>
- **IA-1475** · Warning · 1027:17 · <code>No overload of &#39;int&#39; matches the arguments. Argument types: (int | None). Expected one of: (x: str | Buffer | SupportsInt | SupportsIndex), (x: str | bytes | bytearray, base: SupportsIndex)</code>
- **IA-1476** · Warning · 1598:18 · <code>SQL dialect is not configured.</code>
- **IA-1477** · Warning · 1903:50 · <code>SQL dialect is not configured.</code>

### viewmodels/query_viewmodel.py

- **IA-1478** · Warning · 148:20 · <code>SQL dialect is not configured.</code>
- **IA-1479** · Warning · 269:25 · <code>Expected type &#39;collections.Iterable&#39;, got &#39;Any | None | list[Unknown]&#39; instead</code>
- **IA-1480** · Warning · 885:9 · <code>Unused import statement &#39;import shutil&#39;</code>
- **IA-1481** · Warning · 910:21 · <code>This code is unreachable</code>
- **IA-1482** · Warning · 1386:55 · <code>Expected type &#39;str | dict[Unknown, Unknown]&#39;, got &#39;Literal[True]&#39; instead</code>

### tests/test_retrieval.py

- **IA-1483** · Warning · 286:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1484** · Warning · 305:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1485** · Warning · 323:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1486** · Warning · 340:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1487** · Warning · 358:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1488** · Warning · 376:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1489** · Warning · 390:35 · <code>Expected type &#39;RetrievalService&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>
- **IA-1490** · Warning · 404:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;CatalogModel | OllamaModel | EngineModel | Unknown&#39; instead</code>

### tests/test_relations.py

- **IA-1491** · Warning · 319:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1492** · Warning · 322:47 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1493** · Warning · 332:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1494** · Warning · 337:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1495** · Warning · 338:48 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1496** · Warning · 350:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1497** · Warning · 355:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1498** · Warning · 356:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1499** · Warning · 357:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1500** · Warning · 371:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1501** · Warning · 376:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1502** · Warning · 377:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1503** · Warning · 378:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1504** · Warning · 392:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1505** · Warning · 397:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1506** · Warning · 398:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1507** · Warning · 399:40 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1508** · Warning · 411:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1509** · Warning · 417:36 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1510** · Warning · 418:36 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1511** · Warning · 419:36 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1512** · Warning · 441:32 · <code>Expected type &#39;RelationService&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1513** · Warning · 453:48 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1514** · Warning · 454:49 · <code>Expected type &#39;int&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>
- **IA-1515** · Warning · 529:27 · <code>Expected type &#39;EngineModel&#39;, got &#39;CatalogModel | EngineModel | Unknown&#39; instead</code>

### koordinasyon/20-SORU-CANLI-UYGULAMA-INCELEMESI-2026-11-26.md

- **IA-1516** · Warning · 204:48 · <code>Cannot resolve anchor source:doc=3&amp;ver=3</code>
- **IA-1517** · Warning · 204:48 · <code>Cannot resolve anchor #source:doc=3&amp;ver=3</code>
- **IA-1518** · Warning · 211:46 · <code>Cannot resolve anchor source:doc=4&amp;ver=4</code>
- **IA-1519** · Warning · 211:46 · <code>Cannot resolve anchor #source:doc=4&amp;ver=4</code>
- **IA-1520** · Error · 484:51 · <code>Element details is not closed</code>

### services/profile_switch_service.py

- **IA-1521** · Warning · 386:37 · <code>SQL dialect is not configured.</code>
- **IA-1522** · Warning · 390:35 · <code>SQL dialect is not configured.</code>
- **IA-1523** · Warning · 404:18 · <code>SQL dialect is not configured.</code>
- **IA-1524** · Warning · 409:29 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1525** · Warning · 416:52 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1526** · Warning · 422:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1527** · Warning · 423:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1528** · Warning · 428:18 · <code>SQL dialect is not configured.</code>
- **IA-1529** · Warning · 436:75 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_active&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1530** · Warning · 437:75 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_active&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1531** · Warning · 438:75 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;sha256&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1532** · Warning · 439:75 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;sha256&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1533** · Warning · 548:37 · <code>SQL dialect is not configured.</code>
- **IA-1534** · Warning · 552:35 · <code>SQL dialect is not configured.</code>
- **IA-1535** · Warning · 562:18 · <code>SQL dialect is not configured.</code>
- **IA-1536** · Warning · 574:22 · <code>SQL dialect is not configured.</code>
- **IA-1537** · Warning · 600:46 · <code>SQL dialect is not configured.</code>
- **IA-1538** · Warning · 601:42 · <code>SQL dialect is not configured.</code>
- **IA-1539** · Warning · 608:16 · <code>SQL dialect is not configured.</code>
- **IA-1540** · Warning · 623:16 · <code>SQL dialect is not configured.</code>
- **IA-1541** · Warning · 641:37 · <code>SQL dialect is not configured.</code>
- **IA-1542** · Warning · 645:35 · <code>SQL dialect is not configured.</code>
- **IA-1543** · Warning · 697:74 · <code>SQL dialect is not configured.</code>
- **IA-1544** · Warning · 698:74 · <code>SQL dialect is not configured.</code>
- **IA-1545** · Warning · 709:18 · <code>SQL dialect is not configured.</code>
- **IA-1546** · Warning · 716:18 · <code>SQL dialect is not configured.</code>
- **IA-1547** · Warning · 729:22 · <code>SQL dialect is not configured.</code>
- **IA-1548** · Warning · 736:22 · <code>SQL dialect is not configured.</code>
- **IA-1549** · Warning · 751:22 · <code>SQL dialect is not configured.</code>
- **IA-1550** · Warning · 758:22 · <code>SQL dialect is not configured.</code>
- **IA-1551** · Warning · 769:22 · <code>SQL dialect is not configured.</code>
- **IA-1552** · Warning · 776:22 · <code>SQL dialect is not configured.</code>
- **IA-1553** · Warning · 791:22 · <code>SQL dialect is not configured.</code>
- **IA-1554** · Warning · 798:22 · <code>SQL dialect is not configured.</code>
- **IA-1555** · Warning · 809:22 · <code>SQL dialect is not configured.</code>
- **IA-1556** · Warning · 816:22 · <code>SQL dialect is not configured.</code>
- **IA-1557** · Warning · 858:34 · <code>SQL dialect is not configured.</code>
- **IA-1558** · Warning · 862:14 · <code>SQL dialect is not configured.</code>
- **IA-1559** · Warning · 870:18 · <code>SQL dialect is not configured.</code>
- **IA-1560** · Warning · 890:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_active&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1561** · Warning · 890:81 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1562** · Warning · 894:18 · <code>SQL dialect is not configured.</code>
- **IA-1563** · Warning · 901:18 · <code>SQL dialect is not configured.</code>
- **IA-1564** · Warning · 908:18 · <code>SQL dialect is not configured.</code>
- **IA-1565** · Warning · 969:71 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_active&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1566** · Warning · 978:60 · <code>SQL dialect is not configured.</code>
- **IA-1567** · Warning · 980:30 · <code>SQL dialect is not configured.</code>
- **IA-1568** · Warning · 982:20 · <code>SQL dialect is not configured.</code>
- **IA-1569** · Warning · 1006:26 · <code>SQL dialect is not configured.</code>
- **IA-1570** · Warning · 1009:20 · <code>SQL dialect is not configured.</code>
- **IA-1571** · Warning · 1041:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1572** · Warning · 1042:30 · <code>SQL dialect is not configured.</code>
- **IA-1573** · Warning · 1045:22 · <code>SQL dialect is not configured.</code>
- **IA-1574** · Warning · 1050:26 · <code>SQL dialect is not configured.</code>
- **IA-1575** · Warning · 1075:22 · <code>SQL dialect is not configured.</code>
- **IA-1576** · Warning · 1082:22 · <code>SQL dialect is not configured.</code>
- **IA-1577** · Warning · 1088:42 · <code>SQL dialect is not configured.</code>
- **IA-1578** · Warning · 1094:22 · <code>SQL dialect is not configured.</code>
- **IA-1579** · Warning · 1100:20 · <code>SQL dialect is not configured.</code>
- **IA-1580** · Warning · 1139:24 · <code>SQL dialect is not configured.</code>
- **IA-1581** · Warning · 1172:24 · <code>SQL dialect is not configured.</code>
- **IA-1582** · Warning · 1204:28 · <code>SQL dialect is not configured.</code>
- **IA-1583** · Warning · 1240:24 · <code>SQL dialect is not configured.</code>
- **IA-1584** · Warning · 1272:24 · <code>SQL dialect is not configured.</code>
- **IA-1585** · Warning · 1348:24 · <code>SQL dialect is not configured.</code>
- **IA-1586** · Warning · 1400:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;section_db_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1587** · Warning · 1406:36 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;chunk_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1588** · Warning · 1413:24 · <code>SQL dialect is not configured.</code>
- **IA-1589** · Warning · 1429:34 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;unit&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1590** · Warning · 1430:38 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;page_number&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1591** · Warning · 1431:38 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;char_start&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1592** · Warning · 1432:38 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;char_end&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1593** · Warning · 1433:34 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;evidence_quote&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1594** · Warning · 1433:64 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;raw_quote&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1595** · Warning · 1434:40 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;confidence&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1596** · Warning · 1452:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1597** · Warning · 1455:63 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;is_deleted&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1598** · Warning · 1457:18 · <code>SQL dialect is not configured.</code>
- **IA-1599** · Warning · 1463:18 · <code>SQL dialect is not configured.</code>
- **IA-1600** · Warning · 1478:18 · <code>SQL dialect is not configured.</code>
- **IA-1601** · Warning · 1550:55 · <code>SQL dialect is not configured.</code>
- **IA-1602** · Warning · 1555:37 · <code>SQL dialect is not configured.</code>
- **IA-1603** · Warning · 1558:24 · <code>SQL dialect is not configured.</code>
- **IA-1604** · Warning · 1575:22 · <code>SQL dialect is not configured.</code>
- **IA-1605** · Warning · 1579:34 · <code>SQL dialect is not configured.</code>
- **IA-1606** · Warning · 1585:22 · <code>SQL dialect is not configured.</code>
- **IA-1607** · Warning · 1590:34 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;citations_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1608** · Warning · 1609:24 · <code>SQL dialect is not configured.</code>
- **IA-1609** · Warning · 1628:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1610** · Warning · 1629:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;coverage_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1611** · Warning · 1630:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;calculations_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1612** · Warning · 1631:31 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;warnings_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1613** · Warning · 1685:37 · <code>SQL dialect is not configured.</code>
- **IA-1614** · Warning · 1687:33 · <code>SQL dialect is not configured.</code>
- **IA-1615** · Warning · 1694:52 · <code>SQL dialect is not configured.</code>
- **IA-1616** · Warning · 1704:33 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;section_db_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1617** · Warning · 1707:37 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1618** · Warning · 1708:38 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;attempt_count&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1619** · Warning · 1709:38 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;max_retries&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1620** · Warning · 1710:30 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;error_message&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1621** · Warning · 1711:35 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;completed_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1622** · Warning · 1726:20 · <code>SQL dialect is not configured.</code>
- **IA-1623** · Warning · 1736:24 · <code>SQL dialect is not configured.</code>
- **IA-1624** · Warning · 1753:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;started_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1625** · Warning · 1769:28 · <code>SQL dialect is not configured.</code>
- **IA-1626** · Warning · 1781:36 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;started_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1627** · Warning · 1791:51 · <code>SQL dialect is not configured.</code>
- **IA-1628** · Warning · 1794:20 · <code>SQL dialect is not configured.</code>
- **IA-1629** · Warning · 1802:40 · <code>SQL dialect is not configured.</code>
- **IA-1630** · Warning · 1814:53 · <code>SQL dialect is not configured.</code>
- **IA-1631** · Warning · 1817:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1632** · Warning · 1818:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;error_message&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1633** · Warning · 1819:33 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;finished_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1634** · Warning · 1827:29 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;source_versions_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1635** · Warning · 1842:20 · <code>SQL dialect is not configured.</code>
- **IA-1636** · Warning · 1864:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;session_id&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1637** · Warning · 1867:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;model_name&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1638** · Warning · 1868:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;model_digest&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1639** · Warning · 1871:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;payload_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1640** · Warning · 1872:28 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;metrics_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1641** · Warning · 1873:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;attempt_count&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1642** · Warning · 1874:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;cancel_requested&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1643** · Warning · 1885:22 · <code>SQL dialect is not configured.</code>
- **IA-1644** · Warning · 1890:39 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;status&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1645** · Warning · 1891:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;error_message&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1646** · Warning · 1892:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;finished_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1647** · Warning · 1898:24 · <code>SQL dialect is not configured.</code>
- **IA-1648** · Warning · 1925:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;started_at&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1649** · Warning · 1927:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;duration_ms&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1650** · Warning · 1928:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;input_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1651** · Warning · 1929:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;output_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1652** · Warning · 1931:32 · <code>No overload of &#39;get&#39; matches the arguments. Argument types: (Literal[&quot;metrics_json&quot;]). Expected one of: (key: bytes, default: None), (key: bytes, default: bytes), (key: bytes, default: _T)</code>
- **IA-1653** · Warning · 2047:41 · <code>SQL dialect is not configured.</code>
- **IA-1654** · Warning · 2053:18 · <code>SQL dialect is not configured.</code>
- **IA-1655** · Warning · 2063:41 · <code>SQL dialect is not configured.</code>
- **IA-1656** · Warning · 2094:29 · <code>Expected type &#39;dict[str, Any]&#39;, got &#39;object&#39; instead</code>
- **IA-1657** · Warning · 2174:24 · <code>SQL dialect is not configured.</code>
- **IA-1658** · Warning · 2398:48 · <code>Expected type &#39;bool | None&#39;, got &#39;str&#39; instead</code>

### tests/test_models_dir_resolution.py

- **IA-1659** · Warning · 373:17 · <code>Expected type &#39;dict[str, str | int | dict[str, str] | list[str]]&#39;, got &#39;dict[Literal[&quot;name&quot;, &quot;size&quot;, &quot;details&quot;, &quot;capabilities&quot;], None | Literal[1000] | dict[Literal[&quot;parameter_size&quot;, &quot;quantization_level&quot;, &quot;family&quot;], Literal[&quot;35B-A3B&quot;, &quot;Q4_K_M&quot;, &quot;qwen35moe&quot;]] | list[Literal[&quot;completion&quot;]] | Unknown]&#39; instead</code>
- **IA-1660** · Warning · 472:9 · <code>This code is unreachable</code>
- **IA-1661** · Warning · 473:9 · <code>This code is unreachable</code>
- **IA-1662** · Warning · 474:9 · <code>This code is unreachable</code>

### models/ollama_model.py

- **IA-1663** · Warning · 413:13 · <code>This code is unreachable</code>
- **IA-1664** · Warning · 593:74 · <code>Expected type &#39;list[list[float | int]]&#39;, got &#39;list[list[float]]&#39; instead</code>
- **IA-1665** · Warning · 598:40 · <code>Expected type &#39;list[list[float | int]]&#39;, got &#39;list[list[float]]&#39; instead</code>
- **IA-1666** · Warning · 614:53 · <code>Expected type &#39;list[float | int]&#39;, got &#39;list[float]&#39; instead</code>
- **IA-1667** · Warning · 665:17 · <code>Expected type &#39;list[str | None] | None&#39;, got &#39;list[str] | None&#39; instead</code>
- **IA-1668** · Warning · 1024:13 · <code>This code is unreachable</code>

### koordinasyon/010-RAPOR.md

- **IA-1669** · Warning · 125:243 · <code>Unescaped &#39;|&#39; inside a code span is treated as a column separator in tables</code>

### workers/indexing_worker.py

- **IA-1670** · Warning · 380:22 · <code>SQL dialect is not configured.</code>
- **IA-1671** · Warning · 381:22 · <code>SQL dialect is not configured.</code>
- **IA-1672** · Warning · 382:22 · <code>SQL dialect is not configured.</code>
- **IA-1673** · Warning · 428:17 · <code>Member &#39;None&#39; of &#39;Any | None&#39; is not callable</code>
- **IA-1674** · Warning · 601:21 · <code>Local variable &#39;msvcrt&#39; might be referenced before assignment</code>

### tests/test_assistant_stream_pdf.py

- **IA-1675** · Warning · 604:5 · <code>Unused import statement &#39;import httpx&#39;</code>
- **IA-1676** · Error · 1114:25 · <code>Unresolved reference &#39;re&#39;</code>

### scripts/github_live_updater.py

- **IA-1677** · Warning · 807:21 · <code>This code is unreachable</code>
- **IA-1678** · Warning · 809:9 · <code>This code is unreachable</code>
- **IA-1679** · Warning · 810:5 · <code>This code is unreachable</code>

### services/retrieval_service.py

- **IA-1680** · Warning · 738:76 · <code>Local variable &#39;aligned_q&#39; might be referenced before assignment</code>
- **IA-1681** · Warning · 863:76 · <code>Local variable &#39;aligned_q&#39; might be referenced before assignment</code>
- **IA-1682** · Warning · 976:29 · <code>SQL dialect is not configured.</code>
- **IA-1683** · Warning · 982:54 · <code>SQL dialect is not configured.</code>
- **IA-1684** · Warning · 983:47 · <code>SQL dialect is not configured.</code>
- **IA-1685** · Warning · 995:75 · <code>SQL dialect is not configured.</code>
- **IA-1686** · Warning · 998:58 · <code>SQL dialect is not configured.</code>

### tests/test_session_continuity.py

- **IA-1687** · Warning · 699:16 · <code>SQL dialect is not configured.</code>
- **IA-1688** · Warning · 715:20 · <code>SQL dialect is not configured.</code>
