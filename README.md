# İstanbulzemin AI — Kurumsal Kaynak Doğrulamalı Arşiv Asistanı

## Desteklenen Sistem ve Python Sürümü

- **Python:** `3.12` – `3.14` (`>=3.12,<3.15`; doğrulanan sürüm: `Python 3.14.7`)
- **İşletim Sistemi:** Windows 10/11 (PowerShell / Command Prompt)

## Temiz Kurulum Adımları

Bağımlılıklar üretim, test/geliştirme ve isteğe bağlı OCR olarak ayrı dosyalara bölünmüştür (`pyproject.toml` içindeki `dependencies`, `dev` ve `ocr` gruplarıyla uyumludur):

| Dosya | Amaç |
|---|---|
| `requirements.txt` | Doğrudan üretim bağımlılıkları (`PyMuPDF` ve `lxml` dahil, sürümleri kilitli) |
| `requirements-lock.txt` | Tüm test edilmiş geçişli üretim bağımlılıklarının tam kilit dosyası |
| `requirements-dev.txt` | Üretim + test çalıştırma (`pytest`) bağımlılıkları |
| `requirements-docling.txt` | İsteğe bağlı izole PDF/OCR (`docling`, `pypdfium2`) ortamı |

### 1. Yalnızca Üretim Ortamı (Temiz Sanal Ortam)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
```

### 2. Geliştirme ve Test Ortamı

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

### 3. İsteğe Bağlı İzole OCR / Docling Worker

Ana `.venv` ortamını bozmamak için OCR bağımlılıkları ayrı sanal ortama kurulur ve `DoclingAdapter` (`services/docling_adapter.py`) tarafından `workers/docling_extract.py` aracılığıyla ayrı alt süreç olarak çalıştırılır (`extraction-settings.json` veya `ISTANBULZEMIN_DOCLING_PYTHON` ile yönetilir):

```powershell
python -m venv work\phase012\docling-env
.\work\phase012\docling-env\Scripts\python.exe -m pip install -r requirements-docling.txt
```

### 4. Taşınabilir IDE Ayarlarını Doğrulama / Yeniden Kurma

SQLite SQL lehçesi, `views` kaynak kökü, `tests` test kökü ve izole çalışma dizinleri (`work/`, `.venv/`, `exports/`, `py_runs/`) `.idea/sqldialects.xml`, `.idea/modules.xml`, `.idea/inspectionProfiles/Project_Default.xml` ve `istanbulzemin-asistan.iml` üzerinden taşınabilir biçimde paylaşılır; kişisel veri kaynağı (`dataSources*.xml`) ve makineye özgü SDK (`misc.xml`) paylaşılmaz. Temiz kurulumda doğrulamak veya yeniden üretmek için:

```powershell
.\.venv\Scripts\python.exe scripts\configure_ide.py --apply --verify
```

## Uygulamayı Başlatma

- Paneli başlatmak için: `.\Baslat.bat` veya `.\.venv\Scripts\python.exe main.py`
- Geçici/boş katalogla hızlı doğrulama: `ISTANBULZEMIN_DB_PATH` veya `MainViewModel(allowed_roots=[...], db_path=...)` ile ayrı test veritabanı kullanın.
