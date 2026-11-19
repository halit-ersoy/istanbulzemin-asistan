# İstanbulzemin AI — Kurumsal Kaynak Doğrulamalı Arşiv Asistanı

## Desteklenen Sistem ve Python Sürümü

- **Python:** `3.12` – `3.14` (`>=3.12,<3.15`; doğrulanan sürüm: `Python 3.14.7`)
- **İşletim Sistemi:** Windows 10/11 (PowerShell / Command Prompt)

## Temiz Kurulum Adımları

Bağımlılıklar üretim, test/geliştirme ve isteğe bağlı OCR olarak üç ayrı dosyaya bölünmüştür:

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

Ana `.venv` ortamını bozmamak için OCR bağımlılıkları ayrı sanal ortama kurulur:

```powershell
python -m venv work\phase012\docling-env
.\work\phase012\docling-env\Scripts\python.exe -m pip install -r requirements-docling.txt
```

## Uygulamayı Başlatma

- Paneli başlatmak için: `.\Baslat.bat` veya `.\.venv\Scripts\python.exe main.py`
- Geçici/boş katalogla hızlı doğrulama: `ISTANBULZEMIN_DB_PATH` veya `MainViewModel(allowed_roots=[...], db_path=...)` ile ayrı test veritabanı kullanın.
