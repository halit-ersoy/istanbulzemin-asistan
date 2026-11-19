"""İstanbulzemin AI — Web ve API Sunucu Giriş Noktası (Faz 9)."""

import os
from pathlib import Path
from models.settings_model import archive_roots
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app

# Kök dizin ve SQLite veritabanı
ROOT_DIR = Path(__file__).resolve().parent
DB_PATH = ROOT_DIR / "istanbulzemin_archive.db"

# Semicolon-separated approved folders; no implicit disk-wide access.
allowed_roots = archive_roots()

main_vm = MainViewModel(
    allowed_roots=allowed_roots,
    db_path=DB_PATH,
    allow_cloud_for_internal=os.getenv("ISTANBULZEMIN_ALLOW_CLOUD", "1") == "1",
    allow_cloud_for_confidential=os.getenv("ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", "1") == "1",
)

app = create_app(main_vm)

if __name__ == "__main__":
    import uvicorn
    print("🚀 İstanbulzemin AI Sistem Yönetim Merkezi başlatılıyor: http://127.0.0.1:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000)
