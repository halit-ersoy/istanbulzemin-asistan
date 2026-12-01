"""İstanbulzemin AI — Antigravity CLI ve Komut Satırı Yönetim Arayüzü.

Kullanım:
  python -m views.cli_view ask "soru..." [--provider cloud|local] [--allow-cloud] [--db yol] [--top-k 5]
  python -m views.cli_view research "soru..." [--provider cloud|local] [--allow-cloud] [--max-steps 5] [--db yol]
  python -m views.cli_view relations [--link-all] [--project KOD] [--entity AD] [--db yol]
  python -m views.cli_view scan "C:\\klasor\\yolu"
  python -m views.cli_view status [--db yol]
  python -m views.cli_view salary --doc-id 1 [--inflation 0.35] [--db yol]
  python -m views.cli_view serve [--port 8000]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Optional

# Windows konsol Unicode uyumluluğu
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from viewmodels.main_viewmodel import MainViewModel


def get_default_vm(
    target_root: Path | str = ".",
    db_path: Optional[str] = None,
    allow_cloud: Optional[bool] = None,
    allow_confidential_cloud: Optional[bool] = None,
    gemini_backend: Optional[str] = None,
    profile: Optional[str] = None,
    allow_unrestricted_paths: Optional[bool] = None,
) -> MainViewModel:
    project = Path(__file__).resolve().parents[1]
    from models.settings_model import archive_roots, resolve_runtime_profile
    roots = archive_roots()
    explicit_db: Optional[Path] = None
    if db_path:
        cand = Path(db_path)
        explicit_db = cand if cand.is_absolute() else (project / cand).resolve()

    prof = resolve_runtime_profile(profile_name=profile, db_path=explicit_db)
    resolved_db = Path(prof["db_path"])
    effective_profile_name = profile if profile else (
        prof["profile_name"] if prof["profile_name"] not in {"custom", "default", "memory"} else None
    )

    cloud_enabled = (
        allow_cloud
        if allow_cloud is not None
        else os.getenv("ISTANBULZEMIN_ALLOW_CLOUD", "1") == "1"
    )
    confidential_cloud_enabled = (
        allow_confidential_cloud
        if allow_confidential_cloud is not None
        else os.getenv("ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", "1") == "1"
    )
    unrestricted_paths_enabled = (
        allow_unrestricted_paths
        if allow_unrestricted_paths is not None
        else os.getenv("ISTANBULZEMIN_UNRESTRICTED_PATHS", "1") == "1"
    )
    vm = MainViewModel(
        allowed_roots=roots,
        db_path=resolved_db,
        qdrant_path=prof["qdrant_path"],
        collection_name=prof["collection_name"],
        embedding_model=prof["embedding_model"],
        profile_name=effective_profile_name,
        allow_cloud_for_internal=cloud_enabled,
        allow_cloud_for_confidential=confidential_cloud_enabled,
        allow_unrestricted_paths=unrestricted_paths_enabled,
    )
    if gemini_backend:
        vm.engine.provider.gemini_backend = gemini_backend
    return vm


def cli_ask(
    question: str,
    provider: str = "local",
    top_k: int = 5,
    db_path: Optional[str] = None,
    allow_cloud: Optional[bool] = None,
    allow_confidential_cloud: Optional[bool] = None,
    gemini_backend: Optional[str] = None,
    profile: Optional[str] = None,
) -> None:
    vm = get_default_vm(
        db_path=db_path,
        allow_cloud=allow_cloud,
        allow_confidential_cloud=allow_confidential_cloud,
        gemini_backend=gemini_backend,
        profile=profile,
    )
    prefer_cloud = (provider.lower() != "local")
    try:
        cloud_info = vm.engine.provider.cloud_readiness()
        print(f"\n🔍 Soru Araştırılıyor: {question}")
        if prefer_cloud:
            print(f"Mod: 🌟 Gemini Bulut ({cloud_info.get('active_backend')} · {cloud_info.get('model')})")
            if not vm.security_policy.allow_cloud_for_internal:
                print("⚠️  Not: Kurum içi belgeler için bulut aktarımı kapalı (--allow-cloud veya ISTANBULZEMIN_ALLOW_CLOUD=1 yok); yerel model kullanılacak.")
        else:
            print("Mod: 🖥️ Ollama Qwen3 (Yerel)")
        print()

        res = vm.query_vm.ask(question=question, top_k=top_k, prefer_cloud=prefer_cloud)
        print(f"Kullanılan Sağlayıcı: {res.get('provider_used')}")
        if vm.engine.provider.last_cloud_backend and res.get("provider_used") == "cloud_gemini":
            print(f"Bulut Arka Ucu      : {vm.engine.provider.last_cloud_backend} ({cloud_info.get('model')})")
        print("=" * 70)
        print("  CEVAP:")
        print("=" * 70)
        print(res.get("answer_text", "(Cevap üretilemedi)"))
        print("\n" + "=" * 70)
        print("  KAYNAK VE KANITLAR:")
        print("=" * 70)
        citations = res.get("citations", [])
        if citations:
            for c in citations:
                loc = f"Sayfa: {c.get('page_number') or '-'}"
                if c.get("section_title"):
                    loc += f" | Bölüm: {c.get('section_title')}"
                print(f"  • {c.get('file_name')} ({loc}) [Skor: {c.get('score')}]")
        else:
            print("  (Doğrudan eşleşen kanıt bulunamadı)")

        if res.get("warnings"):
            print("\n⚠️ Uyarılar / Arama Modu Notları:")
            for w in res["warnings"]:
                print(f"  - {w}")

        if res.get("security_notes"):
            print("\n🛡️ Güvenlik Notları:")
            for sn in res["security_notes"]:
                print(f"  - {sn}")
        print()
    finally:
        vm.close()


def cli_research(
    query: str,
    provider: str = "local",
    max_steps: int = 5,
    db_path: Optional[str] = None,
    allow_cloud: Optional[bool] = None,
    allow_confidential_cloud: Optional[bool] = None,
    gemini_backend: Optional[str] = None,
    profile: Optional[str] = None,
) -> None:
    vm = get_default_vm(
        db_path=db_path,
        allow_cloud=allow_cloud,
        allow_confidential_cloud=allow_confidential_cloud,
        gemini_backend=gemini_backend,
        profile=profile,
    )
    prefer_cloud = (provider.lower() != "local")
    try:
        cloud_info = vm.engine.provider.cloud_readiness()
        print(f"\n🧭 Planlı Araştırma Başlatılıyor: {query}")
        if prefer_cloud:
            print(f"Mod: 🌟 Gemini Bulut ({cloud_info.get('active_backend')} · {cloud_info.get('model')})")
            if not vm.security_policy.allow_cloud_for_internal:
                print("⚠️  Not: Kurum içi belgeler için bulut aktarımı kapalı (--allow-cloud yok); yerel model kullanılacak.")
        else:
            print("Mod: 🖥️ Ollama Qwen3 (Yerel)")
        print()

        res = vm.query_vm.research(query=query, max_steps=max_steps, prefer_cloud=prefer_cloud)
        print(f"Strateji : {res.get('strategy')} | Adım: {res.get('total_steps')} | Süre: {res.get('execution_time_ms')} ms")
        print("=" * 70)
        print("  ARAŞTIRMA SENTEZİ:")
        print("=" * 70)
        print(res.get("final_synthesis", "(Sentez üretilemedi)"))

        steps = res.get("steps_executed", [])
        if steps:
            print("\n" + "=" * 70)
            print("  YÜRÜTÜLEN ADIMLAR:")
            print("=" * 70)
            for s in steps:
                print(f"  {s.get('step_index')}. {s.get('action')} -> {s.get('findings')}")

        sources = res.get("sources_cited", [])
        print("\n" + "=" * 70)
        print("  KAYNAK VE KANITLAR:")
        print("=" * 70)
        if sources:
            for src in sources:
                print(f"  • {src.get('file_name')} (Seviye {src.get('level')}, ID {src.get('doc_id')})")
        else:
            print("  (Doğrudan eşleşen kanıt bulunamadı)")

        if res.get("warnings"):
            print("\n⚠️ Arama / Sistem Uyarıları:")
            for w in res["warnings"]:
                print(f"  - {w}")

        if res.get("unresolved_questions"):
            print("\n⚠️ Eksik / Çözümlenmemiş Noktalar:")
            for uq in res["unresolved_questions"]:
                print(f"  - {uq}")
        print()
    finally:
        vm.close()


def cli_scan(
    directory_path: str,
    db_path: Optional[str] = None,
    pdf_backend: Optional[str] = None,
    link_relations: bool = False,
    fast: bool = False,
    profile: Optional[str] = None,
) -> None:
    p = Path(directory_path).resolve()
    if not p.exists():
        print(f"❌ Hata: Belirtilen klasör yolu bulunamadı: {p}")
        return

    project = Path(__file__).resolve().parents[1]
    from models.settings_model import archive_roots, resolve_runtime_profile
    roots: list[Path] = []
    seen_roots: set[str] = set()
    for root in [*archive_roots(), p]:
        key = str(Path(root).resolve()).lower()
        if key not in seen_roots:
            seen_roots.add(key)
            roots.append(Path(root).resolve())

    explicit_db: Optional[Path] = None
    if db_path:
        cand = Path(db_path)
        explicit_db = cand if cand.is_absolute() else (project / cand).resolve()

    prof = resolve_runtime_profile(profile_name=profile, db_path=explicit_db)
    resolved_db = Path(prof["db_path"])

    vm = MainViewModel(
        allowed_roots=roots,
        db_path=resolved_db,
        qdrant_path=prof["qdrant_path"],
        collection_name=prof["collection_name"],
        embedding_model=prof["embedding_model"],
        profile_name=prof["profile_name"],
    )
    try:
        if pdf_backend:
            vm.engine.structure_service.pdf_backend = pdf_backend
        import time as _time
        print(f"\n🚀 Arşiv Taranıyor: {p}")
        print(f"   Aktif Profil    : {prof['profile_name']}")
        print(f"   Katalog DB      : {resolved_db}")
        print(f"   Qdrant Hedefi   : {prof['qdrant_path']} ({prof['collection_name']})")
        print(f"   PDF Arka Ucu    : {vm.engine.structure_service.pdf_backend}")
        print(
            f"   Vektör Modu     : {'Hızlı Yerel 512d (--fast)' if fast else f'Ollama Embedding ({vm.engine.ollama.embedding_model})'}"
        )
        print("Lütfen bekleyiniz (önce klasör envanteri çıkarılıyor)...\n", flush=True)

        start_ts = _time.monotonic()
        last_print_ts = 0.0

        def _on_progress(idx: int, total: int, rec: Any) -> None:
            nonlocal last_print_ts
            now = _time.monotonic()
            if idx == 1 or idx == total or idx % 25 == 0 or (now - last_print_ts) >= 2.0:
                last_print_ts = now
                pct = (idx / total * 100.0) if total else 100.0
                elapsed = max(0.1, now - start_ts)
                eta_sec = int((elapsed / idx) * (total - idx)) if idx > 0 and total > idx else 0
                eta_txt = f"kalan ~{eta_sec // 60}dk {eta_sec % 60}sn" if eta_sec >= 60 else f"kalan ~{eta_sec}sn"
                print(
                    f"  [{idx}/{total}] %{pct:5.1f} | {rec.health_status.value:11s} | {eta_txt} | {rec.name}",
                    flush=True,
                )

        report = vm.scan_vm.run_archive_scan(
            [p],
            progress_callback=_on_progress,
            use_remote_embeddings=not fast,
        )
        print("=" * 70)
        print("  TARAMA SONUÇLARI:")
        print("=" * 70)
        print(f"  Toplam Dosya         : {report.get('total_files', 0):,} adet")
        print(f"  Toplam Boyut         : {round(report.get('total_size_bytes', 0) / (1024*1024), 2):,} MB")
        print(f"  Sağlıklı Okunabilir  : %{round(report.get('supported_accessible_ratio', 1.0) * 100, 1)}")
        print(f"  Kategoriler          : {report.get('by_category', {})}")
        print(f"  Sağlık Dağılımı      : {report.get('by_health_status', {})}")
        print(f"  Sorunlu Dosya Sayısı : {report.get('problematic_file_count', 0)}")
        if link_relations:
            rel_summary = vm.engine.link_all_relations()
            print(f"  İlişki Grafı         : {rel_summary.get('total_relations', 0)} ilişki ({rel_summary.get('documents_linked', 0)} belge)")
        cat = vm.engine.catalog.get_catalog_stats()
        print(f"  Katalog İndeksli     : {cat.get('indexed_documents', 0)}/{cat.get('total_documents', 0)} belge | {cat.get('total_chunks', 0)} parça | {cat.get('total_cells', 0)} hücre")
        print("=" * 70)
        print("✅ Belgeler kataloğa ve FTS5 indekslerine başarıyla işlendi.\n")
    finally:
        vm.close()


def cli_status(db_path: Optional[str] = None, profile: Optional[str] = None) -> None:
    vm = get_default_vm(db_path=db_path, profile=profile)
    try:
        status = vm.get_system_status()
        cloud = status.get("cloud_provider", {})
        vec = status.get("vector_store", {})
        print("=" * 70)
        print("  İSTANBULZEMİN AI — ANTIGRAVITY SİSTEM DURUMU")
        print("=" * 70)
        print(f"  Mimari            : {status.get('architecture')}")
        print(f"  Aktif Profil      : {status.get('profile_name')}")
        print(f"  Katalog DB        : {status.get('db_path')}")
        print(f"  Qdrant Konumu     : {status.get('qdrant_path')} ({status.get('collection_name')})")
        print(f"  Embedding Modeli  : {status.get('embedding_model')} (hazır={'evet' if status.get('embedding_ready') else 'hayır'}, boyut={vec.get('vector_dim')})")
        print(f"  İndeks Modeli     : {vec.get('embedding_model') or '(etiketsiz)'} · nokta={vec.get('points_count', 0)}")
        print(f"  Ollama Yerel Model: {'✅ Çevrimiçi' if status.get('ollama_online') else '❌ Çevrimdışı (Kapalı)'}")
        if cloud.get("ready"):
            print(f"  Gemini Bulut      : ✅ Hazır ({cloud.get('active_backend')} · {cloud.get('model')})")
        else:
            print("  Gemini Bulut      : ❌ Yapılandırılmamış (GEMINI_API_KEY veya agy.exe yok)")
        print(f"  Kurum İçi Bulut   : {'Açık' if status.get('allow_cloud_for_internal') else 'Kapalı (varsayılan)'}")
        print(f"  Gizli Veri Bulut  : {'Açık' if status.get('allow_cloud_for_confidential') else 'Kapalı (varsayılan)'}")
        cat = status.get("catalog", {})
        print(f"  Kayıtlı Belgeler  : {cat.get('total_documents', 0)} adet")
        print(f"  İndeksli Belgeler : {cat.get('indexed_documents', 0)} adet")
        print(f"  Toplam Parça      : {cat.get('total_chunks', 0)} chunk")
        print(f"  Toplam Hücre      : {cat.get('total_cells', 0)} cell")
        print(f"  İşlem Görevleri   : {cat.get('total_processing_jobs', 0)} job")
        print("=" * 70 + "\n")
    finally:
        vm.close()


def cli_salary(doc_id: int, inflation: float, bonus: float, db_path: Optional[str] = None) -> None:
    vm = get_default_vm(db_path=db_path)
    try:
        print(f"\n📈 Belge ID #{doc_id} İçin Maaş & Maliyet Simülasyonu Hesaplanıyor...")
        res = vm.query_vm.simulate_salary_raise(
            doc_id=doc_id,
            inflation_rate=inflation,
            senior_roles_bonus=bonus,
        )
        print("=" * 70)
        print("  SİMÜLASYON RAPORU:")
        print("=" * 70)
        if res.get('error'):
            print(res['error'])
            return
        totals = res.get('summary_totals', {})
        print(f"  Toplam Personel: {res.get('personnel_count', 0)}")
        print(f"  Eski toplam maaş: {totals.get('old_total_gross_salary', 0):,.2f} TL")
        print(f"  Yeni toplam maaş: {totals.get('new_total_gross_salary', 0):,.2f} TL")
        print(f"  Aylık ek maliyet: {totals.get('additional_monthly_company_cost', 0):,.2f} TL")
        print(f"  Yıllık ek maliyet: {totals.get('additional_annual_company_cost', 0):,.2f} TL")
        print("  Sonuçlar seçilen varsayımlara bağlı bir projeksiyondur.")
        print("=" * 70 + "\n")
    finally:
        vm.close()


def cli_relations(
    link_all: bool = False,
    project_code: Optional[str] = None,
    entity_query: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    vm = get_default_vm(db_path=db_path)
    try:
        print("=" * 70)
        print("  İSTANBULZEMİN AI — FAZ 7 İLİŞKİ GRAFI & TUTARSIZLIK DENETİMİ")
        print("=" * 70)
        if link_all:
            summary = vm.engine.link_all_relations()
            print(f"  Bağlanan Belge  : {summary.get('documents_linked', 0)}")
            print(f"  Toplam İlişki   : {summary.get('total_relations', 0)}")
            print(f"  Proje Kodları   : {summary.get('project_codes') or '(Yok)'}")
        if project_code:
            net = vm.query_vm.get_project_graph(project_code)
            print(f"\n  Proje Ekosistemi: {net.get('project_code')} ({net.get('total_documents', 0)} belge)")
            for d in net.get("documents", []):
                print(f"    • [{d.get('doc_id')}] {d.get('file_name')} ({d.get('category')})")
            discs = net.get("discrepancies", [])
            if discs:
                print(f"\n  ⚠️ Çapraz Tutarsızlıklar ({len(discs)}):")
                for disc in discs:
                    print(f"    - [{disc.get('severity')}] {disc.get('issue_type')}: {disc.get('detail')}")
            else:
                print("\n  ✅ Çapraz belge tutarsızlığı tespit edilmedi.")
        if entity_query:
            matches = vm.engine.relation_service.find_documents_by_entity(entity_query)
            print(f"\n  Varlık Taraması ('{entity_query}'): {len(matches)} belge")
            for m in matches:
                print(f"    • [{m.get('doc_id')}] {m.get('file_name')} -> {', '.join(m.get('matched_keys', []))}")
        if not (link_all or project_code or entity_query):
            rels = vm.engine.catalog.get_all_relations()
            print(f"  Kayıtlı Toplam İlişki: {len(rels)}")
            for r in rels[:20]:
                print(f"    • doc#{r.get('source_doc_id')} -[{r.get('relation_type')}]-> {r.get('relation_key')}")
        print("=" * 70 + "\n")
    finally:
        vm.close()


def main() -> None:
    default_provider = os.getenv("ISTANBULZEMIN_DEFAULT_PROVIDER", "local").strip().lower()
    if default_provider not in {"cloud", "local"}:
        default_provider = "local"

    parser = argparse.ArgumentParser(
        prog="antigravity",
        description="İstanbulzemin AI — Antigravity Kurumsal Geoteknik Araştırma ve Arşiv Asistanı CLI",
    )
    subparsers = parser.add_subparsers(dest="command", help="Alt komutlar")

    # ask
    ask_p = subparsers.add_parser("ask", help="Arşive soru sorar ve kanıtlarıyla cevaplar")
    ask_p.add_argument("question", type=str, help="Araştırılacak soru")
    ask_p.add_argument("--provider", type=str, default=default_provider, choices=["cloud", "local"], help="Model seçimi (cloud: Gemini, local: Ollama)")
    ask_p.add_argument("--top-k", type=int, default=5, help="Dönecek maksimum kanıt sayısı")
    ask_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")
    ask_p.add_argument("--profile", type=str, default=None, help="Çalışma profili adı (embedding-profile.json)")
    ask_p.add_argument("--allow-cloud", action="store_true", help="Kurum içi (INTERNAL) belgeler için bulut aktarımını aç")
    ask_p.add_argument("--allow-confidential-cloud", action="store_true", help="Özel/gizli (CONFIDENTIAL) ve PII içeren veriler için de bulut aktarımını aç")
    ask_p.add_argument("--gemini-backend", type=str, default=None, choices=["auto", "rest", "antigravity_cli"], help="Gemini arka ucu seçimi")

    # research
    res_p = subparsers.add_parser("research", help="Faz 5 Research Agent ile planlı çok adımlı araştırma yapar")
    res_p.add_argument("query", type=str, help="Araştırma sorusu")
    res_p.add_argument("--provider", type=str, default=default_provider, choices=["cloud", "local"], help="Model seçimi (cloud: Gemini, local: Ollama)")
    res_p.add_argument("--max-steps", type=int, default=5, help="Maksimum araştırma adımı")
    res_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")
    res_p.add_argument("--profile", type=str, default=None, help="Çalışma profili adı (embedding-profile.json)")
    res_p.add_argument("--allow-cloud", action="store_true", help="Kurum içi (INTERNAL) belgeler için bulut aktarımını aç")
    res_p.add_argument("--allow-confidential-cloud", action="store_true", help="Özel/gizli (CONFIDENTIAL) ve PII içeren veriler için de bulut aktarımını aç")
    res_p.add_argument("--gemini-backend", type=str, default=None, choices=["auto", "rest", "antigravity_cli"], help="Gemini arka ucu seçimi")

    # relations
    rel_p = subparsers.add_parser("relations", help="Faz 7 bilgi grafı ilişkilerini kurar ve çapraz tutarsızlıkları denetler")
    rel_p.add_argument("--link-all", action="store_true", help="Tüm indekslenmiş belgelerin ilişkilerini çıkar/güncelle")
    rel_p.add_argument("--project", type=str, default=None, help="Proje kodu ekosistemi ve tutarsızlık raporu")
    rel_p.add_argument("--entity", type=str, default=None, help="Varlık adına göre ilişkili belgeleri listele")
    rel_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")

    # scan
    scan_p = subparsers.add_parser("scan", help="Belirtilen klasörü veya arşivi tarar ve indeksler")
    scan_p.add_argument("path", type=str, help="Taranacak dizin yolu")
    scan_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")
    scan_p.add_argument("--profile", type=str, default=None, help="Çalışma profili adı (embedding-profile.json)")
    scan_p.add_argument("--pdf-backend", type=str, default=None, choices=["native", "auto", "docling"], help="PDF çıkarıcı arka ucu (hızlı toplu indeks için native önerilir)")
    scan_p.add_argument("--link-relations", action="store_true", help="Tarama sonrası Faz 7 belge ilişkilerini otomatik kur")
    scan_p.add_argument("--fast", action="store_true", help="Yavaş Ollama embedding HTTP çağrılarını atlayıp hızlı yerel 512d vektörlerle indeksle")

    # status
    stat_p = subparsers.add_parser("status", help="Sistem, katalog ve model durumunu gösterir")
    stat_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")
    stat_p.add_argument("--profile", type=str, default=None, help="Çalışma profili adı (embedding-profile.json)")

    # salary
    sal_p = subparsers.add_parser("salary", help="Bordro tablosu üzerinden maaş ve şirket maliyet simülasyonu yapar")
    sal_p.add_argument("--doc-id", type=int, required=True, help="Bordro belgesi ID'si")
    sal_p.add_argument("--inflation", type=float, default=0.35, help="Enflasyon oranı (örn: 0.35)")
    sal_p.add_argument("--bonus", type=float, default=0.05, help="Kıdemli rol ilave zam oranı (örn: 0.05)")
    sal_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")

    # serve
    srv_p = subparsers.add_parser("serve", help="Web yönetim panelini ve API sunucusunu başlatır")
    srv_p.add_argument("--port", type=int, default=8000, help="HTTP portu")
    srv_p.add_argument("--db", type=str, default=None, help="Kullanılacak SQLite katalog dosyası")
    srv_p.add_argument("--profile", type=str, default=None, help="Çalışma profili adı (embedding-profile.json)")
    srv_p.add_argument("--allow-cloud", action="store_true", help="Kurum içi (INTERNAL) belgeler için bulut aktarımını aç")
    srv_p.add_argument("--allow-confidential-cloud", action="store_true", help="Özel/gizli (CONFIDENTIAL) ve PII içeren veriler için de bulut aktarımını aç")

    args = parser.parse_args()

    if args.command == "ask":
        cli_ask(
            args.question,
            provider=args.provider,
            top_k=args.top_k,
            db_path=args.db,
            allow_cloud=True if args.allow_cloud else None,
            allow_confidential_cloud=True if args.allow_confidential_cloud else None,
            gemini_backend=args.gemini_backend,
            profile=args.profile,
        )
    elif args.command == "research":
        cli_research(
            args.query,
            provider=args.provider,
            max_steps=args.max_steps,
            db_path=args.db,
            allow_cloud=True if args.allow_cloud else None,
            allow_confidential_cloud=True if args.allow_confidential_cloud else None,
            gemini_backend=args.gemini_backend,
            profile=args.profile,
        )
    elif args.command == "relations":
        cli_relations(
            link_all=args.link_all,
            project_code=args.project,
            entity_query=args.entity,
            db_path=args.db,
        )
    elif args.command == "scan":
        cli_scan(
            args.path,
            db_path=args.db,
            pdf_backend=args.pdf_backend,
            link_relations=args.link_relations,
            fast=args.fast,
            profile=args.profile,
        )
    elif args.command == "status":
        cli_status(db_path=args.db, profile=args.profile)
    elif args.command == "salary":
        cli_salary(args.doc_id, args.inflation, args.bonus, db_path=args.db)
    elif args.command == "serve":
        import uvicorn
        from views.web_view import create_app
        vm = get_default_vm(
            db_path=args.db,
            allow_cloud=True if args.allow_cloud else None,
            allow_confidential_cloud=True if args.allow_confidential_cloud else None,
            profile=args.profile,
        )
        app = create_app(vm)
        print(f"🚀 İstanbulzemin AI Sistem Yönetim Merkezi başlatılıyor: http://0.0.0.0:{args.port}")
        os.environ.setdefault("ISTANBULZEMIN_ALLOW_LAN", "1")
        uvicorn.run(app, host="0.0.0.0", port=args.port)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
