"""İstanbulzemin AI — 3 GB Pilot İçin Ön Tanımlı 40 Gerçek Türkçe Değerlendirme Sorusu (§4).

Not: Bu sorular ve beklenen belge/bölüm/sayfa bilgileri, model çıktıları karşılaştırılmadan önce
salt-okunur katalog içeriğinden derlenmiştir.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from models.settings_model import archive_roots, resolve_runtime_profile


PILOT_EG2_EVAL_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "Q01",
        "category": "sondaj_ve_kazik_teknik",
        "critical": True,
        "question": "Sondaj veya kazı ile açılan kazık yuvasının betonla doldurulmasıyla yapılan delme kazık tanımı ve her kazık için tutulması zorunlu kayıtlar (kazık numarası, üst/alt kot, çap) hangi teknik şartnamededir?",
        "expected_doc_ids": [176],
        "expected_file_names": ["FORE KAZIK TEKNİK ŞARTNAMESİ.pdf"],
        "expected_page": 1,
        "expected_section": "TANIMLAR / KAYITLAR",
    },
    {
        "id": "Q02",
        "category": "sondaj_ve_kazik_teknik",
        "critical": True,
        "question": "Fore kazık betonlamasına başlamadan önce tremie borusunun kuyu tabanından 1 metre kadar yukarı çekilmesi ve su sızdırmaz kalın dişli manşon kullanılması kuralı hangi yapım yöntemi belgesinde açıklanır?",
        "expected_doc_ids": [177, 178],
        "expected_file_names": ["FORE KAZIK YAPIM YÖNTEMİ.docx", "Fore kazık yapım yöntemi.pdf"],
        "expected_page": None,
        "expected_section": "7. KAZIKLARIN BETONLANMASI",
    },
    {
        "id": "Q03",
        "category": "sondaj_ve_kazik_teknik",
        "critical": True,
        "question": "Fore kazık delgi işlerinde kullanılmamış bentonit çamurunun yoğunluk ve viskozite deneyleriyle kontrol edilmesi hangi belgede yer alır?",
        "expected_doc_ids": [178, 177],
        "expected_file_names": ["Fore kazık yapım yöntemi.pdf", "FORE KAZIK YAPIM YÖNTEMİ.docx"],
        "expected_page": 4,
        "expected_section": "5.5. Bentonit Çamuru Kullanılması",
    },
    {
        "id": "Q04",
        "category": "sondaj_ve_kazik_teknik",
        "critical": True,
        "question": "Delme işlemi yer altı su seviyesinin üstünde bile olsa çelik muhafaza borularının zemine indirilmesi ve boru alt ucunun delme kotu altında tutulması hangi belgede anlatılmaktadır?",
        "expected_doc_ids": [177, 178],
        "expected_file_names": ["FORE KAZIK YAPIM YÖNTEMİ.docx", "Fore kazık yapım yöntemi.pdf"],
        "expected_page": 2,
        "expected_section": "5.3. Muhafaza Borularının Zemine İndirilmesi ve Geriye Çekilmesi",
    },
    {
        "id": "Q05",
        "category": "sondaj_ve_kazik_teknik",
        "critical": True,
        "question": "Zemin Delgi (Delik Delme ve Sondaj) Makinesi Operatörü 8111.20 meslek koduyla Zafer Şahin adına düzenlenen Şubat 2026 tarihli işten ayrılış bildirgesi hangisidir?",
        "expected_doc_ids": [129, 56],
        "expected_file_names": ["Zafer Şahin İAB 01 02 26.pdf", "Zafer Şahin İAB 03 03 26.pdf"],
        "expected_page": 1,
        "expected_section": "17. Meslek Adı ve Kodu",
    },
    {
        "id": "Q06",
        "category": "sondaj_ve_kazik_teknik",
        "critical": False,
        "question": "Muzaffer Çevik Sonar Sondaj ve Jeolojik Araştırma işyerinden Abdullah Albayrak (12947278718) adına düzenlenen işten ayrılış belgesi hangisidir?",
        "expected_doc_ids": [552],
        "expected_file_names": ["ABDULLAH ALBAYRAK - 12947278718_ayrilis.pdf"],
        "expected_page": 1,
        "expected_section": "MUZAFFER ÇEVİK SONAR SONDAJ VE JEOLOJİK ARAŞTIRMA",
    },
    {
        "id": "Q07",
        "category": "sondaj_ve_kazik_teknik",
        "critical": False,
        "question": "Ankraj imalatında işçi sağlığı ve iş güvenliği ile kuşak kirişi yapımı ve kalıp hazırlığı eğitim katılım formu hangi belgededir?",
        "expected_doc_ids": [226],
        "expected_file_names": ["SEÇ-İSG-HE-22-ANKRAJ İMALATINDA.docx"],
        "expected_page": None,
        "expected_section": "KUŞAK KİRİŞİ YAPIMI VE KALIP HAZIRLIĞI",
    },
    {
        "id": "Q08",
        "category": "farkli_kelimelerle_tarif",
        "critical": True,
        "question": "Akaryakıt veya mazotun zemine küçük çaplı dökülmesinde (< 1 bidon) mekanik yöntemle toplanması ve soluma halinde yapılacak ilk yardım önlemlerini içeren güvenlik bilgi formu hangisidir?",
        "expected_doc_ids": [422],
        "expected_file_names": ["msds-motorin Güvenlik Bildirim Formu.pdf"],
        "expected_page": 4,
        "expected_section": "6.3. Muhafaza etme ve temizleme için yöntemler ve materyaller",
    },
    {
        "id": "Q09",
        "category": "farkli_kelimelerle_tarif",
        "critical": True,
        "question": "Kandaki demir deposunu gösteren ferritin değerinin 0,6 çıkması ve 5,5 ay boyunca hemoglobin (9,5) değerinin hiç düzelmemesi hangi laboratuvar karşılaştırma raporunda incelenmektedir?",
        "expected_doc_ids": [932],
        "expected_file_names": ["Zeynep_Erdogan yapay zeka 04.02.26-22.07.26 tahlil karşılaştırması.pdf"],
        "expected_page": 1,
        "expected_section": "1. Demir ve Ferritin — En Kritik Başlık",
    },
    {
        "id": "Q10",
        "category": "farkli_kelimelerle_tarif",
        "critical": True,
        "question": "Yurt dışı tedarikçi ABI GmbH tarafından 30074 müşteri numaralı İstanbul Zemin Mühendislik için düzenlenen yedek parça (spare parts) cari hesap ekstresi hangi belgededir?",
        "expected_doc_ids": [2142],
        "expected_file_names": ["Abi GRupe Ekstre OPL 30074 Istanbul Zemin.pdf"],
        "expected_page": 1,
        "expected_section": "A00100156",
    },
    {
        "id": "Q11",
        "category": "farkli_kelimelerle_tarif",
        "critical": False,
        "question": "Şantiyeden çıkan atık yağların YA-SE / EAG Geri Dönüşüm tesisinde bertaraf edildiğini gösteren 18w16 numaralı tutanak hangi dosyadadır?",
        "expected_doc_ids": [596],
        "expected_file_names": ["18w16 - İSTANBUL ZEMİN MÜHENDİSLİĞİ İNŞAAT SAN. TİC. A.Ş   - Atık İmha R....pdf"],
        "expected_page": 1,
        "expected_section": "ATIK İMHA TUTANAĞI",
    },
    {
        "id": "Q12",
        "category": "farkli_kelimelerle_tarif",
        "critical": False,
        "question": "İnşaat sahasında yemek dağıtımı bittikten sonra ısıtıcı vanalarının kapatılması, kuzine taşarsa gazın kesilmesi ve düdüklü tencere emniyet ventili kuralları hangi talimatta yazılıdır?",
        "expected_doc_ids": [207],
        "expected_file_names": ["Mutfak ve Yemekhane Talimatı.docx"],
        "expected_page": None,
        "expected_section": "13. Yemek dağıtımının sonunda ısıtıcıların vanalarını kapayınız",
    },
    {
        "id": "Q13",
        "category": "farkli_kelimelerle_tarif",
        "critical": False,
        "question": "Binek araçlar ve personel servisleri haricindeki ağır vasıtalarla insan taşınmasını kesinlikle yasaklayan ve seyir halinde kabinde şoförden başkasının bulunmamasını emreden belge hangisidir?",
        "expected_doc_ids": [208],
        "expected_file_names": ["SÜRÜCÜ ŞOFÖR TALİMATI.docx"],
        "expected_page": None,
        "expected_section": "4-BİNEK OTOLAR VE SERVİS ARAÇLARI DIŞINDAKİ VASITALARLA İNSAN TAŞINMASI",
    },
    {
        "id": "Q14",
        "category": "farkli_kelimelerle_tarif",
        "critical": False,
        "question": "Elektrik iç tesisatında hayat koruma amaçlı kaçak akım rölesi kullanım zorunluluğunu ve koruyucu yalıtma tanımını içeren İSG eğitim dokümanı hangisidir?",
        "expected_doc_ids": [221, 212],
        "expected_file_names": ["SEÇ-İSG-HE-04-ELEKTRİK.docx", "ELEKTRİK İŞLERİ TALİMATI.docx"],
        "expected_page": None,
        "expected_section": "ELEKTRİKLE YAPILAN ÇALIŞMALARDA İŞ GÜVENLİĞİ ÖNLEMLERİ",
    },
    {
        "id": "Q15",
        "category": "farkli_kelimelerle_tarif",
        "critical": False,
        "question": "Üniversite yapı malzemesi laboratuvarında 10.04.2013 ve 04.11.2013 tarihlerinde yaptırılan kalibrasyon deneylerinin faturalarının gönderilmesi için yazılan dilekçe hangisidir?",
        "expected_doc_ids": [1307],
        "expected_file_names": ["İTÜ Kalibrasyon.docx"],
        "expected_page": None,
        "expected_section": "DÖNER SERMAYE İŞLETME MÜDÜRLÜĞÜ",
    },
    {
        "id": "Q16",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": True,
        "question": "Fatih Furkan Alkan adına 20.06.2026 tarihli işe giriş bildirgesinin güncellenmiş (güncelleme) sürümü hangi dosyadır?",
        "expected_doc_ids": [83],
        "expected_file_names": ["Fatih Furkan Alkan İGB 20 06 26 güncelleme.pdf"],
        "expected_page": 1,
        "expected_section": "B-SİGORTALININ SOSYAL GÜVENLİK BİLGİLERİ",
    },
    {
        "id": "Q17",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": True,
        "question": "Nazmi Korkmaz adına 04.03.2026 tarihli İPTAL edilen işe giriş bildirgesi hangi dosyadır?",
        "expected_doc_ids": [110],
        "expected_file_names": ["Nazmi Korkmaz İGB 04 03 26 İPTAL.pdf"],
        "expected_page": 1,
        "expected_section": "B-SİGORTALININ SOSYAL GÜVENLİK BİLGİLERİ",
    },
    {
        "id": "Q18",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": True,
        "question": "Kalyon İnşaat Trabzon 900 Yataklı Şehir Hastanesi işinde Abdullah Yoldaş için düzenlenen HSE02.TSH.F11 Rev2-12.10.2016-YENİ geçici işçi işe başlatma kontrol formu hangisidir?",
        "expected_doc_ids": [2489],
        "expected_file_names": ["Abdullah Yoldaş HSE02 TSH F11 Geçici İşçi İşe Başlatma Kontrol Formu_Rev2-12.10.2016-YENİ.pdf"],
        "expected_page": 1,
        "expected_section": "İŞ GÜVENLİĞİ BİRİMİ TARAFINDAN OLUŞTURULACAKTIR",
    },
    {
        "id": "Q19",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": False,
        "question": "Kalyon İnşaat Trabzon 900 Yataklı Şehir Hastanesi işinde Emrehan Gürdal için düzenlenen HSE02.TSH.F11 Rev2-12.10.2016 geçici işçi işe başlatma kontrol formu hangisidir?",
        "expected_doc_ids": [2491],
        "expected_file_names": ["Emrehan Gürdal HSE02 TSH F11 Geçici İşçi İşe Başlatma Kontrol Formu_Rev2-12.10.2016.pdf"],
        "expected_page": 1,
        "expected_section": "İŞ GÜVENLİĞİ BİRİMİ TARAFINDAN OLUŞTURULACAKTIR",
    },
    {
        "id": "Q20",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": True,
        "question": "Zorunlu deprem sigortasında 23.03.2022 tarihli zeyilname (Dask 23.03.22 Zeyl) belgesi ile 23.03.2026 tarihli 67975411 poliçe numaralı yeni DASK ana poliçesinden 2026-2027 dönemine ait olanı hangisidir?",
        "expected_doc_ids": [647],
        "expected_file_names": ["Dask 23.03.26.pdf"],
        "expected_page": 1,
        "expected_section": "ZORUNLU DEPREM SİGORTASI ANA POLİÇE",
    },
    {
        "id": "Q21",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": False,
        "question": "2023 enflasyon muhasebesi çalışması üzerinde 2024 yılında yapılan düzeltme tablosunu içeren Excel dosyası hangisidir?",
        "expected_doc_ids": [2086, 2122],
        "expected_file_names": [
            "2024 de yapılan düzeltme 2023_Enflasyonmuh çalışması.xlsx",
            "1.1 2024 de yapılan düzeltme 2023_Enflasyonmuh çalışması.xlsx",
        ],
        "expected_page": None,
        "expected_section": None,
    },
    {
        "id": "Q22",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": False,
        "question": "Ömer Şımay'a Vakıfbank üzerinden 05.03.2026 tarihinde ödenen 200.000 TL avans dekontu ile 29.04.2026 tarihli 120.000 TL avans dekontundan Mart 2026 tarihli ve 200.000 TL tutarlı olanı hangisidir?",
        "expected_doc_ids": [1391],
        "expected_file_names": ["Ömer Şımay 05.03.26 200.000 avans.pdf"],
        "expected_page": 1,
        "expected_section": "VAKIFBANK / İŞLEM BİLGİLERİ",
    },
    {
        "id": "Q23",
        "category": "revizyon_ve_surum_ayrimi",
        "critical": False,
        "question": "Azer Tamer'e 22.08.2025 tarihinde ödenen 60.000 TL tutarındaki Vakıfbank avans dekontu hangi dosyadır?",
        "expected_doc_ids": [1384],
        "expected_file_names": ["Azer Tamer 22.08.25 60.000 avans.pdf"],
        "expected_page": 1,
        "expected_section": "VAKIFBANK / İŞLEM BİLGİLERİ",
    },
    {
        "id": "Q24",
        "category": "kisi_proje_ve_atama",
        "critical": True,
        "question": "27206387094 T.C. kimlik numaralı Mustafa Akbayrak'ın sahada imalatın yapılması ve kontrolü için Şantiye Şefi olarak görevlendirildiğini gösteren atama yazısı hangisidir?",
        "expected_doc_ids": [197],
        "expected_file_names": ["Şantiye Şefi Atama Yazısı.docx"],
        "expected_page": None,
        "expected_section": "Belge Girişi",
    },
    {
        "id": "Q25",
        "category": "kisi_proje_ve_atama",
        "critical": True,
        "question": "Eyüp Topçular Mahallesi Rams City Haliç projesi dahilinde zemin iyileştirme ve iksa inşaatı yapım işleri için 13.01.2023 - 01.03.2023 tarihleri arasında düzenlenen geçici görevlendirme tutanağı hangisidir?",
        "expected_doc_ids": [2478],
        "expected_file_names": ["haliç rams GEÇİCİ GÖREVLENDİRME TUTANAĞI.DOCX"],
        "expected_page": None,
        "expected_section": "GEÇİCİ GÖREVLENDİRME TUTANAĞI",
    },
    {
        "id": "Q26",
        "category": "kisi_proje_ve_atama",
        "critical": False,
        "question": "Sarıyer Ayazağa Mahallesi 7241-7242-7245 ada Rams Ayazağa şantiyesi için 12.10.2026 - 12.12.2026 tarihlerinde düzenlenen geçici görevlendirme tutanağı hangisidir?",
        "expected_doc_ids": [1315],
        "expected_file_names": ["Geçici görevlendirme ayazğa rams.DOCX"],
        "expected_page": None,
        "expected_section": "GEÇİCİ GÖREVLENDİRME TUTANAĞI",
    },
    {
        "id": "Q27",
        "category": "kisi_proje_ve_atama",
        "critical": False,
        "question": "Kirazlı Halkalı Metro Hattı geçici görevle işe giriş sürecinde 16 saatlik temel İSG eğitimi ve yüksekte çalışma belgesinin son 1 yılı geçmemiş olması şartını içeren Excel tablosu hangisidir?",
        "expected_doc_ids": [2627],
        "expected_file_names": ["KİRAZLI HALKALI METRO HATTI GEÇİCİ GÖREVLE İŞE GİRİŞ SÜRECİ.xlsx"],
        "expected_page": None,
        "expected_section": "Çalışma Sayfası: Sayfa2",
    },
    {
        "id": "Q28",
        "category": "kisi_proje_ve_atama",
        "critical": False,
        "question": "51. Pafta 316 Ada 4/267/268/360 parsellerde bulunan şantiye projesi için düzenlenen sağlık güvenlik koordinatörü atama yazısı hangi belgedir?",
        "expected_doc_ids": [2641],
        "expected_file_names": ["002_SAĞLIK GÜVENLİK KOORDİNATÖRÜ ATAMA YAZISI.pdf"],
        "expected_page": 1,
        "expected_section": "51. PAFTA 316 ADA 4/267/268/360",
    },
    {
        "id": "Q29",
        "category": "kisi_proje_ve_atama",
        "critical": False,
        "question": "Mahmut Yaman adına düzenlenen YB0088/16UY0253-2/00/2722 belge numaralı İnşaat İşçisi (Seviye 2) MYK Mesleki Yeterlilik Belgesi hangisidir?",
        "expected_doc_ids": [2522],
        "expected_file_names": ["Mahmut Yaman MYK Mesleki Yeterlilik Belgesi.pdf"],
        "expected_page": 1,
        "expected_section": "YB0088/16UY0253-2/00/2722",
    },
    {
        "id": "Q30",
        "category": "kisi_proje_ve_atama",
        "critical": False,
        "question": "Taşkınlar İnşaat risk raporu değerlendirme formunda fore kazık makinesinin sahaya nakli ve kurulumu ile iş güvenliği uzmanı A. Cem Acartürk bilgilerini içeren Excel dosyası hangisidir?",
        "expected_doc_ids": [183],
        "expected_file_names": ["Taşkınlar inşaat RİSK RAPORU DEĞERLENDİRME FORMU.xlsx"],
        "expected_page": None,
        "expected_section": "Çalışma Sayfası: Sayfa2",
    },
    {
        "id": "Q31",
        "category": "sozlesme_ve_kurumsal",
        "critical": True,
        "question": "İkitelli OSB Başakşehir adresindeki Tamyıl Makina İnş. San. ve Dış Tic. Ltd. Şti. ile imzalanan servis ve bakım sözleşmesi hangi dosyadır?",
        "expected_doc_ids": [1280],
        "expected_file_names": ["Servis Bakım Sözleşmesi.DOCX"],
        "expected_page": None,
        "expected_section": "SERVİS VE BAKIM SÖZLEŞMESİ",
    },
    {
        "id": "Q32",
        "category": "sozlesme_ve_kurumsal",
        "critical": False,
        "question": "Türkiye İnşaat Sanayicileri İşveren Sendikası (İNTES) Türkiye MYM F.24/REV.09 Mesleki Yeterlilik Belgesi kullanım sözleşmesi hangi dosyadır?",
        "expected_doc_ids": [1239],
        "expected_file_names": ["F.24 Mesleki Yeterlilik Belgesi kullanım sözleşmesi.pdf"],
        "expected_page": 1,
        "expected_section": "MESLEKİ YETERLİLİK BELGESİ KULLANIM SÖZLEŞMESİ",
    },
    {
        "id": "Q33",
        "category": "sozlesme_ve_kurumsal",
        "critical": False,
        "question": "Bursa, Düzce, Erzincan, Kahramanmaraş, Muğla ve Yalova illerini kapsayan ve yüklenicisi İstanbul Zemin Mühendisliği olan Geçici Kabul Tutanağı hangi Excel dosyasındadır?",
        "expected_doc_ids": [1310],
        "expected_file_names": ["Geçici Kabul Tutanağı.xlsx"],
        "expected_page": None,
        "expected_section": "Çalışma Sayfası: Rad",
    },
    {
        "id": "Q34",
        "category": "sozlesme_ve_kurumsal",
        "critical": False,
        "question": "İstanbul Zemin Mühendisliği İnşaat Sanayi ve Ticaret Anonim Şirketi Genel Kurulunun Çalışma Esas ve Usulleri Hakkında İç Yönerge hangi PDF belgesindedir?",
        "expected_doc_ids": [1373],
        "expected_file_names": ["IcYonerge_133881456102856478.pdf"],
        "expected_page": 1,
        "expected_section": "BİRİNCİ BÖLÜM",
    },
    {
        "id": "Q35",
        "category": "sozlesme_ve_kurumsal",
        "critical": False,
        "question": "PTT Kayıtlı Elektronik Posta (KEP) hizmetlerine ilişkin abonelik sözleşmesi hangi dosyadır?",
        "expected_doc_ids": [1349],
        "expected_file_names": ["ptt Kep sözleşme.pdf"],
        "expected_page": 1,
        "expected_section": "KAYITLI ELEKTRONİK POSTA HİZMETLERİNE İLİŞKİN",
    },
    {
        "id": "Q36",
        "category": "finans_vergi_ve_mevzuat",
        "critical": True,
        "question": "Park House 2026 yılı periyodik kontrol birim fiyatları tablosunda yangın su deposu (500) ve yapı iskelesi (2000) kalemlerini içeren Excel dosyası hangisidir?",
        "expected_doc_ids": [2804],
        "expected_file_names": ["PARK HOUSE FİYATLARI.xlsx"],
        "expected_page": None,
        "expected_section": "Çalışma Sayfası: Sayfa1 (2)",
    },
    {
        "id": "Q37",
        "category": "finans_vergi_ve_mevzuat",
        "critical": False,
        "question": "2017 yılı kira ödemelerinden yapılan kesinti listesinde Yılmaz Akşan (TC 11021894714, Esenler) bilgilerini içeren kira stopaj belgesi hangisidir?",
        "expected_doc_ids": [1343],
        "expected_file_names": ["Kira Stopaj.pdf"],
        "expected_page": 1,
        "expected_section": "2017. YILI KİRA ÖDEMELERİNDEN YAPILAN KESİNTİ LİSTESİ",
    },
    {
        "id": "Q38",
        "category": "finans_vergi_ve_mevzuat",
        "critical": False,
        "question": "Halil Çivili'ye Ziraat Bankası TR80 0001 0003 1287 4248 8850 04 IBAN numarasına Kuveyt Türk üzerinden gönderilen kıdem tazminatı ödeme dekontu hangisidir?",
        "expected_doc_ids": [2430],
        "expected_file_names": ["Halil Çivili kıdem dekont.pdf"],
        "expected_page": 1,
        "expected_section": "DEKONT",
    },
    {
        "id": "Q39",
        "category": "finans_vergi_ve_mevzuat",
        "critical": False,
        "question": "Noter satış sözleşmesi ile alınan araç bedeli üzerinden ödenen KDV'nin indirim konusu yapılıp yapılamayacağı hakkında Gelir İdaresi Başkanlığı özelgesi hangi belgedir?",
        "expected_doc_ids": [2035],
        "expected_file_names": [
            "Gelir İdaresi Başkanlığı - Özelge_ Noter satış sözleşmesi ile alınan araç bedeli üzerinden ödenen KDV&#039;nin indirim konusu yapılıp yapılamayacağı ile belge düzeni hk. - 2015-08-04.pdf"
        ],
        "expected_page": 1,
        "expected_section": "İSTANBUL VERGİ DAİRESİ BAŞKANLIĞI",
    },
    {
        "id": "Q40",
        "category": "finans_vergi_ve_mevzuat",
        "critical": False,
        "question": "17.04.2018/68-1 sayılı Otuz Günden Az Çalışanlar İçin Eksik Gün Belgeleri hakkındaki tebliğ özeti hangi PDF dosyasındadır?",
        "expected_doc_ids": [2033],
        "expected_file_names": ["Eksik Gün tebliği.pdf"],
        "expected_page": 1,
        "expected_section": "OTUZ GÜNDEN AZ ÇALIŞANLAR İÇİN EKSİK GÜN BELGELERİ",
    },
]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def _normalize_eval_text(text: Any) -> str:
    from models.catalog_model import normalize_turkish
    import re
    raw = normalize_turkish(str(text or "").lower())
    return " ".join(re.findall(r"[a-z0-9]+", raw))


def evaluate_hit_grounding_details(
    catalog: Any,
    question_spec: dict[str, Any],
    top_hits: list[dict[str, Any]],
    answer_text: str | None = None,
    source_vm: Any = None,
) -> dict[str, Any]:
    """Düzeltme 3: Arama başarısı, sürüm doğruluğu, konum doğruluğu, konumdaki alıntı doğruluğu ve yanıt iddiası desteğini ayrı ayrı ölçer.

    Kurallar:
    - Boş alıntı (`""`) kesinlikle doğrulanmış kanıt sayılmaz (`excerpt_status = "failed"`, `excerpt_verified = False`).
    - Bulunamayan `version_id` ASLA otomatik olarak aktif sürümle doldurulmaz (`version_status = "unverifiable"`).
    - Doğru belge ama yanlış sayfa (ör. alıntı Sayfa 7'de, atıf Sayfa 2'de): `retrieval_status = "passed"`, `location_status = "failed"`, `excerpt_status = "failed"`.
    - Yanıtta kaynakla çelişen tutar (`10.000 TL` vs `100.000 TL`) veya olumsuz ifade (`onaylandı` vs `onaylanmadı`): `claim_status = "failed"`.
    """
    from services.answer_validation import verify_citation_location_and_claim

    # Geriye dönük `_canonical_text` kullanan sentetik testler için sayfa pasajı dönüştürmesi
    normalized_hits: list[dict[str, Any]] = []
    exp_page = question_spec.get("expected_page")
    for h in top_hits:
        hc = dict(h)
        if hc.get("_synthetic_test") and "_canonical_text" in hc and "_location_passages" not in hc and "_location_text" not in hc:
            c_txt = hc.get("_canonical_text")
            if exp_page is not None:
                hc["_location_passages"] = {int(exp_page): c_txt, str(exp_page): c_txt}
            else:
                hc["_location_text"] = c_txt
        normalized_hits.append(hc)

    return verify_citation_location_and_claim(
        catalog=catalog,
        question_spec=question_spec,
        citations_or_hits=normalized_hits,
        answer_text=answer_text,
        source_vm=source_vm,
    )


def _resolve_search_hit_source_and_version(hit: Any) -> dict[str, Any]:
    """L1/L2 sonuçlarından profil kimliğini, L3 sonucundan parça kimliğini ve yayımlanmış sürümü çıkarır.

    Kimlik eksikse `doc_id` veya aktif sürümle otomatik doldurmaz (`None` döner).
    """
    level = int(getattr(hit, "level", 0) or 0)
    meta = dict(getattr(hit, "metadata", None) or {})
    source_kind: str | None = None

    if level in (1, 2):
        raw_sid = meta.get("profile_id")
        if raw_sid is None:
            raw_sid = meta.get("source_id")
    elif level == 3:
        raw_sid = getattr(hit, "chunk_id", None)
        if raw_sid is None:
            raw_sid = meta.get("chunk_id")
        if raw_sid is None:
            raw_sid = meta.get("source_id")
    else:
        raw_sid = meta.get("source_id")

    source_id: int | None = None
    if raw_sid is not None:
        try:
            cand_sid = int(raw_sid)
            if cand_sid > 0:
                source_id = cand_sid
        except (TypeError, ValueError):
            source_id = None

    if level == 3 and source_id is not None:
        source_kind = "chunk"

    raw_vid = meta.get("version_id")
    if raw_vid is None:
        raw_vid = getattr(hit, "version_id", None)
    version_id: int | None = None
    if raw_vid is not None:
        try:
            cand_vid = int(raw_vid)
            if cand_vid > 0:
                version_id = cand_vid
        except (TypeError, ValueError):
            version_id = None

    return {
        "level": level,
        "source_id": source_id,
        "version_id": version_id,
        "source_kind": source_kind,
    }


def _enrich_cached_item_with_live_catalog(
    catalog: Any,
    question_spec: dict[str, Any],
    item_rec: dict[str, Any],
    source_vm: Any = None,
) -> dict[str, Any]:
    """Önbellekten gelen veya yeni çalışan soru sonucuna granüler sürüm/sayfa/bölüm/alıntı doğrulamasını ekler.

    ÖNEMLİ: `source_id` ve `level` mevcutsa yalnızca o kaydın gerçek `doc_id` ve `version_id` eşleşmesi doğrulanır;
    kayıtsız bir atfa `doc_id`, aktif sürüm veya `expected_page` otomatik atanmaz!
    """
    top_results = list(item_rec.get("top_results") or [])
    for tr in top_results:
        did = tr.get("doc_id")
        if did is not None and catalog is not None:
            lvl = int(tr.get("level") or 3)
            sid = tr.get("source_id")
            if lvl == 3 and sid and not tr.get("source_kind"):
                tr["source_kind"] = "chunk"
            tbl = {1: "document_profiles", 2: "section_profiles", 3: "chunks"}.get(lvl)
            if sid and tbl:
                if lvl == 3:
                    sql = "SELECT doc_id, text, version_id, page_number, section_title, section_id FROM chunks WHERE id = ?"
                elif lvl == 2:
                    sql = "SELECT doc_id, summary AS text, version_id, page_start AS page_number, section_title, section_id FROM section_profiles WHERE id = ?"
                else:
                    sql = "SELECT doc_id, overall_summary AS text, version_id, NULL AS page_number, subject AS section_title, NULL AS section_id FROM document_profiles WHERE id = ?"
                row = catalog._conn.execute(sql, (int(sid),)).fetchone()
                if row is None:
                    tr["catalog_record_verified"] = False
                    tr["catalog_mismatch_reason"] = f"{tbl}#{sid} katalogda bulunamadı"
                elif int(row["doc_id"]) != int(did):
                    tr["catalog_record_verified"] = False
                    tr["catalog_mismatch_reason"] = (
                        f"{tbl}#{sid} farklı belgeye ait (row.doc_id={row['doc_id']} != {did})"
                    )
                elif (
                    tr.get("version_id") is not None
                    and row["version_id"] is not None
                    and int(tr["version_id"]) != int(row["version_id"])
                ):
                    tr["catalog_record_verified"] = False
                    tr["catalog_mismatch_reason"] = (
                        f"{tbl}#{sid} sürüm uyuşmazlığı (row.version_id={row['version_id']} != {tr['version_id']})"
                    )
                else:
                    eff_ver = tr.get("version_id") if tr.get("version_id") is not None else row["version_id"]
                    ver_ok = True
                    if eff_ver is not None:
                        ver_row = catalog._conn.execute(
                            "SELECT id FROM document_versions WHERE id = ? AND doc_id = ?",
                            (int(eff_ver), int(did)),
                        ).fetchone()
                        if ver_row is None:
                            ver_ok = False
                            tr["catalog_record_verified"] = False
                            tr["catalog_mismatch_reason"] = (
                                f"version_id={eff_ver} katalogda doc_id={did} altında bulunamadı"
                            )
                    if ver_ok:
                        tr["catalog_record_verified"] = True
                        if not tr.get("excerpt"):
                            tr["excerpt"] = str(row["text"] or "")[:240]
                        if tr.get("version_id") is None and row["version_id"] is not None:
                            tr["version_id"] = int(row["version_id"])
                        if tr.get("page_number") is None and row["page_number"] is not None:
                            tr["page_number"] = int(row["page_number"])
                        if not tr.get("section_title") and row["section_title"]:
                            tr["section_title"] = row["section_title"]
                        if not tr.get("section_id") and row["section_id"]:
                            tr["section_id"] = row["section_id"]
            else:
                tr["catalog_record_verified"] = None
            if tr.get("excerpt") and len(str(tr["excerpt"])) > 180:
                tr["excerpt"] = str(tr["excerpt"])[:180]

    grounding = evaluate_hit_grounding_details(catalog, question_spec, top_results, source_vm=source_vm)
    item_rec["grounding"] = grounding
    return item_rec


def _summarize_granular_grounding(items: list[dict[str, Any]]) -> dict[str, Any]:
    from services.answer_validation import summarize_grounding_criteria

    total_q = len(items)
    doc_hits = sum(1 for it in items if (it.get("grounding") or {}).get("doc_hit"))
    ver_eval = [it for it in items if (it.get("grounding") or {}).get("version_evaluated")]
    ver_hits = sum(1 for it in ver_eval if (it.get("grounding") or {}).get("version_hit"))

    page_eval = [it for it in items if (it.get("grounding") or {}).get("page_evaluated")]
    page_hits = sum(1 for it in page_eval if (it.get("grounding") or {}).get("page_hit") is True)

    sec_eval = [it for it in items if (it.get("grounding") or {}).get("section_evaluated")]
    sec_hits = sum(1 for it in sec_eval if (it.get("grounding") or {}).get("section_hit") is True)

    loc_eval = [it for it in items if (it.get("grounding") or {}).get("location_evaluated")]
    loc_hits = sum(1 for it in loc_eval if (it.get("grounding") or {}).get("location_hit") is True)

    exc_eval = [it for it in items if (it.get("grounding") or {}).get("excerpt_evaluated")]
    exc_hits = sum(1 for it in exc_eval if (it.get("grounding") or {}).get("excerpt_verified") is True)

    criteria_breakdown = summarize_grounding_criteria(items)

    return {
        "document_hit_count": doc_hits,
        "document_hit_total": total_q,
        "document_hit_rate": round(doc_hits / max(1, total_q), 4),
        "version_match_count": ver_hits,
        "version_match_total": len(ver_eval),
        "version_match_rate": round(ver_hits / max(1, len(ver_eval)), 4) if ver_eval else None,
        "page_match_count": page_hits,
        "page_match_total": len(page_eval),
        "page_match_rate": round(page_hits / max(1, len(page_eval)), 4) if page_eval else None,
        "section_match_count": sec_hits,
        "section_match_total": len(sec_eval),
        "section_match_rate": round(sec_hits / max(1, len(sec_eval)), 4) if sec_eval else None,
        "location_match_count": loc_hits,
        "location_match_total": len(loc_eval),
        "location_match_rate": round(loc_hits / max(1, len(loc_eval)), 4) if loc_eval else None,
        "excerpt_grounding_count": exc_hits,
        "excerpt_grounding_total": len(exc_eval),
        "excerpt_grounding_rate": round(exc_hits / max(1, len(exc_eval)), 4) if exc_eval else None,
        "criteria_breakdown": criteria_breakdown,
    }


def evaluate_profile_questions(
    profile_name: str,
    questions: list[dict[str, Any]] | None = None,
    top_k: int = 5,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    from viewmodels.source_viewmodel import SourceViewModel

    prof = resolve_runtime_profile(profile_name=profile_name)
    roots = archive_roots()
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=roots),
        db_path=Path(prof["db_path"]),
        qdrant_path=Path(prof["qdrant_path"]),
        collection_name=prof["collection_name"],
        embedding_model=prof["embedding_model"],
        profile_name=prof["profile_name"],
    )
    source_vm = SourceViewModel(engine)
    q_list = questions or PILOT_EG2_EVAL_QUESTIONS
    existing_items: dict[str, dict[str, Any]] = {}
    if cache_path and cache_path.exists():
        try:
            prev = json.loads(cache_path.read_text(encoding="utf-8"))
            for it in prev.get("items", []):
                if it.get("id"):
                    existing_items[str(it["id"])] = it
        except Exception:
            existing_items = {}

    try:
        # Warm-up query so model loading is not counted in warm p50/p95
        engine.search_multi_level("fore kazık teknik şartnamesi", top_k=top_k)

        items: list[dict[str, Any]] = []
        for idx_q, q in enumerate(q_list, start=1):
            qid = str(q["id"])
            if qid in existing_items:
                enriched_cached = _enrich_cached_item_with_live_catalog(
                    engine.catalog, q, dict(existing_items[qid]), source_vm=source_vm
                )
                items.append(enriched_cached)
                continue

            qtext = q["question"]
            exp_ids = {int(x) for x in q["expected_doc_ids"]}
            exp_names = {str(x).casefold() for x in q["expected_file_names"]}
            is_crit = bool(q.get("critical"))

            # 1) Hybrid multi-level search (normal application retrieval path)
            t0 = time.perf_counter()
            hits = engine.search_multi_level(qtext, top_k=top_k, max_per_document=2)
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            # 2) Pure dense Qdrant search (level 3 + level 1/2 direct vector comparison)
            t1 = time.perf_counter()
            vec_hits = engine.search_vector(qtext, top_k=top_k)
            dt_vec_ms = round((time.perf_counter() - t1) * 1000.0, 2)

            top_docs = []
            found_rank = None
            for idx, h in enumerate(hits[:top_k], start=1):
                matched = (int(h.doc_id) in exp_ids) or (str(h.file_name).casefold() in exp_names)
                if matched and found_rank is None:
                    found_rank = idx
                ident = _resolve_search_hit_source_and_version(h)
                hit_entry: dict[str, Any] = {
                    "rank": idx,
                    "doc_id": int(h.doc_id),
                    "version_id": ident["version_id"],
                    "file_name": h.file_name,
                    "level": ident["level"],
                    "source_id": ident["source_id"],
                    "page_number": h.page_number,
                    "section_id": h.section_id,
                    "section_title": h.title,
                    "excerpt": str(h.content or "")[:180],
                    "score": round(float(h.score), 5),
                }
                if ident["source_kind"] is not None:
                    hit_entry["source_kind"] = ident["source_kind"]
                top_docs.append(hit_entry)

            dense_rank = None
            for idx, vh in enumerate(vec_hits[:top_k], start=1):
                matched = (int(vh.doc_id) in exp_ids) or (str(vh.file_name).casefold() in exp_names)
                if matched and dense_rank is None:
                    dense_rank = idx

            item_rec = {
                "id": qid,
                "category": q["category"],
                "critical": is_crit,
                "question": qtext,
                "expected_doc_ids": list(q["expected_doc_ids"]),
                "expected_file_names": list(q["expected_file_names"]),
                "expected_page": q.get("expected_page"),
                "expected_section": q.get("expected_section"),
                "hybrid_rank": found_rank,
                "hybrid_top1": found_rank == 1,
                "hybrid_top5": found_rank is not None and found_rank <= top_k,
                "dense_rank": dense_rank,
                "dense_top1": dense_rank == 1,
                "dense_top5": dense_rank is not None and dense_rank <= top_k,
                "latency_ms": dt_ms,
                "dense_latency_ms": dt_vec_ms,
                "top_results": top_docs,
            }
            item_rec = _enrich_cached_item_with_live_catalog(
                engine.catalog, q, item_rec, source_vm=source_vm
            )
            items.append(item_rec)

            if idx_q % 5 == 0 or idx_q == len(q_list):
                print(
                    f"  [{profile_name}] {idx_q}/{len(q_list)} ({qid}) hybrid_rank={found_rank} dense_rank={dense_rank} ({dt_ms}ms)",
                    flush=True,
                )
                if cache_path:
                    cache_path.write_text(
                        json.dumps({"profile_name": prof["profile_name"], "partial": idx_q < len(q_list), "items": items}, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

        latencies_ms = [float(it["latency_ms"]) for it in items]
        dense_latencies_ms = [float(it["dense_latency_ms"]) for it in items]
        top1_hits = sum(1 for it in items if it.get("hybrid_top1"))
        top5_hits = sum(1 for it in items if it.get("hybrid_top5"))
        dense_top1_hits = sum(1 for it in items if it.get("dense_top1"))
        dense_top5_hits = sum(1 for it in items if it.get("dense_top5"))
        critical_total = sum(1 for it in items if it.get("critical"))
        critical_top5_hits = sum(1 for it in items if it.get("critical") and it.get("hybrid_top5"))
        critical_dense_top5_hits = sum(1 for it in items if it.get("critical") and it.get("dense_top5"))

        granular_summary = _summarize_granular_grounding(items)
        sorted_lat = sorted(latencies_ms)
        sorted_dense_lat = sorted(dense_latencies_ms)
        total_q = len(q_list)
        result = {
            "profile_name": prof["profile_name"],
            "db_path": str(prof["db_path"]),
            "qdrant_path": str(prof["qdrant_path"]),
            "collection_name": engine.vector_store.collection_name,
            "embedding_model": engine.ollama.embedding_model,
            "model_digest": engine.ollama.embedding_readiness().get("model_digest"),
            "retrieval_status": engine.retrieval_service.last_retrieval_status,
            "total_questions": total_q,
            "critical_questions": critical_total,
            "hybrid_top1_count": top1_hits,
            "hybrid_top1_rate": round(top1_hits / max(1, total_q), 4),
            "hybrid_top5_count": top5_hits,
            "hybrid_top5_rate": round(top5_hits / max(1, total_q), 4),
            "critical_hybrid_top5_count": critical_top5_hits,
            "dense_top1_count": dense_top1_hits,
            "dense_top1_rate": round(dense_top1_hits / max(1, total_q), 4),
            "dense_top5_count": dense_top5_hits,
            "dense_top5_rate": round(dense_top5_hits / max(1, total_q), 4),
            "critical_dense_top5_count": critical_dense_top5_hits,
            "granular_grounding": granular_summary,
            "warm_query_p50_ms": _percentile(sorted_lat, 50.0),
            "warm_query_p95_ms": _percentile(sorted_lat, 95.0),
            "warm_query_mean_ms": round(statistics.mean(sorted_lat), 2) if sorted_lat else 0.0,
            "dense_query_p50_ms": _percentile(sorted_dense_lat, 50.0),
            "dense_query_p95_ms": _percentile(sorted_dense_lat, 95.0),
            "items": items,
        }
        if cache_path:
            cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    finally:
        engine.close()


def compare_profiles(
    legacy_report: dict[str, Any],
    candidate_report: dict[str, Any],
) -> dict[str, Any]:
    leg_by_id = {it["id"]: it for it in legacy_report.get("items", [])}
    cand_by_id = {it["id"]: it for it in candidate_report.get("items", [])}

    improved_hybrid: list[dict[str, Any]] = []
    regressed_hybrid: list[dict[str, Any]] = []
    improved_dense: list[dict[str, Any]] = []
    regressed_dense: list[dict[str, Any]] = []
    lost_critical: list[dict[str, Any]] = []

    for qid, leg in leg_by_id.items():
        cand = cand_by_id.get(qid)
        if not cand:
            continue
        lr, cr = leg.get("hybrid_rank"), cand.get("hybrid_rank")
        if cr is not None and (lr is None or cr < lr):
            improved_hybrid.append({"id": qid, "question": leg["question"], "legacy_rank": lr, "eg2_rank": cr})
        elif lr is not None and (cr is None or cr > lr):
            regressed_hybrid.append({"id": qid, "question": leg["question"], "legacy_rank": lr, "eg2_rank": cr})
            if leg.get("critical") and cr is None:
                lost_critical.append({"id": qid, "question": leg["question"], "legacy_rank": lr, "eg2_rank": cr})

        ldr, cdr = leg.get("dense_rank"), cand.get("dense_rank")
        if cdr is not None and (ldr is None or cdr < ldr):
            improved_dense.append({"id": qid, "question": leg["question"], "legacy_dense_rank": ldr, "eg2_dense_rank": cdr})
        elif ldr is not None and (cdr is None or cdr > ldr):
            regressed_dense.append({"id": qid, "question": leg["question"], "legacy_dense_rank": ldr, "eg2_dense_rank": cdr})

    return {
        "legacy_summary": {k: v for k, v in legacy_report.items() if k != "items"},
        "candidate_summary": {k: v for k, v in candidate_report.items() if k != "items"},
        "improved_hybrid": improved_hybrid,
        "regressed_hybrid": regressed_hybrid,
        "improved_dense": improved_dense,
        "regressed_dense": regressed_dense,
        "lost_critical": lost_critical,
        "acceptance_passed": (
            candidate_report["hybrid_top5_count"] >= legacy_report["hybrid_top5_count"]
            and len(lost_critical) == 0
        ),
    }


def run_diagnostic_grounding_checks(catalog: Any) -> dict[str, Any]:
    """İkinci Düzeltme Görevi Madde 3 — 5 Kabul Senaryosu + Boş Alıntı / Yanlış Sürüm Kontrolleri:
    1) Doğru PDF ve sürüm, alıntı Sayfa 7'de, atıf Sayfa 2'ye -> belge başarılı, konum ve konuma dayanan alıntı başarısız.
    2) Excel'de aynı sayı iki sayfada/hücrede var, alıntılanan hücre başka satıra ait -> yanlış hücreye bağlı iddia başarısız.
    3) Kaynak "100.000 TL", yanıt "10.000 TL" veya kaynak "ödeme onaylanmadı", yanıt "ödeme onaylandı" -> ortak kelimelere rağmen iddia başarısız.
    4) Sürüm belirlenemiyor veya kaynak izi ilgisiz bir belgeye gidiyor -> eksik/yanlış kanıt açıkça `unverifiable` / `failed`.
    5) Doğru sürüm, sayfa/hücre, dolu alıntı ve doğru iddia -> ilgili ölçütlerin her biri ayrı başarılı (`passed`).
    """
    from services.answer_validation import summarize_grounding_criteria

    pdf_page_2_text = "GİRİŞ VE GENEL HÜKÜMLER: Şantiye organizasyonu ve iş programı işفرen onayına sunulur."
    pdf_page_7_text = "Delme kazık: Sondaj veya kazı ile açılan kazık yuvasının betonla doldurulması ile yapılan kazık. Her kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır."

    q_pdf_page7 = {
        "expected_doc_ids": [176],
        "expected_file_names": ["FORE KAZIK TEKNİK ŞARTNAMESİ.pdf"],
        "expected_page": 7,
        "expected_section": "TANIMLAR / KAYITLAR",
        "expected_version_id": 176,
    }

    # Senaryo 1: Doğru PDF ve sürüm, alıntı Sayfa 7'de, fakat atıf Sayfa 2'ye işaret ediyor
    scen1_wrong_page = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": 176,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 2,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": pdf_page_7_text,
                "_synthetic_test": True,
                "_location_passages": {2: pdf_page_2_text, 7: pdf_page_7_text},
            }
        ],
        answer_text="Delme kazık yuvası betonla doldurulur ve her kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulur.",
    )

    # Senaryo 2: Excel'de aynı sayı (100.000 TL) iki sayfada/hücrede var, fakat alıntılanan hücre başka satıra/varlığa ait
    q_excel_cell = {
        "expected_doc_ids": [2086],
        "expected_file_names": ["enflasyon_duzeltme.xlsx"],
        "expected_sheet": "Mizan_2024",
        "expected_cell": "C14",
        "expected_version_id": 2086,
    }
    excel_passages = {
        "Mizan_2023!B4": "Demirbaş Gideri | B4 | 100.000 TL | Onaylı",
        "Mizan_2024!C14": "Kira Tahakkuku | C14 | 100.000 TL | Beklemede",
    }
    scen2_wrong_excel_cell = evaluate_hit_grounding_details(
        catalog,
        q_excel_cell,
        [
            {
                "doc_id": 2086,
                "version_id": 2086,
                "file_name": "enflasyon_duzeltme.xlsx",
                "sheet_name": "Mizan_2023",
                "cell_address": "B4",
                "excerpt": "Demirbaş Gideri | B4 | 100.000 TL | Onaylı",
                "_synthetic_test": True,
                "_location_passages": excel_passages,
            }
        ],
        answer_text="Mizan_2024 sayfası C14 hücresindeki Kira Tahakkuku tutarı 100.000 TL olarak kaydedilmiştir.",
    )

    # Senaryo 3a: Kaynak "100.000 TL", yanıt "10.000 TL" (doğru sayfa ve doğru alıntı ama yanlış tutar iddiası)
    q_amount_claim = {
        "expected_doc_ids": [1391],
        "expected_file_names": ["Ömer Şımay 05.03.26 200.000 avans.pdf"],
        "expected_page": 1,
        "expected_version_id": 1391,
    }
    payment_passage = "Vakıfbank İşlem Dekontu: Ömer Şımay hesabına 100.000 TL hakediş avansı tanımlanmıştır. Ödeme onaylanmadı."
    scen3a_wrong_amount = evaluate_hit_grounding_details(
        catalog,
        q_amount_claim,
        [
            {
                "doc_id": 1391,
                "version_id": 1391,
                "file_name": "Ömer Şımay 05.03.26 200.000 avans.pdf",
                "page_number": 1,
                "excerpt": payment_passage,
                "_synthetic_test": True,
                "_location_passages": {1: payment_passage},
            }
        ],
        answer_text="Vakıfbank işlem dekontuna göre Ömer Şımay hesabına 10.000 TL hakediş avansı tanımlanmıştır.",
    )

    # Senaryo 3b: Kaynak "ödeme onaylanmadı", yanıt "ödeme onaylandı" (kutupluluk tersine çevrildi)
    scen3b_polarity_inversion = evaluate_hit_grounding_details(
        catalog,
        q_amount_claim,
        [
            {
                "doc_id": 1391,
                "version_id": 1391,
                "file_name": "Ömer Şımay 05.03.26 200.000 avans.pdf",
                "page_number": 1,
                "excerpt": payment_passage,
                "_synthetic_test": True,
                "_location_passages": {1: payment_passage},
            }
        ],
        answer_text="Vakıfbank işlem dekontuna göre Ömer Şımay hesabına 100.000 TL hakediş avansı tanımlanmış ve ödeme onaylandı.",
    )

    # Senaryo 4a: Sürüm belirlenemiyor (version_id=None, source_id=None) -> aktif sürümle otomatik doldurulmamalı (`unverifiable`)
    scen4a_missing_version = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": None,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 7,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": pdf_page_7_text,
                "_synthetic_test": True,
                "_location_passages": {7: pdf_page_7_text},
            }
        ],
        answer_text="Delme kazık yuvası betonla doldurulur ve her kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
    )

    # Senaryo 4b: Kaynak izi (trace) ilgisiz bir belgeye (doc_id=999) gidiyor -> `version_status = "failed"`
    scen4b_wrong_trace = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": 176,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 7,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": pdf_page_7_text,
                "_synthetic_test": True,
                "_location_passages": {7: pdf_page_7_text},
                "_trace_result": {"trace": {"doc_id": 999, "version_number": 1}, "version_id": 999},
            }
        ],
        answer_text="Delme kazık yuvası betonla doldurulur ve her kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
    )

    # Senaryo 5: Doğru sürüm, doğru sayfa/hücre, dolu alıntı ve doğru iddia -> 5 ölçütün tamamı `passed`
    scen5_all_valid = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": 176,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 7,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": pdf_page_7_text,
                "_synthetic_test": True,
                "_location_passages": {7: pdf_page_7_text},
                "_trace_result": {"trace": {"doc_id": 176, "version_number": 1}, "version_id": 176},
            }
        ],
        answer_text="Delme kazık yuvası betonla doldurulur ve her kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
    )

    # Geriye dönük uyumluluk testleri (Boş alıntı ve yanlış sürüm)
    wrong_version_res = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": 999999,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 7,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": pdf_page_7_text,
                "_synthetic_test": True,
                "_location_passages": {7: pdf_page_7_text},
            }
        ],
    )
    empty_excerpt_res = evaluate_hit_grounding_details(
        catalog,
        q_pdf_page7,
        [
            {
                "doc_id": 176,
                "version_id": 176,
                "file_name": "FORE KAZIK TEKNİK ŞARTNAMESİ.pdf",
                "page_number": 7,
                "section_title": "TANIMLAR / KAYITLAR",
                "excerpt": "",
                "_synthetic_test": True,
                "_location_passages": {7: pdf_page_7_text},
            }
        ],
    )

    all_scenarios = [
        scen1_wrong_page,
        scen2_wrong_excel_cell,
        scen3a_wrong_amount,
        scen3b_polarity_inversion,
        scen4a_missing_version,
        scen4b_wrong_trace,
        scen5_all_valid,
    ]

    return {
        "right_doc_wrong_page": {
            "doc_hit": scen1_wrong_page["doc_hit"],
            "page_hit": scen1_wrong_page["page_hit"],
            "retrieval_status": scen1_wrong_page["retrieval_status"],
            "location_status": scen1_wrong_page["location_status"],
            "excerpt_status": scen1_wrong_page["excerpt_status"],
            "claim_status": scen1_wrong_page["claim_status"],
            "passed": (
                scen1_wrong_page["retrieval_status"] == "passed"
                and scen1_wrong_page["location_status"] == "failed"
                and scen1_wrong_page["excerpt_status"] == "failed"
                and scen1_wrong_page["claim_status"] == "failed"
            ),
        },
        "excel_same_number_wrong_cell": {
            "retrieval_status": scen2_wrong_excel_cell["retrieval_status"],
            "location_status": scen2_wrong_excel_cell["location_status"],
            "excerpt_status": scen2_wrong_excel_cell["excerpt_status"],
            "claim_status": scen2_wrong_excel_cell["claim_status"],
            "passed": (
                scen2_wrong_excel_cell["retrieval_status"] == "passed"
                and scen2_wrong_excel_cell["location_status"] == "failed"
                and scen2_wrong_excel_cell["claim_status"] == "failed"
            ),
        },
        "wrong_amount_claim_rejected": {
            "retrieval_status": scen3a_wrong_amount["retrieval_status"],
            "location_status": scen3a_wrong_amount["location_status"],
            "excerpt_status": scen3a_wrong_amount["excerpt_status"],
            "claim_status": scen3a_wrong_amount["claim_status"],
            "unsupported_numbers": scen3a_wrong_amount["claim_details"].get("unsupported_numbers"),
            "passed": (
                scen3a_wrong_amount["excerpt_status"] == "passed"
                and scen3a_wrong_amount["claim_status"] == "failed"
            ),
        },
        "polarity_inversion_claim_rejected": {
            "retrieval_status": scen3b_polarity_inversion["retrieval_status"],
            "location_status": scen3b_polarity_inversion["location_status"],
            "excerpt_status": scen3b_polarity_inversion["excerpt_status"],
            "claim_status": scen3b_polarity_inversion["claim_status"],
            "polarity_errors": scen3b_polarity_inversion["claim_details"].get("polarity_errors"),
            "passed": (
                scen3b_polarity_inversion["excerpt_status"] == "passed"
                and scen3b_polarity_inversion["claim_status"] == "failed"
            ),
        },
        "missing_version_not_autofilled": {
            "retrieval_status": scen4a_missing_version["retrieval_status"],
            "version_status": scen4a_missing_version["version_status"],
            "passed": (
                scen4a_missing_version["retrieval_status"] == "passed"
                and scen4a_missing_version["version_status"] == "unverifiable"
            ),
        },
        "trace_to_unrelated_doc_rejected": {
            "retrieval_status": scen4b_wrong_trace["retrieval_status"],
            "version_status": scen4b_wrong_trace["version_status"],
            "claim_status": scen4b_wrong_trace["claim_status"],
            "passed": (
                scen4b_wrong_trace["retrieval_status"] == "passed"
                and scen4b_wrong_trace["version_status"] == "failed"
                and scen4b_wrong_trace["claim_status"] == "failed"
            ),
        },
        "all_valid_reference_case": {
            "retrieval_status": scen5_all_valid["retrieval_status"],
            "version_status": scen5_all_valid["version_status"],
            "location_status": scen5_all_valid["location_status"],
            "excerpt_status": scen5_all_valid["excerpt_status"],
            "claim_status": scen5_all_valid["claim_status"],
            "passed": all(
                scen5_all_valid[k] == "passed"
                for k in ("retrieval_status", "version_status", "location_status", "excerpt_status", "claim_status")
            ),
        },
        "same_name_wrong_version": {
            "doc_hit": wrong_version_res["doc_hit"],
            "version_hit": wrong_version_res["version_hit"],
            "passed": wrong_version_res["doc_hit"] is True and wrong_version_res["version_hit"] is False,
        },
        "empty_excerpt_rejected": {
            "doc_hit": empty_excerpt_res["doc_hit"],
            "excerpt_verified": empty_excerpt_res["excerpt_verified"],
            "passed": empty_excerpt_res["excerpt_verified"] is False,
        },
        "fixture_criteria_summary": summarize_grounding_criteria(all_scenarios),
    }


def _evaluate_saved_q01_q03_q15(
    vm: Any,
    sample_specs: list[dict[str, Any]],
    saved_report_path: Path,
) -> dict[str, Any]:
    """Kayıtlı `eg2_pilot_comparison_v2_2026-11-20.json` dosyasındaki Q01, Q03 ve Q15 yanıtlarını yeni 5 aşamalı ölçütle değerlendirir."""
    from services.answer_validation import summarize_grounding_criteria

    if not saved_report_path.exists():
        return {"available": False, "path": str(saved_report_path), "items": []}

    try:
        raw = json.loads(saved_report_path.read_text(encoding="utf-8"))
        saved_queries = {
            str(it.get("id")): it
            for it in ((raw.get("application_and_resilience") or {}).get("application_queries") or [])
            if it.get("id")
        }
    except Exception as exc:
        return {"available": False, "path": str(saved_report_path), "error": str(exc), "items": []}

    spec_by_id = {str(q["id"]): q for q in sample_specs}
    evaluated_items: list[dict[str, Any]] = []
    for qid in ("Q01", "Q03", "Q15"):
        sq = saved_queries.get(qid)
        q_spec = dict(spec_by_id.get(qid) or {})
        if not sq or not q_spec:
            continue
        top_cit = dict(sq.get("top_citation") or {})
        if not top_cit.get("excerpt") and top_cit.get("excerpt_preview"):
            top_cit["excerpt"] = top_cit["excerpt_preview"]
        ans_preview = str((sq.get("answer_claim_alignment") or {}).get("answer_preview") or "")
        grounding = evaluate_hit_grounding_details(
            vm.engine.catalog,
            q_spec,
            [top_cit] if top_cit.get("doc_id") else [],
            answer_text=ans_preview,
            source_vm=vm.source_vm,
        )
        evaluated_items.append(
            {
                "id": qid,
                "evaluation_mode": "saved_report_v2",
                "provider_used": sq.get("provider_used"),
                "top_citation": top_cit,
                "answer_preview_evaluated": ans_preview,
                "grounding": grounding,
            }
        )

    return {
        "available": True,
        "source_file": str(saved_report_path),
        "items": evaluated_items,
        "criteria_summary": summarize_grounding_criteria(evaluated_items),
    }


def verify_application_flow_and_resilience(profile_name: str = "pilot_eg2") -> dict[str, Any]:
    """Gerçek uygulama akışından kaynak açma, sağlayıcıya giden alıntı, Gemini/yerel yanıt uyumu ve dayanıklılık doğrulamaları.

    Kayıtlı sonuçtan yapılan Q01/Q03/Q15 değerlendirmesini ve yeni canlı (fresh live) koşumu ayrı ayrı raporlar.
    """
    import hashlib
    from services.answer_validation import summarize_grounding_criteria
    from viewmodels.main_viewmodel import MainViewModel

    prof = resolve_runtime_profile(profile_name=profile_name)
    vm = MainViewModel(
        allowed_roots=archive_roots(),
        db_path=Path(prof["db_path"]),
        qdrant_path=Path(prof["qdrant_path"]),
        collection_name=prof["collection_name"],
        embedding_model=prof["embedding_model"],
        profile_name=prof["profile_name"],
    )
    try:
        sample_q_ids = ["Q01", "Q03", "Q15"]
        sample_specs: list[dict[str, Any]] = []
        expected_claims_map = {
            "Q01": ["delme kazık", "kazık numarası", "kot", "çap"],
            "Q03": ["bentonit", "yoğunluk", "viskozite"],
            "Q15": ["10.04.2013", "04.11.2013", "kalibrasyon"],
        }
        for q in PILOT_EG2_EVAL_QUESTIONS:
            if q["id"] in sample_q_ids:
                qc = dict(q)
                qc["expected_claims"] = expected_claims_map.get(q["id"], [])
                sample_specs.append(qc)

        # A) Önceki kayıtlı rapordan (v2) Q01, Q03, Q15 değerlendirmesi
        saved_v2_path = ROOT / "reports" / "eg2_pilot_comparison_v2_2026-11-20.json"
        saved_evaluation = _evaluate_saved_q01_q03_q15(vm, sample_specs, saved_v2_path)

        # B) Yeni canlı (fresh live) Gemini / yerel uygulama koşumu
        app_queries_report: list[dict[str, Any]] = []
        cloud_readiness = vm.engine.provider.cloud_readiness()
        cloud_ready = bool(cloud_readiness.get("ready"))

        for q_spec in sample_specs:
            q_text = q_spec["question"]
            ans = vm.query_vm.ask(q_text, prefer_cloud=cloud_ready, top_k=5)
            citations = ans.get("citations", [])
            expected_ids = set(q_spec.get("expected_doc_ids") or [])
            matched_cit = next(
                (c for c in citations if c.get("doc_id") in expected_ids),
                citations[0] if citations else {},
            )
            top_cit = matched_cit
            opened_source = None
            trace_info = None
            # KURAL: Atıfta version_id yoksa sadece level+source_id üzerinden katalogdan çöz; aktif sürümle otomatik doldurma!
            doc_id = int(top_cit["doc_id"]) if top_cit.get("doc_id") else None
            ver_id = top_cit.get("version_id")
            if doc_id and ver_id is None and top_cit.get("level") and top_cit.get("source_id"):
                tbl = {1: "document_profiles", 2: "section_profiles", 3: "chunks"}.get(int(top_cit["level"]))
                if tbl:
                    r_ver = vm.engine.catalog._conn.execute(
                        f"SELECT version_id FROM {tbl} WHERE id = ? AND doc_id = ?",
                        (int(top_cit["source_id"]), doc_id),
                    ).fetchone()
                    if r_ver and r_ver["version_id"] is not None:
                        ver_id = int(r_ver["version_id"])

            if doc_id and ver_id is not None:
                opened_source = vm.source_vm.source(doc_id, int(ver_id))
            if top_cit.get("level") and top_cit.get("source_id"):
                try:
                    cit_lvl = int(top_cit["level"])
                    cit_sk = top_cit.get("source_kind") or ("chunk" if cit_lvl == 3 else None)
                    trace_info = vm.source_vm.trace(cit_lvl, int(top_cit["source_id"]), source_kind=cit_sk)
                except Exception as exc:
                    trace_info = {"error": str(exc)}

            excerpt_txt = str(top_cit.get("excerpt") or top_cit.get("snippet") or "").strip()
            extraction = (opened_source or {}).get("extraction") or {}
            full_doc_txt = str(extraction.get("full_text") or "")
            answer_text = str(ans.get("answer_text") or "").strip()
            provider_used = str(ans.get("provider_used") or "")

            grounding_check = evaluate_hit_grounding_details(
                vm.engine.catalog,
                q_spec,
                [
                    {
                        "doc_id": c.get("doc_id"),
                        "version_id": c.get("version_id"),
                        "file_name": c.get("file_name"),
                        "page_number": c.get("page_number"),
                        "section_id": c.get("section_id"),
                        "section_title": c.get("section_title"),
                        "level": c.get("level"),
                        "source_id": c.get("source_id"),
                        "source_kind": c.get("source_kind") or ("chunk" if int(c.get("level") or 0) == 3 and c.get("source_id") else None),
                        "excerpt": str(c.get("excerpt") or c.get("snippet") or "").strip(),
                    }
                    for c in citations
                    if c.get("doc_id")
                ],
                answer_text=answer_text,
                source_vm=vm.source_vm,
            )

            trace_payload = (trace_info or {}).get("trace") if isinstance(trace_info, dict) else None
            trace_ver_id = (trace_info or {}).get("version_id") if isinstance(trace_info, dict) else None

            app_queries_report.append(
                {
                    "id": q_spec["id"],
                    "evaluation_mode": "fresh_live_run",
                    "question": q_text,
                    "provider_used": provider_used,
                    "status": ans.get("status"),
                    "citations_count": len(citations),
                    "retrieval_status": dict(vm.engine.retrieval_service.last_retrieval_status),
                    "top_citation": {
                        "doc_id": top_cit.get("doc_id"),
                        "version_id": ver_id,
                        "file_name": top_cit.get("file_name"),
                        "page_number": top_cit.get("page_number"),
                        "section_id": top_cit.get("section_id"),
                        "section_title": top_cit.get("section_title"),
                        "level": top_cit.get("level"),
                        "source_id": top_cit.get("source_id"),
                        "excerpt_non_empty": bool(excerpt_txt),
                        "excerpt_char_len": len(excerpt_txt),
                        "excerpt_sha256": hashlib.sha256(excerpt_txt.encode("utf-8")).hexdigest()[:16] if excerpt_txt else None,
                        "excerpt_preview": excerpt_txt[:160],
                    },
                    "grounding": grounding_check,
                    "opened_source_ok": bool(opened_source and opened_source.get("source_available")),
                    "opened_document_path": (opened_source or {}).get("file_path"),
                    "opened_source_kind": (opened_source or {}).get("source_kind"),
                    "opened_version_number": ((opened_source or {}).get("version") or {}).get("version_number"),
                    "opened_content_sha256": hashlib.sha256(full_doc_txt.encode("utf-8")).hexdigest()[:16] if full_doc_txt else None,
                    "trace_resolved": trace_info is not None and not (isinstance(trace_info, dict) and trace_info.get("error")),
                    "trace_doc_id": (trace_payload or {}).get("doc_id") if isinstance(trace_payload, dict) else None,
                    "trace_version_id": trace_ver_id,
                    "trace_matches_expected_doc_and_version": (
                        isinstance(trace_payload, dict)
                        and int(trace_payload.get("doc_id") or 0) == int(doc_id or -1)
                        and (ver_id is None or int(trace_ver_id or 0) == int(ver_id))
                    ),
                    "answer_claim_alignment": {
                        "answer_non_empty": bool(answer_text),
                        "answer_preview": answer_text[:240],
                        "claim_status": grounding_check.get("claim_status"),
                        "claim_details": grounding_check.get("claim_details"),
                        "aligned_with_source_passage": grounding_check.get("claim_status") == "passed",
                    },
                }
            )

        # 2) Tanılayıcı negatif ve pozitif kabul senaryoları (Madde 3 tablosundaki 5 senaryo dahil)
        diagnostic_checks = run_diagnostic_grounding_checks(vm.engine.catalog)

        # 3) Aynı boyutlu (768d) yanlış model ve aynı etiketli yanlış digest koruması
        try:
            vm.engine.vector_store.validate_model_compatibility(
                incoming_model="embeddinggemma:latest",
                vector_dim=768,
            )
            wrong_model_check = {"blocked": False, "error": None}
        except RuntimeError as exc:
            wrong_model_check = {"blocked": True, "error": str(exc)}

        try:
            vm.engine.vector_store.validate_model_compatibility(
                incoming_model="embeddinggemma-2:270m",
                vector_dim=768,
                incoming_digest="0000000000000000000000000000000000000000000000000000000000000000",
            )
            wrong_digest_check = {"blocked": False, "error": None}
        except RuntimeError as exc:
            wrong_digest_check = {"blocked": True, "error": str(exc)}

        # 4) Ollama kapalıyken (offline) sorgu atıldığında lexical fallback durumunun açıkça dönmesi
        orig_url = vm.engine.ollama.base_url
        vm.engine.ollama.base_url = "http://127.0.0.1:65530"
        try:
            _ = vm.engine.search_multi_level(sample_specs[0]["question"], top_k=3)
            offline_status = dict(vm.engine.retrieval_service.last_retrieval_status)
        finally:
            vm.engine.ollama.base_url = orig_url

        return {
            "application_query": app_queries_report[0] if app_queries_report else {},
            "application_queries": app_queries_report,
            "fresh_live_criteria_summary": summarize_grounding_criteria(app_queries_report),
            "saved_v2_evaluation": saved_evaluation,
            "cloud_provider_readiness": cloud_readiness,
            "diagnostic_grounding_checks": diagnostic_checks,
            "same_dim_wrong_model_protection": wrong_model_check,
            "same_tag_wrong_digest_protection": wrong_digest_check,
            "offline_ollama_fallback_status": offline_status,
        }
    finally:
        if hasattr(vm.engine, "close"):
            vm.engine.close()


def measure_index_footprint_and_throughput(profile_name: str = "pilot_eg2") -> dict[str, Any]:
    import os

    prof = resolve_runtime_profile(profile_name=profile_name)
    db_file = Path(prof["db_path"])
    qdrant_dir = Path(prof["qdrant_path"])

    db_bytes = db_file.stat().st_size if db_file.exists() else 0
    wal_file = Path(str(db_file) + "-wal")
    if wal_file.exists():
        db_bytes += wal_file.stat().st_size

    qdrant_bytes = 0
    if qdrant_dir.exists():
        for p in qdrant_dir.rglob("*"):
            if p.is_file():
                qdrant_bytes += p.stat().st_size

    rss_mb = 0.0
    try:
        import psutil
        process = psutil.Process(os.getpid())
        rss_mb = round(process.memory_info().rss / (1024 * 1024), 2)
    except Exception:
        pass

    return {
        "sqlite_db_bytes": db_bytes,
        "sqlite_db_mb": round(db_bytes / (1024 * 1024), 2),
        "qdrant_dir_bytes": qdrant_bytes,
        "qdrant_dir_mb": round(qdrant_dir / (1024 * 1024), 2) if isinstance(qdrant_dir, (int, float)) else round(qdrant_bytes / (1024 * 1024), 2),
        "total_index_bytes": db_bytes + qdrant_bytes,
        "total_index_mb": round((db_bytes + qdrant_bytes) / (1024 * 1024), 2),
        "evaluator_peak_rss_mb": rss_mb,
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="EmbeddingGemma-2 pilot karşılaştırma ve kabul testi.")
    parser.add_argument("--legacy-profile", default="pilot_legacy")
    parser.add_argument("--candidate-profile", default="pilot_eg2")
    parser.add_argument("--only-profile", default="", help="Sadece tek bir profili değerlendirip ara dosyaya kaydet.")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--output",
        default=str(ROOT / "reports" / "eg2_pilot_comparison_v3_2026-11-20.json"),
    )
    args = parser.parse_args()

    out_dir = Path(args.output).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    legacy_cache = out_dir / f"eval_{args.legacy_profile}.json"
    cand_cache = out_dir / f"eval_{args.candidate_profile}.json"

    if args.only_profile:
        target_cache = out_dir / f"eval_{args.only_profile}.json"
        print(f"[Tek Profil] Değerlendiriliyor: {args.only_profile} ...", flush=True)
        rep = evaluate_profile_questions(args.only_profile, top_k=args.top_k, cache_path=target_cache)
        print(
            f"[Tamamlandı] {args.only_profile}: hybrid_top5={rep['hybrid_top5_count']}/{rep['total_questions']} "
            f"dense_top5={rep['dense_top5_count']}/{rep['total_questions']} "
            f"p50={rep['warm_query_p50_ms']}ms p95={rep['warm_query_p95_ms']}ms -> {target_cache}",
            flush=True,
        )
        return 0

    print(f"[1/4] Eski profil değerlendiriliyor / zenginleştiriliyor: {args.legacy_profile} ...", flush=True)
    legacy_rep = evaluate_profile_questions(args.legacy_profile, top_k=args.top_k, cache_path=legacy_cache)

    print(f"[2/4] Aday profil değerlendiriliyor / zenginleştiriliyor: {args.candidate_profile} ...", flush=True)
    cand_rep = evaluate_profile_questions(args.candidate_profile, top_k=args.top_k, cache_path=cand_cache)

    print("[3/4] Profiller karşılaştırılıyor ve uygulama/dayanıklılık akışları doğrulanıyor ...", flush=True)
    comparison = compare_profiles(legacy_rep, cand_rep)
    app_verification = verify_application_flow_and_resilience(args.candidate_profile)
    legacy_footprint = measure_index_footprint_and_throughput(args.legacy_profile)
    candidate_footprint = measure_index_footprint_and_throughput(args.candidate_profile)

    full_report = {
        "comparison": comparison,
        "application_and_resilience": app_verification,
        "footprint": {
            "legacy": legacy_footprint,
            "candidate": candidate_footprint,
        },
        "legacy_full": legacy_rep,
        "candidate_full": cand_rep,
    }

    out_path = Path(args.output)
    out_path.write_text(json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[4/4] Rapor kaydedildi: {out_path}", flush=True)
    print(json.dumps({
        "comparison": comparison,
        "footprint": full_report["footprint"],
        "application_and_resilience": app_verification,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



