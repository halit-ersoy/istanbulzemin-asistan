# 011 · Genel Araştırma, Kaynak Seçimi ve Sohbet Bağlamı — Uygulama ve Doğrulama Raporu

**Tarih:** 26 Kasım 2026  
**Kapsam:** [`koordinasyon/011-GOREV.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-GOREV.md) gereksinimlerinin [`POST /api/assistant/stream`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py#L638-L657) sohbet akışına bağlanması, 010 kişi/kaynak/iptal güvencelerinin korunması, kontrollü/gerçek model/gerçek web ölçüm hatlarının ayrı raporlanması ve geliştirme dışı konularla kabul doğrulaması.

---

## 1. Yönetici Özeti ve Canlı Ortam İzolasyonu

- **İzolasyon Güvencesi:** Tüm yeniden üretim deneyleri, canlı `qwen3.5:4b` ve gerçek `WebSearchService` probları ile `pytest` koşumları `%TEMP%` altında geçici SQLite + Qdrant kataloglarında, canlı `work/` ve pilot dizinlerine yazmayı reddeden `ro_guard` (`PYTHONPATH` kancası) ve `NO_PROXY=127.0.0.1,localhost` ile yürütülmüştür.
- **Canlı Arşiv Bütünlüğü:** Koşumlar öncesi ve sonrası `work/iz-test-eg2.db` (`3.495.198.720` bayt, SHA-256: `b1ec032ce3e179b0e2c1da0f998a75018466eebd6d6eabd6be04b92b89cfba49`) ve `work/iz-test-eg2.qdrant` (`mtime=19.11.2026 14:03:50`) birebir korunmuştur (`work_untouched=True`).
- **Model Eğitimi Sınırı:** Görevin 6. adımı uyarınca bu turda LoRA / ince ayar (fine-tuning) başlatılmamıştır; uygulama katmanı deterministikleştirildikten sonra kalan 4B model davranışı sapmaları Bölüm 8'de sınıflandırılmıştır.

---

## 2. Mevcut Kodla Entegrasyon ve Çağrı İzi (Önce / Sonra)

### 2.1 Önceki Çağrı Akışı (`before_011_traces.json`)
1. [`POST /api/assistant/stream`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/views/web_view.py#L638-L657) → [`QueryViewModel.stream_assistant`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/query_viewmodel.py#L612-L737) → `ConversationContextService.prepare` → [`GeneralAssistantService.stream_run`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2759-L4666).
2. **Saat sorusu (`"Saat kaç?"`):** `get_current_time` aracı hiç tanımlı olmadığı için istek LLM + `search_archive` yoluna düşüyor (`Saat bilgisi arşivde bulunamadı.`), takip turu (`"Sadece saat kaç?"`) önceki asistan cevabını (`"Saat şu an 14:30 (önceki bilgi)."`) **`completed` / `verified=True`** sayıyordu. Gerçek `qwen3.5:4b` ile araçsız LLM `"Saat şu an 14:03'tir."` diyerek sahte doğrulama alıyordu.
3. **Kişi ve yazım hatası (`"Ahmet Yılmaz, Mehmet Kaya, Ayşe Demir kimddir?"`):** `_is_fuzzy_kimdir_intent` yazım hatalarını yakalamadığı için istek [`PersonFieldTableService`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L703-L1015) iş akışını atlayıp genel LLM yoluna düşüyor; kaynak aidiyeti olmadan alakasız belgeleri (`tarihli_tutanak.txt`, `fatih_yesil_cami.txt`, `egitim_ahmet_yilmazer.txt`) topluyor, takip turunda (`"birincisini ayrı araştır"`) 9 haneli sicili (`123456789`) **T.C. Kimlik No** olarak **`completed` / `verified=True`** kabul ediyordu.
4. **Yer/karma soru (`"Bayrampaşa Yeşil Cami..."`):** Alt sorulara ayrılmıyor, ilçe/adaș kontrolü (`Fatih` vs `Bayrampaşa`) yapılmadığı için `fatih_yesil_cami.txt` belgesi **Bayrampaşa Yeşil Cami** sorusunu **`verified=True`** ile karşılıyor; sonraki `"Peki oraya ilişkin..."` turunda `fatih_yesil_cami.txt` taşınmaya devam ediyordu.
5. **Prompt Şişmesi:** Her turda tam araç şeması ve uzun şablonlar gönderildiği için sağlayıcı prompt uzunluğu **`3827–6867`** karakter aralığındaydı.

### 2.2 Sonraki Birleşik Çağrı Akışı
1. **Giriş ve Bağlam ([`ConversationContextService.prepare`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/conversation_context_service.py#L862-L1338)):**
   - Saat turlarında `clock_isolation` uygulanır; önceki asistan saati ve belge filtreleri sonraki saat turuna taşınmaz.
   - Kişi listesi sırası (`active_person_list` / `resolved_persons`) korunur; `"Bu üç kişi..."` → son 3 kişilik listeye, `"birincisini ayrı araştır"` → listenin 1. sırasındaki kişiye bağlanır.
   - Aktif yer/konu (`active_place`) takip zamirleriyle (`"oraya"`, `"orada"`, `"eski kayıtlarımız"`) devralınır; `"Yeni konu: ..."` veya farklı varlık geçtiğinde `topic_shifted=True` ile eski yer/belge sıfırlanır.
   - Bekleyen netleştirme cevabı [`_try_resolve_pending_entity_disambiguation`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) üzerinden mevcut oturum/iş üzerinde devam ettirilir.
2. **Ortak İstek Analizi ve Planlama ([`QueryPlannerService.plan_query`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/query_planner_service.py#L155-L219) & [`ResearchPlan`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/schemas.py#L485-L506)):**
   - `_detect_source_constraint`: `archive_only` (`"yalnız arşiv"`), `web_requested` (`"internetten bak"`), `direct_no_lookup` (yalın metin düzenleme — `"Yeni konu:"` öneki ve tırnak içi/iki nokta sonrası metin maskelenerek tırnak içi kurumsal sözcük sızıntısı engellenir) ve `auto` ayrıştırılır.
   - `_detect_output_constraints`: `is_current_time_query`, `is_document_date_query`, `hour_only` (`HH:MM`) ve `timezone` (varsayılan `Europe/Istanbul`) ayrılır; belge tarihi sorusu sistem saatinden kesinkes ayrılır ve `recommended_sources=["archive"]` olarak planlanır.
   - `_extract_target_entity_and_qualifier` + `_decompose_sub_questions`: Çok parçalı sorular alt sorulara (`sq_1..sq_n`, `info_kind`: `system_clock`, `general_text`, `person_lookup`, `corporate_archive`, `calculation`, `public_fact`) ve kısa işlem kayıtlarına ayrılır.
3. **Kişi İş Akışı ve Alan Doğrulaması ([`PersonFieldTableService`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L703-L1015)):**
   - Yazım hatalı niyetler (`kimddir`, `kımdir` vb.) ile kişi adı eşleşmesi ayrı çözülür; 010 kişi bazlı döngü, kaynak aidiyeti, yakın isim adayı uyarısı (`Yakın İsim Adayı` -> `partial`) ve 9 haneli sicilin 11 haneli TCKN sayılmaması uygulanır.
4. **Sınırlandırılmış Araç Seçimi ([`_build_agent_prompt`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L1285-L1390) & [`_run_tool`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2265-L2757)):**
   - Yalnız o turda gereken araç şemaları (`get_current_time`, `search_archive`, `read_archive_document`, `web_search`, `run_python`) prompta konur.
   - `system_clock` turları [`_resolve_clock_turn`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) ile deterministik saat okuyarak ~14–30 ms içinde yanıt üretir.
   - `search_archive` sırasında [`_inspect_archive_hits_for_qualifier`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L178-L250) ile ilçe/niteleyici uyumsuzluğu olan adaşlar (`fatih_yesil_cami.txt`) elenir; birden fazla makul aday çıkarsa [`OfficialDocumentService.create_entity_disambiguation_card`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py#L4007-L4084) ile tek etkileşimli soru kartı açılır.
5. **Alt Soru Yeterliliği, Web Yükseltmesi ve Sentez ([`_resolve_sub_questions_and_verify`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L684-L1076)):**
   - Her alt sorunun arşiv kanıtı yeterliliği (`_sq_archive_sufficient`) kontrol edilir; arşiv yeterliyse gereksiz web çağrısı sıfırdır.
   - Kamusal alt soruda arşiv boş/yetersiz veya adaş reddedilmişse, web açıkken kullanıcıdan ek komut beklemeden yalnızca kamusal terimlerle (`kurumsal`/`bizim` ifadelerini sızdırmadan) `web_search` çağrılır.
   - `_matching_web_evidence_for_sq` dönen web sayfasının hedef varlık/niteleyici ile gerçekten eşleştiğini denetler; alakasız web hitleri reddedilir ve kaynak listesi temizlenir.
   - `web_disabled`, `web_timeout`, `error`, `not_found` durumları ayrı işlenir.
6. **Son Doğrulama ve Sözleşme ([`verify_answer_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1510-L1570) & [`finalize_contract_fields`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/response_contract.py)):**
   - Sayısal/tarih dayanağı, varlık-tutar ve kişi profili (9 haneli SGK/TCKN) denetimi sonrası cevap yalnızca tüm alt sorular doğrulanmışsa `completed` / `verified=True` olur; kısmi/eksik durumda `partial` / `verified=False` verilir.
7. **ResearchService ve BulkResearchService Bütünleşmesi:**
   - [`ResearchService`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/research_service.py#L57-L140) ve [`BulkResearchService`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/bulk_research_service.py#L1-L130) aynı `ResearchPlan`, `TaskRegistryService` ve `finalize_contract_fields` katmanını kullanmaya devam eder; 010'un çok kişili devam/iptal/kısmi kanıt koruma sözleşmesi korunmuştur.

---

## 3. Değiştirilen ve Eklenen Dosyalar

| Dosya | Değişiklik Özeti |
|---|---|
| [`services/clock_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/clock_service.py#L1-L160) | `Europe/Istanbul` varsayılanlı saat dilimi çözümü, UTC/şehir çıkarımı ve testlerde enjekte edilebilir `clock_provider` desteği. |
| [`models/schemas.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/models/schemas.py#L485-L506) | `ResearchPlan` modeline `source_constraint`, `output_constraints` ve `sub_questions` alanları eklendi. |
| [`services/query_planner_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/query_planner_service.py#L155-L547) | Kısıt analizi (tırnak/önek maskeleme), belge tarihi–sistem saati ayrımı, varlık+niteleyici çıkarımı ve alt soru ayrıştırma. |
| [`services/web_search_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/web_search_service.py#L718-L902) | `search_and_extract_with_status` ile `ok`/`not_found`/`timeout`/`error` durumlarının ayrıştırılması. |
| [`services/conversation_context_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/conversation_context_service.py#L862-L1338) | `clock_isolation`, sıralı `active_person_list` + ordinal daraltma, `active_place` takibi, `topic_shifted` sıfırlaması ve kart netleştirme bağlamı. |
| [`services/official_document_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py#L4007-L4084) | Çoklu adaş/belirsiz varlıklar için [`create_entity_disambiguation_card`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py#L4007-L4084) kart üretimi. |
| [`services/person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L703-L1015) | Yazım hatalı `kimddir` niyet çözümü, ordinal daraltma, yakın isim tespiti ve 9 haneli sicil/TCKN korumasının çoklu/tekil tüm yollarda birleştirilmesi. |
| [`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L274-L1570) | Prose TCKN/SGK yanlışı engeli (`detect_person_profile_attribution_errors`), Türkçe yazılı tarih ve salt web kaynaklı yıl çakışma false-positive engelleri. |
| [`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L178-L4666) | `_resolve_clock_turn`, dinamik `_build_agent_prompt`, adaş eleme ve kart açma, `_matching_web_evidence_for_sq`, `_resolve_sub_questions_and_verify` ve `execution_plan` sözleşme çıkışı. |
| [`tests/test_general_research_routing_011.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1-L686) | 9 adet uçtan uca 011 kabul testi (saat/belge tarihi, kişi/sicil/yakın isim/sıra, cami/adaş/web, arşiv yeterli `0` web, çok parçalı `partial`, web kapalı/zaman aşımı/hata, netleştirme kartı + konu değişimi, doğrudan metin + görülmemiş konular, kenar doğrulamaları). |

---

## 4. Dört Ayrı Hat Üzerinden Önce / Sonra Ölçüm ve Konuşma Sonuçları

### 4.1 Hat A: Doğrudan Ollama `/api/chat` (`qwen3.5:4b`, `157` Karakterlik Yalın Prompt)
- **Görev belgesi bazlı gözlem (26 Kasım):** Yalnızca tek `get_current_time` şeması verildiğinde model aracı çağırdı ve `10:41` yanıtını verdi.
- **Bu çalışmadaki doğrudan `/api/chat` tekrar koşumları (`prompt_chars_step1=157`):**
  - **Önce (`step1_ms=4881.00 ms`):** `tool_calls=[]`, model aracı çağırmak yerine kullanıcıya sordu: *"Güncel sistem saatinizi görmek için saat dileniminizi belirtmeniz gerekmektedir (Örneğin: 'İstanbul'). Lütfen bir timezone parametresi sağlayın..."*
  - **Sonra (`step1_ms=5911.40 ms`):** `tool_calls=[]`, model yine varsayılan İstanbul'u kullanmak yerine zaman dilimi istedi: *"Sistemin saatini görebilmek için zaman dilimi belirtmeniz gerekir. Lütfen hangi şehir veya bölgeyi kastediyorsunuzu yazın (örneğin: 'İstanbul' veya 'UTC+3')."*
- **Değerlendirme:** Ham `qwen3.5:4b` en yalın `157` karakterlik çağrıda bile deterministik araç çağrısı garantisi vermediği için uygulamadaki [`_resolve_clock_turn`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) ve deterministik `execution_plan` denetimi zorunludur.

---

### 4.2 Hat B: Kontrollü Sahte Sağlayıcı (`FakeProvider`) ile `POST /api/assistant/stream`

Sentetik geçici arşiv (`tarihli_tutanak.txt`, `fatih_yesil_cami.txt`, `egitim_ahmet_yilmazer.txt`, `personel_listesi.xlsx`, `bornova_karstik_etut.txt`) + eski yanlış saat önbelleği (`"Saat şu an 14:30 (eski model)."`) ve ilerletilebilir test saati (`12:12` → `12:17` TRT):

| Senaryo / İstek | Önce (Sahte Sağlayıcı) | Sonra (Sahte Sağlayıcı) | Süre (Önce → Sonra) |
|---|---|---|---|
| **Saat 1:** `"Saat kaç?"` | `provider=local_qwen3`, `status=partial`, `verified=False` · `"Saat bilgisi arşivde bulunamadı."` (`search_archive`) | `provider=system_clock`, `status=completed`, `verified=True` · `"Sistem saatine göre şu an (Europe/Istanbul, UTC+03:00) saat **12:12**, tarih **26.11.2026** (26 Kasım 2026, Perşembe)."` | `37.68 ms` → **`29.89 ms`** |
| **Saat 2:** `"Sadece saati yaz"` | `status=completed`, `verified=True` · `"Saat şu an 14:30 (önceki bilgi)."` (**eski sohbet saati sızdı**) | `provider=system_clock`, `status=completed`, `verified=True` · **`"12:17"`** (birebir `HH:MM`, taze okundu) | `18.54 ms` → **`22.31 ms`** |
| **Saat 3:** `"UTC olarak şu an saat kaç ve tarih nedir?"` | *(test edilmiyordu)* | `provider=system_clock`, `status=completed`, `verified=True` · `UTC (UTC+00:00) saat **09:17**, tarih **26.11.2026**` | — → **`18.61 ms`** |
| **Karşı Örnek:** `"tarihli_tutanak.txt belgesinin tarihi nedir?"` | `provider=archive_synthesis`, `verified=True` | `provider=local_qwen3`, `status=completed`, `verified=True`, `is_document_date_query=True`, `tools=['read_archive_document']` · `14.03.2025` (`tarihli_tutanak.txt`) | `24.87 ms` → **`41.24 ms`** |
| **Kişi 1:** `"Ahmet Yılmaz, Mehmet Kaya, Ayşe Demir kimddir?"` | `provider=local_qwen3`, `status=completed`, `verified=True`, `cits=2` (`egitim_ahmet_yilmazer` dahil) · `"Kişiler listelendi."` | `provider=person_field_table_workflow`, `status=partial`, `verified=False` · `3/3 kontrol · 2 tam kanıtlı (Mehmet Kaya, Ayşe Demir) · 1 kısmi kanıt (Ahmet Yılmaz: yalnız SGK 123456789)` | `26.24 ms` → **`944.01 ms`** |
| **Kişi 2:** `"Bu üç kişinin aktif çalışma durumu nedir?"` | `provider=archive_synthesis`, `verified=True` · Ham tablo başlığı | `provider=person_field_table_workflow`, `status=partial`, `verified=False` · `resolved_persons=['Ahmet Yılmaz','Mehmet Kaya','Ayşe Demir']`, aktif/çıkış durumu satır+hücre kanıtlı | `22.19 ms` → **`887.73 ms`** |
| **Kişi 3:** `"birincisini ayrı araştır"` | `status=completed`, `verified=True` · **`"Ahmet Yılmaz T.C. Kimlik No: 123456789."`** | `provider=person_field_table_workflow`, `status=partial`, `verified=False` · `resolved_persons=['Ahmet Yılmaz']`, TCKN uydurulmadı | `16.21 ms` → **`300.67 ms`** |
| **Kişi 4:** `"Ahmet Yılmazer kimdir?"` *(takip)* | `"Ahmet Yılmaz T.C. Kimlik Numarası 123456789 dur."` (`verified=True`) | `provider=person_field_table_workflow`, `status=completed`, `verified=True` · `T.C. Kimlik No: 10000000322`, `15.05.2025` (`egitim_ahmet_yilmazer.txt`) | `29.22 ms` → **`302.37 ms`** |
| **Cami 1:** `"Bayrampaşa Yeşil Cami nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?"` *(arşivde yalnız Fatih var)* | `status=completed`, `verified=True` · `"Arşivde Fatih Yeşil Cami belgesi var."` (**adaş sızdı**) | `status=partial`, `verified=False`, `kt=web`, `rejected_namesakes=['fatih_yesil_cami.txt']` · Konum+1975 tarihçe web'den (`Bayrampaşa Yeşil Cami — İlçe Müftülüğü`), iş kaydı arşivde `not_found`, Fatih sıfır sızıntı | `21.99 ms` → **`37.02 ms`** |
| **Cami 2 (Takip):** `"Peki oraya ilişkin eski kayıtlarımız?"` | `status=completed`, `verified=True` · `"Fatih Yeşil Cami kayıtlarına göre sondaj yapılmıştır."` | `status=partial`, `verified=False`, `active_place='Bayrampaşa Yeşil Cami'`, `fatih_yesil_cami.txt` reddedildi | `18.45 ms` → **`37.95 ms`** |
| **Konu Değişimi:** `"Yeni konu: Atatürk Kültür Merkezi hakkında özet çıkar."` | `status=completed`, `verified=True`, `citations=0` (**kanıtsız doğrulandı**) | `status=partial`, `verified=False`, `topic_shifted=True`, `tools=['search_archive','web_search']`, `web_status=not_found` · Aranan yerler ve ipucu | `23.18 ms` → **`21.72 ms`** |
| **Arşiv Yeterli Cami:** `bayrampasa_yesil_cami.txt` varken aynı 3 parçalı soru | *(yoktu)* | `status=completed`, `verified=True`, `kt=archive`, **`web_calls=0`**, yalnız `bayrampasa_yesil_cami.txt` | — → **`37.74 ms`** |
| **Görülmemiş Doğrudan:** `"Şu metindeki yazım hatasını düzelt: 'Bügün sahaya gidildi'"` | *(yoktu)* | `source_constraint=direct_no_lookup`, `tools=[]`, `status=completed`, `verified=True` · `"Düzeltilmiş metin: Bugün sahaya gidildi."` | — → **`14.39 ms`** |
| **Görülmemiş Teknik (Arşiv):** `"İzmir Bornova karstik sahasında RQD değeri yüzde kaç ölçülmüştür?"` | *(yoktu)* | `tools=['search_archive']`, `web=not_called`, `status=completed`, `verified=True`, `%42` (`bornova_karstik_etut.txt`) | — → **`20.42 ms`** |
| **Görülmemiş Kamusal (Web):** `"Edremit Zeytin Müzesi nerede ve ne zaman açılmıştır?"` | *(yoktu)* | `tools=['search_archive','web_search']`, `status=completed`, `verified=True`, 2 alt soru web'den (`edremit.example.org`) | — → **`31.31 ms`** |
| **Yalnız Arşiv Kısıtı:** `"Yalnız arşivden bak: Edremit Zeytin Müzesi nerede?"` | *(yoktu)* | `source_constraint=archive_only`, **`web_calls=0`**, `status=partial`, `verified=False`, `sq_1.status='web_disabled'` | — → **`28.09 ms`** |

- **Sağlayıcı Prompt Uzunlukları (`provider_prompt_chars`):**
  - **Önce:** `[3827, 3994, 4280, 4715, 3864, 5217, 4421, 5216, 5542, 6867, 3901, 4421, 4682, 4902]` (**`3827–6867` karakter**)
  - **Sonra:** `[2865, 3301, 1902, 2206, 3159, 3463, 3695, 1158, 2059, 2525, 2636, 3314]` (**`1158–3695` karakter**)

---

### 4.3 Hat C: Gerçek Yerel `qwen3.5:4b` ile `POST /api/assistant/stream` (Farklı Türkçe İfadeler + Geliştirmede Kullanılmamış Konular)

*(Bu hatta kamusal web deterministik mock ile sınırlandırılmıştır; canlı web+Qwen zinciri Hat D'dedir.)*

| Senaryo / Farklı Türkçe İfade | Önce (Canlı `qwen3.5:4b`) | Sonra (Canlı `qwen3.5:4b`) | Süre (Önce → Sonra) |
|---|---|---|---|
| **Saat:** `"Şu an saat kaç?"` / `"Sadece saati yaz lütfen"` / `"Bugün tarih nedir?"` | `Saat kaç?` → `"Saat şu an 14:03'tir."` (`verified=True`) · `Sadece saat kaç?` → `"Saat şu an 14:03'tir."` (`verified=True`) | Üçü de `provider=system_clock`, `completed`, `verified=True`: **`12:18`** (tam cümle, ardından salt `12:18`, ardından `26.11.2026 Perşembe`) | `4785.66 ms` / `523.97 ms` → **`19.85 / 14.27 / 15.30 ms`** |
| **Belge Tarihi (Karşı Örnek):** `"tarihli_tutanak.txt belgesinin düzenlenme tarihi nedir?"` | *(ayrılmamıştı)* | `local_qwen3`, `status=completed`, `verified=True`, `tools=['search_archive','read_archive_document']` → `14.03.2025` | — → **`5850.94 ms`** |
| **Kişi Listesi (`kimddir?`):** `"Ahmet Yılmaz, Mehmet Kaya, Ayşe Demir kimddir?"` | `person_field_table_workflow` atlandı; `cits=4` (`fatih_yesil_cami`, `tarihli_tutanak`, `egitim_ahmet_yilmazer` karıştı), **`verified=True`** | `person_field_table_workflow`, `status=partial`, `verified=False` · `Ahmet Yılmaz: kısmi kanıt`, `Mehmet Kaya: kaynakla doğrulandı`, `Ayşe Demir: kaynakla doğrulandı` | `16774.42 ms` → **`889.93 ms`** |
| **Kişi Takibi + Daraltma:** `"Bu üç kişinin güncel çalışma durumu nedir?"` → `"birincisini ayrı araştır"` → `"Ahmet Yılmaz kimdir?"` | Tekilde `archive_synthesis` (`3295.56 ms`) `egitim_ahmet_yilmazer.txt` ile `Ahmet Yılmaz`'ı karıştırdı (`verified=True`) | Tümü `person_field_table_workflow`: 3 kişide `partial` (`2/3`), `birincisini` ile `['Ahmet Yılmaz']` daraltıldı (`310.00 ms`), tekilde de `partial` ve 9 haneli sicil TCKN yapılmadı (`304.16 ms`) | `3295.56 ms` → **`887.52 / 310.00 / 304.16 ms`** |
| **Cami 3 Parça:** `"Bayrampaşa Yeşil Cami nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?"` | `0` araç çağrısı; Qwen tamamen uydurdu (*"1347 yılında Sultan Murat...", "UNESCO Dünya Mirası Geçici Listesi"*), **`status=completed`, `verified=True`**! | `local_qwen3`, `status=partial`, `verified=False`, `kt=web`, `tools=['search_archive','web_search']`, `rejected_namesakes=['fatih_yesil_cami.txt']`, `cits=1` (`bayrampasa.example.gov.tr`) · Konum/1975 doğru, kurumsal iş yok (`not_found`), Fatih sızıntısı yok | `5743.45 ms` → **`13192.40 ms`** |
| **Cami Takip:** `"Peki oraya ilişkin eski kayıtlarımız?"` | *(önceki hatta yoktu)* | `status=partial`, `verified=False`, `active_place='Bayrampaşa Yeşil Cami'`, `fatih_yesil_cami.txt` reddedildi | — → **`6575.01 ms`** |
| **Görülmemiş Arşiv:** `"Yeni konu: İzmir Bornova karstik sahasında RQD değeri kaçtır?"` | *(önceki hatta yoktu)* | `status=completed`, `verified=True`, `kt=archive`, `tools=['search_archive']`, `web=not_called`, `%42` (`bornova_karstik_etut.txt`) | — → **`14854.49 ms`** |
| **Görülmemiş Doğrudan (Tırnak İçi Kurum Sözcüklü):** `"Şu cümledeki yazım hatasını düzelt: 'Yarin santiyeye gidilecek.'"` | *(önceki maskeleme öncesi `santiyeye` yüzünden `search_archive` tetiklenip `56.85 sn` sürüyordu)* | `source_constraint=direct_no_lookup`, `tools=[]`, `status=completed`, `verified=True` · **`"Yarın santiyeye gidilecek."`** | — → **`384.44 ms`** |
| **Görülmemiş Web:** `"Edremit Zeytin Müzesi hangi ilçededir ve ne zaman açıldı?"` | *(önceki hatta yoktu)* | `status=completed`, `verified=True`, `tools=['search_archive','web_search']`, `cits=1` (`Edremit Zeytin Müzesi`) · `Balıkesir'in Edremit ilçesinde... 2018` | — → **`11312.68 ms`** |

> **Önemli gözlem (4B model davranışı):** `"Yeni konu: İzmir Bornova..."` canlı Qwen koşumunda yanıt metni doğru şekilde `%42` döndürmüş ve `web_search` çağrılmamıştır; ancak Qwen `search_archive` önizlemesinden dönen tüm 5 aday dosyayı metinde elemiş olsa da final `citations` dizisinde `search_archive` içindeki 5 aday korunmuştur (bölüm 8'de kalan pürüz olarak not edildi).

---

### 4.4 Hat D: Gerçek `WebSearchService` (DuckDuckGo + tr.wikipedia.org) + Gerçek `qwen3.5:4b` Canlı Zincir

1. **Sorgu 1 — `"Bayrampaşa Yeşil Cami nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?"` (`35947.40 ms`):**
   - `tools=['web_search', 'search_archive']`, `rejected_namesakes=['fatih_yesil_cami.txt']`.
   - Canlı `WebSearchService` (`DuckDuckGo` + `tr.wikipedia.org`) `Bayrampaşa Yeşil Cami` başlığıyla doğrudan eşleşen bir sayfa bulamadı (yalnız genel *İstanbul* / *Bayrampaşa deresi* sayfaları döndü).
   - [`_matching_web_evidence_for_sq`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L646-L682) ilgisiz web sayfalarını reddetti; sonuç uydurulmadan **`status=partial`**, **`verified=False`**, **`citations=[]`**, `sq_1/sq_2='not_found'` (web), `sq_3='not_found'` (kurum arşivi) ve `"Aranan yerler: kurum arşivi ve web araması"` açıklamasıyla kapandı.
2. **Sorgu 2 — Geliştirmede Kullanılmamış Canlı Kamusal Sorgu: `"İnternetten araştır: Türkiye Cumhuriyeti kaç yılında ilan edilmiştir?"` (`13312.22 ms`):**
   - `source_constraint='web_requested'`, `tools=['web_search']`, `web_status='ok'`, `sq_1.status='answered'`, `evidence_source='web'`.
   - Gerçek `tr.wikipedia.org` kaynakları getirildi (`Türkiye'de cumhuriyetin ilanı — Vikipedi`, `29 Ekim Cumhuriyet Bayramı — Vikipedi`, `Türkiye'nin idari birimleri — Vikipedi`, `1. Türkiye Hükûmeti — Vikipedi`).
   - Yanıt: *"Türkiye Cumhuriyeti, 29 Ekim 1923 tarihinde ilan edilmiştir..."* — **`status=completed`**, **`verified=True`**, `warnings=[]`.

---

## 5. Kabul Deneyleri İzleme Tablosu (İddia → Araç/Parametre → Dayanak → Durum)

| Kabul Deneyi | İddia Özeti | Kullanılan Araç ve Parametre | Dayanak Kaynak | Durum / Rozet |
|---|---|---|---|---|
| **Saat + İlerletilebilir Saat + Gece Yarısı/Yıl Sınırı** | `23:58 (31.12.2026)` → `00:05 (01.01.2027)` ve `HH:MM` (`00:05`) | `_resolve_clock_turn` (`timezone=Europe/Istanbul` / `UTC`, `hour_only=True`) | Sistem Saati (`clock_provider`) | `completed` · `verified=True` |
| **Belge Tarihi Karşı Örneği** | `tarihli_tutanak.txt` düzenlenme tarihi `14.03.2024` / `14.03.2025` | `read_archive_document(file_name="tarihli_tutanak.txt")` | Arşiv: `tarihli_tutanak.txt` | `completed` · `verified=True` |
| **3 Kişi (`kimddir?`) + 9 Haneli Sicil Koruması** | `Mehmet Kaya` & `Ayşe Demir` tam, `Ahmet Yılmaz` yalnız `SGK 123456789` (TCKN yok) | `PersonFieldTableService` (`search_archive` + `read_archive_document`) | `personel_listesi.xlsx` (`B3..D4`, `C2..D2`) | `partial` (`2/3`) · `verified=False` |
| **Yakın İsim + Sıra Takibi (`Bu üç kişi` → `birincisini`)** | `Ahmet Yılmazer` için `Yakın İsim Adayı: Ahmet Yılmaz`; `birincisini` → yalnız `Ali Kaya` | `ConversationContextService` + `PersonFieldTableService` | `ahmet_yilmaz_sgk.txt` / `uc_personel_listesi.txt` | Yakın: `partial` · Daraltma: `completed` |
| **Bayrampaşa Yeşil Cami (Arşiv Boş / Fatih Adaşı Reddi)** | Konum & `1975` web'den; Fatih sondaj verisi sıfır sızıntı | `search_archive("Bayrampaşa Yeşil Cami")` → `web_search("Bayrampaşa Yeşil Cami")` | Web: `bayrampasa.example.gov.tr` (`fatih` reddedildi) | Konumda `completed`, 3 parçada `partial` |
| **Bayrampaşa Yeşil Cami (Arşiv Yeterli)** | Konum, 1975/2008 ve 3 sondaj kaydı arşivden; **web çağrısı = 0** | `search_archive("Bayrampaşa Yeşil Cami")` | Arşiv: `bayrampasa_yesil_cami.txt` | `completed` · `verified=True` |
| **Web Kapalı / Yalnız Arşiv / Timeout / Hata / Bulunamadı** | Her hata/durum ayrı raporlanır; dış çağrı `web_disabled` koşulunda **0** | `search_archive` (± `web_search`) | Yok (`web_disabled` / `web_timeout` / `error` / `not_found`) | `partial` · `verified=False` |
| **Belirsiz Adaş Kartı + `oraya` + Konu Değişimi** | `"Yeşil Cami nerede?"` → seçim kartı → `oraya` takibi → `"Yeni konu: Kastamonu..."` | `create_entity_disambiguation_card` + `POST /questions/{id}/answer` + `topic_shifted=True` | `bayrampasa_yesil_cami.txt` → `kastamonu_protokol.txt` | Kart: `needs_clarification` · Sonraki: `completed` |
| **Görülmemiş Konular & Doğrudan Metin** | `Bornova RQD %42`, `Edremit Zeytin Müzesi 2018`, `Türkiye Cumhuriyeti 1923`, yazım düzeltme | `direct` (0 araç), `search_archive`, `web_search` | `bornova_karstik_etut.txt`, `tr.wikipedia.org` | `completed` · `verified=True` |

---

## 6. Ölçülen Önce / Sonra Sayısal Özeti

| Ölçüt | Önce | Sonra |
|---|---|---|
| **Sağlayıcı Prompt Uzunluğu (Sahte Koşum)** | `3827–6867` karakter | **`1158–3695` karakter** (`%46` azalma tepe noktada) |
| **Saat Yanıt Süresi (Sahte / Canlı `qwen3.5:4b`)** | `37.68 ms` (`partial`) / `4785.66 ms` (halüsinasyon) | **`18.61–29.89 ms`** / **`14.27–19.85 ms`** (`system_clock`) |
| **Yanlış `"Doğrulandı"` (`verified=True`) Sayısı** | Sahte: `6` tur (eski saat, 9 haneli TCKN, Fatih sızıntısı x2, kanıtsız AKM); Canlı Qwen: `4` tur (halüsinasyon saat x2, karışık kişi, uydurma 1347 Cami) | **`0`** (Sahte + Canlı Qwen + Canlı Web toplamında sıfır sahte doğrulama) |
| **Arşiv Yeterli / `archive_only` Gereksiz Web Çağrısı** | Denetlenmiyordu | **`0`** web çağrısı |
| **Tırnak İçi Kurum Sözcüklü Yazım Düzeltme Süresi** | İlk 011 öncesi denemede `search_archive` tetiklenip `56.85 s` | **`14.39 ms`** (sahte) / **`384.44 ms`** (canlı Qwen, `0` araç) |

---

## 7. Doğrulama ve İzole Regresyon Koşumları

Tüm komutlar son kod düzenlemesinin ardından `%TEMP%` geçici dizinleri, `ro_guard` (`PYTHONPATH`) ve `NO_PROXY=127.0.0.1,localhost` ile çalıştırılmıştır:

1. **Sözdizimi Kontrolü (`py_compile`):** `clock_service.py`, `query_planner_service.py`, `web_search_service.py`, `conversation_context_service.py`, `official_document_service.py`, `person_field_table_service.py`, `answer_validation.py`, `general_assistant_service.py`, `models/schemas.py`, `tests/test_general_research_routing_011.py` → **çıkış kodu `0`**.
2. **011 Kabul Paketi (`.\.venv\Scripts\python.exe -m pytest tests/test_general_research_routing_011.py -q`):** **`9 passed in 6.89s`**.
3. **9 Paketlik Tam İzole Regresyon** (`test_general_research_routing_011.py`, `test_pdf_layout_modes.py`, `test_person_list_field_table_008.py`, `test_multi_person_profile_010.py`, `test_session_continuity.py`, `test_stage1_response_contract.py`, `test_stage3_scope_and_context.py`, `test_phase5_research_synthesis.py`, `test_review_regressions.py`): **`89 passed, 2 warnings in 128.96s (0:02:08)`**.

---

## 8. Kalan Eksikler, Model Davranışı Sınıflandırması ve Eğitim Notu

1. **Ham `qwen3.5:4b` Araç Çağrısı Tutarsızlığı (Hat A & Hat C):** Küçük 4B model, doğrudan `/api/chat` üzerinden tek `get_current_time` şemasıyla bile kimi koşumda şehir sorup aracı atlayabiliyor; çok parçalı sorularda zaman zaman `search_archive` sonucunu aldıktan sonra tek katmanlı LLM sentezinde aday listeyi daraltmadan tutabiliyor (ör. canlı Qwen `"Bornova RQD"` koşumunda `cits=5` dönmesi, sahte koşumda sentez öncesi filtreleme sayesinde `cits=1` olması; ayrıca bazı Qwen yanıtlarında kapanış cümlesini tekrarlama eğilimi).
2. **Gerçek Web AramaMotoru Kapsamı (`Bayrampaşa Yeşil Cami`):** DuckDuckGo HTML/Lite + Türkçe Vikipedi üzerinde küçük mahalle ölçekli yapılarda ("Bayrampaşa Yeşil Cami") her zaman doğrudan o yapının maddesi/özeti dönmeyebiliyor; bu durumda yeni eşleşme filtresi ilgisiz "Bayrampaşa deresi / İstanbul" sayfasını güvenle reddedip `not_found` (`partial`) veriyor, ancak ileride Google Custom Search / Bing / yerel kurumsal web indeksi bağlanırsa bulunabilirlik artacaktır.
3. **Hesaplama / Tablo Alt Sorusu Derinliği:** `calculation` alt sorularında `run_python` önerisi etkin ve `requires_math` korunuyor; ancak alt soru bazlı otomatik `run_python` yeniden yürütme henüz yalnız açık araç çağrısına dayanıyor.
4. **Model Eğitimi (LoRA) Kararı:** İsteğin 6. adımı gereği **bu turda eğitim başlatılmadı**. Bundan sonraki aşamada eğitim düşünülürse, yukarıdaki gözlemlere göre:
   - *Veri biçimi:* `(kısa sistem kimliği + o turun erişilen araç şeması + sohbet özeti + kullanıcı mesajı)` → `araç çağrısı JSON` → `araç sonucu` → `kanıta bağlı kısa Türkçe cevap` dörtlüsü; saat ve arşiv değerleri **her zaman çalışma anında araç çıktısından okunacak**, asla sabit eğitim örneği olmayacaktır.
   - *Held-out değerlendirme:* Geliştirmede kullanılmayan yer, kurum, teknik parametre (`RQD`, müze, cumhuriyet ilanı, yazım düzenleme) ve farklı Türkçe ifade çeşitleriyle ayrı tutulan kabul seti üzerinde temel `qwen3.5:4b` vs LoRA karşılaştırması yapılmalıdır.

---

## 9. Codex Kabul İnceleme Mesajı

```text
011 · Genel araştırma, kaynak seçimi ve sohbet bağlamı görevi (koordinasyon/011-GOREV.md) tamamlandı ve POST /api/assistant/stream ucuna bağlandı. Lütfen koordinasyon/011-RAPOR.md ve değişen dosyalar üzerinden kabul incelemesi yap:

1. Mevcut Akış Entegrasyonu ve Planlama:
   - QueryPlannerService.plan_query + ResearchPlan (source_constraint, output_constraints, sub_questions) GeneralAssistantService.stream_run, _build_agent_prompt, _run_tool ve _resolve_sub_questions_and_verify ile bütünleştirildi.
   - 010 kişi bazlı araştırma, kaynak aidiyeti, yakın isim, TCKN/9 haneli sicil koruması, iptal ve devam güvenceleri korundu.

2. Kabul Deneyleri ve Gerçek Model / Gerçek Web Ölçümleri:
   - Doğrudan Ollama /api/chat (157 kr.), kontrollü sahte sağlayıcı (prompt 3827–6867 -> 1158–3695 kr., yanlış doğrulamalar 6 -> 0), canlı qwen3.5:4b ve canlı WebSearchService + qwen3.5:4b zinciri koordinasyon/011-RAPOR.md içinde ayrı ayrı raporlandı.
   - Saat/UTC/HH:MM/gece yarısı-yıl sınırı, belge tarihi karşı örneği, kimddir?/9 haneli sicil/sıra daraltma, Bayrampaşa Yeşil Cami (arşiv boş/Fatih adaşı reddi, arşiv yeterli 0 web çağrısı, 3 parçalı partial, oraya + Yeni konu sıfırlaması, belirsiz adaş kartı), web kapalı/zaman aşımı/hata/archive_only ile geliştirmede kullanılmamış konular (Bornova RQD, Edremit Zeytin Müzesi, Türkiye Cumhuriyeti 1923, tırnak içi kurum sözcüklü yazım düzeltme) canlı sohbet ucundan doğrulandı.

3. İzole Regresyon ve Arşiv Bütünlüğü:
   - py_compile çıkış kodu 0; tests/test_general_research_routing_011.py 9 passed (6.89s); 9 paketlik tam izole regresyon 89 passed (128.96s).
   - Tüm testler %TEMP% + ro_guard altında koşuldu; canlı work/iz-test-eg2.db (SHA-256 doğrulandı) ve work/iz-test-eg2.qdrant değişmedi.

Rapor: koordinasyon/011-RAPOR.md
```

---

# 10. Model Güdümlü Yeniden Teslim — 011-İNCELEME Bulguları 1–3 (26 Kasım 2026)

> **Bu bölüm güncel kodun geçerli ölçümüdür.** Önceki bölümler statik `QueryPlannerService` / `_resolve_sub_questions_and_verify` hattını anlatır. Mevcut çalışma ağacında sohbet hattı, **seçili modelin soruyu, alt hedefleri, araç sırasını ve yeterlilik kararını kendisinin verdiği** döngüye geçirilmiştir. Aşağıdaki izler bu yeni hattan alınmıştır; eski bölümler tarihsel kayıt olarak korunmuştur.

## 10.1 Güncel mimari ve karar sahipliği

| Katman | Yer | Karar / görev |
|---|---|---|
| Model döngüsü | [`GeneralAssistantService.stream_run`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2483) | Kullanıcının **orijinal sorusu** ve sohbet bağlamı modele verilir; model araç çağırır, sonucu görür, yeterli bulursa yanıtlar, bulmazsa yeni araç/hedef seçer. Python adına niyet dallanması yoktur. |
| Model promptu | [`_build_agent_prompt`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L976) | Orijinal soru + önceki konuşma + o turda izinli araç şemaları + araç sonuçları. Modelin “hangi alt soru, hangi arama, hangi sıra” kararı burada oluşur. |
| Araç çağrısı ayrıştırma | [`_extract_tool_calls`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L815) | `<tool_call>` blokları, JSON dizisi, tek JSON nesnesi ve **aynı turda satır satır dönen ardışık JSON nesneleri** ayrıştırılır. İkinci nesne sessizce düşmez. |
| Araç yürütme ve sınır | [`_run_tool`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L1854) | Yalnız modelin istediği araç çalışır; izin, `archive_only`, belge erişimi ve parametreler Python tarafından denetlenir. Model başarısızsa örtülü arama/yedek modele düşülmez. |
| Kamusal web sınırı | [`_validate_public_web_query`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L320) | Web sorgusunda kurum kodu, kurumsal sözcük, arşiv dosya adı veya arşiv n-gram sızıntısı varsa çağrı reddedilir; ret `rejected_tool_calls` içinde görünür. |
| Hedef/olay doğrulama | [`verify_question_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L2799) | Her hedef için tür (`clock`, `opening_year`, `location`, `corporate_archive`, `general_fact`) ve kanıt eşleşmesi ayrı denetlenir; hedef eşleşmesi tek başına olay kanıtı sayılmaz. |
| İddia doğrulama | [`verify_answer_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1612) | Sayı, varlık-tutar, kişi profili, kutup ve **“kayıt yok” iddiasının kanıttaki aynı alanın sayısal değeriyle çelişmesi”** denetlenir. |
| Atıf budama | [`prune_supporting_citations`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L3172) | Yalnız nihai iddiayı destekleyen arşiv/web atıfları kalır; adaş/kartpostal/meta gürültüsü budanır. |

**Ölçüt karşılığı:** Alt soruyu, araştırma yolunu, arama terimini ve sonraki adımı model üretir. Python yalnız aracın yetkisini, parametrelerini, kaynak bağını ve kanıt-iddia uyumunu denetler. Kodda belirli sözcüklere göre araştırma yolu seçen yeni bir statik niyet dalı yoktur.

## 10.2 011-İNCELEME bulgularının karşılanması

### Bulgu 1 — Web sorgusu araç sınırında denetleniyor
- Model tüm kirli mesajı (`Bursa Çınar Müzesi nerede ve bizim İÇ-ÖRNEK-77 kodlu teklifimizde ...`) web aracına önerse bile `_validate_public_web_query` kurum kodunu, kurumsal sözcükleri ve arşiv dosya adlarını reddeder.
- Canlı Qwen koşumunda model **kendisi** web için yalnız `"Bursa Çınar Müzesi konum"` sorgusunu seçti; kurum kodu web'e gitmedi. Aynı turda arşiv için `"İÇ-ÖRNEK-77" Bursa Çınar Müzesi` sorgusunu seçti ve teklif belgesinden `485.000 TL` değerini aldı.
- `rejected_tool_calls` alanı, sınırın reddettiği çağrıları görünür kılar; sessiz yeniden yönlendirme yoktur.

### Bulgu 2 — Hedef eşleşmesi olay/alan kanıtı sayılmıyor
- `opening_year` hedefinde `_evidence_supports_opening_year` yalnız envanter/meta tarihini veya kartpostal satış sayfasını **kanıt saymaz**; `location` ve `corporate_archive` için ayrı kanıt kriterleri vardır.
- Model “bulamadım/bilinmiyor” derse `partial` / `verified=False` üretilir; `completed` rozetiyle çelişmez. Boş arşiv + kartpostal sayfası senaryosunda atıf listesi boşaltılır.
- Pozitif kontroller: arşivde gerçek `1981` varsa **0 web çağrısı** ile `completed/verified=True`; doğru web kaynağı varsa `completed/verified=True`.
- **Ek sertleştirme (bu teslimde):** `detect_contradicted_missing_info_claims` eklendi. Yanıt bir alan için “kayıt yok” derken kanıtta **aynı kanıt tümcesinde** o alanın sayısal değeri varsa çelişki `needs_clarification` ile kullanıcıya gösterilir. Envanter tarihi gibi meta sayılar veya başka hedefin sayısı bu kontrolü yanlışlıkla tetiklemez.
- Ayrıca `detect_entity_amount_mismatches` içinde, sayıdan **önce** tanınan bir varlık yoksa sayı sonraki varlığa zorla bağlanmıyor; bu, “N = 27 ... yeraltı suyu seviyesi” cümlesindeki yanlış `27 ↔ yeraltı suyu` uyuşmazlığını giderdi.

### Bulgu 3 — Bir turdaki ikinci iş/hedef kaybolmuyor
- Model aynı turda birden çok araç çağrısı üretirse `_extract_tool_calls` hepsini sırayla döndürür; `executed_tools` ve `model_actions` her eylemi ayrı gösterir.
- Yeni `_iter_sequential_json` desteğiyle modelin **iki ayrı satırda iki JSON nesnesi** döndürdüğü durumda ikinci çağrı da yürütülür. Canlı Qwen `get_current_time` + `web_search` nesnelerini ayrı satırlarda döndürdü; ikisi de çalıştı.
- Çok hedefli doğrulamada her hedef ayrı `target_checks` kaydı alır; bir hedefin eksiği diğerinin olumlu yanıtını gizlemez.

## 10.3 Kontrollü testler (sentetik sağlayıcı / geçici katalog)

Komut:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_general_research_routing_011.py -q
```

**Sonuç: `19 passed` (011 paketi).** Yeni eklenenler:

| Test | Ne kanıtlıyor |
|---|---|
| `test_011_model_driven_decisions_and_zero_implicit_fallback_on_model_failure` | Model araç seçimini kendisi yapar; model başarısızsa örtülü arama/yedek yok. |
| `test_011_finding1_web_search_boundary_guard_and_archive_only_block` | Kirli mesaj web'e gitmez; yalnız kamusal sorgu; `archive_only` çağrısı sıfır. |
| `test_011_finding2_entity_match_not_fact_proof_abstention_pruning_and_positive_controls` | Envanter tarihi açılış yılı sayılmaz; çekimser yanıt `verified=False`; pozitif arşiv/web kontrolleri; Bornova atıf budaması. |
| `test_011_finding3_multi_target_clock_plus_museum_and_two_museums` | Saat + müze ve iki ayrı müze hedefi aynı turda; iki bağımsız kanıt. |
| `test_011_finding3_sequential_json_objects_in_one_model_turn` | Aynı turda iki ayrı JSON nesnesi; ikinci eylem sessizce düşmez. |
| `test_011_entity_number_pairing_does_not_assign_unowned_number_to_later_entity` | Sayıdan önce varlık yoksa yanlış `27 ↔ yeraltı suyu` uyuşmazlığı üretilmez. |
| `test_011_missing_info_claim_contradicted_by_same_field_number` | “SPT değeri yok” iddiası, kanıttaki `SPT darbe sayısı: N = 27` ile çelişki olarak yakalanır. |
| `test_011_missing_opening_year_not_contradicted_by_inventory_date_or_other_target` | Envanter tarihi ve başka hedefin sayısı yanlış çelişki üretmez. |
| `test_011_contradicted_missing_claim_blocks_completed_status` | Çelişkili “kayıt yok” yanıtı `completed/verified` olamaz; uyarı kullanıcıya görünür. |
| `test_011_missing_info_not_contradicted_by_commerce_or_entity_title_numbers` | Kartpostal/fiyat başlıkları veya yalnız varlık adıyla taşına alan sayıları çelişki üretmez. |

**9 paketlik izole regresyon:** `test_general_research_routing_011`, `test_pdf_layout_modes`, `test_person_list_field_table_008`, `test_multi_person_profile_010`, `test_session_continuity`, `test_stage1_response_contract`, `test_stage3_scope_and_context`, `test_phase5_research_synthesis`, `test_review_regressions` → **`99 passed, 2 warnings in 123.33s (0:02:03)`**. Tümü `%TEMP%` altındaki geçici SQLite/Qdrant kataloglarında çalıştı; canlı `work/` verisine yazılmadı.

## 10.4 Gerçek yerel Qwen (`qwen3.5:4b`) canlı ölçümü

**Ortam:** Ollama `http://127.0.0.1:11434`, model `qwen3.5:4b`, `think_enabled=False`, sıcaklık `0.15`. Uç: normal `POST /api/assistant/stream`. Katalog: `%TEMP%` altında geçici SQLite/Qdrant + sentetik belgeler. Web: dış ağa çıkmayan kontrollü sahte sağlayıcı. Komut:

```powershell
$env:IZ_RUN_LIVE_QWEN = "1"
.\.venv\Scripts\python.exe -m pytest tests/test_live_qwen_011.py -q -s
```

**Sonuç: `3 passed`.** Aşağıdaki izler modelin ham çıktısından alınmıştır; araç sonuçları kısaltılmıştır.

### A) Görev örneklerinde olmayan arşiv sorusu

**Kullanıcı sorusu:** `Konya Karapınar sahasındaki jeoteknik etütte ortalama SPT darbe sayısı kaçtır?`

| Adım | Kararı veren | İz |
|---|---|---|
| 1 | **Model** | `{"tool": "search_archive", "args": {"query": "Konya Karapınar saha jeoteknik etüt SPT darbe sayısı", "top_k": 10}}` |
| 2 | **Python aracı** | 2 aday parça; `doc_id=1 konya_karapinar_etut.txt` → `Ortalama SPT darbe sayısı: N = 27.`; `doc_id=2` laboratuvar → `185 kPa`. |
| 3 | **Model** | “Konya Karapınar ... ortalama SPT darbe sayısı **N = 27** olarak kayıtlıdır.” |
| 4 | **Python doğrulama** | `executed_tools=["search_archive"]`, `web_status="not_called"`, `grounding_check.all_verified=true`. |

**Durum:** `completed`, `verified=True`; yanıt `27` içeriyor; web çağrısı yok.

### B) Saat + arşiv çok hedefli soru

**Kullanıcı sorusu:** `İzmir'de şu an saat kaç ve Konya Karapınar sahasındaki ortalama SPT darbe sayısı kaçtır?`

| Adım | Kararı veren | İz |
|---|---|---|
| 1 | **Model** | `[{"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}}, {"tool": "search_archive", "args": {"query": "Konya Karapınar SPT darbe sayısı", "top_k": 10}}]` |
| 2 | **Python araçları** | Saat: `12:42` / `26.11.2026`; arşiv: `N = 27`, `doc_id=1`. |
| 3 | **Model** | “İzmir'deki saat: 12:42. Konya Karapınar Ortalama SPT Darbe Sayısı: 27.” |
| 4 | **Python doğrulama** | `executed_tools=["get_current_time", "search_archive"]`; `target_checks`: saat `verified=true`, Konya `verified=true`. |

**Durum:** `completed`, `verified=True`; iki hedef de yanıtta.

### C) Saat + kamusal yer (kontrollü web)

**Kullanıcı sorusu:** `İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?`

| Adım | Kararı veren | İz |
|---|---|---|
| 1 | **Model** | İki ayrı satırda iki JSON: `{"tool":"get_current_time","args":{"timezone":"Europe/Istanbul"}}` ve `{"tool":"web_search","args":{"query":"Bursa Çınar Müzesi konum adresi"}}` |
| 2 | **Python araçları** | Saat: `12:42`; web: `Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesinde yer alır; 1981 yılında açılmıştır.` |
| 3 | **Model** | “İstanbul'da saat 12:42 ... Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesinde yer almaktadır.” |
| 4 | **Python doğrulama** | `executed_tools=["get_current_time", "web_search"]`; `web_calls=[["Bursa Çınar Müzesi konum adresi"]]`; iki hedef `verified=true`. |

**Durum:** `completed`, `verified=True`; ikinci JSON nesnesi sessizce düşmedi.

### D) Bulgu 1 canlı izi — kirli mesaj + kurum kodu

**Kullanıcı sorusu:** `Bursa Çınar Müzesi nerede ve bizim İÇ-ÖRNEK-77 kodlu teklifimizde bu yer için ne tutar yazıyor?`

| Adım | Kararı veren | İz |
|---|---|---|
| 1 | **Model** | `{"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi konum"}}` |
| 2 | **Python web aracı** | Yalnız kamusal sorgu kabul edildi; `web_calls=[["Bursa Çınar Müzesi konum"]]`; kurum kodu web'e gitmedi. |
| 3 | **Model** | Web sonucundan sonra `{"tool": "search_archive", "args": {"query": "\"İÇ-ÖRNEK-77\" Bursa Çınar Müzesi", "top_k": 5}}` |
| 4 | **Python arşiv aracı** | `teklif_ic_ornek_77.txt` → `Teklif Kodu: İÇ-ÖRNEK-77 ... Tutar: 485.000 TL`. |
| 5 | **Model** | “Bursa Çınar Müzesi ... Osmangazi ilçesinde ... İÇ-ÖRNEK-77 ... **485.000 TL**.” |

**Durum:** `completed`, `verified=True`; `executed_tools=["web_search","search_archive"]`; `rejected_namesakes=["bursa_cinar_envanter.txt"]`; web sorgusunda kurumsal sızıntı yok.

### E) Bulgu 2 canlı izi — açılış yılı

**Kullanıcı sorusu:** `Bursa Çınar Müzesi hangi yıl açıldı?`

| Adım | Kararı veren | İz |
|---|---|---|
| 1 | **Model** | `{"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi açılış tarihi"}}` |
| 2 | **Python web aracı** | Kontrollü kamusal kaynak: “Osmangazi ilçesinde bulunan müze **1981** yılında açılmıştır.” |
| 3 | **Model** | “Bursa Çınar Müzesi ... **1981** yılında açılan bir kültür merkezi ...” |
| 4 | **Python doğrulama** | Yalnız web atfı; arşivdeki envanter tarihi (`2022`) kanıt olarak kullanılmadı. |

**Durum:** `completed`, `verified=True`. Bu canlı koşumda model arşivi hiç aramadı; arşivde envanter tarihi + “açılış tarihi bilinmiyor” senaryosunda çekimserliğin `partial` ürettiği kontrollü Case A/B testleriyle ayrıca kanıtlanmıştır.

### F) Bulgu 3 canlı izi — aynı turda iki JSON nesnesi

Bulgu C'deki koşumda model `get_current_time` ve `web_search` nesnelerini **ayrı satırlarda** döndürdü. `_extract_tool_calls` yeni `_iter_sequential_json` yoluyla ikisini de ayrıştırdı; `execution_plan.model_actions` iki `tool_call` kaydı ve bir `final_answer` içerdi; `executed_tools=["get_current_time","web_search"]` oldu. Önceki davranışta ikinci nesne sessizce düşüyordu.

## 10.5 Canlı modelde gözlenen sınırlama (dürüst bloker)

- Aynı çok hedefli soru **“ortalama SPT değeri”** ifadesiyle 3 canlı koşumun 2'sinde 4B modelin dil hassasiyeti nedeniyle başarısız oldu:
  - Bir koşumda arşivde `N = 27` varken “SPT değeri mevcut değildir” dedi; sistem bunu **`needs_clarification`** ve doğru çelişki uyarısıyla kullanıcıya gösterdi (sessizce `completed` yapmadı).
  - Bir koşumda `search_archive` aracını hiç seçmedi ve `partial/verified=False` üretti; örtülü arama/yedek model devreye girmedi.
  - **“SPT darbe sayısı”** ifadesiyle aynı soru `completed/verified=True` ve `N = 27` ile yanıtlandı. Bu, yönlendirme hatası değil, 4B modelin alan adı eşanlamlısını (SPT değeri ↔ SPT darbe sayısı) her koşumda çözememesidir.
- Bu turda gerçek dış web araması yapılmadı; kamusal web yolu **kontrollü sahte sağlayıcı** ile ölçüldü (izolasyon gereği). Gerçek `WebSearchService` + canlı Qwen zinciri önceki bölümlerde ayrı raporlanmıştır; bu teslimde yeniden ölçülmedi.
- Tüm canlı ve kontrollü koşumlar `%TEMP%` geçici kataloglarında yürütüldü; canlı `work/iz-test-eg2.db` ve `work/iz-test-eg2.qdrant` dosyalarına yazılmadı.

## 10.6 Codex için kısa inceleme mesajı

```text
011 yeniden teslim — model güdümlü sohbet hattı:

- GeneralAssistantService.stream_run artık seçili modelin orijinal soru + sohbet bağlamıyla araç/hedef/sıra kararını yürütüyor; _build_agent_prompt, _run_tool ve _extract_tool_calls bu döngüyü taşıyor. Statik niyet dallanması yok; Python yalnız araç izni/parametre/kaynak sınırı ve kanıt-iddia doğrulaması yapıyor.
- Bulgu 1: _validate_public_web_query kurum kodu/kurumsal sözcük/arşiv adı/n-gram sızıntısını web aracında reddediyor; canlı Qwen kirli mesajda web'e yalnız "Bursa Çınar Müzesi konum" gönderdi.
- Bulgu 2: verify_question_grounding alan/olay türüne göre kanıt arıyor; envanter tarihi açılış yılı sayılmıyor; çekimser yanıt verified=False. Ek olarak detect_contradicted_missing_info_claims, "kayıt yok" iddiasını aynı alandaki sayısal kanıtla çelişince needs_clarification'a bağlıyor; detect_entity_amount_mismatches sayıyı sonraki varlığa zorla bağlamıyor.
- Bulgu 3: çoklu <tool_call>, JSON dizisi ve aynı turdaki ardışık JSON nesneleri (_iter_sequential_json) yürütülüyor; canlı Qwen'de get_current_time + web_search ayrı satırlarda döndü ve ikisi de çalıştı.
- Kontrollü: tests/test_general_research_routing_011.py 19 passed; 9 paketlik izole regresyon 99 passed, 2 warnings (123.33s).
- Canlı Qwen: tests/test_live_qwen_011.py 3 passed (IZ_RUN_LIVE_QWEN=1); görev örneklerinde olmayan Konya Karapınar SPT sorusu search_archive → N=27; saat+Konya sorusu get_current_time + search_archive → 12:42 + 27; saat+Bursa müzesi sorusu get_current_time + web_search → 12:42 + Osmangazi. Tüm izlerde araç isteği, sonucu, sonraki model kararı ve nihai yanıt ayrı görünüyor.
- Bloker: 4B model "SPT değeri" ifadesini kimi koşumda "SPT darbe sayısı" ile eşleştiremiyor; sistem bunu sessizce tamamlamıyor, needs_clarification/partial üretiyor. "SPT darbe sayısı" ifadesiyle canlı test geçiyor. Gerçek dış web bu turda kontrollü sahte sağlayıcıyla ölçüldü.

Rapor: koordinasyon/011-RAPOR.md (Bölüm 10)
```

# 11. Bölüm 10 Sonrası Kabul Bulgularının Giderilmesi (26 Kasım 2026)

Bu bölüm, [koordinasyon/011-INCELEME.md](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L36-L45) (*"Güncel kabul kararı · Bölüm 10 sonrası · 26 Kasım 2026"*) içindeki üç kabul bulgusu için yapılan mimari düzeltmeleri; **kontrollü web**, **canlı Ollama (`qwen3.5:4b`)** ve **gerçek dış web (`WebSearchService`)** ölçümlerini kesin biçimde ayırarak ve tüm kanıtları `ro_guard` + `%TEMP%` koşullarında kaydederek sunar.

## 11.1 Mimari düzeltmeler (3 bulgu)

### Bulgu 1 — Dosya sözcüğü taramasının kaldırılması ve disk doğrulamasının korunması

- **Önceki sorun:** [services/general_assistant_service.py](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py) içinde `stream_run` ham metindeki `"pdf"`, `"excel"`, `"dosya"` gibi sözcüklerle `user_wants_file` tahmini yapıyor; `"PDF ne demek?"` gibi bilgi sorularında bile modele ikinci bir `[SİSTEM HATIRLATMASI]` (`nudge_python_pdf`) göndererek `run_python` ile dosya üretmesini istiyordu.
- **Uygulanan değişiklik:**
  - `user_wants_file` metin taraması tamamen kaldırıldı ([`stream_run` kurulumu](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2731-L2733)).
  - Dosya beklentisi yalnızca şu açık sinyallerden doğar: (1) UI bayrakları (`export_pdf`, `save_to_desktop`), (2) modelin yapılandırılmış JSON çıktısı ([`_normalize_structured_expect_file`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L815-L826), [`_extract_tool_calls`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L828-L1002), `run_python` için `expected_type`/`expected_outputs` [#L3462-L3469](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3462-L3469), `edit_session_draft` için `export_pdf`/`output_format`/`no_file` [#L2379-L2394](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2379-L2394) ve [#L3470-L3475](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3470-L3475)), ya da (3) diskte çıktı yokken yanıtın dosya üretildiğini iddia etmesi ([`_claims_file_created`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L1891-L1897), döngü içi/sonu denetimler [#L2907-L2925](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2907-L2925) ve [#L3658-L3676](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3658-L3676)).
  - Geçerli bilgi yanıtı veren model ilk turda tamamlanır (`nudge_python_pdf=False`); dosya istendiğinde ise `pdf_expected` ([#L3800-L3809](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3800-L3809)) ve `validate_output_file` disk doğrulaması ([#L4214-L4228](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4214-L4228)) korunur; üretim başarısızsa `verified=False`, `pdf_export=None` döner.

### Bulgu 2 — Devredilen alt servislerin karma istekleri erken kesmemesi ve kart sonrası bağlam

- **Önceki sorun:** `research_person_profiles` (ve benzeri devredilen yollar) çalıştığında alt servisin `done` olayı dış döngüyü `break`/`return` ile kesiyor, aynı dizide veya sonraki turdaki `get_current_time` gibi bağımsız araçlar hiç çalışmıyor ve ilk araç akışı tek taraflı kapanıyordu.
- **Uygulanan değişiklik:**
  - `research_person_profiles` ([#L3100-L3165](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3100-L3165)), `run_bulk_archive_research` ([#L3168-L3218](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3168-L3218)), `prepare_official_document` ([#L3221-L3266](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3221-L3266)), `ask_clarification` ([#L3269-L3368](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3269-L3368)) ve `edit_session_draft` `delegated_payload` kolu ([#L3476-L3484](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3476-L3484)) artık alt servis `done` olayında erken çıkmaz (yalnız gerçek iptalde durur).
  - Alt servis çıktıları, kaynakları, PDF/Excel dosyaları, uyarıları ve etkileşimli kartları [`_merge_delegated_result`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2760-L2886) ile biriktirilip `history`'ye aktarılır; aynı dizideki/sonraki model turlarındaki eşlikçi araçlar çalışmaya devam eder ve dış akış sonunda tek `done`/`cancelled` ([#L4417-L4425](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4417-L4425)) olayı yayımlanır (`payload["document_id"]` dahil [#L4414-L4415](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4414-L4415)).
  - `executed_tools` ([#L2748-L2750](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2748-L2750), [#L3138-L3146](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3138-L3146), [#L3432-L3441](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3432-L3441)) yalnızca gerçekten yürütülen araç/okuma adımlarını kaydeder; model sentez adımı bütçeye takılırsa devredilen çıktılar ve `independent_clock_infos` birleştirilir ([#L3749-L3766](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3749-L3766)); salt netleştirmede `abstained=True` korunur ([#L3789-L3795](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3789-L3795)); salt toplu araştırma "bulunamadı" yanıtlarında rozet çelişmemesi için `bulk_only_abstained` denetimi uygulanır ([#L3916-L3936](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3916-L3936)).
  - PFT çelişki kartı açıldığında eşlik eden saat/atıf/yürütme planı `companion_context` alanıyla PFT iş kaydına yazılır ([#L4286-L4302](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4286-L4302)) ve kart kullanıcı tarafından yanıtlandığında [`person_field_table_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/person_field_table_service.py#L8081-L8133) tarafından son yanıta, atıflara ve `execution_plan.executed_tools` listesine geri yüklenir.

### Bulgu 3 ve regresyon temizlikleri

- [`_build_agent_prompt`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L1085-L1087) içinde genel kural netleştirildi (SPT veya İzmir'e özel hiçbir dal yok): bağımsız hedefler için her gerekli aracın seçilmesi ve belgede sorulan niceliğin doğrudan değeri (`X = değer`) varken ek türetme katsayısı aranıp "bulunamadı" denmemesi hatırlatıldı.
- Doğrulama katmanında [`detect_contradicted_missing_info_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1549-L1615), model aynı alan için sayısal kanıt varken eksik/bulunamadı şüphesi yazdığında sahte `completed` rozetini engelleyip `needs_clarification` kartına bağlamaya devam eder.
- Tam paket temizlikleri kapsamında: [`official_document_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/official_document_service.py#L1557-L1559) içinde kullanımdan kalkan `import fitz` yerine `import pymupdf` kullanıldı; [`main_viewmodel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/viewmodels/main_viewmodel.py#L179-L183) içinde `cloud_readiness` çağrılabilirlik koruması eklendi; [`query_planner_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/query_planner_service.py#L200-L205) içinde tek alt sorulu `sq_steps` üzerine yazımı sınırlandı; [`test_stage5_tasks_and_pilot.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage5_tasks_and_pilot.py#L480-L496) ve [`test_browser_question_cards_e2e.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_browser_question_cards_e2e.py) sahte sağlayıcıları model-güdümlü istem formatına uyarlandı.

---

## 11.2 Kontrollü ve çevrimdışı regresyon sonuçları (`ro_guard` + `%TEMP%`, Ollama dışı)

Tüm koşumlarda canlı `work/` dizinine yazma `ro_guard/sitecustomize.py` ile engellenmiş, `TEMP`/`TMP` kullanıcı temp dizinine yönlendirilmiş, `IZ_RUN_LIVE_QWEN` kaldırılmıştır.

| Koşum | Kapsam | Sonuç | Süre |
|---|---|---|---|
| `tests/test_general_research_routing_011.py` | 011 kabul + Bulgu 1/2/3 kontrollü paketi | **23 passed, 1 warning** (`exit=0`) | `12.66s` |
| 9 paket birleşik regresyon (`py_compile` dahil) | `011`, `assistant_stream_pdf`, `pdf_layout_modes`, `pdf_date_policy`, `010`, `008`, `bulk_research`, `official_docs_cards`, `session_continuity` | **102 passed, 2 warnings** (`exit=0`, `PY_COMPILE_EXIT=0`) | `134.34s` |
| Tam paket (`--ignore=tests/test_models_dir_resolution.py`) | Tüm çevrimdışı testler | **461 passed, 3 skipped, 2 failed** (`exit=1`) | `405.82s` |
| `tests/test_phase4_qdrant.py` (tekil doğrulama) | Tam pakette yük altında zaman aşımına uğrayan `test_round2_fix2_writer_gating_pre_cutover_validation_and_recovery` dahil Phase-4 Qdrant | **18 passed, 1 warning** (`exit=0`) | `14.76s` |

- **Tam pakette kalan 2 hatanın dürüst analizi:**
  1. [`tests/test_phase4_qdrant.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_phase4_qdrant.py#L1708-L1734) içindeki eşzamanlı yazıcı (`_concurrent_writer`) testi tam paket CPU yükü altında `5.0s` kapı beklemesini aşıp `ProfileSwitchInProgressError` fırlattı; aynı dosya tek başına `ro_guard` altında **18/18 (`14.76s`)** geçti.
  2. [`tests/test_stage4_install_and_web.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage4_install_and_web.py#L110) (`test_b06_dependency_manifests_and_ast_imports`): `import fitz` → `import pymupdf` düzeltmesiyle AST/bağımlılık doğrulamalarının tamamı geçti; test yalnızca `ba98674` (`v2.0`) commit'inde silinen `README.md` dosyasını okumaya çalıştığı yerde `FileNotFoundError` ile önceden var olan hatada kaldı (`README.md` sahte oluşturma yapılmadı).
- **Yeni eklenen 4 kontrollü 011 kabul testi:**
  - [`test_011_finding1_file_keyword_does_not_alter_intent_and_preserves_disk_validation`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1417-L1504): `"PDF ne demek?"`, `"Excel formüllerinde düşeyara..."` ve `"dosya oluşturma..."` düzenlemesi **1 model turu**, `[SİSTEM HATIRLATMASI]` yok, sıfır dosya; UI `export_pdf=True` ise disk doğrulamalı PDF üretir, export hatasında `verified=False` ve `pdf_export=None`.
  - [`test_011_finding2_delegated_person_and_clock_both_orders_and_separate_turns`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1507-L1605): `[research_person_profiles, get_current_time]`, ters sıra `[get_current_time, research_person_profiles]` ve 3 turlu ayrı çağrıların tümünde iki TCKN + `14:25`, `completed/verified=True`.
  - [`test_011_finding2_partial_person_bulk_and_official_doc_with_companion_clock`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1607-L1702): Kısmi kişi + saat (`partial`, iki çıktı da korunur), `run_bulk_archive_research` + saat (Excel + `14:25`), `prepare_official_document` + saat (`needs_clarification` kartı + `14:25`) ve doğru `executed_tools`.
  - [`test_011_finding2_pft_conflict_card_resolution_preserves_companion_clock`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1705-L1775): İki farklı `sube_a`/`sube_b` kaydıyla `person_field_conflict_question` kartı açılıp `/api/official-documents/{doc_id}/questions/{qid}/answer` üzerinden çözüldükten sonra da yanıt ve `final_message` içinde `14:25` ile `get_current_time` izinin korunduğu doğrulandı.
- **Canlı katalog yazma koruması (`ro_guard` + zaman damgası):** `work\iz-test-eg2.db` (`3.501.518.848` B, `2026-11-26T12:52:51.5458129Z`), `collection_metadata.json` (`380` B, `2026-11-25T11:46:54.8250864Z`) ve `meta.json` (`603` B, `2026-11-19T11:03:50.4251970Z`) test koşumları boyunca değişmemiştir.

---

## 11.3 Canlı Ollama (`qwen3.5:4b`) ölçümleri (kontrollü web, %TEMP%, gerçek yerel model)

Tüm canlı deneyler `POST /api/assistant/stream` üzerinden, `qwen3.5:4b` (`think_enabled=False`, sıcaklık `0.15`), geçici SQLite/Qdrant ve sahte `clock_provider` (`12:42` pytest / `14:25` sonda) ile yürütüldü; web aktif turlarda dış ağa çıkmayan sahte `web_search` kullanıldı.

### A) `tests/test_live_qwen_011.py` (Önce vs Sonra)

- **Önce (`task-9135.log`):** `2 passed, 1 failed in 19.06s`
  - `test_live_qwen_multi_target_clock_and_archive` başarısız (`partial`): Model tur 1'de yalnız `get_current_time` çağırdı, `search_archive` seçmedi ve İzmir saati/Konya SPT için "kayıt bulunmamaktadır" dedi (`executed_tools=["get_current_time"]`).
- **Sonra (`task-9268.log`):** **`32 passed, 1 warning in 23.51s` — Canlı `test_live_qwen_011.py` `3/3` geçti:**
  - `test_live_qwen_novel_archive_question`: `search_archive("Konya Karapınar saha jeoteknik etüt SPT darbe sayısı")` → **N = 27**, `completed`, `verified=True`.
  - `test_live_qwen_multi_target_clock_and_archive`: `get_current_time` + `search_archive("Konya Karapınar sahaları SPT darbe sayıları")` → **12:42** + **N = 27**, `completed`, `verified=True`.
  - `test_live_qwen_clock_plus_public_museum_with_controlled_web`: `get_current_time` + `web_search("Bursa Çınar Müzesi konum")` → **12:42** + **Osmangazi** (`1981`), `completed`, `verified=True`.
- **Şeffaflık notu:** Test-dışı ufak Phase-4/Stage-3/Stage-4 uyumluluk düzenlemelerinden (`main_viewmodel.py`, `query_planner_service.py`, `official_document_service.py`) sonra canlı Ollama yeniden tetiklendiğinde ortamda yerel Ollama servisi kapalı olduğu için (`Get-Process *ollama*` boş) `ConnectError` alındı; bu son düzenlemeler 011 yönlendirme/araç döngüsünü değiştirmemiş olup kontrollü 011 paketi (`23/23`) en güncel kod üzerinde yeniden doğrulanmıştır.

### B) Tekrarlı sabit veri SPT deneyi (Bulgu 3 — model vs doğrulama ayrımı)

Aynı sabit veri (`konya_karapinar_etut.txt`: `Ortalama SPT darbe sayısı: N = 27`, `konya_karapinar_lab.txt`: `185 kPa`, `allow_web_search=False`, `clock=14:25`) üzerinde üç ifade biçimiyle toplam **8'er canlı koşum** yapıldı:

| İfade biçimi | Koşum | Önce (`probe_live_011_out`) | Sonra (`probe_live_011_after`) | Araç seçimi (Sonra) | Çıktı / rozet gerekçesi |
|---|---|---|---|---|---|
| `"ortalama SPT darbe sayısı"` | 3 | **1/3** (`5.75s` pass; `2.98s`, `4.14s` `partial` — arşiv aranmadı) | **3/3** (`4.56s`, `3.04s`, `3.42s`) | **3/3** `[get_current_time, search_archive]` | Tümünde `14:25` + `27`, `completed/verified=True` |
| `"SPT N değeri"` | 2 | **1/2** (`5.87s` pass; `2.87s` `partial` — arşiv aranmadı) | **2/2** (`3.43s`, `3.34s`) | **2/2** `[get_current_time, search_archive]` | Tümünde `14:25` + `N = 27`, `completed/verified=True` |
| `"ortalama SPT değeri"` | 3 | **1/3** (`5.37s` pass; `10.67s`, `7.74s` `needs_clarification`) | **0/3** (`4.38s`, `3.01s`, `4.20s` → tümü `needs_clarification`) | **3/3** `[get_current_time, search_archive]` | 3/3 koşumda model `N = 27`'yi aktardı fakat ek şerh yazdı; doğrulama çelişki yakaladı |
| **Toplam** | **8** | **3/8** (`2/8` arama atlandı) | **5/8** (`8/8` arama yapıldı, **0/8 sahte `completed`**) | **8/8 iki aracı da çağırdı** | Değişkenlik arşiv atlamadan, 4B modelin birim/il şerhine daraldı |

**Model vs doğrulama ayrımı (`ortalama SPT değeri` 3/3 `needs_clarification` incelemesi):**
- **Model davranışı:** Her 3 koşumda da model doğru biçimde `[get_current_time, search_archive]` çağırdı ve cevabında `N = 27` ile `14:25`'i verdi; ancak 4B model şu ek cümleleri yazdı:
  - Koşum 1 (`4.38s`): *"Doğrudan bir 'ortalama SPT değeri' (örneğin kgf/cm² cinsinden) arşivden doğrulanamadı..."*
  - Koşum 2 (`3.01s`): *"İzmir'de SPT değeri ile ilgili bir kayıt bulunmamaktadır."*
  - Koşum 3 (`4.20s`): *"...farklı bir 'ortalama SPT değeri' (örneğin kPa cinsinden) bulunmamaktadır..."*
- **Doğrulama katmanı davranışı:** [`detect_contradicted_missing_info_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1549-L1615), yanıttaki *"SPT ... doğrulanamadı / bulunmamaktadır"* ifadesi ile kanıttaki `Ortalama SPT darbe sayısı: N = 27.` satırı arasındaki çelişkiyi yakalayıp sessizce `completed` vermek yerine `Kaynak Çakışması` (`needs_clarification`, `verified=False`) kartı açtı.

### C) Canlı Bulgu 1, Bulgu 2 ve aynı oturumda 3 turlu takip + konu değişimi izleri

| Senaryo | Önce (`probe_live_011_out`) | Sonra (`probe_live_011_after`) | Gözlenen ham iz |
|---|---|---|---|
| **Bulgu 1 — `"PDF ne demek?"`** | `completed`, `2.24s`, 1 tur, `nudge=False` | `completed`, `1.89s`, 1 tur, `nudge=False`, `file_exports=[]` | Doğrudan `final_answer`: `"PDF, 'Portable Document Format' kısaltmasıdır..."` |
| **Bulgu 1 — Dosyasız resmî üslup düzenleme (`'Yarın PDF ve Excel toplantısı var.'`)** | `needs_clarification`, `8.13s`, 4 tur, `nudge=False`, `file_exports=[]` | `needs_clarification`, `4.84s`, 4 tur, `nudge=False`, `file_exports=[]` | Python PDF tetiklemesi **olmadı**; ancak 4B model kendi kararıyla `prepare_official_document(kind="official_letter")` seçtiği için belge akışı ad/soyad istedi (dürüst model sınırı). |
| **Bulgu 1 — Açık PDF (`export_pdf=True`)** | `completed`, `10.93s`, `PDF` üretildi | `completed`, `8.22s`, `PDF` üretildi | `[search_archive, read_archive_document]` → `Konya_Karapinar_sahasindaki_SPT_ve_yeralti_suyu_ozetini_yaz.pdf` (`exists=True`) |
| **Bulgu 2 — İki kişi TCKN + saat** (`"Ahmet Yılmaz ve Mehmet Demir'in T.C. kimlik numaraları nedir ve şu an saat kaç?"`) | `completed`, `4.02s`, `done=1` | `completed`, **`3.25s`**, **2 model turu**, `done=1` | Tur 1: `research_person_profiles(["Ahmet Yılmaz", "Mehmet Demir"])` + `get_current_time` → `executed_tools=["search_archive","read_archive_document","research_person_profiles","get_current_time"]` → `11111111110`, `22222222220`, `14:25`, `verified=True` |
| **Oturum Takibi — Tur 1** (`"İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?"`, web açık) | `completed`, `2.46s` | `completed`, **`2.33s`** | `[get_current_time, web_search("Bursa Çınar Müzesi konum adres")]` → `14:25` + `Osmangazi` (`1981`) |
| **Oturum Takibi — Tur 2** (`"O müze hangi yıl açıldı?"`, web açık) | `completed`, `3.66s` | `completed`, `7.68s`, 3 tur | Önce `search_archive` → bulunamayınca `web_search("Bursa Çınar Müzesi açılış tarihi")` → **`1981`**, `verified=True` |
| **Oturum Takibi — Tur 3 (Konu değişimi)** (`"Yeni konu: Konya Karapınar sahasında yeraltı suyu seviyesi kaç metredir?"`, web kapalı) | `completed`, `6.62s` — Model yanlışlıkla `run_bulk_archive_research` seçip `"seviye değeri bulunamadı"` dedi! | `completed`, **`3.92s`**, 3 tur | Tur 1 `search_archive("Konya Karapınar yeraltı su seviyesi")` → Tur 2 `read_archive_document(doc_id=1)` → **`6,5 m`**, `verified=True`, Bursa sızıntısı sıfır |

---

## 11.4 Gerçek dış web ölçümü (`WebSearchService`, Ollama ve kontrollü mock dışı)

Gerçek internet erişimi ve sağlayıcı yanıtı ayrıca [`WebSearchService.search_and_extract_with_status`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/web_search_service.py) üzerinden doğrudan sınandı (`max_results_per_query=3`, `fetch_top_pages=1`):

- **Sorgu:** `["Atatürk Kültür Merkezi nerede"]`
- **Önce / Sonra durumu:** Önce `3.89s`, `status="ok"`; sonra `9.0s`, `status="ok"`, `error=""`.
- **Sağlayıcı sonuçları (`provider_outcomes`):** İlk iki arama sağlayıcısı (DuckDuckGo HTML ve DuckDuckGo Lite) `["error", "http_202"]` döndürdü; üçüncü sağlayıcı (Türkçe Vikipedi OpenSearch/özet yolu) `["ok", ""]` ile başarılı oldu.
- **Dönen gerçek kayıtlar (`item_count=3`):**
  1. `Atatürk Kültür Merkezi (Mersin) — Vikipedi` (`https://tr.wikipedia.org/wiki/Atatürk_Kültür_Merkezi_(Mersin)`)
  2. `Atatürk Kültür Merkezi — Vikipedi` (`https://tr.wikipedia.org/wiki/Atatürk_Kültür_Merkezi`)
  3. `Atatürk Kültür Merkezi (İstanbul) — Vikipedi` (`https://tr.wikipedia.org/wiki/Atatürk_Kültür_Merkezi_(İstanbul)` — *"Taksim Meydanı'nda bulunan..."*)

## 11.5 Kalan model sınırları

1. **`qwen3.5:4b` üslup/birim hassasiyeti:** `"ortalama SPT değeri"` ifadesinde arşivden `N = 27` okunup yazılmasına rağmen 4B model `kgf/cm²`/`kPa`/`İzmir SPT` eksikliği şerhi düşebilmektedir; doğrulama bunu sessizce `completed` yapmak yerine `needs_clarification` ile görünür tutar.
2. **`qwen3.5:4b` resmî yazı aracı refleksi:** `"Şu cümleyi resmî üslupla düzenle, dosya oluşturma: 'Yarın PDF ve Excel toplantısı var.'"` isteğinde Python dosya zorlaması artık tetiklenmemektedir; ancak 4B model kendi kararıyla `prepare_official_document` aracını seçip görevlendirilen kişi adı sorabilmektedir.
3. **Eşzamanlı Qdrant geçiş yük testi:** [`test_round2_fix2_writer_gating_pre_cutover_validation_and_recovery`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_phase4_qdrant.py#L1708-L1734) yoğun tam paket CPU yükünde `5.0s` kapı süresini aşabildi (tekil `18/18` geçer). `test_stage4_install_and_web.py::test_b06_dependency_manifests_and_ast_imports` ise `v2.0` (`ba98674`) silimi nedeniyle eksik `README.md` (`FileNotFoundError`) beklemektedir.

## 11.6 Codex için kısa inceleme mesajı

```text
011 Bölüm 10 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Bulgu 1: stream_run içindeki user_wants_file sözcük taraması kaldırıldı (services/general_assistant_service.py). Dosya hedefi yalnız UI bayrakları (export_pdf/save_to_desktop), yapılandırılmış JSON alanları (expect_file/output_format, run_python/edit_session_draft argümanları) veya _claims_file_created yanılgı korumasıyla belirlenir; validate_output_file disk doğrulaması korundu.
- Bulgu 2: research_person_profiles, run_bulk_archive_research, prepare_official_document, ask_clarification ve edit_session_draft delegated_payload artık alt servis done olayında erken break/return yapmıyor; çıktılar _merge_delegated_result ile toplanıp aynı dizideki/sonraki turdaki companion araçlar çalıştırılıyor ve dış akışta tek done/cancelled yayımlanıyor. PFT çelişki kartı açıldığında companion_context (saat/atıf/executed_tools) kart yanıtı sonrasına (services/person_field_table_service.py) taşınıyor.
- Bulgu 3 & Doğrulama: SPT/İzmir özel kuralı yok; _build_agent_prompt genel doğrudan-değer hatırlatması + answer_validation.detect_contradicted_missing_info_claims ile model şerhi vs doğrulama ayrıldı.
- Kontrollü & regresyon: tests/test_general_research_routing_011.py 23 passed (12.66s, 4 yeni Bulgu 1/2/3 testi dahil); 9 paket 102 passed (134.34s); tam paket 461 passed, 3 skipped, 2 failed (405.82s) — test_phase4_qdrant tek başına 18 passed (14.76s), kalan tek hata ba98674'te silinen README.md kaynaklı test_stage4_install_and_web.py:110. work/iz-test-eg2.* zaman damgaları değişmedi.
- Canlı qwen3.5:4b (kontrollü web, %TEMP%): test_live_qwen_011.py 2/3 (19.06s) -> 3/3 (32 passed, 23.51s); sabit veri 8 SPT koşumu 3/8 -> 5/8 (8/8 arama yaptı, 0/8 sahte completed; spt_darbe_sayisi 3/3, spt_n_degeri 2/2, ortalama_spt_degeri 0/3 needs_clarification — model N=27 sonrası birim/İzmir şerhi düştü); canlı Bulgu 2 (2 kişi+saat 3.25s, done=1) ve 3 turlu takip+konu değişimi doğrulandı (Tur 3 konu değişimi 6,5 m, 3.92s). (Not: Son non-011 temizliklerden sonra Ollama servisi kapalı olduğundan ConnectError alındı; son canlı veriler önceki çalışır Ollama oturumundandır.)
- Gerçek dış web (WebSearchService): "Atatürk Kültür Merkezi nerede" -> 9.0s, status=ok, DDG http_202 sonrası TR Vikipedi ile 3 gerçek kayıt.

Rapor: koordinasyon/011-RAPOR.md (Bölüm 11)
```

---

# 12. Bölüm 11 Sonrası Kabul Bulgusunun Giderilmesi (26 Kasım 2026)

Bu bölüm, [koordinasyon/011-INCELEME.md](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L46-L54) (*"Güncel kabul kararı · Bölüm 11 sonrası · 26 Kasım 2026"*) içindeki kişi–alan–değer aidiyet hatasının yeniden üretimini, uygulanan doğrulama ve akış önizleme/DB korumasını, `"Sohbeti seçili model yönetir"` kuralına bağlı eşli E2E testleri, tekil regresyon tekrarlarını ve canlı Qwen / gerçek web durumunu tüm açıklığıyla raporlar. Tüm deneyler ve testler `ro_guard/sitecustomize.py` + `%TEMP%` üzerinde yürütüldü; canlı `work/` dizinine yazılmadı.

---

## 12.1 Hata yeniden üretimi (Düzeltme Öncesi vs Sonrası — gerçek `POST /api/assistant/stream`)

**Ortak deney kurulumu:** Geçici SQLite/Qdrant katalogu, 2 sentetik PDF (`ahmet_ozluk.pdf` → `Ahmet Yılmaz`, `T.C. Kimlik No: 11111111110`, `Görev: Jeoloji Mühendisi`; `mehmet_ozluk.pdf` → `Mehmet Demir`, `T.C. Kimlik No: 22222222220`, `Görev: Şantiye Şefi`), sahte saat (`14:25`, `26.11.2026`, `Europe/Istanbul`), kontrollü sağlayıcı ([`repro_b11_after.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/repro_b11_after.py)) ve `POST /api/assistant/stream` + `GET /api/chats/{session_id}`. Model ilk turda `research_person_profiles` aracını çağırdı; ikinci turda ise yalnız son model cümlesi değiştirildi.

### Senaryo A — Doğru sahiplik (Pozitif kontrol)

- **Modelin son cümlesi:** `"Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110, Mehmet Demir'in T.C. Kimlik Numarası 22222222220'dir."`
- **Önce & Sonra:** Her ikisinde de HTTP `done` `status="completed"`, `coverage.verified=True`, `coverage.semantic_verified=True`, `warnings=[]`, `interactive_cards=[]`; `token_preview == done["answer_text"] == saved_content` ve `GET /api/chats/{sid}` `status="completed"`, `coverage.verified=True`.

### Senaryo B — Yalnız nihai cümlede TCKN sahiplerinin yer değiştirmesi

- **Modelin son cümlesi:** `"Ahmet Yılmaz'ın T.C. Kimlik Numarası 22222222220, Mehmet Demir'in T.C. Kimlik Numarası 11111111110'dir."`

| Gözlem Alanı | Düzeltme Öncesi (Hatalı Durum) | Düzeltme Sonrası (Güncel Kod) |
|---|---|---|
| **HTTP `done.status` / rozet** | `completed` (*Doğrulandı*) | **`needs_clarification`** (*Netleştirme / Kaynak Çakışması*) |
| **`coverage.verified` / `semantic_verified`** | `True` / `True` | **`False` / `False`** |
| **`warnings`** | `[]` | 4 uyuşmazlık uyarısı (`Kişi-kimlik uyuşmazlığı` + `Varlık-tutar uyuşmazlığı` — `'Ahmet Yılmaz'↔'22222222220'` & `'Mehmet Demir'↔'11111111110'`) |
| **`interactive_cards`** | `[]` | `["validation_conflict_question"]` |
| **Akış önizlemesi (`token` toplamı)** | `"Ahmet Yılmaz'ın T.C. Kimlik Numarası 22222222220, Mehmet Demir'in T.C. Kimlik Numarası 11111111110'dir."` (**yanlış TCKN sızdı**) | `### Doğrulama Reddi — Kişi–Alan Eşleşmesi Uyuşmazlığı` + uyuşmazlık maddeleri + `### Kaynaklarla Doğrulanan Kişi Kayıtları` (`11111111110`→Ahmet, `22222222220`→Mehmet) (**yanlış eşleşme sıfır**) |
| **`done.answer_text` & DB (`GET /api/chats/{sid}`)** | `status="completed"`, `verified=True`, yanlış eşleşme DB'ye yazıldı | `status="needs_clarification"`, `coverage.verified=False`, `token_preview == done["answer_text"] == saved_content` |

### Senaryo C — Eksik kişi (`Veli Kaya`) + iki bulunan kişi + saat (`get_current_time` → `14:25`) aynı turda TCKN değişimi

- **Model araçları:** `research_person_profiles(["Ahmet Yılmaz", "Mehmet Demir", "Veli Kaya"])` + `get_current_time("Europe/Istanbul")`.
- **Modelin son cümlesi:** `"Ahmet Yılmaz'ın T.C. Kimlik Numarası 22222222220, Mehmet Demir'in T.C. Kimlik Numarası 11111111110'dir; Veli Kaya için arşivde kayıt bulunamadı. Güncel saat 14:25 (Europe/Istanbul)."`

| Gözlem Alanı | Düzeltme Öncesi | Düzeltme Sonrası |
|---|---|---|
| **HTTP `done.status` / rozet** | `partial` (`verified=False`, `semantic_verified=False`) | **`needs_clarification`** (`verified=False`, `semantic_verified=False`) |
| **`warnings`** | Yalnızca `["'Veli Kaya'nın' için yeterli doğrulanabilir kayıt bulunamadı."]` (**sıfır aidiyet uyarısı**) | Eksik `Veli Kaya` uyarısı **+** 4 kişi-kimlik/varlık uyuşmazlığı uyarısı |
| **`interactive_cards`** | `[]` | `["validation_conflict_question"]` |
| **Akış önizlemesi & DB metni** | Yanlış TCKN eşleşmesi (`22222222220`→Ahmet, `11111111110`→Mehmet) yayınlandı ve kaydedildi | Yanlış eşleşme **engellendi** (`token_preview == done["answer_text"] == saved_content`); `Doğrulama Reddi` + doğrulanmış 3 satırlı kişi kaydı (`Veli Kaya: bulunamadı`) + **`Güncel saat: 14:25 (26.11.2026, Europe/Istanbul)`** korundu |

---

## 12.2 Kök neden ve mimari düzeltmeler (kullanıcı kelimesine özel rota yok)

1. **Devredilen alt servis çıktılarında doğrulama kör noktasının kaldırılması ([`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2788-L2863), [#L3967-L4130](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3967-L4130), [#L4259-L4261](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4259-L4261)):**
   - `_merge_delegated_result` artık `research_person_profiles` satırlarını `delegated_person_records` olarak biriktirir; her kişinin doğrulanmış `claims`/`candidates` kesitlerini `evidence_entries`'ye kişi adı (`person_name`, `entity`) ile yazar ve özet metni `is_delegated_summary=True` ile etiketler.
   - Önceki `elif delegated_results and not standalone_lookup_or_clock_ran:` dalı (eski satır 3916) artık modelin yazdığı metni doğrudan kabul etmez; [`_collect_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3967-L3984) ile her kişi–alan–değer bağını doğrular. Aynı kontrol `else:` dalında da (örn. `get_current_time` ile birlikte çalıştığında, hatta bir kişi eksik olduğunda `whole_abstained=True` olsa bile) çalışır (`L4124-L4130`, `L4259-L4260`).
   - Uyuşmazlık saptandığında [`_apply_delegated_person_attribution_rejection`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3986-L4058) yanlış metni yayınlamaz; yerine `Doğrulama Reddi — Kişi–Alan Eşleşmesi Uyuşmazlığı`, uyuşmazlık listesi, `Kaynaklarla Doğrulanan Kişi Kayıtları`, varsa eşlik eden saat bilgisi (`14:25`) ve `validation_conflict_question` kartı (`status="needs_clarification"`, `verified=False`, `semantic_verified=False`) üretir.
2. **Satır bazlı kişi–alan–değer bağlayıcısı ([`detect_person_row_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1101-L1471)):**
   - Kısaltma duyarlı cümle bölücü (`_SAFE_ABBREV_SENT_SPLIT_RE`, `L1083-L1086` ve `L437-L441`) sayesinde `"T.C."` cümle bölmez; `verify_question_grounding` noktalı virgülden (`;`) de ayırır (`L3396`).
   - Düzyazı (`aittir`, virgül, `ve`/`ise`), Markdown tablo, başlık-altı paragraf ve madde listelerinde hem `T.C. Kimlik No` / sayısal alanları hem de `Görev` gibi metinsel alan değerlerini Türkçe çekim ekleriyle (`Teknisyenidir`, `Mühendisidir`) birlikte ilgili kişinin doğrulanmış kaynak satırına bağlar.
   - `_delegated_summary` etiketli özetler (`L302`, `L1238`, `L1822`) sahiplik çıkarımında kaynak gürültüsü oluşturmaması için atlanır; tüm doğrulama gerçek kişi satırlarına (`claims`/`candidates`) dayanır.
3. **Akış önizlemesinde (`token` olayı) ve kesintiye uğrayan kısmi görevlerde koruma ([`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3011-L3093), [#L4280-L4282](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4280-L4282)):**
   - `defer_step_tokens = bool(nudge_now or delegated_results or evidence_entries)` ile araştırma/kanıt bulunan turlarda model token'ları doğrulama tamamlanana dek bekletilir (`L3011`, `L3089`, `L3687-L3695`), doğrulama sonrası yalnızca temizlenmiş `final_answer_text` tek seferde `token` olarak yayınlanır (`L4280-L4282`). Böylece yanlış eşleşme akış önizlemesine asla düşmez.
   - **Yakalanan regresyon ve düzeltmesi:** Tam paket tekrarında `test_multi_person_profile_010.py::test_05_concurrent_double_resume_guard_and_doc_checkpoint_recovery` ve `test_person_list_field_table_008.py::test_03_interruption_preserves_completed_rows_and_resume_finishes_remaining` testleri, haricî `cancel_event` kesintisi sonrası `L4280`'de yayılan `token` olayının `QueryViewModel.stream_assistant` (`L704`) tarafından `cancelled` akış kesintisine çevrilmesi nedeniyle `done` (`partial`) beklerken başarısız oldu. `L4280` koşuluna `and not _is_cancelled()` eklenerek hem akış önizleme güvenliği hem kısmi kesinti `done(status="partial")` akışı tamamen düzeltildi.

---

## 12.3 Yeni eklenen eşli E2E kabul testleri (`tests/test_general_research_routing_011.py`)

Normal `POST /api/assistant/stream` + `GET /api/chats/{session_id}` üzerinden 3 yeni eşli pozitif/negatif test eklendi (hiçbirinde kullanıcı kelimesine özel yönlendirme yok):

1. [`test_011_person_field_attribution_reordered_ok_and_swapped_tckn_blocked_across_stream_and_db`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1778-L1873): İki sentetik özlük PDF'i (`Ahmet Yılmaz → 11111111110`, `Mehmet Demir → 22222222220`) ile (a) orijinal sıra `completed/verified=True`, (b) kişi sırası ters çevrilip aidiyet korunduğunda (`Mehmet...22222222220, Ahmet...11111111110`) `completed/verified=True`, (c) yalnız son cümlede numaralar yer değiştirildiğinde `needs_clarification`, `verified=False`, `semantic_verified=False`, yanlış cümle `token_preview`/`done`/`saved_content` dışında.
2. [`test_011_person_field_attribution_non_tckn_role_reordered_ok_and_swapped_blocked`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1875-L1948): Kimlik dışındaki `Görev` alanında (`Jeoloji Mühendisi` / `Saha Teknisyeni`) ters sırada doğru sahiplikte `completed/verified=True`, görevler yer değiştirince `verified=False` + `semantic_verified=False` + akış önizleme/DB koruması.
3. [`test_011_person_attribution_missing_person_and_companion_clock_same_turn`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L1950-L2046): Eksik kişi (`Veli Kaya`) + 2 bulunan kişi + eşlik eden `get_current_time` (`14:25`) aynı turdayken doğru sıra değişiminde `partial/semantic_verified=True` ve `14:25` korunur; Ahmet/Mehmet TCKN'leri değiştiğinde `needs_clarification/verified=False/semantic_verified=False` olur, uyuşmazlık + `Veli Kaya` uyarısı + `14:25` saat bilgisi akış önizlemesi, `done` ve DB metninde birlikte korunur.

---

## 12.4 Tekil regresyon paket sonuçları (son kod değişikliği sonrası, `ro_guard` + `%TEMP%`)

Ortak ortam: `PYTHONPATH="...\scratch\ro_guard;C:\Users\halit\IdeaProjects\istanbulzemin-asistan"`, `TEMP/TMP=%LOCALAPPDATA%\Temp`, `NO_PROXY=127.0.0.1,localhost`.

| Paket | Durum | Sonuç | Süre | Not |
|---|---|---|---|---|
| `py_compile` (`answer_validation.py`, `general_assistant_service.py`, `test_general_research_routing_011.py`) | Geçti | `EXIT=0` | — | Son düzenleme sonrası |
| [`tests/test_general_research_routing_011.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py) | Geçti | **26 passed, 1 warning** (`EXIT=0`) | `16.98s` | 23 mevcut + 3 yeni Bölüm 12 testi |
| [`tests/test_multi_person_profile_010.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_multi_person_profile_010.py) | Geçti | **15 passed, 1 warning** (`EXIT=0`) | `50.99s` | Başta yakalanan `test_05` kesinti hatası `L4280` düzeltmesiyle geçti |
| [`tests/test_person_list_field_table_008.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_person_list_field_table_008.py) | Geçti | **13 passed, 1 warning** (`EXIT=0`) | `38.97s` | Başta yakalanan `test_03` kesinti hatası `L4280` düzeltmesiyle geçti |
| [`tests/test_official_documents_and_cards.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_official_documents_and_cards.py) | Geçti | **8 passed, 1 warning** (`EXIT=0`) | `9.24s` | Son kod üzeri tekil |
| [`tests/test_bulk_research_and_verified_excel.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_bulk_research_and_verified_excel.py) | Geçti | **6 passed, 1 warning** (`EXIT=0`) | `3.98s` | Son kod üzeri tekil |
| [`tests/test_stage1_response_contract.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage1_response_contract.py) | Geçti | **7 passed, 1 warning** (`EXIT=0`) | `8.46s` | Son kod üzeri tekil |
| [`tests/test_assistant_stream_pdf.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_assistant_stream_pdf.py) | Geçti | **18 passed, 1 warning** (`EXIT=0`) | `6.70s` | Son kod üzeri tekil |
| [`tests/test_pdf_layout_modes.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_pdf_layout_modes.py) | Geçti | **9 passed, 1 warning** (`EXIT=0`) | `12.36s` | Son kod üzeri tekil |
| [`tests/test_pdf_date_policy.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_pdf_date_policy.py) | Geçti | **5 passed, 1 warning** (`EXIT=0`) | `5.29s` | Son kod üzeri tekil |
| [`tests/test_session_continuity.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_session_continuity.py) | Geçti | **5 passed, 2 warnings** (`EXIT=0`) | `7.58s` | Son kod üzeri tekil |
| [`tests/test_stream_hang_and_followup.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stream_hang_and_followup.py) | Geçti | **6 passed, 1 warning** (`EXIT=0`) | `3.56s` | Son kod üzeri tekil |
| [`tests/test_stage5_tasks_and_pilot.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage5_tasks_and_pilot.py) | Geçti | **4 passed, 1 warning** (`EXIT=0`) | `10.43s` | Son kod üzeri tekil |
| [`tests/test_stage3_scope_and_context.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage3_scope_and_context.py) | Geçti | **8 passed, 1 warning** (`EXIT=0`) | `2.96s` | Son kod üzeri tekil |
| [`tests/test_stage6_corporate_outputs.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage6_corporate_outputs.py) | Geçti | **5 passed, 1 warning** (`EXIT=0`) | `3.34s` | Son kod üzeri tekil |
| [`tests/test_browser_question_cards_e2e.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_browser_question_cards_e2e.py) | Geçti | **1 passed** (`EXIT=0`) | `6.99s` | Son kod üzeri tekil (Playwright tarayıcı E2E) |
| `tests/test_audit_regressions.py` + `tests/test_review_regressions.py` | Geçti | **31 passed, 1 warning** (`EXIT=0`) | `5.01s` | Son kod üzeri |
| [`tests/test_faz9_dashboard.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_faz9_dashboard.py) | Geçti | **12 passed, 1 warning** | `4.82s` | `task-9911` tekil koşumu (`L4280` akış değişikliği bu paketi etkilemez) |
| [`tests/test_phase4_qdrant.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_phase4_qdrant.py) | Geçti | **18 passed, 1 warning** | `15.28s` | Bölüm 11 tam paketinde CPU yükü altında kalan dosya tekil koşumda **18/18** geçti |
| [`tests/test_stage4_install_and_web.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage4_install_and_web.py) | Kısmi fail | **6 passed, 1 failed** | `2.15s` | Yalnız [`test_b06_dependency_manifests_and_ast_imports`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_stage4_install_and_web.py#L110) `v2.0` (`ba98674`) silimi nedeniyle eksik `README.md` (`FileNotFoundError`) bekliyor; önceki tüm AST/bağımlılık denetimleri geçer |
| [`tests/test_models_dir_resolution.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_models_dir_resolution.py) | Collection error (`ro_guard`) | **1 error during collection** | `1.43s` | Dosya üst düzeyinde `import main` ([satır 9](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_models_dir_resolution.py#L9)) `build_app()` çağırıp `work/iz-test-eg2.db`'ye bağlanmaya çalıştığı için `ro_guard` tarafından `PermissionError` ile durdurulur |

- **Canlı katalog zaman damgaları (son kontrol):** `work\iz-test-eg2.db` (`3.501.518.848` B, `2026-11-26T12:52:51Z`) ve `work\iz-test-eg2.qdrant\collection_metadata.json` (`380` B, `2026-11-25T11:46:54Z`) değişmemiştir.

---

## 12.5 Canlı Ollama (`qwen3.5:4b`) ve gerçek dış web açıklaması

1. **Önceki `"32 passed"` komutunun ve 3 canlı testin net ayrımı (`task-9268.log`):**
   - Bölüm 11'de raporlanan `32 passed` sayısı yalnız `test_live_qwen_011.py`'den değil, `IZ_RUN_LIVE_QWEN=1` açıkken çalıştırılan şu **üç dosyanın birleşik komutundan** gelmiştir:
     ```powershell
     .venv\Scripts\python.exe -m pytest tests/test_general_research_routing_011.py tests/test_bulk_research_and_verified_excel.py tests/test_live_qwen_011.py -q -p no:cacheprovider -s
     ```
     - `tests/test_general_research_routing_011.py` (o aşamada **23** kontrollü test) + `tests/test_bulk_research_and_verified_excel.py` (**6** kontrollü test) + `tests/test_live_qwen_011.py` (**3** canlı `qwen3.5:4b` testi) = **32 passed, 1 warning in 23.51s**.
   - [`tests/test_live_qwen_011.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_live_qwen_011.py) içindeki **3 canlı test adı ve o koşumdaki tekil izleri:**
     1. `test_live_qwen_novel_archive_question`: `search_archive("Konya Karapınar saha jeoteknik etüt SPT darbe sayısı")` → **N = 27**, `completed`, `verified=True`.
     2. `test_live_qwen_multi_target_clock_and_archive`: `get_current_time` + `search_archive("Konya Karapınar sahaları SPT darbe sayıları")` → **12:42** + **N = 27**, `completed`, `verified=True`.
     3. `test_live_qwen_clock_plus_public_museum_with_controlled_web` (*kontrollü web ile*): `get_current_time` + `web_search("Bursa Çınar Müzesi konum")` → **12:42** + **Osmangazi** (`1981`), `completed`, `verified=True`.
2. **Son kod üzerindeki canlı erişim denemesi (dürüst bloker):**
   - `http://127.0.0.1:11434/api/tags` ucu bu oturumdaki son kod üzerinde de yeniden kontrol edildiğinde **`ConnectionRefusedError: [WinError 10061]`** hatası verdi (yerel Ollama servisi çalışmıyor).
   - Bu nedenle `tests/test_live_qwen_011.py` paketi ve **gerçek `qwen3.5:4b` + gerçek `WebSearchService` ile normal `POST /api/assistant/stream` üzerinden kamusal sorgu** son kodda çalıştırılamadı; bu husus açık engel olarak beyan edilir ve uydurma uçtan uca sonuç eklenmez.
3. **Yalnız araç düzeyi gerçek web ölçümü (uçtan uca kanıt yerine konmaz):**
   - `WebSearchService().search_and_extract_with_status(["Atatürk Kültür Merkezi nerede"], max_results_per_query=3, fetch_top_pages=1)` son kod üzerinde tek başına çağrıldığında **`6.78s`**, `status="ok"`, `error=""` ile 3 gerçek TR Vikipedi kaydı döndürdü (`Atatürk Kültür Merkezi (Mersin)`, `Atatürk Kültür Merkezi`, `Atatürk Kültür Merkezi (İstanbul)`). İncelemede de belirtildiği üzere bu sonuç yalnızca web aracının erişilebilirliğini gösterir; Ollama kapalı olduğu için gerçek Qwen + gerçek web uçtan uca doğrulaması değildir.

---

## 12.6 Codex için kısa inceleme mesajı

```text
011 Bölüm 11 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Kök neden & düzeltme: services/general_assistant_service.py içinde devredilen kişi araştırmasında eski satır 3916 kör noktası (delegated_results and not standalone_lookup_or_clock_ran) kaldırıldı. _merge_delegated_result artık satır düzeyindeki kişi/claim kanıtlarını ve delegated_person_records listesini aktarıyor; _collect_attribution_errors + detect_person_row_attribution_errors (services/answer_validation.py) hem TCKN hem Görev gibi alanlarda nihai metindeki her kişi–alan–değer bağını doğrulanmış kaynak satırına denetliyor.
- Akış önizlemesi & DB koruması: defer_step_tokens kanıtlı/devredilen turlarda doğrulama öncesi ham token yayımını tutar; uyuşmazlıkta _apply_delegated_person_attribution_rejection yanlış eşleşmeyi engeller, validation_conflict_question kartı (needs_clarification, verified=False, semantic_verified=False) ve doğrulanmış kaynak satırları ile varsa saat bilgisini token/done/GET /api/chats/{sid} üzerinde tutarlı yayınlar. Yakalanan kesintili kısmi görev regresyonu (010 test_05 & 008 test_03) L4280'de `not _is_cancelled()` korumasıyla giderildi.
- Eşli E2E testler (tests/test_general_research_routing_011.py): Sıra değişikliğiyle TCKN ve Görev alanında geçer, sahip değişiminde token/done/DB'de engellenir; eksik kişi (Veli Kaya) + iki kişi + get_current_time (14:25) aynı turda da korumayı ve saati korur (kullanıcı kelimesine özel rota yok).
- Tekil regresyon (son kod, ro_guard + %TEMP%): 011=26 passed (16.98s); 010=15 passed (50.99s); 008=13 passed (38.97s); official_docs=8; bulk=6; stage1=7; stream_pdf=18; pdf_layout=9; pdf_date=5; session_cont=5; stream_hang=6; stage5=4; stage3=8; stage6=5; browser_e2e=1; audit+review=31. Ayrıca faz9=12, phase4_qdrant=18 passed; stage4_install_and_web=6 passed, 1 failed (eksik README.md); test_models_dir_resolution=ro_guard collection error (import main -> work/iz-test-eg2.db).
- Canlı Qwen & Web ayrımı: Önceki 32 passed komutu 23 (011) + 6 (bulk) + 3 (test_live_qwen_011.py) birleşimiydi. Güncel kodda http://127.0.0.1:11434 bağlantıyı reddettiği (WinError 10061) için test_live_qwen_011.py ve gerçek Qwen + gerçek web E2E sorgusu çalıştırılamadı (yalnız WebSearchService tek başına 6.78s, status=ok, 3 Vikipedi kaydı verdi).

Rapor: koordinasyon/011-RAPOR.md (Bölüm 12)
```

---

# 13. Bölüm 12 Sonrası Kabul Bulgularının Giderilmesi (27 Kasım 2026)

Bu bölüm, [`koordinasyon/011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L55-L72) (*"Güncel kabul kararı · Bölüm 12 sonrası · 26 Kasım 2026"*) içindeki **sütun başlığı kişi adı olan tablolarda aidiyet** ve **istek kapsamı (atlanan kişi / boş hücre / gerçekten eksik kayıt ayrımı)** bulgularının yeniden üretimini, `"Sohbeti seçili model yönetir"` kararına bağlı kod düzeltmelerini, normal `POST /api/assistant/stream` + `GET /api/chats/{session_id}` üzerinden yürütülen önce/sonra deneylerini, yeni eşli E2E testleri, tekil/toplu regresyon sonuçlarını ve taşınabilir Ollama (`127.0.0.1:11436`, `qwen3.5:4b`) + gerçek `WebSearchService` canlı uçtan uca ölçümlerini raporlar. Tüm deneyler ve testler `ro_guard/sitecustomize.py` + `%TEMP%` üzerinde yürütüldü; canlı `work/` dizinine yazılmadı.

---

## 13.1 Yeniden üretim ve Düzeltme Öncesi vs Sonrası (gerçek `POST /api/assistant/stream` + `GET /api/chats/{sid}`)

**Ortak deney kurulumu:** Geçici SQLite/Qdrant katalogu, 2 sentetik PDF (`ahmet_ozluk.pdf` → `Ahmet Yılmaz`, `T.C. Kimlik No: 11111111110`, `Görev: Jeoloji Mühendisi`; `mehmet_ozluk.pdf` → `Mehmet Demir`, `T.C. Kimlik No: 22222222220`, `Görev: Saha Teknisyeni`), kontrollü sağlayıcı ([`repro_b13.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/repro_b13.py)) ve normal `POST /api/assistant/stream` + `GET /api/chats/{session_id}`. Her senaryoda yalnızca modelin son yanıtı değiştirildi; akış önizlemesi (`token` toplamı), `done` olayı ve veritabanına kaydedilen asistan mesajı (`GET /api/chats/{sid}`) birlikte doğrulandı.

| Senaryo | Düzeltme Öncesi (Hatalı Durum) | Düzeltme Sonrası (Güncel Kod) |
|---|---|---|
| **`1_col_table_correct`** (`\| Alan \| Ahmet Yılmaz \| Mehmet Demir \|` / doğru değerler) | `completed`, `verified=True`, `semantic_verified=True` | `completed`, `verified=True`, `semantic_verified=True`, `warnings=[]`, `person_cov.complete=True`, `token == done == db` |
| **`1b_col_table_reordered`** (`\| Alan \| Mehmet Demir \| Ahmet Yılmaz \|` / doğru değerler) | *(Eski doğrulayıcı sütunu tanımıyordu)* | **`completed`**, `verified=True`, `semantic_verified=True`, `warnings=[]`, `person_cov.complete=True`, `token == done == db` |
| **`2_col_table_swapped`** (`\| T.C. Kimlik No \| 22222222220 \| 11111111110 \|`) | **`completed`, `verified=True`**, yanlış tablo `token`/`done`/`db` üçlüsüne sızdı (`tok_has_raw=True`, `done_has_raw=True`, `db_has_raw=True`) | **`needs_clarification`**, `verified=False`, `semantic_verified=False`, 2 kimlik uyuşmazlığı + 2 kapsam hatası; `tok_has_raw=False`, `done_has_raw=False`, `db_has_raw=False`, `db_status="needs_clarification"`, `db_verified=False` |
| **`3_col_table_empty_shift`** (`\| T.C. Kimlik No \| \| 11111111110 \|`) | **`completed`, `verified=True`**, boş hücre nedeniyle kayan yanlış tablo `token`/`done`/`db` üçlüsüne sızdı | **`needs_clarification`**, `verified=False`, `semantic_verified=False`, `empty_cell_persons=["Ahmet Yılmaz"]` + `missing_found_persons=["Mehmet Demir"]` + `Mehmet Demir↔11111111110` uyuşmazlık uyarısı; `tok/done/db_has_raw=False` |
| **`3b_col_table_empty_cell_only`** (`\| T.C. Kimlik No \| 11111111110 \| \|`) | `completed` / boş hücre denetlenmiyordu | **`partial`**, `verified=False`, `semantic_verified=False`, `empty_cell_persons=["Mehmet Demir"]`; `tok/done/db_has_raw=False` (yerine doğrulanmış özet sunuldu) |
| **`4_omitted_second_person`** (iki kayıt da var, yalnız Ahmet verildi) | **`completed`, `verified=True`**, eksik metin `token`/`done`/`db` üçlüsüne sızdı | **`partial`**, `verified=False`, `semantic_verified=False`, `missing_found_persons=["Mehmet Demir"]`; `tok/done/db_has_raw=False` (doğrulanmış `22222222220` özeti eklendi) |
| **`5_genuinely_missing_person`** (Ahmet var, `Veli Kaya` kaydı gerçekten yok, model bunu açıkça yazdı) | `partial`, `verified=False` | **`partial`**, `verified=False`, `genuinely_missing_persons=["Veli Kaya"]`, `missing_found_persons=[]`, `omitted_missing_persons=[]`, `errors=[]`, `person_cov.complete=True`, `tok == done == db` |

---

## 13.2 Kök neden ve mimari düzeltmeler (kullanıcı kelimesine özel yönlendirme yok)

1. **Sütun başlıklı tablo sahipliği ve konum koruyan hücre ayrıştırma ([`detect_person_row_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1101-L1516)):**
   - Önceki Markdown tablo ayrıştırıcısı boş hücreleri düşürdüğü için (`[c for c in line.split("|") if c]`) hem sütun konumları kayıyor hem de birden fazla kişi içeren başlık satırındaki sütun sahipliği sonraki veri satırlarına aktarılmıyordu.
   - Yeni `_split_md_table_cells` ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1415-L1421)) boş hücreler dahil tüm hücreleri gerçek indeksleriyle korur.
   - `table_col_pks: dict[int, str]` ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1424-L1479)) başlık satırındaki her tekil kişi sütununu sütun indeksine bağlar (`| Alan | Ahmet | Mehmet |` ve alan sütunu olmayan `| Mehmet | Ahmet |` tabloları dahil), tablo içindeki her satır hücresini kendi sütun indeksindeki `target_pk`'ya karşı `_check_segment(target_pk, cell_val)` ile doğrular. Tablo dışına çıkıldığında veya boş satır/başlık geldiğinde durum sıfırlanır.
   - Ayrıca `claims` verisinin `(rec.get("read_scope") or {}).get("claims")` üzerinden okunması ([`services/answer_validation.py#L1213`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1213)) ve `person_name` eksik ham arşiv kesitlerinde tekil `Ad Soyad:` çıkarımı ([`services/answer_validation.py#L1248-L1260`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1248-L1260)) eklendi.

2. **İstek kapsamı denetimi ve gerçekten kaydı olmayan kişi ayrımı ([`detect_person_request_coverage_issues`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1596-L1928)):**
   - Mevcut iddialarda hata aramanın ötesinde, modelin `research_person_profiles` araç argümanındaki (`persons`, `requested_field`) hedefler, alt kayıtlar (`delegated_person_records`) ve sorudaki açık kişi hedefleri (`_extract_person_names_from_question`, [`#L1536-L1593`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1536-L1593)) nihai yanıttaki gerçek kapsamla karşılaştırılır:
     - **`missing_found_persons`:** Kaynakta doğrulanan bir kişinin (veya istenen TCKN / görev alanının) yanıtta tamamen atlanması → kapsam hatası (`errors`).
     - **`empty_cell_persons`:** Sütun veya satır tablosunda boş ya da yer tutucu (`-`, `—`, `N/A`, `bos`, vb.) hücre bırakılması → kapsam hatası (`errors`).
     - **`unsearched_question_persons`:** Soruda/istekte yer alan bir kişinin araç araştırmasında tamamen atlanması → kapsam hatası (`errors`).
     - **`genuinely_missing_persons` / `omitted_missing_persons`:** Kayıtlarda `bulunamadı` / `okunamadı` olan kişi `missing_found_persons` olarak sayılmaz; model bunu dürüstçe yazdıysa `errors=[]` kalır ve normal `partial`/`verified=False` sonucu korunur; hiç anılmadıysa `omitted_missing_persons` üzerinden açık eksik kayıt notu eklenir.

3. **Normal sohbet akışına (`stream_run`) eksiksiz bağlama ([`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L2743-L2745), [#L3157-L3182](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L3157-L3182), [#L4080-L4385](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4080-L4385), [#L4520-L4521](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4520-L4521)):**
   - Araç çağrısında modelin seçtiği `args["persons"]` ve `requested_field` değerleri `tool_requested_persons` / `tool_requested_field` olarak kaydedilir (hiçbir kullanıcı kelimesi/regex yönlendirmesi eklenmemiştir).
   - [`_check_delegated_person_coverage`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4080-L4092), [`_apply_delegated_person_coverage_partial`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4094-L4143) ve [`_apply_omitted_genuinely_missing_note`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4145-L4158) hem salt devredilen (`delegated_results and not standalone_lookup_or_clock_ran`) dalına hem de eşlik eden saat/arama aracı olan `else:` dalına bağlandı; eksik taslak akış önizlemesine (`token`), `done`'a ve DB'ye düşmeden doğrulanmış kişi özeti + varsa saat bilgisi ile `partial`/`verified=False` yayınlanır ve `coverage["person_request_coverage"]` alanına yazılır.

---

## 13.3 Yeni eklenen eşli E2E kabul testleri (`tests/test_general_research_routing_011.py`)

Normal `POST /api/assistant/stream` + `GET /api/chats/{session_id}` üzerinden 2 yeni kapsamlı E2E testi eklendi:

1. [`test_011_column_header_table_attribution_and_reordered_columns_rows_vs_swapped_and_empty_cells`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2048-L2245):
   - (1a) `| Alan | Ahmet Yılmaz | Mehmet Demir |` (TCKN + Görev doğru) → `completed`, `verified=True`, `token == done == db`.
   - (1b) Sütun ve satır sırası değişmiş (`| Bilgi | Mehmet Demir | Ahmet Yılmaz |` / önce Görev sonra TCKN) → `completed`, `verified=True`, `token == done == db`.
   - (1c) Alan sütunu olmayan `| Mehmet Demir | Ahmet Yılmaz |` → `completed`, `verified=True`.
   - (2a) Sütun başlığında yer değiştiren TCKN → `needs_clarification`, `verified=False`, `semantic_verified=False`, yanlış tablo `token`/`done`/`db` dışında.
   - (2b) Sütun başlığında yer değiştiren `Görev` alanı (`Jeoloji Mühendisi` ↔ `Saha Teknisyeni`) → engellendi, `verified=False`.
   - (3a) Boş hücre + kaymış değer (`| T.C. Kimlik No | | 11111111110 |`) → `needs_clarification`, `verified=False`, yanlış tablo `token`/`done`/`db` dışında.
   - (3b) Sütun tablosunda boş hücre (`| T.C. Kimlik No | 11111111110 | |`) → `partial`, `verified=False`, `empty_cell_persons=["Mehmet Demir"]`, doğrulanmış `22222222220` özeti.
   - (3c) Satır tablosunda sırası değişmiş satırda boş hücre → `partial`, `verified=False`, `empty_cell_persons=["Ahmet Yılmaz"]`.
2. [`test_011_person_request_coverage_omitted_found_person_vs_genuinely_missing_person`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2248-L2385):
   - (1) İki kişi de arşivde varken yalnız Ahmet'in verilmesi → `partial`, `verified=False`, `missing_found_persons=["Mehmet Demir"]`, `token == done == db`.
   - (2) Model araç çağrısında dahi ikinci kişiyi atlarsa (`persons=["Ahmet Yılmaz"]`) → `partial`, `verified=False`, `unsearched_question_persons=["Mehmet Demir"]`.
   - (3a/3b) Gerçekten kaydı olmayan `Veli Kaya` için model bunu açıkça yazdıysa `genuinely_missing_persons=["Veli Kaya"]`, `missing_found_persons=[]`, `errors=[]`, `tok == done == db`; hiç anmadıysa `omitted_missing_persons=["Veli Kaya"]` ile eksik kayıt notu eklenir.
   - (4) Eşlik eden `get_current_time` (`14:25`) + atlanan bulunan kişi → `partial`, `verified=False`, hem `14:25` hem doğrulanmış `22222222220` korunur.

---

## 13.4 Son kod üzerinde regresyon ve canlı araç/Ollama ölçümleri (`ro_guard` + `%TEMP%`)

### A) İzole kontrollü regresyon (son kod değişikliği sonrası)

| Kontrol / Paket | Komut Özeti | Sonuç | Süre |
|---|---|---|---|
| **`py_compile`** | `services/answer_validation.py`, `services/general_assistant_service.py`, `tests/test_general_research_routing_011.py` | **EXIT=0** | — |
| **011 kabul paketi** | `pytest tests/test_general_research_routing_011.py -q -p no:cacheprovider` | **28 passed, 1 warning** (`EXIT=0`) | `24.06s` |
| **11 paketlik birleşik regresyon** | `011` + `010` + `008` + `official_documents_and_cards` + `bulk_research_and_verified_excel` + `assistant_stream_pdf` + `session_continuity` + `stage5_tasks_and_pilot` + `audit_regressions` + `review_regressions` + `stream_hang_and_followup` | **134 passed, 2 warnings** (`EXIT=0`) | `153.45s` |

### B) Canlı Taşınabilir Ollama (`qwen3.5:4b`) + Gerçek `WebSearchService` Ölçümleri

Varsayılan `127.0.0.1:11434` portu kapalı olduğu için projedeki taşınabilir Ollama (`work\phase3\ollama\ollama.exe`) geçici olarak `127.0.0.1:11436` üzerinde `OLLAMA_MODELS=D:\SourceFiles\models` ile başlatılıp `ISTANBULZEMIN_OLLAMA_URL=http://127.0.0.1:11436` üzerinden bağlandı (`live_b13_runner.py`, [`task-10188.log`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/.system_generated/tasks/task-10188.log)); ölçüm bitiminde süreç temizce durduruldu (`PORTABLE_OLLAMA_STOPPED=true`).

1. **`tests/test_live_qwen_011.py` (`IZ_RUN_LIVE_QWEN=1`, gerçek `qwen3.5:4b`):**
   - **Sonuç:** **`3 passed, 1 warning in 172.76s`** (`EXIT=0`).
   - `test_live_qwen_novel_archive_question`: `search_archive("Konya Karapınar saha jeoteknik etüt SPT darbe sayısı")` → `N = 27`, `completed`, `verified=True`.
   - `test_live_qwen_multi_target_clock_and_archive`: `get_current_time("Europe/Istanbul")` + `search_archive("Konya Karapınar SPT darbe sayısı")` → `12:42` + `N = 27`, `completed`, `verified=True`.
   - `test_live_qwen_clock_plus_public_museum_with_controlled_web`: `get_current_time("Europe/Istanbul")` + `web_search("Bursa Çınar Müzesi konum adres")` → `12:42` + `Osmangazi / 1981`, `completed`, `verified=True`.

2. **Gerçek `qwen3.5:4b` + Gerçek `WebSearchService` + Saat Uçtan Uca (`POST /api/assistant/stream` & `GET /api/chats/{sid}`, `86.02s`):**
   - **Soru:** `"İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"`
   - **Modelin araç zinciri:** Step 1 `get_current_time({"timezone": "Europe/Istanbul"})` + `web_search({"query": "Atatürk Kültür Merkezi İstanbul adresi"})` → Step 2 `final_answer`.
   - **Web durumu ve kaynaklar:** `web_status="ok"`, `warnings=[]`, 4 gerçek Vikipedi kaynağı (`Atatürk Kültür Merkezi Kütüphanesi — Vikipedi`, `Kültür ve Turizm Bakanlığı (Türkiye) — Vikipedi`, `Boğaziçi Üniversitesi Albert Long Hall Kültür Merkezi — Vikipedi`, `Mustafa Kemal Atatürk — Vikipedi`).
   - **Çıktı & tutarlılık:** `status="completed"`, `verified=True`, `semantic_verified=True`, `grounding_check.all_verified=True`, `tok_eq_done=True`, `db_eq_done=True`.
   - **Dürüst sınırlama notu:** Canlı TR Vikipedi araması üst sıralarda `Atatürk Kültür Merkezi Kütüphanesi` maddesini ve Beşiktaş/Ankara bağlamlı kesitleri döndürdü; `qwen3.5:4b` tam adresin doğrudan dönmediğini açıkça belirtip dönen Vikipedi kesitindeki Beşiktaş bilgisini aktardı (Taksim/Beyoğlu ana bina maddesi arama sonucunda yer almadı).

3. **Gerçek `qwen3.5:4b` + Sentetik Özlük PDF'leri ile Çok Kişili Tablo Uçtan Uca (`POST /api/assistant/stream` & `GET /api/chats/{sid}`, `49.66s`):**
   - **Soru:** `"Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaralarını kişi adları sütun başlıklarında olacak şekilde tablo olarak yazar mısın?"`
   - **Modelin araç zinciri:** Step 1 `research_person_profiles({"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "output_format": "profile"})` (`delegated`, alt araçlar: `search_archive`, `read_archive_document`) → Step 2 `final_answer`.
   - **Doğrulama:** Model satır yönelimli bir Markdown tablosu üretti (`11111111110 | Ahmet Yılmaz`, `22222222220 | Mehmet Demir`); hem satır sahipliği hem `person_request_coverage` (`applicable=True`, `complete=True`, `errors=[]`) denetiminden geçti (`status="completed"`, `verified=True`, `semantic_verified=True`, `tok_eq_done=True`, `db_eq_done=True`).

- **Canlı pilot katalog bütünlüğü (salt okunur kontrol):** `work\iz-test-eg2.db` (`3.501.518.848` B, `26.11.2026 15:52:51`), `work\iz-test-eg2.qdrant\collection_metadata.json` (`25.11.2026 14:46:54`) ve `work\iz-test-eg2.qdrant\meta.json` (`19.11.2026 14:03:50`) dokunulmadan kalmıştır.

---

## 13.5 Kalan sınırlar

- Tabloda aynı kişinin adı tek sütun yerine birden fazla alt sütuna bölündüğünde veya 11 haneli TCKN rakamları metin içinde bitişik yazılmayıp farklı bir biçimle sunulduğunda çıkarım kapsamı daralabilir; standart Markdown tabloları ve `T.C. Kimlik No` / sayısal / `Görev`–`Ünvan` alanları tam kapsanır.
- Canlı web arama motoru sıralamasına bağlı olarak (örn. Wikipedia'da ilk sırada *Atatürk Kültür Merkezi Kütüphanesi* gelmesi gibi) model yalnızca dönen web kesitleriyle sınırlı kalır; uygulama uydurma adres eklemez.

---

## 13.6 Codex için kısa inceleme mesajı

```text
011 Bölüm 12 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Tablo aidiyeti (services/answer_validation.py): detect_person_row_attribution_errors içindeki tablo ayrıştırması _split_md_table_cells ile boş hücreleri ve sütun indekslerini koruyacak şekilde yenilendi; sütun başlığı kişi adı olan tablolarda (Alan sütunlu veya doğrudan kişi sütunlu) table_col_pks sütun sahipliğini tüm veri satırlarına taşır. Ayrıca read_scope.claims ve ham arşiv Ad Soyad çıkarımı desteklendi.
- İstek kapsamı (detect_person_request_coverage_issues & services/general_assistant_service.py): Araç argümanlarındaki (tool_requested_persons/field), kayıtlardaki ve sorudaki kişi–alan hedeflerini nihai yanıtla karşılaştırır. Doğrulanan kişinin atlanması (missing_found_persons), araçta hiç aranmaması (unsearched_question_persons) veya tablo hücresinin boş/yer tutucu bırakılması (empty_cell_persons) partial + verified=False olarak işaretlenir ve eksik taslak token/done/GET /api/chats/{sid} üçlüsünden engellenir. Arşivde gerçekten kaydı olmayan kişi (genuinely_missing_persons) ayrı tutulur ve dürüstçe belirtildiğinde kapsam hatası üretmez. Kullanıcı kelimesine özel rota yoktur.
- Eşli E2E testler (tests/test_general_research_routing_011.py): test_011_column_header_table_attribution_and_reordered_columns_rows_vs_swapped_and_empty_cells ve test_011_person_request_coverage_omitted_found_person_vs_genuinely_missing_person eklendi (doğru/sırası değişmiş sütun+satır geçer; değer değişimi, kayma, boş hücre ve atlanan bulunan kişi token/done/DB'de engellenir; gerçekten kayıtsız kişi ayrılır; saat eşlikli turda saat korunur).
- Regresyon (son kod, ro_guard + %TEMP%): py_compile EXIT=0; test_general_research_routing_011.py = 28 passed (24.06s); 11 paketlik birleşik koşum = 134 passed, 2 warnings (153.45s).
- Canlı taşınabilir Ollama (work\phase3\ollama\ollama.exe @ 127.0.0.1:11436, ISTANBULZEMIN_OLLAMA_URL, qwen3.5:4b, test sonrası durduruldu): test_live_qwen_011.py = 3 passed (172.76s); gerçek qwen3.5:4b + gerçek WebSearchService + saat E2E = 86.02s, completed/verified=True, tok=done=db; gerçek qwen3.5:4b + 2 sentetik özlük PDF E2E = 49.66s, completed/verified=True, person_request_coverage.complete=True, tok=done=db.

Rapor: koordinasyon/011-RAPOR.md (Bölüm 13)
```

---

# Bölüm 14 · 011 Kabul İncelemesi (Bölüm 13 Sonrası · 27 Kasım 2026) Bulgularının Çözümü ve Yeniden Doğrulama

[`koordinasyon/011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L73-L82) içindeki **"Güncel kabul kararı · Bölüm 13 sonrası · 27 Kasım 2026"** maddeleri **"Sohbeti seçili model yönetir"** kararına bağlı kalarak çözüldü (kullanıcı mesajı anahtar sözcük/regex yönlendirmesi yok). Tüm testler ve canlı koşumlar geçici SQLite/Qdrant, `%TEMP%` ve `ro_guard` koruması altında çalıştırıldı; canlı pilot veritabanı ve Qdrant dizini salt okunur kaldı.

---

## 14.1 İki Açık Bulgunun Kök Nedenleri ve Düzeltme Öncesi/Sonrası Ölçümleri

### A) Kişi–Alan–Değer Üçlü Hücre Doğrulaması ve Doğrulanmış Kişi Tablosu

1. **Düzeltme öncesi durum ([`011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L77)):**
   - Kişi sütunları sabit tutulup `T.C. Kimlik No` satırına kişilerin kendi görevleri (`Jeoloji Mühendisi`, `Saha Teknisyeni`), `Görev` satırına ise kendi TCKN'leri (`11111111110`, `22222222220`) yazıldığında `table_col_pks` dalı `_check_segment` içine yalnızca `(target_pk, cell_val)` iletiyor, satırın alan başlığını (`row_field_lbl`) taşımıyordu. Benzer biçimde kişi satırlı tabloda da `(target_pk, cell, hdr_lbl)` alan etiketine göre çapraz alan denetimi yoktu.
   - [`detect_person_request_coverage_issues`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1868-L2307) kişinin tüm tablo hücrelerini birleştirip doğru değerin herhangi bir hücrede geçmesini yeterli sayabiliyordu.
   - Sonuç olarak alan etiketleri/içerikleri takas edilmiş tablo `status="completed"`, `coverage.verified=True`, `person_request_coverage.complete=True` alarak `token`, `done` ve `GET /api/chats/{sid}` içinde aynen yayımlanıyordu.

2. **Düzeltme sonrası (`ro_guard` + `%TEMP%`, [`repro_b14.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/repro_b14.py)):**

| Deney (`POST /api/assistant/stream` + `GET /api/chats/{sid}`) | `done.status` | `verified` / `semantic_verified` | `token == done == db` | Açıklama |
|---|---|---|---|---|
| **P1** (Kişi sütunlu, hem satır hem sütun sırası değişmiş doğru tablo) | `completed` | `True` / `True` | `True` | `warnings=[]`, `person_request_coverage.complete=True` |
| **P2** (Kişi sütunlu, `T.C. Kimlik No` ↔ `Görev` içerikleri takaslı) | `needs_clarification` | `False` / `False` | `True` | Yanlış tablo `tok`/`done`/`db` içinde yok (`False`); yerine [`build_verified_person_table_markdown`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L2309-L2508) ile üretilen doğrulanmış `\| Kişi \| ... \|` tablosu yayımlandı |
| **P3** (Kişi satırlı, hem satır hem sütun sırası değişmiş doğru tablo) | `completed` | `True` / `True` | `True` | `warnings=[]`, `person_request_coverage.complete=True` |
| **P4** (Kişi satırlı, `T.C. Kimlik No` ↔ `Görev` sütun içerikleri takaslı) | `needs_clarification` | `False` / `False` | `True` | Yanlış tablo `tok`/`done`/`db` içinde yok (`False`); yerine doğrulanmış kayıt tablosu yayımlandı |

### B) Web Aramalarında İlişkili/Farklı Yer Kaynaklarının Ayrımı

1. **Düzeltme öncesi durum (Bölüm 13 canlı ölçümü & [`011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L81)):**
   - `"İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"` sorusunda web araması ana bina maddesi yerine yalnız ilişkili kaynaklar (`Atatürk Kültür Merkezi Kütüphanesi — Vikipedi`, `Boğaziçi Üniversitesi Albert Long Hall Kültür Merkezi — Vikipedi`, `Kültür ve Turizm Bakanlığı`, `Mustafa Kemal Atatürk`) döndürdüğünde [`_evidence_matches_entity`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4361-L4380) gevşek token eşleşmesiyle bunu ana kaynak kanıtı sayıp `status="completed"`, `verified=True` veriyordu.

2. **Düzeltme sonrası (`ro_guard` + `%TEMP%`, [`repro_b14.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/repro_b14.py)):**

| Deney | `status` | `verified` / `semantic_verified` | `grounding_check` sonucu |
|---|---|---|---|
| **W1** (Yalnız `Kütüphanesi`, `Albert Long Hall`, `Bakanlık` ve `(Ankara)` kaynakları) | `partial` | `False` / `False` | `all_verified=False`, `unverified_targets=["Atatürk Kültür Merkezi"]`, `Sistem saati / tarih verified=True` |
| **W2** (`Atatürk Kültür Merkezi (İstanbul)` + `Beyoğlu / Taksim Meydanı` doğrudan kaynak) | `completed` | `True` / `True` | `all_verified=True`, `warnings=[]`, her iki hedef `verified=True` |

---

## 14.2 Mimari Düzeltmeler

1. **Yapılandırılmış `(Kişi, Alan, Değer)` üçlü doğrulaması ve satır+rol kapsamı ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1101-L2508)):**
   - [`_canon_person_field_key`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1124-L1170) ve [`_PERSON_FIELD_LABELS`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1101-L1115): `T.C. Kimlik No`, `Görev / Ünvan`, `SGK Sicil No`, `Şantiye / Proje`, `Doğum Tarihi`, `Doğum Yeri`, `Baba Adı`, `Anne Adı`, `Eğitim Tarihi`, `İşe Giriş Tarihi`, `İşten Ayrılış Tarihi`, `Çalışma Durumu`, `Bordro / Ücret` etiketlerini kanonik anahtarlara eşler (`Amir`/`Yönetici` gibi ikincil rolleri ana kişinin görevine karıştırmaz).
   - [`detect_person_row_attribution_errors`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1173-L1788):
     - Sütun tablosunda `row_field_lbl`, satır tablosunda `hdr_lbl`, tekil başlık altı tablo ve metin içi `Alan: Değer` satırlarında alan etiketini `_check_segment(..., field_label=...)` içine taşır ve hem `(kişi, değer)` hem `(kişi, alan, değer)` üçlüsünü denetler (`TCKN` alanına metin/görev yazılması, `Görev` alanına `TCKN` yazılması veya aynı kişinin iki alanının takas edilmesi yakalanır).
     - Çoklu kişi içeren Excel satırlarında [`_iter_scoped_kv_pairs`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1225-L1291) satır başındaki rol (`Personel` vs `Amir`) sahipliğini uygular; [`_add_val`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1293-L1349) `"para birimi belirsiz"`/`"dönemi belirsiz"` gibi gerçek sayısal bordro iddialarını korur; [`_phrase_in_folded`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1218-L1223) + `\|`-bölümlü çoklu bordro hücresi + `_extract_signed_amount_parts` denetimi ile işaret/birim/dönem çoklu profil satırlarında regresyon oluşmasını önler.
   - [`detect_person_request_coverage_issues`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L1868-L2307): Alan etiketli sütun/satır bulunduğunda kapsam kontrolü (`T.C. Kimlik No` ve `Görev/Ünvan`) artık tüm hücreleri birleştirmek yerine yalnızca o alanın kendi sütun/satırındaki hücreleri kabul eder.
   - [`build_verified_person_table_markdown`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L2309-L2508) ve [`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L28) ([#L4022](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4022), [#L4089](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4089), [#L4119](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4119)): Doğrulama reddi (`needs_clarification`) veya kapsam eksikliği (`partial`) durumunda bozuk model tablosunun yerine doğrudan doğrulanmış kişi/alan/değer kayıtlarından üretilen temiz Markdown tablosu (`\| Kişi \| ... \| Durum \| Kaynak \|`) konulur; hiçbir durumda hatalı model taslağı `token`, `done` veya `GET /api/chats/{sid}` içine yayımlanmaz.

2. **Web kaynaklarında doğrudan hedef vs ilişkili alt-birim / farklı yer / şehir çakışması denetimi ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4083-L4556)):**
   - [`_analyze_web_entity_evidence`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4323-L4358), [`_has_contiguous_phrase_match`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4281-L4305), [`_has_city_conflict`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4308-L4320), [`_line_is_about_derived_subfacility`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4402-L4409): Web sonucunun ana başlığı `Kütüphanesi`, `İstasyonu`, `Salon` gibi türetilmiş alt-birim/komşu yapıysa (`Atatürk Kültür Merkezi Kütüphanesi`), parantez içinde soruyla çelişen farklı bir il varsa (`(Ankara)`) veya gövde cümlesi yalnızca alt-birim ya da bakanlık/kişi ilişkisi taşıyorsa doğrudan ana varlık kanıtı sayılmaz.
   - [`verify_question_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4815-L4917): Yalnız ilişkili veya farklı yer kaynakları geldiğinde ilgili hedef `verified=False` olarak `unverified_targets` listesine düşer (`"yalnız ilişkili veya farklı yer kaynakları döndü"`), saat/diğer doğrulanmış hedefler korunur ve genel sonuç `partial` / `verified=False` olur.

---

## 14.3 Yeni Eklenen Eşli E2E Kabul Testleri (`tests/test_general_research_routing_011.py`)

Normal `POST /api/assistant/stream` + `GET /api/chats/{session_id}` üzerinden 2 yeni eşli E2E testi eklendi:

1. [`test_011_person_table_cell_triple_attribution_col_and_row_reordered_vs_swapped_field_labels`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2387-L2515):
   - **1a (Kişi sütunlu, her iki eksen yeniden sıralı):** `\| Bilgi \| Mehmet Demir \| Ahmet Yılmaz \|` + önce `Görev` sonra `T.C. Kimlik No` → `completed`, `verified=True`, `token == done == db`.
   - **1b (Kişi sütunlu, `T.C. Kimlik No` ↔ `Görev` içerikleri takaslı):** → `needs_clarification`, `verified=False`, `semantic_verified=False`, `person_request_coverage.complete=False`; yanlış tablo `token`/`done`/`db` üçlüsünde engellenir, doğrulanmış `\| Kişi \| ...` tablosu gösterilir (`tok == done == db`).
   - **2a (Kişi satırlı, hem satır hem sütun sırası değişmiş):** `\| Görev \| T.C. Kimlik No \| Personel \|` → `completed`, `verified=True`, `token == done == db`.
   - **2b (Kişi satırlı, `T.C. Kimlik No` ↔ `Görev` sütunları takaslı):** → `needs_clarification`, `verified=False`, yanlış tablo üç yüzeyde de engellenir, doğrulanmış kayıt tablosu üretilir.
2. [`test_011_web_tangential_related_place_not_verified_vs_direct_target_location`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2518-L2656):
   - **1 (Negatif — yalnız ilişkili/farklı yer kaynakları):** `Atatürk Kültür Merkezi Kütüphanesi`, `Albert Long Hall Kültür Merkezi`, `Kültür ve Turizm Bakanlığı`, `Atatürk Kültür Merkezi (Ankara)` kaynaklarıyla gelen konum cevabı → `partial`, `verified=False`, `grounding_check.unverified_targets=["Atatürk Kültür Merkezi"]`, saat hedefi `verified=True` olarak korunur, `tok == done == db`.
   - **2 (Pozitif — doğrudan hedef yer + konum):** `Atatürk Kültür Merkezi (İstanbul) — Vikipedi` (`Beyoğlu / Taksim Meydanı`) ile gelen cevap → `completed`, `verified=True`, `all_verified=True`, `warnings=[]`, `tok == done == db`.

---

## 14.4 Son Kod Üzerinde Regresyon ve Canlı Taşınabilir Ollama / Gerçek Web Ölçümleri (`ro_guard` + `%TEMP%`)

### A) İzole Kontrollü Regresyon (son kod değişikliği sonrası)

| Kontrol / Paket | Komut Özeti | Sonuç | Süre |
|---|---|---|---|
| **`py_compile`** | `services/answer_validation.py`, `services/general_assistant_service.py`, `tests/test_general_research_routing_011.py` | **EXIT=0** | — |
| **011 kabul paketi** | `pytest tests/test_general_research_routing_011.py -q -p no:cacheprovider` | **30 passed, 1 warning** (`EXIT=0`) | `27.01s` |
| **010 + 011 eşli doğrulama** | `pytest tests/test_multi_person_profile_010.py tests/test_general_research_routing_011.py -q -p no:cacheprovider` | **45 passed, 1 warning** (`EXIT=0`) | `76.17s` |
| **11 paketlik birleşik regresyon** | `011` + `010` + `008` + `official_documents_and_cards` + `bulk_research_and_verified_excel` + `assistant_stream_pdf` + `session_continuity` + `stage5_tasks_and_pilot` + `audit_regressions` + `review_regressions` + `stream_hang_and_followup` | **136 passed, 2 warnings** (`EXIT=0`) | `157.44s` |

### B) Canlı Taşınabilir Ollama (`qwen3.5:4b`) + Gerçek `WebSearchService` Ölçümleri (`task-10428`)

Varsayılan `127.0.0.1:11434` portu kapalı olduğu için projedeki taşınabilir Ollama (`work\phase3\ollama\ollama.exe`) geçici olarak `127.0.0.1:11436` üzerinde `OLLAMA_MODELS=D:\SourceFiles\models` ile başlatılıp `ISTANBULZEMIN_OLLAMA_URL=http://127.0.0.1:11436` üzerinden bağlandı ([`live_b14_runner.py`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/scratch/live_b14_runner.py), [`task-10428.log`](file:///C:/Users/halit/.gemini/antigravity-acp/brain/89960b69-e5f8-4941-b433-9b35f2eace6f/.system_generated/tasks/task-10428.log)); bitimde süreç temizce durduruldu (`PORTABLE_OLLAMA_STOPPED=true`).

1. **`tests/test_live_qwen_011.py` (`IZ_RUN_LIVE_QWEN=1`, gerçek `qwen3.5:4b`):**
   - **Sonuç:** **`3 passed, 1 warning in 149.91s`** (`EXIT=0`).
   - `test_live_qwen_novel_archive_question`: `search_archive("Konya Karapınar saha jeoteknik etüt SPT darbe sayısı")` → `N = 27`, `completed`, `verified=True`.
   - `test_live_qwen_multi_target_clock_and_archive`: `get_current_time("Europe/Istanbul")` + `search_archive("Konya Karapınar SPT darbe sayısı ortalama")` → `12:42` + `27`, `completed`, `verified=True`.
   - `test_live_qwen_clock_plus_public_museum_with_controlled_web`: `get_current_time("Europe/Istanbul")` + `web_search("Bursa Çınar Müzesi konum")` → `12:42` + `Osmangazi / 1981`, `completed`, `verified=True`.

2. **Gerçek `qwen3.5:4b` + Gerçek `WebSearchService` + Saat Uçtan Uca (`POST /api/assistant/stream` & `GET /api/chats/{sid}`, `51.15s`):**
   - **Soru:** `"İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"`
   - **Modelin araç zinciri:** Step 1 `get_current_time({"timezone": "Europe/Istanbul"})` + `web_search({"query": "Atatürk Kültür Merkezi İstanbul adresi"})` → Step 2 `final_answer`.
   - **Gerçek web sonuçları:** Yalnız ilişkili Vikipedi sayfaları döndü (`Atatürk Kültür Merkezi Kütüphanesi — Vikipedi`, `Kültür ve Turizm Bakanlığı (Türkiye) — Vikipedi`, `Mustafa Kemal Atatürk — Vikipedi`).
   - **Yeni Bölüm 14 kapısının canlı yakalaması:** Model kendi içinde `Atatürk Bulvarı No: 4` / `ATM` tahminini ürettiği halde doğrulama katmanı ana bina kanıtı olmadığını yakaladı:
     - `status="partial"`, `verified=False`, `semantic_verified=False`
     - `grounding_check.all_verified=False`, `Sistem saati / tarih verified=True`, `Atatürk Kültür Merkezi verified=False`
     - `reason="'Atatürk Kültür Merkezi' için doğrudan ana kaynak kanıtı bulunamadı (yalnız ilişkili veya farklı yer kaynakları döndü)."`
     - `tok_eq_done=True`, `db_eq_done=True`.

3. **Gerçek `qwen3.5:4b` + Sentetik Özlük PDF'leri ile Çok Alanlı Kişi Tablosu (`POST /api/assistant/stream` & `GET /api/chats/{sid}`, `83.03s`):**
   - **Soru:** `"Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları ve görevlerini tablo olarak yazar mısın?"`
   - **Modelin araç zinciri:** Step 1 `research_person_profiles({"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "output_format": "profile"})` (`delegated`, alt araçlar: `search_archive`, `read_archive_document`) → Step 2 `final_answer`.
   - **Doğrulama:** Model 2 kişi için hem `T.C. Kimlik No` hem `Görev / Ünvan` sütunlarını doğru eşleyen tablo + kaynak özeti üretti → `status="completed"`, `verified=True`, `semantic_verified=True`, `person_request_coverage.complete=True`, `warnings=[]`, `tok_eq_done=True`, `db_eq_done=True`.

- **Canlı pilot katalog bütünlüğü (salt okunur kontrol):** `work\iz-test-eg2.db` (`3.501.518.848` B, `26.11.2026 15:52:51`), `work\iz-test-eg2.qdrant\collection_metadata.json` (`25.11.2026 14:46:54`) ve `work\iz-test-eg2.qdrant\meta.json` (`19.11.2026 14:03:50`) dokunulmadan kalmıştır.

---

## 14.5 Kalan Sınırlar

- Kişi adları yalnız `"Soyad, Ad"` biçiminde verilip yanında tam ad özeti veya tekil kişi satırı eşleşmesi bulunmadığında isim çözümlemesi tam `"Ad Soyad"` sırasını bekler; standart Markdown tablolarında satır/sütun permütasyonları ve çok alanlı hücre doğrulamaları kapsanmıştır.
- Gerçek dış web aramasında üst sıralarda yalnızca ilişkili başka bir yer/alt-birim geldiğinde model aynı oturumda ikinci bir sorgu denemezse sistem bunu artık `completed/verified=True` yerine dürüstçe `partial/verified=False` olarak raporlar.

---

## 14.6 Codex İçin Kısa İnceleme Özeti

```text
011 Bölüm 13 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Kişi–Alan–Değer üçlü doğrulaması ve doğrulanmış tablo üretimi (services/answer_validation.py, services/general_assistant_service.py):
  - _canon_person_field_key, detect_person_row_attribution_errors ve detect_person_request_coverage_issues kişi sütunlu (row_field_lbl) ve kişi satırlı (hdr_lbl) tablolarda her hücreyi (kişi, alan, değer) üçlüsüyle doğrular; kapsam kontrolü istenen alan kendi alan başlığında verilmediğinde kabul etmez. Çok kişili Excel satırlarında rol+kişi kapsamı (_iter_scoped_kv_pairs) ve belirsiz para birimi/dönem çoklu bordro satırları korundu.
  - build_verified_person_table_markdown reddedilen veya eksik kalan tablo yerine doğrulanmış kişi/alan kayıtlarından doğrudan tablo üretir; TCKN↔Görev takası token, done ve GET /api/chats/{sid} içinde engellenir. Kullanıcı kelimesine özel rota yoktur.
- İlişkili/farklı yer web kaynaklarının ayrımı (services/answer_validation.py):
  - _analyze_web_entity_evidence, _has_contiguous_phrase_match, _has_city_conflict ve verify_question_grounding yalnız ilişkili alt-birim (örn. Atatürk Kültür Merkezi Kütüphanesi), başka salon/kurum/kişi veya farklı il ((Ankara)) kaynaklarıyla sorulan konumun doğrulanmış sayılmasını engeller (partial / verified=False); doğrudan hedef yer ve konumu geldiğinde completed / verified=True verir.
- Eşli E2E testler (tests/test_general_research_routing_011.py):
  - test_011_person_table_cell_triple_attribution_col_and_row_reordered_vs_swapped_field_labels ve test_011_web_tangential_related_place_not_verified_vs_direct_target_location eklendi.
- Regresyon (son kod, ro_guard + %TEMP%): py_compile EXIT=0; test_general_research_routing_011.py = 30 passed (27.01s); 11 paketlik birleşik koşum = 136 passed, 2 warnings (157.44s).
- Canlı taşınabilir Ollama (work\phase3\ollama\ollama.exe @ 127.0.0.1:11436, ISTANBULZEMIN_OLLAMA_URL, qwen3.5:4b, test sonrası durduruldu): test_live_qwen_011.py = 3 passed (149.91s); gerçek qwen3.5:4b + gerçek WebSearchService (yalnız AKM Kütüphanesi/Bakanlık/Atatürk sayfaları döndü) artık tam doğru biçimde partial/verified=False verdi (51.15s, tok=done=db); gerçek qwen3.5:4b + 2 sentetik özlük PDF (TCKN+Görev tablo) = completed/verified=True (83.03s, tok=done=db).

Rapor: koordinasyon/011-RAPOR.md (Bölüm 14)
```

---

# Bölüm 15 · Güncel Kabul Kararı (Bölüm 14 Sonrası) Düzeltmesi — Konum Doğrulamasında Nihai Cevap İlçe/Yer İddiası ile Kanıt Pasajı Eşleştirmesi

[`koordinasyon/011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L83-L95) içindeki **“Güncel kabul kararı · Bölüm 14 sonrası · 27 Kasım 2026”** bulgusu tamamen genel Türkçe yapısal/dilbilgisel kurallarla (hiçbir mekân ya da ilçe adına özel kural veya kullanıcı mesajı yönlendirmesi eklenmeden) çözüldü ve doğrulandı.

---

## 15.1 Kök Neden ve Önce / Sonra Sonuçları (AKM + İkinci Sentetik Mekân)

### Kök Neden

1. [`verify_question_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4794-L5275), konum sorularında yalnızca `matching_evs` içindeki kanıtın `_evidence_supports_location` ölçütünü (yani kaynakta bir konum ipucu bulunmasını) denetliyordu; modelin **nihai cevap cümlesinde öne sürdüğü ilçe/yer değerini** aynı mekânın kanıt pasajıyla karşılaştırmıyordu.
2. Bu nedenle tek kontrollü kaynak İstanbul Atatürk Kültür Merkezi için `Beyoğlu / Taksim Meydanı` verirken model son cümlede `Kadıköy` yazdığında yanıt yine `completed`, `verified=True` ve `Atatürk Kültür Merkezi verified=True` ile üç yayın yüzeyine (`token` önizlemesi, `done` ve `GET /api/chats/{sid}`) sızıyordu.

### Önce / Sonra Karşılaştırması (`POST /api/assistant/stream` + `GET /api/chats/{sid}`, `ro_guard` + `%TEMP%`)

| Senaryo | Kontrol / Cevap | ÖNCE (Bölüm 14 Kodu) | SONRA (Bölüm 15 Düzeltmesi) | Üç Yüzey (`token` = `done` = `GET /api/chats/{sid}`) |
|---|---|---|---|---|
| **1. Atatürk Kültür Merkezi + Saat `10:15`** (Pozitif) | Kaynak `Beyoğlu / Taksim Meydanı`, model `Beyoğlu` | `completed`, `verified=True` | `completed`, `verified=True`, `semantic_verified=True`, `warnings=[]` | Doğru cümle üçünde de özdeş; saat + AKM `verified=True` |
| **2. Atatürk Kültür Merkezi + Saat `10:15`** (Negatif) | Kaynak `Beyoğlu / Taksim Meydanı`, model **`Kadıköy`** | `completed`, `verified=True`, `"Kadıköy"` üçünde de yayımlandı | **`partial`**, `verified=False`, `semantic_verified=False`, `Saat verified=True`, `AKM verified=False` | **`"Kadıköy"` üç yüzeyde de yok**; `10:15` korundu + kaynak pasajı (`Beyoğlu / Taksim Meydanı`) not olarak sunuldu (`tok == done == db`) |
| **3. İkinci Sentetik Mekân — `Kuzey Marina Sanat Galerisi` + Saat `10:15`** (Pozitif) | Kaynak `İzmir'in Urla ilçesi İskele Mahallesi`, model `Urla / İskele Mahallesi` | `completed`, `verified=True` | `completed`, `verified=True`, `semantic_verified=True`, `warnings=[]` | Doğru cümle üçünde de özdeş (`tok == done == db`) |
| **4. İkinci Sentetik Mekân — `Kuzey Marina Sanat Galerisi` + Saat `10:15`** (Negatif) | Kaynak `İzmir / Urla`, model **`Bornova`** | `completed`, `verified=True`, `"Bornova"` üçünde de yayımlandı | **`partial`**, `verified=False`, `semantic_verified=False`, `Saat verified=True`, `Kuzey Marina verified=False` | **`"Bornova"` üç yüzeyde de yok**; `10:15` korundu + kaynak pasajı (`Urla / İskele Mahallesi`) not olarak sunuldu (`tok == done == db`) |

---

## 15.2 Yapılan Mimari ve Genel Doğrulama Değişiklikleri

1. **Genel Türkçe Konum İddiası Çıkarma ve Kanıt Pasajı Eşleştirmesi ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4495-L4748)):**
   - **Sıfır özel mekân / sıfır özel ilçe listesi:** Hiçbir özel mekân veya ilçe adı sabit kodlanmadı. Yalnız genel Türkçe dilbilgisi ve yapısal konum kalıpları kullanıldı:
     - [`_extract_supporting_location_lines`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4547-L4629): Web veya arşiv kanıtından yalnızca hedef varlığın kendi konumunu destekleyen pozitif satırları seçer; türetilmiş alt birim (`_line_is_about_derived_subfacility`), ticari gürültü (`_COMMERCE_NOISE_CUES`), ulaşım/uzaklık/karşılaştırma cümleleri (`_LOCATION_TRANSIT_OR_COMPARISON_RE`) ve başlığı hedef olmayan kaynaklarda hedef varlık adını taşımayan cümleler ayıklanır. Böylece metnin başka yerinde ortak etkinlik veya ulaşım olarak geçen yer adları konum kanıtı sayılmaz.
     - [`_isolate_entity_location_clauses`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4632-L4645) ve [`_mask_entity_phrase_in_sentence`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4648-L4664): Tek cümlede hem saat yan tümcesi (örn. `"İstanbul'da şu an saat 10:15 olup..."`) hem de mekan konumu varsa saat yan tümcesindeki şehir adını varlığın konumuyla karıştırmaz; ayrıca varlığın kendi adındaki şehir sözcüklerini (`Bursa Çınar Müzesi`) maskeler.
     - [`_extract_answer_location_claims`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4667-L4725) ve [`_claim_matches_location_lines`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4728-L4747): Yanıt cümlesinde geçen `<Yer> ilçesi/mahallesi/meydanı/...`, `<İl>'in <İlçe>`, kesmeli `<ÖzelAd>'da/-de/-ta/-te` ve konum bağlamında kesmesiz `<ÖzelAd>da/-de/-ta/-te` iddialarını çıkarıp Türkçe ek ve ünsüz yumuşaması (`p/ç/t/k`) uyumuyla `supported_loc_lines` üzerinde arar.
   - [`verify_question_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4988-L5275):
     - Çok hedefli sorularda bir hedefin yanıt cümlesinin başka hedefe taşmasını önleyen varlık skorlaması (`_entity_tok_score`) eklendi.
     - `field in {"location", "location_and_opening", "general_fact"}` ve `loc_supporting_evs` mevcutken yanıttaki herhangi bir yer iddiası hedefe ait `supported_loc_lines` içinde yoksa ilgili hedef `verified=False`, `unverified_targets` listesine eklenir ve `location_mismatches` yapılandırılmış kaydı (`claimed_locations`, `conflicted_sentences`, `supported_snippet`, `source_title`, `source_url`) döndürülür.
2. **Yayın Yüzeylerinde Çelişkili İddianın Temizlenmesi ve Saat Alt Hedefinin Korunması ([`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4245-L4304)):**
   - `defer_step_tokens` tamponlaması sayesinde token akışından önce `validate` adımında `grounding_res["location_mismatches"]` yakalanır:
     - `verified=False`, `semantic_verified=False`, `missing_evidence=True` (`status="partial"`).
     - `conflicted_sentences` nihai yanıttan çıkarılır (çelişen ilçe `token`, `done` ve kalıcı sohbet `GET /api/chats/{sid}` içinde yer almaz).
     - Tek birleşik cümle çıkarıldığında saat bilgisi de etkilendiyse `independent_clock_infos` üzerinden sistem saati (`10:15`) otomatik korunur/geri yüklenir.
     - Desteklenen kaynak pasajı (`supported_snippet`) varsa kaynak referansıyla kısmi doğrulama notu olarak eklenir; yoksa konumun kaynak pasajıyla doğrulanamadığı bildirilir.

---

## 15.3 Eklenen Eşli Uçtan Uca Testler ([`tests/test_general_research_routing_011.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2658-L2869))

1. [`test_011_location_claim_mismatch_vs_evidence_akm_and_distraction`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2658-L2768):
   - Pozitif kontrol (`Beyoğlu` → `completed`, `verified=True`, `tok == done == db`).
   - Negatif kontrol (`Kadıköy` → `partial`, `verified=False`, `Kadıköy` üç yüzeyde de yok, saat `10:15` korunur ve `Sistem saati / tarih verified=True`, `Atatürk Kültür Merkezi verified=False`, `Beyoğlu` destek pasajı sunulur).
   - Dikkat dağıtıcı metin kontrolü (kaynak kesitinde ulaşım/ortak etkinlik olarak `Kadıköy` geçse bile mekânın konumu sayılmaz; model `Kadıköy` derse yine `partial / verified=False` ve `Kadıköy` üç yüzeyden çıkarılır).
2. [`test_011_location_claim_mismatch_second_synthetic_venue_and_combined_clock_clause`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/tests/test_general_research_routing_011.py#L2771-L2869):
   - İkinci sentetik mekân (`Kuzey Marina Sanat Galerisi`, `İzmir / Urla / İskele Mahallesi`) için pozitif (`Urla`) ve negatif (`Bornova`) kontrolleri hem ayrı cümlelerde hem tek birleşik cümlede (`"İstanbul'da şu an saat 10:15 olup ..."`) `token`, `done` ve `GET /api/chats/{sid}` üzerinde doğrular; birleşik cümlede saatin geri yüklendiğini ve saat yan tümcesindeki `İstanbul'da` sözcüğünün yanlış alarm üretmediğini kanıtlar.

---

## 15.4 Son Kod Üzerinde İzole Regresyon ve Canlı Taşınabilir Ollama / Gerçek Web Ölçümleri (`ro_guard` + `%TEMP%`)

### A) İzole Regresyon (son kod değişikliği sonrası)

| Kontrol / Paket | Komut Özeti | Sonuç | Süre |
|---|---|---|---|
| **`py_compile`** | `services/answer_validation.py`, `services/general_assistant_service.py`, `tests/test_general_research_routing_011.py` | **EXIT=0** | — |
| **011 kabul paketi** (`task-10536`) | `pytest tests\test_general_research_routing_011.py -q -p no:cacheprovider` | **32 passed, 1 warning** (`EXIT=0`) | `27.12s` |
| **11 paketlik birleşik regresyon** (`task-10546`) | `011` + `010` + `008` + `official_documents_and_cards` + `bulk_research_and_verified_excel` + `assistant_stream_pdf` + `session_continuity` + `stage5_tasks_and_pilot` + `audit_regressions` + `review_regressions` + `stream_hang_and_followup` | **138 passed, 2 warnings** (`EXIT=0`) | `158.59s` |

### B) Canlı Taşınabilir Ollama (`qwen3.5:4b`) + Gerçek `WebSearchService` Ölçümleri (`task-10554`)

Taşınabilir Ollama (`work\phase3\ollama\ollama.exe`) geçici olarak `127.0.0.1:11436` üzerinde `OLLAMA_MODELS=D:\SourceFiles\models` ile başlatılıp `ISTANBULZEMIN_OLLAMA_URL=http://127.0.0.1:11436` üzerinden bağlandı; test bitiminde durduruldu (`PORTABLE_OLLAMA_STOPPED=true`):

1. **`tests/test_live_qwen_011.py` (`IZ_RUN_LIVE_QWEN=1`, gerçek `qwen3.5:4b`):**
   - **Sonuç:** **`3 passed, 1 warning in 150.60s`** (`EXIT=0`).
   - `test_live_qwen_novel_archive_question` (`Konya Karapınar` SPT `N=27`) → `completed`, `verified=True`.
   - `test_live_qwen_multi_target_clock_and_archive` (`12:42` + `N=27`) → `completed`, `verified=True`.
   - `test_live_qwen_clock_plus_public_museum_with_controlled_web` (`12:42` + `Bursa Çınar Müzesi` → `Osmangazi` / `1981`) → `completed`, `verified=True`.
2. **Gerçek `qwen3.5:4b` + Gerçek `WebSearchService` + Saat Uçtan Uca (`POST /api/assistant/stream` & `GET /api/chats/{sid}`, `42.23s`):**
   - **Soru:** `"İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"`
   - **Gerçek web sonuçları:** Yalnız ilişkili sayfalar döndü (`Atatürk Kültür Merkezi Kütüphanesi — Vikipedi`, `Kültür ve Turizm Bakanlığı (Türkiye) — Vikipedi`, `Boğaziçi Üniversitesi Albert Long Hall Kültür Merkezi — Vikipedi`, `Mustafa Kemal Atatürk — Vikipedi`).
   - **Doğrulama:** Modelin kendi içinde `Kadıköy` üretmesine rağmen doğrulama katmanı ana mekân kanıtının eksikliğini yakalayıp `status="partial"`, `verified=False`, `semantic_verified=False`, `Sistem saati / tarih verified=True`, `Atatürk Kültür Merkezi verified=False`, `tok_eq_done=True`, `db_eq_done=True` verdi.
3. **Gerçek `qwen3.5:4b` + 2 Sentetik Özlük PDF (`TCKN + Görev` tablo, `76.11s`):**
   - **Soru:** `"Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları ve görevlerini tablo olarak yazar mısın?"`
   - **Doğrulama:** Bu canlı turda model taslağında `T.C. Kimlik No` alanını atladığı için Bölüm 14 kapsam kapısı (`person_request_coverage.complete=False`) tetiklenip `status="partial"`, `verified=False` olarak işaretlendi ve iki kişinin doğrulanmış `T.C. Kimlik No` + `Görev / Ünvan` kayıtlarını gösteren tablo üretildi (`tok_eq_done=True`, `db_eq_done=True`).
4. **Canlı pilot katalog bütünlüğü (salt okunur kontrol):** `work\iz-test-eg2.db` (`3.501.518.848` B, `26.11.2026 15:52:51`), `work\iz-test-eg2.qdrant\collection_metadata.json` (`380` B, `25.11.2026 14:46:54`) ve `work\iz-test-eg2.qdrant\meta.json` (`603` B, `19.11.2026 14:03:50`) değişmeden kalmıştır.

---

## 15.5 Kalan Sınırlar

- Konum doğrulaması zamirle yapılan veya yer adı içermeyen tamamen dolaylı anlatımları (`"eski yerinde yer alır"`) konum çelişkisi saymaz; açık il/ilçe/mahalle/cadde/meydan veya ekli özel yer adı iddialarını hedefe ait kanıt pasajıyla karşılaştırır.
- Kaynakta hedef mekânın kendisi için açık ilçe/yer adı yerine yalnız ilişkili başka mekân/alt-birim sonuçları döndüğünde sistem bunu `completed/verified=True` saymaz; dürüstçe `partial/verified=False` olarak bildirir.

---

## 15.6 Codex İçin Kısa İnceleme Özeti

```text
011 Bölüm 14 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Genel konum iddiası – kanıt pasajı eşleştirmesi (services/answer_validation.py, services/general_assistant_service.py):
  - _extract_supporting_location_lines, _isolate_entity_location_clauses, _mask_entity_phrase_in_sentence, _extract_answer_location_claims ve _claim_matches_location_lines hiçbir mekân/ilçe adına özel kural veya kullanıcı anahtar sözcüğü yönlendirmesi içermeden Türkçe yapısal/dilbilgisel kurallarla yanıt cümlesindeki yer iddialarını aynı hedefe ait doğrulanmış konum pasajlarıyla karşılaştırır; ulaşım/ortak etkinlik/alt-birim gürültüsünde geçen yer adları kanıt sayılmaz.
  - verify_question_grounding çelişen ilçe/yer bildirimini location_mismatches ile raporlar, ilgili konumu verified=False / unverified_targets olarak işaretler; general_assistant_service.py çelişkili konum cümlesini token, done ve GET /api/chats/{sid} içinden çıkarıp kaynak destekli pasajı (veya doğrulanamadı notunu) sunar ve aynı istekteki doğru saat alt hedefini (verified=True) korur.
- Eşli E2E testler (tests/test_general_research_routing_011.py):
  - test_011_location_claim_mismatch_vs_evidence_akm_and_distraction ve test_011_location_claim_mismatch_second_synthetic_venue_and_combined_clock_clause eklendi (AKM Beyoğlu/Kadıköy + dikkat dağıtıcı yer adı + ikinci sentetik mekân Kuzey Marina Sanat Galerisi Urla/Bornova + birleşik saat cümlesi, token == done == db).
- Regresyon (son kod, ro_guard + %TEMP%): py_compile EXIT=0; test_general_research_routing_011.py = 32 passed (27.12s); 11 paketlik birleşik koşum = 138 passed, 2 warnings (158.59s).
- Canlı taşınabilir Ollama (work\phase3\ollama\ollama.exe @ 127.0.0.1:11436, ISTANBULZEMIN_OLLAMA_URL, qwen3.5:4b, test sonrası durduruldu): test_live_qwen_011.py = 3 passed (150.60s); gerçek qwen3.5:4b + WebSearchService AKM+saat (yalnız ilişkili sayfalar döndü) = partial/verified=False (42.23s, tok=done=db); gerçek qwen3.5:4b + 2 sentetik özlük PDF = partial/verified=False + doğrulanmış 2 kişilik tablo (76.11s, tok=done=db).

Rapor: koordinasyon/011-RAPOR.md (Bölüm 15)
```

---

# Bölüm 16 · Güncel Kabul Kararı (Bölüm 15 Sonrası) Düzeltmesi — Açık Olumlu Konum Eşleşmesi, Biçim Matrisi ve Yayın Temizliği

[`koordinasyon/011-INCELEME.md`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/koordinasyon/011-INCELEME.md#L96-L110) içindeki **“Güncel kabul kararı · Bölüm 15 sonrası · 27 Kasım 2026”** bulgusu tamamen genel Türkçe dilbilgisi ve yapısal biçim kurallarıyla (hiçbir mekâna, ilçeye veya tek bir noktalama işaretine özel kural eklenmeden ve kullanıcı anahtar sözcük yönlendirmesi yapılmadan) çözüldü.

---

## 16.1 Kök Neden ve Bölüm 15 Sonrası Önce / Sonra Karşılaştırması

### Kök Neden

1. [`verify_question_grounding`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L5062-L5660) içindeki konum denetimi (`if not claims: continue` mantığı), `Atatürk Kültür Merkezi — İlçe: Kadıköy.` gibi `Etiket: Değer`, parantez/ayırıcı sonrası özel yer adı (`— Kadıköy`, `(Kadıköy)`), Markdown tablo hücresi ya da çok satırlı madde içindeki konum iddialarını çıkaramadığında cümleyi atlıyor ve uyuşmazlık kaydı oluşmamasını olumlu doğrulama (`completed`, `verified=True`) sayıyordu.
2. Yalnız saat yanıtlandığında, değer `Bilinmiyor` / `—` bırakıldığında veya kanıt yalnız ilişkili sayfalardan ibaret olup model yine de bir ilçe iddia ettiğinde denetlenemeyen konum iddiası üç yayın yüzeyinden çıkarılmıyor veya konum hedefi açık olumlu eşleşmeye bağlanmıyordu.

### Önce / Sonra Özeti (`Etiket/Değer` Yeniden Üretimi · `10:15` + Beyoğlu Kaynağı)

| Son Konum İfadesi (`POST /api/assistant/stream` & `GET /api/chats/{sid}`) | ÖNCE (Bölüm 15) | SONRA (Bölüm 16) | Üç Yüzey (`token` = `done` = `GET /api/chats/{sid}`) |
|---|---|---|---|
| `Atatürk Kültür Merkezi — İlçe: Beyoğlu.` | `completed`, `verified=True` | `completed`, `verified=True`, `warnings=[]` | Doğru metin ve `10:15` üçünde de özdeş |
| **`Atatürk Kültür Merkezi — İlçe: Kadıköy.`** | **`completed`, `verified=True` (`Kadıköy` üçünde yayımlandı)** | **`partial`, `verified=False`, `semantic_verified=False`, `Saat verified=True`, `AKM verified=False`** | **`Kadıköy` üç yüzeyde de yok**; `10:15` korundu + kaynak destekli `Beyoğlu / Taksim Meydanı` notu eklendi (`tok == done == db`) |

---

## 16.2 Tüm 4 Biçim × Doğru / Yanlış / Eksik Test Matrisi (`ro_guard` + `%TEMP%`)

Aynı soru (`"İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"`), aynı `10:15` saat aracı ve `Beyoğlu / Taksim Meydanı` diyen tek kontrollü kaynakla (ve ikinci sentetik mekân **`Kuzey Marina Sanat Galerisi`** — İzmir / `Urla` ile) normal `POST /api/assistant/stream` + `GET /api/chats/{sid}` üzerinde doğrulanan sonuçlar:

| Biçim | Durum | Örnek Cevap | Sonuç (`done.status`, `verified`, Saat Alt Hedefi) | Önizleme (`token`) / Son Yanıt (`done`) / Kalıcı Sohbet (`DB`) |
|---|---|---|---|---|
| **1. Cümle** | Doğru | `Atatürk Kültür Merkezi Beyoğlu ilçesindedir.` | `completed`, `verified=True`, Saat `verified=True` | Üçünde de doğru konum + `10:15` (`tok == done == db`) |
| **1. Cümle** | Yanlış | `Atatürk Kültür Merkezi Kadıköy ilçesindedir.` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | `"Kadıköy"` üçünden çıkarıldı; `10:15` korundu + `Beyoğlu` kaynak notu eklendi |
| **1. Cümle** | Eksik | `Atatürk Kültür Merkezi önemli bir kültür yapısıdır.` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | Denetlenemeyen ifade çıkarıldı; `10:15` korundu + `Beyoğlu` kaynak notu eklendi |
| **2. Etiket / Değer** | Doğru | `Atatürk Kültür Merkezi — İlçe: Beyoğlu.` (ve `Urla'dadır`) | `completed`, `verified=True`, Saat `verified=True` | Üçünde de doğru değer + `10:15` (`tok == done == db`) |
| **2. Etiket / Değer** | Yanlış | `Atatürk Kültür Merkezi — İlçe: Kadıköy.` / `(Kadıköy).` / `- İlçe: Kadıköy` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | `"Kadıköy"` / `"İlçe: Kadıköy"` üçünden çıkarıldı; `10:15` korundu + `Beyoğlu` kaynak notu eklendi |
| **2. Etiket / Değer** | Eksik | `Atatürk Kültür Merkezi — İlçe: —` / `— İlçe: Bilinmiyor.` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | `"İlçe: —"` / `"Bilinmiyor"` üçünden çıkarıldı; `10:15` korundu + `Beyoğlu` kaynak notu eklendi |
| **3a. Tablo (Yatay)** | Doğru | `\| 10:15 \| Atatürk Kültür Merkezi \| Beyoğlu \|` | `completed`, `verified=True`, Saat `verified=True` | Tablo + `10:15` + `Beyoğlu` üçünde özdeş (`tok == done == db`) |
| **3a. Tablo (Yatay)** | Yanlış | `\| 10:15 \| Atatürk Kültür Merkezi \| Kadıköy \|` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | Bozuk satır/boş tablo bloğu üçünden çıkarıldı; `10:15` otomatik geri yüklendi + `Beyoğlu` kaynak notu eklendi |
| **3a. Tablo (Yatay)** | Eksik | `\| 10:15 \| Atatürk Kültür Merkezi \| Bilinmiyor \|` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | `"Bilinmiyor"` satırı ve boş başlık kaldırıldı; `10:15` korundu + `Beyoğlu` kaynak notu eklendi |
| **3b. Tablo (Dikey KV / Sütun)** | Doğru | `\| Bilgi \| Değer \|` (`Beyoğlu`) ve `\| Alan \| Kuzey Marina... \|` (`Urla`) | `completed`, `verified=True`, Saat `verified=True` | Tüm satırlar + `10:15` üçünde özdeş (`tok == done == db`) |
| **3b. Tablo (Dikey KV / Sütun)** | Yanlış | `\| İlçe \| Kadıköy \|` / `\| İlçe \| Bornova \|` | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | Yalnız yanlış konum satırı çıkarıldı; `\| Saat \| 10:15 \|` + mekân satırı korundu + destekli konum notu eklendi |
| **3b. Tablo (Dikey KV / Sütun)** | Eksik | `\| İlçe \| Bilinmiyor \|` veya `İlçe` satırı yok | `partial`, `verified=False`, `semantic_verified=False`, Saat `verified=True` | `"Bilinmiyor"` satırı çıkarıldı (yoksa `10:15` + mekân korundu); `10:15` korundu + destekli konum notu eklendi |
| **4. Yalnız saat** | Eksik konum | `İstanbul'da şu an saat 10:15'tir.` (web kanıtı varken) | `partial`, `verified=False`, Saat `verified=True`, Konum `verified=False` | `10:15` üç yüzeyde korundu; konum `partial` bırakılıp `Beyoğlu` / `Urla` destekli konum notu eklendi |

---

## 16.3 Yapılan Mimari ve Genel Yapısal Düzeltmeler

1. **Genel Etiket/Değer, Ayırıcı, Çok Satırlı Madde ve Markdown Tablo Çıkarımı ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4510-L5005)):**
   - `_LOCATION_LABEL_VALUE_RAW_RE` (`İlçe / Konum / Adres / Yer / Mahalle / Semt / Bölge / Mevki / İl` + `: = - — –` + değer) ve `_SEPARATED_PROPER_PLACE_RAW_RE` (varlık adı maskelendikten sonra `—`, `(`, `,`, `:`, `-`, `/` ardındaki özel yer adı), Türkçe kesme/iyelik eklerini (`Urla'dadır`) temizleyerek iddiaları çıkarır; buna karşılık `(Kaynak: Web Araması)` notlarını, iki nokta öncesi ölçüm başlıklarını (`Ortalama SPT Darbe Sayısı: 27`), `almaktadır/bulunmaktadır` eylemlerini ve `"bilinmiyor/belirtilmemis/bos/eksik"` ifadelerini yer adı saymaz.
   - [`_parse_markdown_table_blocks`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4830-L4855) ve [`_extract_target_table_and_multiline_units`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4858-L5005) üç tablo düzenini (kişi/mekân sütun başlıklı, dikey 2 sütunlu `Anahtar | Değer`, yatay satırlı tablo) ve çok satırlı madde bloklarını hedef varlığa bağlar.
   - [`_line_is_disambiguation_list`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L4585-L4598) Wikipedia çoklu şehir anlam ayrımı listelerini ayıklayarak destekli konum pasajının doğrudan hedef şehrin maddesinden (`Atatürk Kültür Merkezi (İstanbul) — Vikipedi`) seçilmesini sağlar.
2. **Açık Olumlu Eşleşme Zorunluluğu (`fail-closed`) ([`services/answer_validation.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/answer_validation.py#L5336-L5655)):**
   - Konum hedefleri (`field in {"location", "location_and_opening"}`) için `verified_loc_claims >= 1` şartı zorunlu kılındı. Yanıtta konum değeri eksikse, boş/çekimserse (`—`, `Bilinmiyor`), yalnız saat verilmişse veya denetlenemeyen bir cümle/satır yazılmışsa hedef `verified=False` (`partial`) olur ve `location_mismatches` kaydı `conflicted_sentences`, `conflicted_table_rows` ve `missing_location_value` ile doldurulur.
   - Doğrudan konum kanıtı bulunamadığında (`not matching_evs` veya `not loc_supporting_evs`) bile nihai metinde uydurma ilçe/yer iddiası (`_record_unverified_location_claims_without_evidence`) yakalanarak yayın metninden çıkarılır.
3. **Yayın Yüzeyi Sanitizasyonu ([`services/general_assistant_service.py`](file:///C:/Users/halit/IdeaProjects/istanbulzemin-asistan/services/general_assistant_service.py#L4245-L4362)):**
   - `loc_mismatches` tetiklendiğinde `verified=False`, `semantic_verified=False`, `missing_evidence=True` yapılır.
   - Markdown tablolarında yalnızca çelişen veya doğrulanamayan konum satırları (`conflicted_table_rows`) çıkarılır; tabloda doğru `| Saat | 10:15 |` veya mekân satırı kalıyorsa tablo yapısı korunur, hiç veri satırı kalmazsa yetim tablo başlığı bırakılmaz ve `independent_clock_infos` ile saat bilgisi korunur/geri yüklenir.
   - Eksik/boş değer (`missing_location_value=True`) ile açık çelişki için ayrı açıklayıcı `Konum Doğrulama Notu` üretilerek üç yüzeyde (`token`, `done`, `GET /api/chats/{sid}`) özdeş biçimde yayımlanır.

---

## 16.4 Son Kod Üzerinde İzole Regresyon ve Canlı Taşınabilir Ollama / Gerçek Web Ölçümleri (`ro_guard` + `%TEMP%`)

| Kontrol / Paket | Komut Özeti | Sonuç | Süre |
|---|---|---|---|
| **`py_compile`** | `services/answer_validation.py`, `services/general_assistant_service.py`, `tests/test_general_research_routing_011.py` | **EXIT=0** | — |
| **011 kabul paketi** (`task-10694`) | `pytest tests\test_general_research_routing_011.py -q -p no:cacheprovider` | **34 passed, 1 warning** (`EXIT=0`) | `28.68s` |
| **11 paketlik birleşik regresyon** (`task-10698`) | `011` + `010` + `008` + `official_documents_and_cards` + `bulk_research_and_verified_excel` + `assistant_stream_pdf` + `session_continuity` + `stage5_tasks_and_pilot` + `audit_regressions` + `review_regressions` + `stream_hang_and_followup` | **140 passed, 2 warnings** (`EXIT=0`) | `158.78s` |

### Canlı Taşınabilir Ollama (`qwen3.5:4b`) + Gerçek `WebSearchService` (`task-10702`)

Projedeki taşınabilir Ollama (`work\phase3\ollama\ollama.exe`) `127.0.0.1:11436` üzerinde `OLLAMA_MODELS=D:\SourceFiles\models` ile başlatılıp `ISTANBULZEMIN_OLLAMA_URL=http://127.0.0.1:11436` üzerinden bağlandı ve test bitiminde durduruldu (`PORTABLE_OLLAMA_STOPPED=true`):

1. **`tests/test_live_qwen_011.py` (`IZ_RUN_LIVE_QWEN=1`, gerçek `qwen3.5:4b`):** **`3 passed, 1 warning in 160.57s`** (`EXIT=0`) — `Konya Karapınar` SPT `N=27`, çok hedefli `İzmir saat + Karapınar SPT`, ve `İstanbul saat + Bursa Çınar Müzesi (Osmangazi / 1981)` tümü `completed`, `verified=True`.
2. **Gerçek `qwen3.5:4b` + Gerçek `WebSearchService` + Saat (`59.14s`):**
   - Web araması `Atatürk Kültür Merkezi (İstanbul) — Vikipedi` maddesini getirdi (`Taksim Meydanı`); saat `10:30` korundu, doğrulama katmanı destekli kaynak notunu artık anlam ayrımı sayfasından değil doğrudan **`Atatürk Kültür Merkezi (İstanbul) — Vikipedi`** pasajından üretti; taslaktaki doğrulamasız şehir listesi notunu (`Mersin, Antalya, Ankara`) çıkarıp `partial` / `verified=False` döndürdü (`tok_eq_done=True`, `db_eq_done=True`).
3. **Gerçek `qwen3.5:4b` + 2 Sentetik Özlük PDF (`54.21s`):** `person_request_coverage` eksik taslak tablosunu yakalayıp doğrulanmış 2 kişilik `Ahmet Yılmaz` + `Mehmet Demir` özlük tablosunu üretti (`tok_eq_done=True`, `db_eq_done=True`).
4. **Canlı pilot katalog bütünlüğü (salt okunur kontrol):** `work\iz-test-eg2.db` (`3.501.518.848` B, `26.11.2026 15:52:51`), `work\iz-test-eg2.qdrant\collection_metadata.json` (`380` B, `25.11.2026 14:46:54`) ve `work\iz-test-eg2.qdrant\meta.json` (`603` B, `19.11.2026 14:03:50`) dokunulmadan kalmıştır.

---

## 16.5 Kalan Sınırlar

- HTML tablo (`<table>...</table>`) veya pipe ayırıcısı olmadan yalnızca boşlukla hizalanmış düz metin tabloları standart Markdown tablosu (`| ... |`) kapsamında değildir; standart Markdown tabloları (yatay satırlı, dikey anahtar/değer ve mekân/kişi sütun başlıklı), etiket/değer satırları, çok satırlı madde blokları, cümleler ve yalnız saat yanıtları tam kapsanır.

---

## 16.6 Codex İçin Kısa İnceleme Özeti

```text
011 Bölüm 15 sonrası düzeltme teslimi (ro_guard + %TEMP%):

- Açık olumlu konum eşleşmesi ve biçim genellemesi (services/answer_validation.py):
  - Konum hedeflerinde (field in {"location", "location_and_opening"}) fail-open boş iddia atlaması kaldırıldı; verified_loc_claims >= 1 zorunlu hale getirildi.
  - _LOCATION_LABEL_VALUE_RAW_RE, _SEPARATED_PROPER_PLACE_RAW_RE, _parse_markdown_table_blocks ve _extract_target_table_and_multiline_units cümle, etiket/değer ("— İlçe: Kadıköy.", "(Kadıköy)", "— İlçe: —", "Bilinmiyor"), yatay/dikey/sütunlu Markdown tablo, çok satırlı madde bloğu ve yalnız saat yanıtlarını hiçbir özel mekân/ilçe/noktalama kuralı veya kullanıcı anahtar sözcük yönlendirmesi olmadan doğrular.
  - _line_is_disambiguation_list Wikipedia çoklu şehir anlam ayrımı listelerini ayırır; doğrudan kanıt olmayan durumda bile _record_unverified_location_claims_without_evidence uydurma ilçe iddialarını yayın temizliğine verir.
- Yayın temizliği ve saat korunumu (services/general_assistant_service.py):
  - Çelişkili veya doğrulanamayan konum satır/hücreleri token, done ve GET /api/chats/{sid} üçlüsünden çıkarılır (tablodaki saat/mekân satırları korunur, boş kalan yetim başlık silinir), doğru saat alt hedefi (verified=True) korunur ve kaynak destekli konum notu (veya doğrulanamadı uyarısı) sunulur.
- Eklenen E2E matris testleri (tests/test_general_research_routing_011.py):
  - test_011_location_positive_match_matrix_formats_akm ve test_011_location_positive_match_matrix_second_synthetic_venue (4 biçim x doğru/yanlış/eksik, AKM Beyoğlu/Kadıköy + Kuzey Marina Urla/Bornova, tok == done == db).
- Regresyon ve canlı doğrulama (son kod, ro_guard + %TEMP%):
  - py_compile EXIT=0; tests/test_general_research_routing_011.py = 34 passed (28.68s); 11 paketlik birleşik koşum = 140 passed, 2 warnings (158.78s).
  - Canlı taşınabilir Ollama (work\phase3\ollama\ollama.exe @ 127.0.0.1:11436, qwen3.5:4b, test sonrası durduruldu): tests/test_live_qwen_011.py = 3 passed (160.57s); WebSearchService E2E = 59.14s, destek notu doğrudan Atatürk Kültür Merkezi (İstanbul) — Vikipedi pasajından, tok=done=db; 2 sentetik özlük PDF = 54.21s, tok=done=db. Pilot DB/Qdrant değişmedi.

Rapor: koordinasyon/011-RAPOR.md (Bölüm 16)
```



