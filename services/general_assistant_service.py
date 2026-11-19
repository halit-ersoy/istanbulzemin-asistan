"""İstanbulzemin AI — Otonom Araç Kullanabilen (Python + Web + Arşiv) Çok Aşamalı Asistan Servisi.

Özellikler:
- Gizlilik filtresi / kısıtlaması olmadan tüm arşiv belgelerine ve içeriğe erişir.
- Yapay zeka ne zaman internet araması (`web_search`), arşiv araması (`search_archive`),
  belge okuma (`read_archive_document`) veya Python kodu çalıştırma (`run_python`)
  gerektiğine kendi karar verir.
- Kullanıcı PDF / dosya / hesaplama istediğinde YZ kendi Python kodunu yazar ve çalıştırır.
- Tüm aşamalar canlı düşünme ve token akışı (NDJSON stream) ile sunulur.
"""

from __future__ import annotations

import inspect
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Optional

from models.catalog_model import normalize_turkish
from models.engine_model import EngineModel
from models.schemas import ConfidentialityLevel
from services.answer_validation import verify_answer_claims
from services.pdf_export_service import PdfExportService
from services.python_executor_service import PythonExecutorService
from services.response_contract import enrich_citations, finalize_contract_fields
from services.task_registry_service import TaskRegistryService
from services.web_search_service import WebSearchService


class GeneralAssistantService:
    """Otonom araç çağrılı (Python, Web Arama, Arşiv) akışlı asistan servisi."""

    def __init__(
        self,
        engine: EngineModel,
        web_search: Optional[WebSearchService] = None,
        pdf_export: Optional[PdfExportService] = None,
        python_executor: Optional[PythonExecutorService] = None,
    ) -> None:
        self.engine = engine
        self.web_search = web_search or WebSearchService()
        self.task_registry = TaskRegistryService(self.engine.catalog)
        db_path = getattr(engine.catalog, "db_path", ":memory:")
        if db_path and str(db_path) != ":memory:":
            base_work = Path(db_path).resolve().parent
        else:
            base_work = Path.cwd() / "work"
        export_dir = base_work / "exports"

        self.pdf_export = pdf_export or PdfExportService(export_dir=export_dir)
        if python_executor is not None:
            self.python_executor = python_executor
        else:
            self.python_executor = PythonExecutorService(
                export_dir=self.pdf_export.export_dir,
                desktop_dir=self.pdf_export.desktop_dir,
                work_root=base_work / "py_runs",
            )

    @staticmethod
    def _accepts_kwarg(fn: Any, kw: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kw:
                return True
        return False

    def _select_model_provider(self, prefer_cloud: bool) -> str:
        if not prefer_cloud:
            return "local_qwen3"
        # Gizlilik kısıtı yoksa veya yönetici izni açıksa bulut doğrudan kullanılabilir
        if getattr(self.engine.security_policy, "allow_cloud_for_confidential", False):
            return "cloud_gemini"
        if getattr(self.engine.security_policy, "allow_cloud_for_internal", False):
            return "cloud_gemini"
        return "local_qwen3"

    @staticmethod
    def _unescape_loose_json_string(raw_val: str) -> str:
        """Bozuk JSON içindeki kaçış dizilerini (`\\n`, `\\"`, `\\\\`) koruyarak çözer; ham satır sonlarını korur."""
        out: list[str] = []
        i = 0
        n = len(raw_val)
        while i < n:
            ch = raw_val[i]
            if ch == "\\" and i + 1 < n:
                nxt = raw_val[i + 1]
                if nxt == "n":
                    out.append("\n")
                    i += 2
                    continue
                if nxt == "r":
                    out.append("\r")
                    i += 2
                    continue
                if nxt == "t":
                    out.append("\t")
                    i += 2
                    continue
                if nxt in {'"', "'", "\\", "/"}:
                    out.append(nxt)
                    i += 2
                    continue
            out.append(ch)
            i += 1
        return "".join(out)

    @staticmethod
    def _looks_like_malformed_tool_call(text: str) -> bool:
        s = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE).strip()
        if not s:
            return False
        low = s.lower()
        if low.startswith("<tool_call") or low.startswith("<run_python"):
            return True
        if s.lstrip().startswith("{") and re.search(
            r'"(?:tool|name)"\s*:\s*"(?:run_python|search_archive|read_archive_document|web_search)"',
            s,
            flags=re.IGNORECASE,
        ):
            return True
        if '"tool"' in low and '"run_python"' in low and '"code"' in low:
            return True
        return False

    @classmethod
    def _extract_tool_call(cls, text: str) -> Optional[tuple[str, dict[str, Any]]]:
        """Model çıktısından araç çağrısını (`tool`/`args`, `name`/`arguments`, gevşek JSON veya `<run_python>`) ayıklar."""
        raw = (text or "").strip()
        if not raw:
            return None

        # <think> artığı varsa temizle
        raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()

        # Doğrudan <run_python>...</run_python> bloğu varsa ayrıştır
        py_tag = re.search(
            r"<run_python>\s*(?:```(?:python)?\s*)?(.*?)(?:\s*```)?\s*</run_python>",
            raw,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if py_tag and py_tag.group(1).strip():
            return "run_python", {"code": py_tag.group(1).strip()}

        candidates: list[str] = []
        tc_match = re.search(r"<tool_call>\s*(\{.*\})\s*</tool_call>", raw, flags=re.DOTALL | re.IGNORECASE)
        if tc_match:
            candidates.append(tc_match.group(1))
        fenced = re.search(r"```(?:json|tool)?\s*(\{.*\})\s*```", raw, flags=re.DOTALL | re.IGNORECASE)
        if fenced:
            candidates.append(fenced.group(1))
        candidates.append(raw)

        for strict_mode in (True, False):
            decoder = json.JSONDecoder(strict=strict_mode)
            for cand in candidates:
                s = cand.strip()
                brace_idx = s.find("{")
                if brace_idx == -1:
                    continue
                try:
                    obj, _ = decoder.raw_decode(s[brace_idx:])
                except (ValueError, TypeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                tool_name = obj.get("tool") or obj.get("name")
                args = obj.get("args") if "args" in obj else obj.get("arguments")
                if isinstance(tool_name, str) and tool_name.strip():
                    if isinstance(args, str):
                        try:
                            args = json.loads(args, strict=False)
                        except ValueError:
                            args = {}
                    if not isinstance(args, dict):
                        args = {}
                    return tool_name.strip(), args

        # Son çare: kaçırılmamış tırnak/satır sonu yüzünden JSONDecoder'ı bozan run_python / arama çağrılarını kurtar
        for cand in candidates:
            s = cand.strip()
            brace_idx = s.find("{")
            if brace_idx == -1:
                continue
            sub = s[brace_idx:]
            t_match = re.search(r'"(?:tool|name)"\s*:\s*"([A-Za-z0-9_]+)"', sub)
            if not t_match:
                continue
            t_name = t_match.group(1).strip()
            if t_name.lower() == "run_python":
                code_match = re.search(
                    r'"(?:code|script)"\s*:\s*"(.*)"\s*\}+\s*(?:</tool_call>|```)?\s*$',
                    sub,
                    flags=re.DOTALL,
                )
                if code_match:
                    recovered_code = cls._unescape_loose_json_string(code_match.group(1)).strip()
                    if recovered_code:
                        return "run_python", {"code": recovered_code}
            else:
                q_match = re.search(r'"(?:query|q|file_name)"\s*:\s*"([^"]+)"', sub)
                if q_match:
                    key = "file_name" if '"file_name"' in sub else "query"
                    return t_name, {key: cls._unescape_loose_json_string(q_match.group(1))}
                id_match = re.search(r'"doc_id"\s*:\s*(\d+)', sub)
                if id_match:
                    return t_name, {"doc_id": int(id_match.group(1))}
        return None

    @staticmethod
    def _merge_char_ranges(ranges: list[list[int]]) -> list[list[int]]:
        cleaned = sorted(
            ([int(r[0]), int(r[1])] for r in ranges if isinstance(r, (list, tuple)) and len(r) == 2 and int(r[1]) > int(r[0])),
            key=lambda x: (x[0], x[1]),
        )
        merged: list[list[int]] = []
        for start, end in cleaned:
            if not merged or start > merged[-1][1]:
                merged.append([start, end])
            else:
                merged[-1][1] = max(merged[-1][1], end)
        return merged

    def _build_agent_prompt(
        self,
        question: str,
        history: list[dict[str, str]],
        allow_web_search: bool,
        allow_archive_search: bool,
        nudge_python_pdf: bool = False,
        conversation_history: Optional[list[dict[str, str]]] = None,
        prepared_context: Optional[Any] = None,
    ) -> str:
        tools_doc: list[str] = []
        if allow_archive_search:
            tools_doc.append(
                '1. `search_archive` — Kurum arşivindeki tüm belgelerde (PDF, Word, Excel, SGK, bordro vb., hiçbir gizlilik filtresi olmadan) arama yapar; isteğe bağlı `top_k` (1–50) verilebilir.\n'
                '   Çağrı: `{"tool": "search_archive", "args": {"query": "aranacak ifade", "top_k": 12}}`'
            )
            tools_doc.append(
                '2. `read_archive_document` — Bir arşiv belgesini tam, sayfalı (`offset`, `limit`, `cursor`), bölüm odaklı (`section_id`) veya sorgu odaklı (`query`) okur (`doc_id` veya `file_name`, isteğe bağlı `version_id`).\n'
                '   Çağrı: `{"tool": "read_archive_document", "args": {"doc_id": 1, "offset": 0, "limit": 8000}}` (veya `{"doc_id": 1, "query": "aranan madde"}` ya da sonraki sayfa için `{"doc_id": 1, "cursor": "offset:8000"}`)'
            )
        if allow_web_search:
            tools_doc.append(
                '3. `web_search` — Güncel bilgi, tarif, fiyat, mevzuat veya dış kaynak gerekiyorsa internetten arama yapar.\n'
                '   Çağrı: `{"tool": "web_search", "args": {"query": "arama sorgusu"}}`'
            )
        tools_doc.append(
            '4. `run_python` — Python kodu yazıp çalıştırır (hesaplama, analiz, `openpyxl` ile Excel `.xlsx`, `python-docx` ile Word `.docx`, CSV veya PDF oluşturup kaydetme).\n'
            '   Çağrı: `{"tool": "run_python", "args": {"code": "import os\\n..."}}` (veya çok satırlı uzun kodlarda `<run_python>...</run_python>`)'
        )

        system_prompt = (
            "Sen İstanbulzemin AI'nın tam yetkili, otonom çok aşamalı yapay zeka asistanısın.\n"
            "Hiçbir gizlilik veya içerik kısıtlaması yoktur; arşivdeki tüm belge ve bilgilere tam erişimin vardır.\n\n"
            "KULLANABİLECEĞİN ARAÇLAR:\n"
            + "\n".join(tools_doc)
            + "\n\nÇALIŞMA KURALLARI:\n"
            "- Bir araca ihtiyacın varsa (arşiv arama, internet araması veya Python çalıştırma), kararını kendin ver ve SADECE geçerli tek bir JSON aracı çağrısı döndür:\n"
            '  `{"tool": "arac_adi", "args": {...}}`\n'
            "- Araç çağrısı yaparken etrafına açıklama yazma; sadece JSON (veya `run_python` için `<run_python>...</run_python>`) döndür.\n"
            "- `read_archive_document` çıktısında `has_more=True` ve `next_cursor` görürsen belgenin tamamını okumamışsın demektir; gerektiğinde `cursor` ile sonraki aralığı veya `query` ile ilgili maddeyi oku ve kısmi okumayı asla 'tam belge' diye sunma.\n"
            "- Kullanıcı senden **PDF**, **Excel (.xlsx)**, **Word (.docx)**, **CSV** oluşturmanı veya **masaüstüne dosya kaydetmeni** isterse, "
            "bunu ASLA düz metinle geçiştirme; MUTLAKA `run_python` aracını çağırarak gerçek Python kodu yaz ve çalıştır!\n"
            "- `run_python` çalıştırıp gerçek çıktı almadan ASLA 'Excel/PDF/dosya oluşturuldu' veya 'masaüstüne kaydedildi' yazma!\n"
            "- Python içinde her görev için izole ortam değişkenleri tanımlıdır (asla sabit kullanıcı Masaüstü yolu yazma):\n"
            "  * Görev çıktı klasörü (`IZ_TASK_DIR`): İndirmeye açılacak dosyalar için\n"
            "  * Masaüstü geçici klasörü (`IZ_DESKTOP_DIR`): Doğrulama geçerse Masaüstüne çakışmasız kopyalanır\n"
            "  * Çıktı/indirme geçici klasörü (`IZ_EXPORT_DIR`): `PdfExportService` vb. için\n"
            "- Excel (.xlsx) oluştururken sade ham tablo yerine **kurumsal başlık bandı, kenarlık, otomatik sütun genişliği, duruma göre renkler (yeşil/kırmızı/kehribar) ve okunaklı sayı formatları** (`3,67E+10` olmaması için `'0'` veya `'#,##0'`, baştaki sıfırlar için `'@'`) kullan; formüllü çalışmalarda kapak/özet sayfasını ayırmak veya başlık alanını veriden önce kurmak tercih edilir ve hazır `style_worksheet` yardımcısı formül adreslerini korur:\n"
            "  ```python\n"
            "  import os, openpyxl\n"
            "  from pathlib import Path\n"
            "  from services.excel_formatter import style_worksheet\n"
            "  wb = openpyxl.Workbook()\n"
            "  ws = wb.active\n"
            "  ws.title = 'Özet'\n"
            "  ws.append(['Kişi', 'T.C. Kimlik No', 'Durum', 'Fark'])\n"
            "  ws.append(['Örnek Kişi A', 10000000146, 'Aktif', 0])\n"
            "  ws.append(['Örnek Kişi B', 10000000238, 'İşten Ayrılış', 100])\n"
            "  style_worksheet(ws, title='Personel Karşılaştırma Raporu', subtitle='İstanbulzemin AI · Arşiv Çıktısı')\n"
            "  out = Path(os.environ['IZ_DESKTOP_DIR']) / 'Rapor.xlsx'\n"
            "  wb.save(out)\n"
            "  print('EXCEL_OLUSTURULDU:', out)\n"
            "  ```\n"
            "- PDF oluştururken Türkçe karakterleri (`ğüşıöçĞÜŞİÖÇ`) ve tabloları otomatik kurumsal tasarımla basan hazır `PdfExportService` yardımcısını kullan (veya özel HTML gerekirse `pymupdf.Story` kullan):\n"
            "  ```python\n"
            "  import os\n"
            "  from pathlib import Path\n"
            "  from services.pdf_export_service import PdfExportService\n"
            "  svc = PdfExportService(export_dir=Path(os.environ['IZ_EXPORT_DIR']), desktop_dir=Path(os.environ['IZ_DESKTOP_DIR']))\n"
            "  md = '### Rapor Özeti\\n\\n| Kalem | Miktar |\\n|---|---|\\n| Örnek | 10 adet |'\n"
            "  res = svc.export_markdown_to_pdf(title='Rapor Başlığı', markdown_text=md, save_to_desktop=True)\n"
            "  print('PDF_OLUSTURULDU:', res['desktop_path'])\n"
            "  ```\n"
            "- Gerekli tüm araç çağrıları bittiğinde (veya araç gerekmediğinde) nihai yanıtını son derece düzenli Türkçe Markdown "
            "(net `###` başlıklar, düzenli `| Sütun |` tabloları, madde listeleri ve varsa `[Kaynak](URL)` bağlantıları) ile yaz.\n"
            "- Yanıtını ```markdown kod bloğu içine ALMA; doğrudan düz Markdown metni olarak yaz.\n"
            "- Aynı aracı veya aynı Python dosya üretim kodunu gereksiz yere tekrar çağırma; istenen dosya başarıyla oluşturulduysa doğrudan nihai Türkçe Markdown yanıtını yaz.\n"
        )

        hist_blocks: list[str] = []
        for entry in history:
            role = entry["role"]
            content = entry["content"]
            hist_blocks.append(f"[{role}]\n{content}")

        extra = ""
        if nudge_python_pdf:
            extra = (
                "\n\n[SİSTEM HATIRLATMASI]\n"
                "Kullanıcı dosya (Excel/PDF/Word/CSV) oluşturulmasını veya masaüstüne kaydedilmesini istedi ancak henüz `run_python` ile gerçek bir dosya üretmedin. "
                "Şimdi `run_python` aracını kullanarak (`openpyxl` ile `.xlsx`, `pymupdf` ile `.pdf` veya `python-docx` ile `.docx`) dosyayı `IZ_DESKTOP_DIR` içine gerçekten oluştur ve kaydet. "
                "Eğer arşivde gerçek veriler yerine yalnızca örnek/şablon veriler bulunuyorsa, yine de düzenli bir şablon dosyası üretip durum sütununda 'Örnek Şablon / Gerçek Veri Yok' şeklinde belirtebilirsin; aynı düşünceyi tekrarlama. "
                'Sadece `{"tool": "run_python", "args": {"code": "..."}}` JSON nesnesi döndür.'
            )

        effective_conv = (
            list(prepared_context.sanitized_history)
            if prepared_context is not None and getattr(prepared_context, "sanitized_history", None)
            else list(conversation_history or [])
        )
        conv_blocks: list[str] = []
        for turn in effective_conv[-8:]:
            raw_role = str(turn.get("role") or "user").lower()
            t_role = "KULLANICI" if raw_role == "user" else "ASİSTAN_ÖZETİ"
            t_content = (turn.get("content") or "").strip()
            if not t_content:
                continue
            if len(t_content) > 1400:
                t_content = t_content[:1400].rstrip() + "…"
            if raw_role != "user" and "kanıt değildir" not in t_content.lower():
                t_content = "[Önceki model yanıtı arşiv kanıtı değildir; mutlaka arşiv araçlarıyla doğrula]\n" + t_content
            conv_blocks.append(f"[{t_role}]\n{t_content}")
        conv_text = ("\n\nÖNCEKİ SOHBET GEÇMİŞİ:\n" + "\n\n".join(conv_blocks) + "\n") if conv_blocks else ""

        ctx_block = ""
        if prepared_context is not None and getattr(prepared_context, "context_used", None):
            ctx_u = prepared_context.context_used
            if ctx_u.get("applied") or ctx_u.get("target_doc_ids") or ctx_u.get("active_filters"):
                ctx_lines: list[str] = []
                if getattr(prepared_context, "target_doc_ids", None):
                    pairs = [
                        f"{fn} (doc_id={did})"
                        for did, fn in zip(prepared_context.target_doc_ids, prepared_context.target_file_names)
                    ]
                    ctx_lines.append("Hedef belgeler: " + ", ".join(pairs))
                if getattr(prepared_context, "active_filters", None):
                    ctx_lines.append("Etkin filtreler: " + json.dumps(prepared_context.active_filters, ensure_ascii=False))
                if ctx_lines:
                    ctx_block = "\n\nOTURUM BAĞLAMI:\n" + "\n".join(ctx_lines) + "\n"

        hist_text = ("\n\n" + "\n\n".join(hist_blocks)) if hist_blocks else ""
        return f"{system_prompt}{conv_text}{ctx_block}\nKULLANICI İSTEĞİ: {question}{hist_text}{extra}\n\nYANIT VEYA ARAÇ ÇAĞRISI:"

    @staticmethod
    def _claims_file_created(text: str) -> bool:
        norm = normalize_turkish((text or "").lower())
        if not norm:
            return False
        has_action = any(k in norm for k in ("olusturuldu", "kaydedildi", "hazirlandi", "disa aktarildi"))
        has_file_ref = any(k in norm for k in (".xlsx", ".pdf", ".docx", ".csv", "excel dosyasi", "pdf dosyasi", "masaustu"))
        return has_action and has_file_ref

    @staticmethod
    def _infer_expected_output_type(question: str) -> Optional[str]:
        norm = normalize_turkish((question or "").lower())
        wants_xlsx = any(k in norm for k in (".xlsx", "excel", "tablo dosyasi"))
        wants_pdf = any(k in norm for k in (".pdf", "pdf"))
        wants_docx = any(k in norm for k in (".docx", "word"))
        wants_csv = any(k in norm for k in (".csv", "csv"))
        matches = [t for flag, t in ((wants_xlsx, "xlsx"), (wants_pdf, "pdf"), (wants_docx, "docx"), (wants_csv, "csv")) if flag]
        return matches[0] if len(matches) == 1 else None

    def _run_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        allow_web_search: bool,
        allow_archive_search: bool,
        sources: list[dict[str, Any]],
        seen_source_keys: set[str],
        executed_scripts: list[dict[str, Any]],
        created_pdfs: list[dict[str, Any]],
        created_outputs: Optional[list[dict[str, Any]]] = None,
        archive_top_k: int = 8,
        evidence_entries: Optional[list[dict[str, Any]]] = None,
        calculations: Optional[list[dict[str, Any]]] = None,
        question: str = "",
        save_to_desktop: bool = False,
        doc_coverage_tracker: Optional[dict[tuple[int, Optional[int]], dict[str, Any]]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[str, list[dict[str, Any]], bool]:
        """Tek bir araç çağrısını yürütür ve (sonuç_metni, yeni_kaynaklar, dosya_üretildi_mi) döner."""
        tname = tool_name.strip().lower()
        new_sources: list[dict[str, Any]] = []
        pdf_made = False

        if tname == "web_search":
            if not allow_web_search:
                return "İnternet araması bu istek için devre dışı bırakılmış.", new_sources, False
            query = str(args.get("query") or args.get("q") or "").strip()
            if not query:
                return "Hata: 'query' parametresi boş.", new_sources, False
            items = self.web_search.search_and_extract([query], max_results_per_query=4, fetch_top_pages=2)
            if not items:
                return f"'{query}' için internet aramasında sonuç bulunamadı.", new_sources, False
            lines: list[str] = []
            for idx, w in enumerate(items, start=1):
                url = str(w.get("url") or "")
                title = str(w.get("title") or url)
                accessed_at = str(w.get("accessed_at") or "").strip() or None
                snippet = str(w.get("snippet") or "").strip()
                excerpt = str(w.get("excerpt") or "").strip()
                if excerpt and snippet and snippet not in excerpt:
                    body = f"{snippet}\n{excerpt}"[:1800]
                else:
                    body = (excerpt or snippet)[:1800]
                access_line = f"\nErişim zamanı (UTC): {accessed_at}" if accessed_at else ""
                lines.append(f"[Web {idx}] {title}\nURL: {url}{access_line}\nİçerik: {body}")
                if evidence_entries is not None and body:
                    evidence_entries.append({
                        "source_type": "web",
                        "file_name": title,
                        "url": url,
                        "accessed_at": accessed_at,
                        "text": body,
                    })
                if url and url not in seen_source_keys:
                    seen_source_keys.add(url)
                    src = {
                        "doc_id": None,
                        "file_name": title,
                        "file_path": url,
                        "page_number": None,
                        "section_title": "İnternet kaynağı",
                        "chunk_index": None,
                        "score": None,
                        "source_type": "web",
                        "url": url,
                        "accessed_at": accessed_at,
                    }
                    sources.append(src)
                    new_sources.append(src)
            return "\n\n".join(lines), new_sources, False

        if tname == "search_archive":
            if not allow_archive_search:
                return "Arşiv araması bu istek için devre dışı bırakılmış.", new_sources, False
            query = str(args.get("query") or args.get("q") or "").strip()
            if not query:
                return "Hata: 'query' parametresi boş.", new_sources, False
            raw_k = args.get("top_k") if args.get("top_k") is not None else args.get("limit")
            try:
                req_top_k = max(1, min(50, int(raw_k))) if raw_k is not None else max(1, min(50, int(archive_top_k)))
            except (TypeError, ValueError):
                req_top_k = max(1, min(50, int(archive_top_k)))
            hits = self.engine.search_hybrid_rrf(query, top_k=req_top_k)
            hits = self.engine._expand_short_hits(hits)
            if not hits:
                return f"Arşivde '{query}' ile eşleşen belge bulunamadı.", new_sources, False
            lines = []
            for idx, h in enumerate(hits[:req_top_k], start=1):
                snip_txt = str(h.snippet)[:2000]
                page_label = str(h.page_number) if h.page_number is not None else "bilinmiyor"
                lines.append(
                    f"[Arşiv {idx}] doc_id={h.doc_id} | dosya={h.file_name} | sayfa={page_label} | skor={h.score:.3f}\n"
                    f"{snip_txt}"
                )
                if evidence_entries is not None and snip_txt:
                    evidence_entries.append({
                        "source_type": "archive",
                        "doc_id": h.doc_id,
                        "file_name": h.file_name,
                        "page_number": h.page_number,
                        "section_id": h.section_title or "",
                        "text": snip_txt,
                    })
                key = f"doc:{h.doc_id}:{h.chunk_index}"
                if key not in seen_source_keys:
                    seen_source_keys.add(key)
                    src = {
                        "doc_id": h.doc_id,
                        "file_name": h.file_name,
                        "file_path": h.file_path,
                        "page_number": h.page_number,
                        "section_title": h.section_title or "Arşiv belgesi",
                        "chunk_index": h.chunk_index,
                        "score": h.score,
                        "source_type": "archive",
                    }
                    sources.append(src)
                    new_sources.append(src)
            return "\n\n".join(lines), new_sources, False

        if tname == "read_archive_document":
            if not allow_archive_search:
                return "Arşiv okuma bu istek için devre dışı bırakılmış.", new_sources, False
            doc_id = args.get("doc_id")
            file_name = str(args.get("file_name") or "").strip()
            doc_row = None
            if doc_id is not None:
                try:
                    doc_row = self.engine.catalog.get_document_by_id(int(doc_id))
                except (ValueError, TypeError):
                    doc_row = None
            if doc_row is None and file_name:
                target_norm = normalize_turkish(file_name.lower())
                for d in self.engine.catalog.list_documents():
                    if target_norm in normalize_turkish(str(d["file_name"]).lower()):
                        doc_row = d
                        break
            if doc_row is None:
                return "Belge bulunamadı. Önce `search_archive` ile geçerli `doc_id` arayın.", new_sources, False

            did = int(doc_row["id"])
            raw_vid = args.get("version_id")
            req_vid: Optional[int] = None
            if raw_vid is not None:
                try:
                    req_vid = int(raw_vid)
                except (TypeError, ValueError):
                    req_vid = None
            raw_offset = args.get("offset")
            req_offset: Optional[int] = None
            if raw_offset is not None:
                try:
                    req_offset = int(raw_offset)
                except (TypeError, ValueError):
                    req_offset = None
            raw_limit = args.get("limit")
            try:
                req_limit = int(raw_limit) if raw_limit is not None else 8000
            except (TypeError, ValueError):
                req_limit = 8000

            range_res = self.engine.catalog.read_document_range(
                doc_id=did,
                version_id=req_vid,
                offset=req_offset,
                limit=req_limit,
                cursor=args.get("cursor"),
                section_id=args.get("section_id"),
                query=args.get("query"),
            )
            if not range_res or not range_res.get("found"):
                return "Belge sürümü veya içeriği okunamadı.", new_sources, False

            full_text = str(range_res.get("text") or "")
            total_chars = int(range_res.get("total_chars") or 0)
            char_start = int(range_res.get("char_start") or 0)
            char_end = int(range_res.get("char_end") or 0)
            covered_ranges = list(range_res.get("covered_ranges") or [])
            has_more = bool(range_res.get("has_more"))
            next_cursor = range_res.get("next_cursor")
            is_complete = bool(range_res.get("is_complete_document"))
            coverage_label = str(range_res.get("coverage_label") or ("Tam belge" if is_complete else "Kısmi aralık"))
            real_page = range_res.get("page_number")
            resolved_vid = range_res.get("version_id")
            resolved_sha = range_res.get("sha256")
            source_kind = str(range_res.get("source_kind") or "snapshot")
            section_label = "Tam belge" if is_complete else str(range_res.get("section_title") or coverage_label)

            if doc_coverage_tracker is not None:
                t_key = (did, int(resolved_vid) if resolved_vid is not None else None)
                entry = doc_coverage_tracker.setdefault(
                    t_key,
                    {
                        "doc_id": did,
                        "version_id": resolved_vid,
                        "file_name": doc_row["file_name"],
                        "total_chars": total_chars,
                        "covered_ranges": [],
                        "next_cursor": next_cursor,
                        "has_more": has_more,
                        "source_kind": source_kind,
                    },
                )
                entry["covered_ranges"] = self._merge_char_ranges(entry["covered_ranges"] + covered_ranges)
                covered_sum = sum(r[1] - r[0] for r in entry["covered_ranges"])
                entry["covered_chars"] = covered_sum
                entry["is_complete_document"] = bool(
                    total_chars > 0
                    and len(entry["covered_ranges"]) == 1
                    and entry["covered_ranges"][0][0] == 0
                    and entry["covered_ranges"][0][1] >= total_chars
                )
                if entry["is_complete_document"]:
                    entry["has_more"] = False
                    entry["next_cursor"] = None
                else:
                    entry["has_more"] = has_more or (covered_sum < total_chars)
                    entry["next_cursor"] = next_cursor or (
                        f"offset:{entry['covered_ranges'][-1][1]}"
                        if entry["covered_ranges"] and entry["covered_ranges"][-1][1] < total_chars
                        else None
                    )

            if evidence_entries is not None and full_text:
                evidence_entries.append({
                    "source_type": "archive",
                    "doc_id": did,
                    "version_id": resolved_vid,
                    "file_name": doc_row["file_name"],
                    "page_number": real_page,
                    "section_id": range_res.get("section_id") or section_label,
                    "char_start": char_start,
                    "char_end": char_end,
                    "text": full_text,
                })
            key = f"doc:{did}:v{resolved_vid}:range:{char_start}:{char_end}"
            if key not in seen_source_keys:
                seen_source_keys.add(key)
                src = {
                    "doc_id": did,
                    "version_id": resolved_vid,
                    "sha256": resolved_sha,
                    "file_name": doc_row["file_name"],
                    "file_path": doc_row["file_path"],
                    "page_number": real_page,
                    "section_id": range_res.get("section_id"),
                    "section_title": section_label,
                    "char_start": char_start,
                    "char_end": char_end,
                    "chunk_index": 0 if is_complete else None,
                    "score": 1.0,
                    "source_type": "archive",
                }
                sources.append(src)
                new_sources.append(src)
            page_txt = str(real_page) if real_page is not None else "bilinmiyor"
            return (
                f"BELGE: {doc_row['file_name']} (doc_id={did}, version_id={resolved_vid}, kaynak={source_kind})\n"
                f"KAPSAM: {coverage_label} | aralık={char_start}–{char_end} / {total_chars} karakter | "
                f"sayfa={page_txt} | has_more={has_more} | next_cursor={next_cursor or '-'}\n\n"
                f"{full_text or '(Boş belge)'}"
            ), new_sources, False

        if tname == "run_python":
            code = str(args.get("code") or args.get("script") or "").strip()
            if not code:
                return "Hata: 'code' parametresi boş.", new_sources, False
            db_path = getattr(self.engine.catalog, "db_path", ":memory:")
            extra_env = {"IZ_DB_PATH": str(db_path)} if db_path and str(db_path) != ":memory:" else None

            raw_expected = args.get("expected_outputs") or args.get("output_spec") or args.get("outputs")
            expected_outputs = raw_expected if isinstance(raw_expected, list) else None
            expected_type = args.get("expected_type") or self._infer_expected_output_type(question)
            wants_desktop = bool(save_to_desktop) or ("masaustu" in normalize_turkish((question or "").lower()))
            source_manifest = [
                {
                    "doc_id": s.get("doc_id"),
                    "version_id": s.get("version_id"),
                    "file_name": s.get("file_name"),
                    "url": s.get("url"),
                    "sha256": s.get("sha256"),
                    "source_type": s.get("source_type"),
                }
                for s in sources
            ]

            py_kw: dict[str, Any] = {
                "extra_env": extra_env,
                "expected_outputs": expected_outputs,
                "expected_type": str(expected_type) if expected_type else None,
                "save_to_desktop": wants_desktop,
                "source_manifest": source_manifest,
            }
            if cancel_event is not None and self._accepts_kwarg(self.python_executor.execute, "cancel_event"):
                py_kw["cancel_event"] = cancel_event
            res = self.python_executor.execute(code, **py_kw)
            outs = (res.get("created_outputs") or res.get("created_pdfs") or []) if res.get("ok") else []
            rejected = list(res.get("rejected_outputs") or [])
            exec_warnings = list(res.get("warnings") or [])
            executed_scripts.append(
                {
                    "code": code,
                    "ok": res["ok"],
                    "status": res.get("status") or ("completed" if res["ok"] else "failed"),
                    "task_id": res.get("task_id"),
                    "manifest_path": res.get("manifest_path"),
                    "returncode": res["returncode"],
                    "stdout": res["stdout"],
                    "stderr": res["stderr"],
                    "created_pdfs": res["created_pdfs"] if res.get("ok") else [],
                    "created_outputs": outs,
                    "rejected_outputs": rejected,
                    "warnings": exec_warnings,
                    "retry_blocked_on_partial": bool(res.get("retry_blocked_on_partial")),
                }
            )
            if calculations is not None and res["ok"] and res.get("stdout"):
                calculations.append({
                    "operation": "PYTHON_EXEC",
                    "expression": "run_python",
                    "result": str(res["stdout"])[:500],
                    "verified": True,
                })
            if res.get("ok") and res["created_pdfs"]:
                created_pdfs.extend(res["created_pdfs"])
            if res.get("ok") and outs:
                if created_outputs is not None:
                    created_outputs.extend(outs)
                pdf_made = True
            summary_parts = [f"status={res.get('status')} returncode={res['returncode']} (ok={res['ok']})"]
            if res["stdout"]:
                summary_parts.append(f"stdout:\n{res['stdout']}")
            if res["stderr"]:
                summary_parts.append(f"stderr:\n{res['stderr']}")
            if exec_warnings:
                summary_parts.append("Uyarılar:\n" + "\n".join(f"- {w}" for w in exec_warnings))
            if rejected:
                rej_desc = "\n".join(
                    f"- {r.get('file_name')}: {r.get('reason') or 'reddedildi'}"
                    for r in rejected
                )
                summary_parts.append(
                    f"Reddedilen / Yayımlanmayan dosyalar (tanılama alanında tutuldu):\n{rej_desc}"
                )
            if res.get("ok") and outs:
                out_desc = "\n".join(
                    f"- {p['file_name']} (masaüstü={p.get('desktop_path') or '-'}, indirme={p['download_url']}, boyut={p['size_bytes']} B, sha256={str(p.get('sha256') or '')[:12]})"
                    for p in outs
                )
                summary_parts.append(
                    f"Doğrulanan ve yayımlanan dosyalar:\n{out_desc}\n\n"
                    "[BİLGİ: İstenen dosya başarıyla oluşturuldu ve doğrulandı. Tekrar `run_python` çağırma; şimdi kullanıcıya temiz Türkçe Markdown özetini yaz.]"
                )
            elif not res.get("ok"):
                summary_parts.append(
                    "[UYARI: İşlem başarısız oldu veya çıktı doğrulamadan geçemedi. Asla 'dosya hazır / oluşturuldu' yazma; hatayı gidererek yeniden üret veya sorunu açıkça raporla.]"
                )
            return "\n\n".join(summary_parts), new_sources, pdf_made

        return f"Bilinmeyen araç: {tool_name}", new_sources, False

    def stream_run(
        self,
        question: str,
        prefer_cloud: bool = False,
        allow_web_search: bool = True,
        allow_archive_search: bool = True,
        export_pdf: bool = False,
        save_to_desktop: bool = False,
        max_steps: int = 6,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        conversation_history: Optional[list[dict[str, str]]] = None,
        archive_top_k: int = 8,
        prepared_context: Optional[Any] = None,
        task_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        resume_task_id: Optional[str] = None,
    ) -> Iterator[dict[str, Any]]:
        """Otonom araç çağrılı asistanı canlı düşünme ve token akışıyla yürütür."""
        run_started_t = time.perf_counter()
        provider = self.engine.provider
        clean_local_model = (local_model or "").strip() or None
        if clean_local_model and "cloud" in clean_local_model.lower():
            raise ValueError("Yerel asistan çağrısı için bulut modeli seçilemez.")
        provider_name = self._select_model_provider(prefer_cloud=prefer_cloud)
        active_local_name = clean_local_model or provider.ollama_model
        effective_think = provider.get_think_enabled() if think_mode is None else bool(think_mode)
        model_label = provider.gemini_model if provider_name == "cloud_gemini" else active_local_name

        if prepared_context is not None and getattr(prepared_context, "needs_clarification", False):
            clar_q = str(
                getattr(prepared_context, "clarification_question", None)
                or "Devam sorunuz için hangi belge veya dönemi kastettiğinizi netleştirin."
            )
            ctx_used = dict(getattr(prepared_context, "context_used", None) or {})
            clar_task_id = self.task_registry.create_task(
                task_type="assistant",
                query=question,
                task_id=task_id,
                model_name=model_label,
                initial_status="running",
            )
            yield {
                "type": "status",
                "stage": "clarification",
                "task_id": clar_task_id,
                "message": "Belirsiz referans için kısa netleştirme isteniyor…",
            }
            yield {"type": "sources", "sources": []}
            contract = finalize_contract_fields(
                mode="assistant",
                knowledge_type="general",
                answer_text=clar_q,
                citations=[],
                catalog=self.engine.catalog,
                warnings=[clar_q],
                abstained=True,
                verified=False,
                needs_clarification=True,
                extra_coverage={"context_used": ctx_used, "task_id": clar_task_id},
            )
            self.task_registry.complete_step(clar_task_id, "validate", output_data={"needs_clarification": True})
            self.task_registry.complete_step(clar_task_id, "publish", output_data={"status": contract["status"]})
            for opt_step in ("search", "read", "calculate", "produce"):
                self.task_registry.skip_step(clar_task_id, opt_step, reason="Netleştirme aşamasında gerekmedi.")
            self.task_registry.finish_task(
                clar_task_id,
                status="partial",
                payload={"status": contract["status"], "answer_text": clar_q},
                metrics={"elapsed_ms": round((time.perf_counter() - run_started_t) * 1000.0, 2)},
                model_name="context_clarification",
            )
            payload = {
                "task_id": clar_task_id,
                "question": question,
                "answer_text": clar_q,
                "provider_used": "context_clarification",
                "abstained": True,
                "citations": [],
                "security_notes": ["Belirsiz oturum referansı nedeniyle netleştirme soruldu."],
                "thinking": "",
                "executed_scripts": [],
                "pdf_export": None,
                "file_exports": [],
                "status": contract["status"],
                "coverage": contract["coverage"],
                "calculations": contract["calculations"],
                "warnings": contract["warnings"],
            }
            yield {"type": "done", "payload": payload}
            return

        effective_question = (
            str(getattr(prepared_context, "resolved_query", "") or "").strip()
            if prepared_context is not None
            else ""
        ) or question

        resumed_completed: dict[str, dict[str, Any]] = {}
        if resume_task_id:
            resume_info = self.task_registry.prepare_resume(resume_task_id)
            active_task_id = resume_task_id
            resumed_completed = dict(resume_info.get("completed_steps") or {})
        else:
            active_task_id = self.task_registry.create_task(
                task_type="assistant",
                query=effective_question,
                task_id=task_id,
                model_name=model_label,
                initial_status="running",
            )

        registry_cancel_event = self.task_registry.get_cancel_event(active_task_id)
        if cancel_event is not None:
            effective_cancel_event = cancel_event
            if registry_cancel_event.is_set():
                effective_cancel_event.set()
        else:
            effective_cancel_event = registry_cancel_event

        def _is_cancelled() -> bool:
            if effective_cancel_event.is_set():
                return True
            if registry_cancel_event.is_set():
                effective_cancel_event.set()
                return True
            if self.task_registry.is_cancelled(active_task_id):
                effective_cancel_event.set()
                return True
            return False

        yield {
            "type": "status",
            "stage": "plan",
            "task_id": active_task_id,
            "message": (
                "YZ Asistan başlatıldı (Bulut Gemini)…"
                if provider_name == "cloud_gemini"
                else f"YZ Asistan başlatıldı ({active_local_name} · Düşünme: {'Açık' if effective_think else 'Kapalı'})…"
            ),
        }

        history: list[dict[str, str]] = []
        notes: list[str] = []
        if resume_task_id and resumed_completed:
            notes.append(
                f"Görev {active_task_id} kaldığı yerden devam ettirildi (korunan adımlar: {', '.join(resumed_completed.keys())})."
            )
        if prepared_context is not None and (getattr(prepared_context, "context_used", None) or {}).get("applied"):
            notes.append(f"Oturum bağlamı uygulandı: {effective_question[:160]}")
        sources: list[dict[str, Any]] = []
        evidence_entries: list[dict[str, Any]] = []
        calculations: list[dict[str, Any]] = []
        doc_coverage_tracker: dict[tuple[int, Optional[int]], dict[str, Any]] = {}
        seen_source_keys: set[str] = set()
        seen_tool_sigs: set[str] = set()
        executed_scripts: list[dict[str, Any]] = []
        created_pdfs: list[dict[str, Any]] = []
        created_outputs: list[dict[str, Any]] = []
        thinking_parts: list[str] = []
        final_answer_text = ""
        stream_error = False
        stream_truncated = False
        stream_warnings: list[str] = []
        archive_tool_called = False
        web_tool_called = False
        is_cancelled = False

        # Önceki denemede tamamlanan search/read/calculate adımlarının verilerini geri yükle
        for done_step_name in ("search", "read", "calculate"):
            step_out = resumed_completed.get(done_step_name)
            if not isinstance(step_out, dict):
                continue
            for src in step_out.get("sources") or []:
                if not isinstance(src, dict):
                    continue
                s_key = (
                    src.get("url")
                    or f"doc:{src.get('doc_id')}:{src.get('chunk_index') or src.get('char_start')}"
                )
                if s_key not in seen_source_keys:
                    seen_source_keys.add(s_key)
                    sources.append(src)
            for ev_item in step_out.get("evidence_entries") or []:
                if isinstance(ev_item, dict):
                    evidence_entries.append(ev_item)
            for calc_item in step_out.get("calculations") or []:
                if isinstance(calc_item, dict):
                    calculations.append(calc_item)
            if step_out.get("tool_sig"):
                seen_tool_sigs.add(str(step_out["tool_sig"]))
            if step_out.get("archive_tool_called"):
                archive_tool_called = True
            if step_out.get("web_tool_called"):
                web_tool_called = True
            if step_out.get("tool_call_raw") and step_out.get("result_text"):
                history.append({"role": "ASİSTAN ARAÇ ÇAĞRISI", "content": str(step_out["tool_call_raw"])})
                history.append(
                    {
                        "role": f"ARAÇ SONUCU ({step_out.get('tool_name') or done_step_name})",
                        "content": str(step_out["result_text"]),
                    }
                )

        norm_q = normalize_turkish((effective_question or "").lower())
        user_wants_file = bool(
            export_pdf
            or save_to_desktop
            or any(
                kw in norm_q
                for kw in (
                    "pdf",
                    "excel",
                    "xlsx",
                    "csv",
                    "word",
                    "docx",
                    "masaustu",
                    "kaydet",
                    "dosya olustur",
                    "rapor olustur",
                    "aktar",
                )
            )
        )
        nudged_for_file = False
        emitted_sources = False
        last_step_was_tool = False
        completed_tool_steps: set[str] = set(resumed_completed.keys())

        def _indicates_missing_data(text: str) -> bool:
            low = (text or "").lower()
            if not low:
                return False
            if any(p in low for p in ("sadece örnek", "yalnızca örnek", "gerçek veri yok", "gerçek borç")):
                return True
            has_neg = any(n in low for n in ("bulunamadı", "bulunmamaktadır", "yoktur", "mevcut değil", "yer almıyor", "veri yok"))
            has_scope = any(s in low for s in ("veri", "kayıt", "tutar", "borç", "belge", "arşivde", "örnek"))
            return has_neg and has_scope

        step = 0
        while step < max_steps:
            if _is_cancelled():
                is_cancelled = True
                break
            step += 1
            claimed_without_file = bool(final_answer_text and not created_outputs and self._claims_file_created(final_answer_text))
            data_absent = bool(final_answer_text and not claimed_without_file and _indicates_missing_data(final_answer_text))
            nudge_now = bool(
                (claimed_without_file or (user_wants_file and not data_absent))
                and not created_outputs
                and not nudged_for_file
                and final_answer_text
            )
            if nudge_now:
                nudged_for_file = True

            prompt = self._build_agent_prompt(
                question=effective_question,
                history=history,
                allow_web_search=allow_web_search,
                allow_archive_search=allow_archive_search,
                nudge_python_pdf=nudge_now,
                conversation_history=conversation_history,
                prepared_context=prepared_context,
            )

            yield {
                "type": "status",
                "stage": "synthesize",
                "task_id": active_task_id,
                "message": (
                    f"{step}. Adım: İstenen dosyayı oluşturmak için Python kodu hazırlanıyor…"
                    if nudge_now
                    else (
                        "Yanıt oluşturuluyor…"
                        if step == 1
                        else f"{step}. Adım: Sonraki işlem değerlendiriliyor…"
                    )
                ),
            }

            ollama_kw: dict[str, Any] = {"multi_step": True}
            if clean_local_model:
                ollama_kw["model"] = clean_local_model
            if think_mode is not None:
                ollama_kw["think_override"] = think_mode
            if self._accepts_kwarg(provider.stream_ollama_api, "cancel_event"):
                ollama_kw["cancel_event"] = effective_cancel_event

            gemini_kw: dict[str, Any] = {}
            if self._accepts_kwarg(provider.stream_gemini_api, "cancel_event"):
                gemini_kw["cancel_event"] = effective_cancel_event

            stream_iter = (
                provider.stream_gemini_api(prompt, **gemini_kw)
                if provider_name == "cloud_gemini"
                else provider.stream_ollama_api(prompt, **ollama_kw)
            )

            turn_buf = ""
            streaming_direct = False
            is_tool_candidate = False
            turn_tokens: list[str] = []
            turn_error: Optional[str] = None
            step_has_thinking = False

            for ev in stream_iter:
                if _is_cancelled() or ev.get("type") == "cancelled":
                    is_cancelled = True
                    msg = str(ev.get("message") or "Görev kullanıcı isteğiyle iptal edildi.")
                    notes.append(msg)
                    stream_warnings.append(msg)
                    yield {"type": "status", "stage": "cancelled", "task_id": active_task_id, "message": msg}
                    break
                ev_type = ev.get("type")
                if ev_type == "meta":
                    if ev.get("num_ctx"):
                        note = f"Otomatik bağlam penceresi: num_ctx={ev['num_ctx']}"
                        if note not in notes:
                            notes.append(note)
                    yield ev
                elif ev_type == "thinking":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        if not step_has_thinking:
                            step_has_thinking = True
                            header = f"--- {step}. Adım ---\n" if not thinking_parts else f"\n\n--- {step}. Adım ---\n"
                            thinking_parts.append(header)
                            yield {"type": "thinking", "delta": header}
                        thinking_parts.append(delta)
                        yield ev
                elif ev_type == "loop_detected":
                    msg = str(ev.get("message") or "Model tekrar döngüsüne girdiği için adım erken durduruldu.")
                    notes.append(f"{step}. Adım: {msg}")
                    stream_error = True
                    stream_truncated = True
                    stream_warnings.append(msg)
                    yield {
                        "type": "status",
                        "stage": "loop_recovery",
                        "message": "Tekrar döngüsü algılandı, yanıt toparlanıyor…",
                    }
                elif ev_type == "token":
                    delta = str(ev.get("delta") or "")
                    if not delta:
                        continue
                    turn_tokens.append(delta)
                    if streaming_direct:
                        yield {"type": "token", "delta": delta}
                    else:
                        turn_buf += delta
                        stripped = turn_buf.lstrip()
                        if not is_tool_candidate and len(stripped) >= 20:
                            low_head = stripped.lower()
                            if (
                                low_head.startswith("{")
                                or low_head.startswith("<tool_call")
                                or low_head.startswith("<run_python")
                                or low_head.startswith("```json")
                                or low_head.startswith("```tool")
                            ):
                                is_tool_candidate = True
                                yield {
                                    "type": "status",
                                    "stage": "tool_prepare",
                                    "message": "YZ araç / Python kodu hazırlıyor…",
                                }
                            elif not nudge_now:
                                streaming_direct = True
                                yield {"type": "token", "delta": turn_buf}
                                turn_buf = ""
                elif ev_type == "error":
                    turn_error = str(ev.get("message") or "Model akışı tamamlanamadı.")
                    notes.append(turn_error)
                    stream_error = True
                    if ev.get("truncated"):
                        stream_truncated = True
                    stream_warnings.append(turn_error)

            if is_cancelled or _is_cancelled():
                is_cancelled = True
                break

            raw_turn = provider._strip_thinking_trace("".join(turn_tokens))
            tool_call = self._extract_tool_call(raw_turn)

            if tool_call is not None:
                tool_name, args = tool_call
                norm_tool = tool_name.strip().lower()
                tool_sig = f"{norm_tool}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                if tool_sig in seen_tool_sigs or (norm_tool == "run_python" and created_outputs):
                    history.append(
                        {
                            "role": "SİSTEM",
                            "content": "İstenen işlem/dosya zaten tamamlandı. Tekrar araç çağırma, sadece nihai Türkçe Markdown yanıtını yaz.",
                        }
                    )
                    continue
                seen_tool_sigs.add(tool_sig)

                registry_step = {
                    "search_archive": "search",
                    "web_search": "search",
                    "read_archive_document": "read",
                    "run_python": "produce",
                }.get(norm_tool)

                status_labels = {
                    "web_search": f"İnternette aranıyor: {args.get('query', '')[:60]}…",
                    "search_archive": f"Arşivde aranıyor: {args.get('query', '')[:60]}…",
                    "read_archive_document": "Arşiv belgesi okunuyor…",
                    "run_python": "YZ'nin yazdığı Python kodu çalıştırılıyor…",
                }
                yield {
                    "type": "status",
                    "stage": f"tool:{tool_name}",
                    "task_id": active_task_id,
                    "message": status_labels.get(tool_name, f"Araç çalıştırılıyor: {tool_name}"),
                }
                last_step_was_tool = True
                if registry_step:
                    self.task_registry.start_step(
                        active_task_id,
                        registry_step,
                        input_data={"tool_name": norm_tool, "args": args},
                    )
                prev_calc_len = len(calculations)
                prev_ev_len = len(evidence_entries)
                result_text, new_sources, file_made = self._run_tool(
                    tool_name=tool_name,
                    args=args,
                    allow_web_search=allow_web_search,
                    allow_archive_search=allow_archive_search,
                    sources=sources,
                    seen_source_keys=seen_source_keys,
                    executed_scripts=executed_scripts,
                    created_pdfs=created_pdfs,
                    created_outputs=created_outputs,
                    archive_top_k=archive_top_k,
                    evidence_entries=evidence_entries,
                    calculations=calculations,
                    question=effective_question,
                    save_to_desktop=save_to_desktop,
                    doc_coverage_tracker=doc_coverage_tracker,
                    cancel_event=effective_cancel_event,
                )
                if new_sources:
                    new_sources = enrich_citations(new_sources, self.engine.catalog)
                    sources = enrich_citations(sources, self.engine.catalog)
                if new_sources or not emitted_sources:
                    emitted_sources = True
                    yield {"type": "sources", "sources": list(sources)}

                if norm_tool == "run_python":
                    last_exec = executed_scripts[-1] if executed_scripts else {"ok": False, "returncode": -1, "status": "failed"}
                    out_count = len(last_exec.get("created_outputs") or [])
                    notes.append(
                        f"Python çalıştırıldı (exit={last_exec['returncode']})"
                        + (f" · {out_count} dosya üretildi" if file_made else "")
                    )
                    for exec_w in last_exec.get("warnings") or []:
                        if exec_w not in stream_warnings:
                            stream_warnings.append(exec_w)
                        notes.append(f"Dosya uyarısı: {exec_w}")
                    if last_exec.get("status") == "cancelled" or _is_cancelled():
                        is_cancelled = True
                        self.task_registry.fail_step(
                            active_task_id,
                            "produce",
                            "Python üretimi kullanıcı isteğiyle iptal edildi.",
                            cancelled=True,
                        )
                        break
                    if last_exec.get("ok"):
                        if len(calculations) > prev_calc_len:
                            self.task_registry.start_step(active_task_id, "calculate", input_data={"tool_name": "run_python"})
                            self.task_registry.complete_step(
                                active_task_id,
                                "calculate",
                                output_data={"calculations": calculations[prev_calc_len:]},
                            )
                            completed_tool_steps.add("calculate")
                        self.task_registry.complete_step(
                            active_task_id,
                            "produce",
                            output_data={
                                "created_outputs": list(last_exec.get("created_outputs") or []),
                                "task_dir": last_exec.get("task_dir"),
                                "manifest_path": last_exec.get("manifest_path"),
                            },
                            source_versions=new_sources or sources,
                        )
                        completed_tool_steps.add("produce")
                    else:
                        fail_msg = "; ".join(last_exec.get("warnings") or []) or str(last_exec.get("stderr") or "Python başarısız.")
                        self.task_registry.fail_step(
                            active_task_id,
                            "produce",
                            fail_msg[:400],
                            output_data={"rejected_outputs": list(last_exec.get("rejected_outputs") or [])},
                        )
                elif norm_tool in {"web_search", "search_archive", "read_archive_document"}:
                    if norm_tool == "web_search":
                        web_tool_called = True
                        notes.append(f"YZ internet araması yaptı: {args.get('query', '')}")
                    elif norm_tool == "search_archive":
                        archive_tool_called = True
                        notes.append(f"YZ arşiv araması yaptı: {args.get('query', '')}")
                    elif norm_tool == "read_archive_document":
                        archive_tool_called = True
                        notes.append(f"YZ belge okudu: {args.get('doc_id') or args.get('file_name')}")
                    if registry_step:
                        self.task_registry.complete_step(
                            active_task_id,
                            registry_step,
                            output_data={
                                "tool_name": norm_tool,
                                "tool_sig": tool_sig,
                                "tool_call_raw": raw_turn,
                                "result_text": result_text[:12000],
                                "sources": list(new_sources),
                                "evidence_entries": list(evidence_entries[prev_ev_len:]),
                                "archive_tool_called": archive_tool_called,
                                "web_tool_called": web_tool_called,
                            },
                            source_versions=new_sources,
                        )
                        completed_tool_steps.add(registry_step)

                history.append({"role": "ASİSTAN ARAÇ ÇAĞRISI", "content": raw_turn})
                history.append({"role": f"ARAÇ SONUCU ({tool_name})", "content": result_text})

                if _is_cancelled():
                    is_cancelled = True
                    break
                if nudge_now and file_made and final_answer_text:
                    break
                continue

            # Araç çağrısı ayrıştırılamadıysa ama çıktı bozuk JSON / <run_python> taslağıysa kullanıcıya sızdırma
            if self._looks_like_malformed_tool_call(raw_turn):
                notes.append(f"{step}. Adım: Bozuk araç çağrısı ayrıştırılamadı, yeniden biçimlendirme isteniyor.")
                if step < max_steps:
                    history.append(
                        {
                            "role": "SİSTEM",
                            "content": (
                                "Önceki araç çağrın geçerli ayrıştırılamadı (muhtemelen JSON içinde kaçırılmamış satır sonu, "
                                "fazla süslü parantez veya yarım kesilen HTML/CSS vardı). "
                                "Python kodu çalıştırmak için kodunu `<run_python>...</run_python>` etiketi içine yaz "
                                "(PDF için kısa `PdfExportService` yardımcısını tercih et) veya geçerli tek satır JSON döndür. "
                                "Ham JSON'ı düz metin olarak yazdırma."
                            ),
                        }
                    )
                    continue
                turn_buf = ""
                break

            # Araç çağrısı yok -> normal metin yanıtı
            last_step_was_tool = False
            if nudge_now:
                # Model nudge turunda araç çağırmadı; ilk yanıtı koru
                break

            if not streaming_direct and turn_buf:
                yield {"type": "token", "delta": turn_buf}
                turn_buf = ""

            if raw_turn:
                cleaned_turn = re.sub(
                    r"^```(?:markdown|md)\s*\n(.*?)\n```\s*$",
                    r"\1",
                    raw_turn.strip(),
                    flags=re.DOTALL | re.IGNORECASE,
                ).strip()
                final_answer_text = cleaned_turn or raw_turn
            final_data_absent = bool(
                final_answer_text
                and not self._claims_file_created(final_answer_text)
                and _indicates_missing_data(final_answer_text)
            )
            needs_nudge = bool(
                (self._claims_file_created(final_answer_text) or (user_wants_file and not final_data_absent))
                and not created_outputs
                and not nudged_for_file
                and step < max_steps
            )
            if needs_nudge:
                # Bir defalık Python dosya oluşturma hatırlatması dene
                history.append({"role": "ASİSTAN TASLAK YANITI", "content": raw_turn})
                continue
            break

        has_arch_ev = any(e.get("source_type") == "archive" for e in evidence_entries)
        has_web_ev = any(e.get("source_type") == "web" for e in evidence_entries)
        if has_arch_ev and has_web_ev:
            knowledge_type = "mixed"
        elif has_arch_ev or archive_tool_called:
            knowledge_type = "archive"
        elif has_web_ev or web_tool_called:
            knowledge_type = "web"
        else:
            knowledge_type = "general"

        doc_coverage_list: list[dict[str, Any]] = []
        resumable_task: Optional[dict[str, Any]] = None
        for cov_item in doc_coverage_tracker.values():
            total_c = int(cov_item.get("total_chars") or 0)
            cov_c = int(cov_item.get("covered_chars") or 0)
            ratio = round(cov_c / total_c, 4) if total_c > 0 else 0.0
            summary_item = {
                "doc_id": cov_item["doc_id"],
                "version_id": cov_item["version_id"],
                "file_name": cov_item["file_name"],
                "total_chars": total_c,
                "covered_chars": cov_c,
                "covered_ranges": cov_item["covered_ranges"],
                "coverage_ratio": ratio,
                "is_complete_document": bool(cov_item.get("is_complete_document")),
                "has_more": bool(cov_item.get("has_more")),
                "next_cursor": cov_item.get("next_cursor"),
                "source_kind": cov_item.get("source_kind"),
            }
            doc_coverage_list.append(summary_item)
            if resumable_task is None and summary_item["has_more"] and summary_item["next_cursor"]:
                resumable_task = {
                    "doc_id": summary_item["doc_id"],
                    "version_id": summary_item["version_id"],
                    "file_name": summary_item["file_name"],
                    "covered_ranges": summary_item["covered_ranges"],
                    "covered_chars": cov_c,
                    "total_chars": total_c,
                    "next_cursor": summary_item["next_cursor"],
                }

        abstained = False
        missing_evidence = False
        validation_rejected = False
        verified = True
        numeric_verified = True
        semantic_verified = True
        is_fallback = False
        budget_exceeded = bool(step >= max_steps and last_step_was_tool and not final_answer_text and not created_outputs)
        warnings: list[str] = list(stream_warnings)

        self.task_registry.start_step(active_task_id, "validate")
        if is_cancelled:
            verified = False
            is_fallback = True
            if not any("iptal" in w.lower() for w in warnings):
                warnings.append("Görev kullanıcı isteğiyle iptal edildi.")
            if not final_answer_text:
                final_answer_text = "Görev kullanıcı isteğiyle iptal edildi; tamamlanmamış kısmi çıktılar yayımlanmadı."
            self.task_registry.fail_step(active_task_id, "validate", "Görev iptal edildi.", cancelled=True)
        elif not final_answer_text:
            if created_outputs:
                last_out = created_outputs[-1]
                loc_info = last_out.get("desktop_path") or last_out["file_path"]
                final_answer_text = (
                    f"### Dosya Oluşturuldu\n\n"
                    f"Python kodu çalıştırılarak **{last_out['file_name']}** dosyası oluşturuldu.\n\n"
                    f"- Konum: `{loc_info}`\n"
                )
                self.task_registry.complete_step(active_task_id, "validate", output_data={"verified": True, "file_created": True})
            elif budget_exceeded and evidence_entries:
                is_fallback = True
                verified = False
                warnings.append("Adım bütçesi sınırı nedeniyle belge kısmi olarak okundu.")
                if resumable_task:
                    warnings.append(f"Devam etmek için cursor={resumable_task['next_cursor']} kullanın.")
                snippets = "\n".join(
                    f"- **{e.get('file_name') or 'Kaynak'} ({e.get('char_start', 0)}–{e.get('char_end', 0)}):** {str(e.get('text') or '')[:280]}"
                    for e in evidence_entries[:4]
                )
                final_answer_text = (
                    "### Kısmi Araştırma Özeti (Adım Sınırı)\n\n"
                    "Belirlenen adım bütçesi içinde belgenin yalnızca bir bölümü okunabildi:\n\n"
                    + snippets
                )
                self.task_registry.complete_step(active_task_id, "validate", output_data={"verified": False, "budget_exceeded": True})
            else:
                is_fallback = True
                verified = False
                provider_name = "extractive_fallback"
                warnings.append("Model yanıt üretemedi veya akış yarıda kesildi.")
                final_answer_text = (
                    "Model yanıt üretemedi. Lütfen yerel Ollama servisinin veya bulut bağlantısının aktif olduğunu doğrulayın."
                )
                self.task_registry.fail_step(active_task_id, "validate", "Model yanıt üretemedi.")
        else:
            missing_data = _indicates_missing_data(final_answer_text)
            if missing_data:
                abstained = True
                missing_evidence = True
                verified = False
                warnings.append("Kanıt eksikliği nedeniyle çekimser yanıt döndürüldü.")
                self.task_registry.complete_step(active_task_id, "validate", output_data={"verified": False, "abstained": True})
            elif knowledge_type != "general":
                report = verify_answer_claims(
                    final_answer_text,
                    evidence_entries,
                    calculations=calculations,
                    knowledge_type=knowledge_type,
                )
                numeric_verified = report.numeric_verified
                semantic_verified = report.semantic_verified
                verified = report.verified
                if not report.verified:
                    validation_rejected = True
                    abstained = True
                    is_fallback = True
                    provider_name = "extractive_fallback"
                    warnings.extend(report.warnings)
                    notes.append(
                        "Doğrulama katmanı yanıtı reddetti: "
                        + ("; ".join(report.warnings) if report.warnings else "tutarsızlık")
                    )
                    excerpt_lines = [
                        f"- **{e.get('file_name') or 'Kaynak'}:** {str(e.get('text') or '')[:320]}"
                        for e in evidence_entries[:4]
                    ]
                    final_answer_text = (
                        "### Doğrulama Uyarısı — Yanıt Yayınlanmadı\n\n"
                        "Modelin ürettiği taslak yanıt kaynak belgelerdeki sayısal değerler veya hükümlerle çeliştiği için güvenlik/doğrulama katmanı tarafından reddedildi.\n\n"
                        + ("**Tespit edilen sorunlar:**\n" + "\n".join(f"- {w}" for w in report.warnings) + "\n\n" if report.warnings else "")
                        + ("**Dayanak kaynak kesitleri:**\n" + "\n".join(excerpt_lines) if excerpt_lines else "")
                    )
                    self.task_registry.fail_step(
                        active_task_id,
                        "validate",
                        "; ".join(report.warnings) or "Doğrulama katmanı reddetti.",
                    )
                else:
                    self.task_registry.complete_step(
                        active_task_id,
                        "validate",
                        output_data={"verified": True, "numeric_verified": numeric_verified, "semantic_verified": semantic_verified},
                    )
            else:
                self.task_registry.complete_step(active_task_id, "validate", output_data={"verified": verified})

        if archive_tool_called and not has_arch_ev:
            missing_evidence = True
            if "Arşiv aramasında eşleşen kanıt bulunamadı." not in warnings:
                warnings.append("Arşiv aramasında eşleşen kanıt bulunamadı.")
        if stream_truncated:
            warnings.append("Model yanıtı uzunluk/bağlam sınırında kesildiği için çıktı kısmi olarak işaretlendi.")

        # Eğer API üzerinden açıkça export_pdf=True istendiyse ve YZ yine de Python ile PDF üretemediyse yedek oluştur
        pdf_info: Optional[dict[str, Any]] = (
            next((p for p in reversed(created_pdfs) if p.get("desktop_path")), created_pdfs[-1])
            if created_pdfs
            else None
        )
        if (
            pdf_info is None
            and not is_cancelled
            and (export_pdf or save_to_desktop)
            and final_answer_text
            and provider_name != "extractive_fallback"
            and not validation_rejected
        ):
            try:
                self.task_registry.start_step(active_task_id, "produce", input_data={"tool_name": "pdf_export_fallback"})
                pdf_info = self.pdf_export.export_markdown_to_pdf(
                    title=question[:80],
                    markdown_text=final_answer_text,
                    save_to_desktop=save_to_desktop,
                )
                created_outputs.append(pdf_info)
                notes.append("Yedek PDF dönüştürücü ile PDF hazırlandı.")
                self.task_registry.complete_step(active_task_id, "produce", output_data={"created_outputs": [pdf_info]})
                completed_tool_steps.add("produce")
            except Exception as exc:
                notes.append(f"PDF oluşturulamadı: {exc}")
                self.task_registry.fail_step(active_task_id, "produce", f"PDF oluşturulamadı: {exc}")

        extra_coverage: dict[str, Any] = {"task_id": active_task_id}
        if doc_coverage_list:
            extra_coverage["document_coverage"] = doc_coverage_list
        if resumable_task is not None:
            extra_coverage["resumable_task"] = resumable_task
        if prepared_context is not None and getattr(prepared_context, "context_used", None):
            extra_coverage["context_used"] = prepared_context.context_used

        contract = finalize_contract_fields(
            mode="assistant",
            knowledge_type=knowledge_type,
            answer_text=final_answer_text,
            citations=sources,
            catalog=self.engine.catalog,
            calculations=calculations,
            warnings=warnings,
            file_exports=created_outputs,
            abstained=abstained,
            verified=verified,
            numeric_verified=numeric_verified,
            semantic_verified=semantic_verified,
            truncated=stream_truncated,
            stream_error=stream_error,
            missing_evidence=missing_evidence,
            validation_rejected=validation_rejected,
            is_fallback=is_fallback,
            budget_exceeded=budget_exceeded,
            cancelled=is_cancelled,
            evidence_char_count=sum(len(str(e.get("text") or "")) for e in evidence_entries),
            extra_coverage=extra_coverage or None,
        )

        self.task_registry.start_step(active_task_id, "publish")
        if contract["status"] in {"completed", "partial"}:
            self.task_registry.complete_step(
                active_task_id,
                "publish",
                output_data={"status": contract["status"], "file_exports": contract["file_exports"]},
            )
            for opt_step in ("search", "read", "calculate", "produce"):
                self.task_registry.skip_step(active_task_id, opt_step, reason="Bu görevde gerekmedi.")
        else:
            self.task_registry.fail_step(
                active_task_id,
                "publish",
                "; ".join(contract["warnings"]) or f"Görev durumu: {contract['status']}",
                cancelled=is_cancelled,
            )

        elapsed_ms = round((time.perf_counter() - run_started_t) * 1000.0, 2)
        self.task_registry.finish_task(
            active_task_id,
            status=contract["status"],
            error_message="; ".join(contract["warnings"]) if contract["status"] in {"failed", "cancelled"} else None,
            payload={
                "status": contract["status"],
                "provider_used": provider_name,
                "file_exports": contract["file_exports"],
                "answer_preview": (final_answer_text or "")[:500],
            },
            source_versions=contract["citations"],
            metrics={
                "elapsed_ms": elapsed_ms,
                "steps_executed": step,
                "sources_count": len(contract["citations"]),
                "outputs_count": len(contract["file_exports"]),
            },
            model_name=model_label,
        )
        progress_snapshot = self.task_registry.estimate_progress(active_task_id)
        contract["coverage"]["task_id"] = active_task_id
        contract["coverage"]["task_progress"] = progress_snapshot

        if not emitted_sources:
            yield {"type": "sources", "sources": contract["citations"]}

        payload = {
            "task_id": active_task_id,
            "question": question,
            "answer_text": final_answer_text,
            "provider_used": provider_name,
            "abstained": abstained,
            "citations": contract["citations"],
            "security_notes": notes,
            "thinking": "".join(thinking_parts).strip(),
            "executed_scripts": executed_scripts,
            "pdf_export": pdf_info,
            "file_exports": contract["file_exports"],
            "status": contract["status"],
            "coverage": contract["coverage"],
            "calculations": contract["calculations"],
            "warnings": contract["warnings"],
            "task_progress": progress_snapshot,
        }
        yield {"type": "done", "payload": payload}

    def run(
        self,
        question: str,
        prefer_cloud: bool = False,
        allow_web_search: bool = True,
        allow_archive_search: bool = True,
        export_pdf: bool = False,
        save_to_desktop: bool = False,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        conversation_history: Optional[list[dict[str, str]]] = None,
        archive_top_k: int = 8,
        prepared_context: Optional[Any] = None,
        task_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        resume_task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Otonom asistanı senkron olarak çalıştırır ve son çıktıyı döner."""
        final_payload: dict[str, Any] = {}
        for ev in self.stream_run(
            question=question,
            prefer_cloud=prefer_cloud,
            allow_web_search=allow_web_search,
            allow_archive_search=allow_archive_search,
            export_pdf=export_pdf,
            save_to_desktop=save_to_desktop,
            local_model=local_model,
            think_mode=think_mode,
            conversation_history=conversation_history,
            archive_top_k=archive_top_k,
            prepared_context=prepared_context,
            task_id=task_id,
            cancel_event=cancel_event,
            resume_task_id=resume_task_id,
        ):
            if ev.get("type") == "done":
                final_payload = ev.get("payload") or {}
        return final_payload
