# IntelliJ temizliği · kabul incelemesi

Karar: Düzeltme turu gerekiyor. Çalışma ağacındaki kod, başlangıç envanteri ve uygulama raporu incelendi. Bu incelemede yeni bir tam IDE taraması veya tam pytest koşumu yapılmadı.

## 1. Pilot değerlendirmesinde kaynak kimliği hatası

scripts/evaluate_eg2_pilot.py satır 654, metadata.source_id ve chunk_id bulunmayınca doc_id kullanıyor. services/retrieval_service.py satır 782 ve 916, L1 ve L2 kaynaklarında gerçek anahtarı metadata.profile_id olarak veriyor. Değerlendirme betiğinin devamı ise source_id ile document_profiles.id veya section_profiles.id arıyor. doc_id=7, profile_id=81, version_id=3 ile gerçek MultiLevelSearchResult nesneleri oluşturup betikteki ifadeyi çalıştırdım. L1 ve L2 sonuçları da 7 verdi. Bu durum değerlendirmede sürüm kanıtını kaybettirebilir veya aynı belgeye ait farklı bir kartı seçtirebilir.

Düzeltme: L1 ve L2 için profil, L3 için parça kimliğini kullan. Arama sonucundaki yayımlanmış sürümü taşı ve katalog kaydının belge/sürüm eşleşmesini doğrula. Eksik kimlikte doğrulanamayan durumu koru. Normal değerlendirme girişinden farklı doc_id/profile_id/chunk_id, aynı belgede birden fazla kart/sürüm ve eksik kimlik senaryolarını sına. Puanlama ile kaynak izini birlikte kontrol et.

## 2. IDE kapanış sayımı

Raporda 13 büyük dosya için timedOut ve SQL için yeniden yükleme bekleniyor. AST, pytest ve SQLite bütünlük kontrolü farklı sorulara cevap verir. SDK/stub gerekçeli uyarılar için gerçek IDE mesajını, satırı ve teknik gerekçeyi kaydet. Aynı SDK/profil ile yeniden indeksleme bittikten sonra dosyalar dahil tam proje taramasını dışa aktar. Zaman aşımı olursa uzun süreli Inspect Code taraması kullan. Gerçek seviyelere göre Error/Warning sayısını, kanıtlanmış yanlış pozitif ve doğrulanamayan sayısını ayrı ver. Başlangıçtaki 1.688 kimliği ve ek dosyaları son çıktı ile karşılaştır. Sırf dosya satırı aralığının işlenmiş olması kapanış kanıtı sayılmasın.

## 3. Ayarların yeniden üretilebilirliği

git check-ignore -v hem .idea/sqldialects.xml hem istanbulzemin-asistan.iml için ignore kuralını doğruladı. SQLite ataması ve views kaynak kökü bu makinede mevcut. Temiz bir checkout için yalnız gerekli taşınabilir ayarları seçici paylaş veya bunları kuran ve doğrulayan proje adımı sağla. Kişisel veri kaynağı tanımları ve makineye özgü SDK yolu paylaşılmasın. Mevcut iml ayrıca work/phase012/docling-env/Lib/site-packages yolunu proje kaynağı sayıyor. Gerçek kaynak/test kapsamını ve ayrı Docling yorumlayıcısının rolünü temiz kurulumda doğrula.

## 4. Test durumu

Bağımsız çalıştırmada test_profile_index_migrates_existing_cards_and_bounds_large_candidates geçti (1,49 sn). test_b06_dependency_manifests_and_ast_imports satır 108 eksik README.md nedeniyle yeniden başarısız oldu. ba98674 ağacında da bu dosya yok. Kök README mevcut dokümantasyon düzeninin parçası olacaksa gerçek kurulum içeriğiyle oluştur; belgeler taşınmışsa testi gerçek, sürümlenen kurulum belgesine bağla ve içerik kontrollerini koru. Qdrant için rapordaki birleşik zaman aşımını kayıtlı test kimliğiyle aynı yükte yeniden değerlendir. Tekil ve birleşik sonuçları ayrı göster.

## Teslim

Ürün kodunda bu inceleme kapsamında değişiklik yapılmadı. Düzeltmeleri ve yeniden üretilebilir kanıtları INTELLIJ-CODE-ANALYSIS-UYGULAMA-RAPORU.md sonuna yeni bölüm olarak ekle. Canlı pilotu veya Yakup kurulumunu değiştirmeden geçici katalog kullan.

## Bölüm 9 sonrası bağımsız kabul kararı · 30 Kasım 2026

**Kısmi kabul.** Eski 877 lehçe uyarısı kapandı. Ham IntelliJ XML ihracatını yeniden saydım. 4.608 problemden 597'si ERROR, 824'ü WARNING, 3.183'ü WEAK WARNING ve 4'ü GRAMMAR_ERROR. 597 kırmızı kaydın tamamı SqlResolveInspection grubunda. Ayrıntılar aynı klasördeki INTELLIJ-CODE-ANALYSIS-BOLUM-9-BULGULAR.csv içinde özgün mesaj, önem seviyesi, konum ve B9 kimliğiyle yer alıyor. Bu sayım mevcut ihracata ait; IDE taramasını bu incelemede yeniden başlatmadım.

Pilot kaynak testi, IDE ayarlarının yeniden üretim testi, README kurulumu testi ve Qdrant paketini birlikte çalıştırdım: 26 passed, 1 warning (18,96 sn). Tam paketteki 522 passed / 3 skipped sayısı uygulayıcının koşumudur. Eski profil ID yerine belge ID kullanma vakası için düzeltmeyi kabul ediyorum. Git durumunda yeni IDE dosyaları ve README hâlen izlenmeyen dosyalar olarak görünüyor; bir sonraki teslimin dosya listesinde bulunduklarını doğrulayın.

1. İlk öncelik, güncel uygulamanın geçici, boş SQLite katalogda ürettiği şemayı IDE'ye tanıtmak. FTS5 sanal tabloları, geçiş SQL'i ve testlere özgü tabloları doğru kapsamda doğrulayın. Aynı profille yeniden tarayın. Kalan kırmızıları gerçek SQL ve ilgili şema üzerinde tek tek kontrol edin. 597 kaydın aynı denetimden gelmesi bunların tümünün yanlış pozitif olduğunu kanıtlamaz.
2. Geçici çok sürümlü katalogda kimliklerin ayrı ayrı eksik olduğu iki karşı örneği çalıştırdım. L2 belge 7 için source_id eksik, version_id=3 iken catalog_record_verified=None ve version_status=passed geldi. source_id=81 ve version_id eksik iken katalogdan 3 çözüldü ve iki kontrol de geçti. Raporun eksik kimlikte daima unverifiable ifadesini düzeltin. Doğru sürümü bilme ile kaynağı izleyebilme ayrı ölçütler olsun. Birincisinde kaynak izi doğrulanamaz, ikincisinde doğru karttan türetilen sürümün kökeni gösterilebilir. İkisini de ayrı otomatik vaka yapın.
3. 824 uyarının 480'i ilk envanterin Markdown sunumundan geliyor. Özgün mesaj ve IA kimliklerini koruyarak tanı metinlerini kod çiti veya CSV biçiminde sunun. 191 SQL uyarısını davranışına göre inceleyin (özellikle WHERE'siz toplu işlemler). 148 CSS sınıfı için JS/şablon veya DOM kullanımını, 5 Python uyarısı için uygun ortamı doğrulayın. Zayıf uyarıları ve dil bilgisi kayıtlarını aynı çizelgede takip edin. Profil kapatma veya tüm dosya türünü filtreleme yoluyla kayıt düşürmeyin.
4. Sonucu yeni XML sayımı ve B9 kimliklerine eşlenen düzeltilen, kanıtlanan yanlış pozitif, açık kayıt durumlarıyla Bölüm 10'a yazın. SQL yapılandırması ve Markdown sunumu değişince yeni kayıtlarda hangi sınıfların değiştiğini ayrıca belirtin. Canlı pilot ve saha verisi gerekmiyor.
