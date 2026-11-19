"""İstanbulzemin AI — Masaüstü 'iz' Klasörü Pilot Test Çalıştırıcısı (Faz 10)."""

import json
import sys
from dataclasses import asdict
from pathlib import Path

# Windows konsol Unicode uyumluluğu
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from services.pilot_benchmark_service import PilotBenchmarkService


def main() -> None:
    desktop_iz = Path.home() / "OneDrive" / "Masaüstü" / "iz"
    if not desktop_iz.exists():
        desktop_iz = Path.home() / "Desktop" / "iz"
    if not desktop_iz.exists():
        raise FileNotFoundError(f"Masaüstünde 'iz' klasörü bulunamadı: {desktop_iz}")

    reports_dir = Path("reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_file = reports_dir / "pilot_benchmark_report.json"
    temp_db_path = reports_dir / "pilot_benchmark.db"

    print("=======================================================================")
    print("  İSTANBULZEMİN AI — FAZ 10 BÜYÜK ÖLÇEKLİ PİLOT TEST BAŞLATILIYOR")
    print(f"  Hedef Klasör: {desktop_iz}")
    print("=======================================================================\n")

    service = PilotBenchmarkService(
        target_dir=desktop_iz,
        output_db_path=temp_db_path,
    )

    # 1. Aşama: Envanter + 150 adet örneklem çıkarım ve FTS5 indeksleme
    print("[1/4] Arşiv dosya keşfi, sağlık ve boyut taraması yapılıyor...")
    report = service.run_pilot_benchmark(max_extract_samples=150)

    # Raporu kaydet
    report_dict = asdict(report)
    with report_file.open("w", encoding="utf-8") as f:
        json.dump(report_dict, f, ensure_ascii=False, indent=2)

    print("\n-----------------------------------------------------------------------")
    print("  PİLOT BENCHMARK SONUÇLARI:")
    print("-----------------------------------------------------------------------")
    print(f"  Toplam Keşfedilen Dosya : {report.total_files_discovered:,} adet")
    print(f"  Toplam Arşiv Boyutu     : {report.total_size_mb:,} MB ({report.total_size_gb} GB)")
    print(f"  Envanter Tarama Süresi  : {report.inventory_duration_sec:.2f} saniye")
    print(f"  Tarama Hızı             : {report.inventory_speed_files_per_sec:.1f} dosya/sn ({report.inventory_speed_mb_per_sec:.1f} MB/sn)")
    print(f"  İncelenen Örneklem      : {report.batch_processed_files} dosya")
    print(f"  Çıkarılan Parça (Chunk) : {report.total_chunks_created:,} adet")
    print(f"  Çıkarılan Hücre (Cell)  : {report.total_cells_created:,} adet")
    print(f"  Çıkarım & İndeks Hızı   : {report.extraction_speed_files_per_sec:.2f} dosya/sn")
    print(f"  Tepe Bellek (RAM)       : {report.peak_memory_mb:.2f} MB")
    print(f"  Oluşan Veritabanı Boyutu: {report.sqlite_db_size_mb:.2f} MB")
    print(f"  Ortalama Arama Gecikmesi: {report.avg_query_latency_ms:.2f} ms")
    print("\n-----------------------------------------------------------------------")
    print("  400 GB TAM ARŞİV İÇİN PROJEKSİYON HESABI:")
    print("-----------------------------------------------------------------------")
    print(f"  400 GB İçin Tahmini Ek Disk Alanı: ~{report.projected_400gb_disk_required_gb} GB (Orijinal dosyalara dokunulmaz)")
    print(f"  400 GB İçin Toplam Parça Sayısı : ~{report.projected_400gb_total_chunks_millions} Milyon parça")
    print(f"  400 GB Arka Plan İndeksleme     : ~{report.projected_400gb_indexing_hours} saat (Hafta sonu arka planda)")
    print(f"  Önerilen Minimum Sistem Belleği : {report.recommended_ram_gb} GB RAM")
    print("-----------------------------------------------------------------------\n")
    print(f"Detaylı JSON raporu kaydedildi: {report_file.resolve()}")

    service.catalog.close()


if __name__ == "__main__":
    main()
