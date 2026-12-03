"""İstanbulzemin AI — Excel, Finans ve Yapısal Veri Analizi Servisi (Faz 6).

Özellikler:
1. Kesin Matematiksel Hesaplama (Zero LLM Arithmetic Hallucination):
   - Model kafasından toplama/çıkarma yapmaz; Python ve SQL üzerinden kuruşu kuruşuna (%100) hesaplar.
2. Türkçe Sayı, Tutar ve Para Birimi Standartlaştırma:
   - "2.450.000 TL", "125.500,75 TL", "$45,000", "220 kPa" -> float + birim ayrıştırma.
3. Hücre ve Koordinat İzlenebilirliği (Cell-Level Provenance):
   - Hesaplamaya giren her satırın kaynak dosyası, çalışma sayfası ve hücre adresi (örn. `Maaşlar.xlsx!Bordro!D14`) korunur.
4. Gelişmiş Projeksiyon ve Simülasyon Motoru:
   - Enflasyon oranına göre maaş zamları
   - Görev/unvan bazlı kıdem ve unvan çarpanları
   - SGK ve işveren maliyeti katsayıları
   - Eski toplam, yeni toplam ve şirkete ek maliyet raporu
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from models.catalog_model import CatalogModel
from models.schemas import CalculationResult, StructuredTableRecord


class AnalyticsService:
    """Faz 6 — Yapısal Veri, Excel Tabloları ve Finansal Hesaplama Motoru."""

    def __init__(self, catalog: CatalogModel) -> None:
        self.catalog = catalog

    def parse_numeric_value(self, raw_str: Any) -> tuple[Optional[float], Optional[str]]:
        """Türkçe ve uluslararası para birimleri, virgüllü sayılar ve tutarları ayrıştırır.

        Örnekler:
        - "2.450.000 TL" -> (2450000.0, "TL")
        - "125.500,75 TL" -> (125500.75, "TL")
        - "$45,000.50" -> (45000.5, "USD")
        - "220 kPa" -> (220.0, "kPa")
        """
        if raw_str is None:
            return None, None
        if isinstance(raw_str, (int, float)):
            return float(raw_str), None

        text = str(raw_str).strip()
        if not text:
            return None, None
        if text.startswith("="):
            raise ValueError("Formül hücresi için doğrulanmış hesaplanmış değer gerekli.")

        # Para birimi veya fiziksel birim tespiti
        unit = None
        if "TL" in text.upper() or "₺" in text:
            unit = "TL"
        elif "$" in text or "USD" in text.upper():
            unit = "USD"
        elif "€" in text or "EUR" in text.upper():
            unit = "EUR"
        elif "KPA" in text.upper():
            unit = "kPa"
        elif "%" in text:
            unit = "%"

        # Rakamlar ve ayraçlar dışındakileri temizle
        clean = re.sub(r"[^\d,.-]", "", text)
        if not clean:
            return None, unit

        # Türkçe ve Uluslararası format analizi:
        if "," in clean and "." in clean:
            if clean.rfind(",") > clean.rfind("."):
                # Türkçe: binlik nokta, ondalık virgül (örn. 2.450.000,50)
                clean = clean.replace(".", "").replace(",", ".")
            else:
                # Uluslararası: binlik virgül, ondalık nokta (örn. 45,000.50)
                clean = clean.replace(",", "")
        elif "." in clean:
            # Sadece nokta var: örn. "2.450.000", "85.000" veya "220.5"
            parts = clean.split(".")
            if len(parts) > 2:
                # Yalnızca gerçek binlik gruplama (3'er hane) ise sayı say;
                # "301.01.001" (hesap kodu) veya "29.11.2025" (tarih) sayı değildir.
                lead = parts[0].lstrip("-")
                if lead.isdigit() and 1 <= len(lead) <= 3 and all(len(p) == 3 and p.isdigit() for p in parts[1:]):
                    clean = clean.replace(".", "")
                else:
                    return None, unit
            elif len(parts) == 2:
                # Tek nokta: eğer son kısım 3 basamaklı ise binlik ayracıdır (örn. 85.000)
                if len(parts[1]) == 3:
                    clean = clean.replace(".", "")
                # Aksi halde ondalıktır (örn. 220.5, 45.50)
        elif "," in clean:
            # Sadece virgül var: örn. "125,50" veya "2,450,000"
            parts = clean.split(",")
            if len(parts) > 2:
                lead = parts[0].lstrip("-")
                if lead.isdigit() and 1 <= len(lead) <= 3 and all(len(p) == 3 and p.isdigit() for p in parts[1:]):
                    clean = clean.replace(",", "")
                else:
                    return None, unit
            elif len(parts) == 2:
                if len(parts[1]) == 3:
                    clean = clean.replace(",", "")
                else:
                    clean = clean.replace(",", ".")

        try:
            val = float(clean)
            return val, unit
        except ValueError:
            return None, unit

    @staticmethod
    def _is_aggregate_formula(formula: Optional[str]) -> bool:
        if not formula:
            return False
        return bool(re.match(r"^=\s*\+?\s*(SUM|TOPLA|SUBTOTAL|ALTTOPLAM|AVERAGE|ORTALAMA)\s*\(", formula.strip(), re.IGNORECASE))

    @staticmethod
    def _col_letter_from_addr(addr: str, col_index: int) -> str:
        letters = "".join(ch for ch in (addr or "") if ch.isalpha())
        return letters or f"C{col_index}"

    @staticmethod
    def _looks_like_header_text(val: Any) -> bool:
        if val is None or isinstance(val, (int, float)):
            return False
        s = str(val).strip()
        if not s or len(s) > 45 or s.startswith("="):
            return False
        # Tarih veya salt sayısal değer başlık değildir
        if re.fullmatch(r"[\d\s.,:/\-]+", s):
            return False
        return any(ch.isalpha() for ch in s)

    def reconstruct_table(self, doc_id: int, sheet_name: Optional[str] = None) -> list[StructuredTableRecord]:
        """SQLite `cells` tablosundaki ayrık hücreleri yapısal satır-sütun tablosuna dönüştürür."""
        cells = self.catalog.get_cells_by_doc_id(doc_id=doc_id, sheet_name=sheet_name)
        if not cells:
            return []

        doc_meta = self.catalog.get_document_by_id(doc_id)
        file_name = doc_meta["file_name"] if doc_meta else f"Belge_{doc_id}"

        # sheet_name'e göre ham hücreleri grupla
        raw_sheets: dict[str, dict[int, dict[int, dict[str, Any]]]] = {}
        for c in cells:
            s_name = c["sheet_name"]
            r_idx = c["row_index"]
            c_idx = c["col_index"]
            raw_sheets.setdefault(s_name, {}).setdefault(r_idx, {})[c_idx] = c

        records: list[StructuredTableRecord] = []
        for s_name, by_row in raw_sheets.items():
            sorted_rows = sorted(by_row.keys())
            if not sorted_rows:
                continue

            # Başlık satırı seçimi:
            # 1) Sentetik testler (row_index=0)
            # 2) Gerçek Excel tabloları: ilk 10 satır içinde >=2 kısa metin başlıklı ilk satır
            # 3) Aksi halde ilk satır
            if 0 in by_row:
                header_row = 0
            else:
                header_row = sorted_rows[0]
                first_cells = by_row[header_row].values()
                indexed_data_row = header_row > 1 and any(
                    self._looks_like_header_text(cell.get("column_header"))
                    and cell["column_header"] != cell["raw_value"]
                    and cell["column_header"] != self._col_letter_from_addr(cell["cell_address"], cell["col_index"])
                    for cell in first_cells
                )
                if indexed_data_row:
                    header_row -= 1
                else:
                    for cand_r in sorted_rows[:10]:
                        row_cells = list(by_row[cand_r].values())
                        if len(row_cells) >= 2 and all(self._looks_like_header_text(cell["raw_value"]) for cell in row_cells):
                            header_row = cand_r
                            break

            # Başlıkları çıkar ve aynı sayfadaki tekrar eden sütun adlarını (örn. iki tane 'gün') ayrıştır
            sheet_headers: dict[int, str] = {}
            used_names: set[str] = set()
            all_col_indices = sorted({c_idx for r_cells in by_row.values() for c_idx in r_cells})

            for c_idx in all_col_indices:
                header_cell = by_row.get(header_row, {}).get(c_idx)
                candidate_name: Optional[str] = None
                if header_cell is not None and self._looks_like_header_text(header_cell["raw_value"]):
                    candidate_name = str(header_cell["raw_value"]).strip()
                else:
                    # Herhangi bir satırdaki column_header bilgisini (sayı/tarih değilse) kullan
                    for r_idx in sorted_rows:
                        cell_obj = by_row[r_idx].get(c_idx)
                        if cell_obj and cell_obj.get("column_header") and self._looks_like_header_text(cell_obj["column_header"]):
                            candidate_name = str(cell_obj["column_header"]).strip()
                            break
                sample_cell = next((by_row[r].get(c_idx) for r in sorted_rows if by_row[r].get(c_idx)), None)
                resolved_name = candidate_name or self._col_letter_from_addr(sample_cell["cell_address"] if sample_cell else "", c_idx)

                if resolved_name in used_names:
                    suffix = self._col_letter_from_addr(sample_cell["cell_address"] if sample_cell else "", c_idx)
                    resolved_name = f"{resolved_name} ({suffix})"
                used_names.add(resolved_name)
                sheet_headers[c_idx] = resolved_name

            # Vertical aggregates summarize prior rows; horizontal SUM is a normal
            # calculated column. A blank row after a total ends this table block.
            data_indices: list[int] = []
            previous_row = header_row
            after_total = False
            for r_idx in sorted_rows:
                if r_idx <= header_row:
                    continue
                row_cells = by_row[r_idx]
                if after_total and r_idx > previous_row + 1:
                    # A blank line alone is not a table boundary. A date column
                    # changing to an account code identifies a different block.
                    from models.catalog_model import normalize_turkish
                    incompatible = False
                    for c_idx, name in sheet_headers.items():
                        if "tarih" not in normalize_turkish(name):
                            continue
                        value = str(row_cells.get(c_idx, {}).get("raw_value", ""))
                        if value and not re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{4}", value):
                            incompatible = True
                    if incompatible:
                        break
                is_total = False
                for cell in row_cells.values():
                    formula = cell.get("formula") or str(cell["raw_value"])
                    if not self._is_aggregate_formula(formula):
                        continue
                    refs = re.findall(r"\$?[A-Z]+\$?(\d+)", formula.upper())
                    if refs and all(int(row) < r_idx for row in refs):
                        is_total = True
                previous_row = r_idx
                if is_total:
                    after_total = True
                    continue
                after_total = False
                data_indices.append(r_idx)

            data_rows: list[dict[str, Any]] = []
            coordinates: dict[str, str] = {}
            for out_idx, r_idx in enumerate(data_indices, start=1):
                row_dict: dict[str, Any] = {}
                for c_idx, cell in by_row[r_idx].items():
                    col_name = sheet_headers[c_idx]
                    raw_val = cell["raw_value"]
                    formula = cell.get("formula")
                    cached = cell.get("cached_value")

                    if (formula or (isinstance(raw_val, str) and raw_val.strip().startswith("="))) and cached not in (None, ""):
                        try:
                            val: Any = float(cached)
                        except (ValueError, TypeError):
                            val = str(cached)
                    elif cell.get("data_type") in ("int", "float", "n"):
                        try:
                            val = float(raw_val)
                        except (ValueError, TypeError):
                            val = raw_val
                    else:
                        val = raw_val

                    row_dict[col_name] = val
                    coordinates[f"row_{out_idx}:{col_name}"] = cell["cell_address"]
                data_rows.append(row_dict)

            headers = [sheet_headers[c_idx] for c_idx in all_col_indices]
            records.append(
                StructuredTableRecord(
                    doc_id=doc_id,
                    file_name=file_name,
                    sheet_name=s_name,
                    headers=headers,
                    rows=data_rows,
                    cell_coordinates=coordinates,
                )
            )
        return records

    def query_filter(self, table: StructuredTableRecord, query: str):
        """Resolve conservative categorical/year filters, rejecting unsupported scope.

        No LLM-generated expressions or executable SQL are accepted here.
        """
        from models.catalog_model import normalize_turkish
        q = normalize_turkish(query)
        if re.search(r"\b(haric|disinda|arasinda|oncesi|sonrasi|buyuk|kucuk|uzeri|alti|en az|en fazla)\b|[<>]", q):
            raise ValueError("Aralık, dışlama veya karşılaştırma koşulu güvenle çözülemedi; açık satır filtresi gerekli.")
        if re.search(r"\b(tum|butun)\s+(belge|dosya|sayfa|proje)", q):
            raise ValueError("Birden fazla belge/sayfa kapsamı için tek tablo toplamı üretilmedi.")
        filters = []
        labels = []
        recognized_values = []
        for column in table.headers:
            matches = set()
            for row in table.rows:
                raw = row.get(column)
                if not isinstance(raw, str) or not raw.strip():
                    continue
                value = normalize_turkish(raw).strip()
                if not any(ch.isalpha() for ch in value) or len(value) < 3 or len(value) > 100:
                    continue
                if re.search(r"(?<!\w)" + re.escape(value) + r"(?:ler|lar|lerin|larin|in|nin|i|yi|de|da|daki|deki)?(?!\w)", q):
                    matches.add(value)
            if matches:
                recognized_values.extend(matches)
                if len(matches) > 1 and " veya " not in q:
                    raise ValueError(f"{column} için birden fazla koşul var; VE/VEYA seçimi gerekli.")
                filters.append(lambda row, col=column, vals=frozenset(matches): normalize_turkish(str(row.get(col, ''))).strip() in vals)
                labels.append(f"{column}: {', '.join(sorted(matches))}")
        years = set(re.findall(r"(?<![\w-])(?:19|20)\d{2}(?![\w-])", q))
        if years:
            date_cols = [h for h in table.headers if any(t in normalize_turkish(h) for t in ('tarih', 'donem', 'yil', 'date'))]
            if len(date_cols) != 1 or len(years) != 1:
                raise ValueError("Yıl filtresi için tek tarih/dönem sütunu ve tek yıl gerekli.")
            col = date_cols[0]
            year = next(iter(years))
            filters.append(lambda row, col=col, year=year: bool(re.search(r'(?<!\d)' + year + r'(?!\d)', str(row.get(col, '')))))
            labels.append(f"{col}: {year}")
        months = ('ocak', 'subat', 'mart', 'nisan', 'mayis', 'haziran', 'temmuz', 'agustos', 'eylul', 'ekim', 'kasim', 'aralik')
        if any(re.search(r'\b' + m + r'\b', q) for m in months):
            raise ValueError("Aylık filtre otomatik olarak doğrulanamıyor; tarih aralığını açık filtreyle seçin.")
        if re.search(r"\b(sadece|yalnizca|yalniz|olan|ait|icin)\b", q) and not filters:
            raise ValueError("Sorudaki satır koşulu eşleştirilemedi; filtresiz toplam üretilmedi.")
        # Account for every remaining qualifier. Unknown names/departments must
        # not turn a restricted question into an unrestricted total.
        vocabulary = " ".join([table.file_name, table.sheet_name, *table.headers, *recognized_values])
        known = set(re.findall(r"[a-z0-9]+", normalize_turkish(vocabulary)))
        known.update("toplam ortalama maksimum minimum en yuksek dusuk kac adet sayi hesapla hesaplama ne kadar nedir tutar ve veya ile icin sadece yalnizca yalniz olan ait bana ver goster lutfen sayfa belge dosya tablo sutun genel ic rakam deger tl butun tum personel yil donem".split())
        known.update(years)
        suffixes = (
            "i", "u", "a", "e", "in", "un", "ini", "unu", "nin", "nun", "inin", "unun",
            "lar", "ler", "lari", "leri", "larin", "lerin",
            "da", "de", "nda", "nde", "daki", "deki", "ndaki", "ndeki",
            "inda", "inde", "indaki", "indeki",
            "sinda", "sinde", "sindaki", "sindeki",
            "sunda", "sunde", "sundaki", "sundeki",
            "si", "sini", "su", "sunu", "sunun",
        )
        unknown = [word for word in re.findall(r"[a-z0-9]+", q)
                   if word not in known and not any(word == base + suffix for base in known for suffix in suffixes)]
        if unknown:
            raise ValueError("Sorgu koşulu doğrulanamadı: " + ", ".join(dict.fromkeys(unknown)) + ". Filtresiz toplam üretilmedi.")
        return (lambda row: all(fn(row) for fn in filters)), labels

    def calculate_metric(
        self,
        table: StructuredTableRecord,
        target_column: str,
        operation: str = "SUM",  # SUM, AVG, MIN, MAX, COUNT
        filter_fn: Optional[Callable[[dict[str, Any]], bool]] = None,
    ) -> CalculationResult:
        """Belirtilen sütunda %100 kesin matematiksel hesaplama yapar ve kaynak hücreleri listeler."""
        from decimal import Decimal
        op = operation.upper()
        if op not in {"SUM", "AVG", "MIN", "MAX", "COUNT"}:
            raise ValueError(f"Desteklenmeyen işlem: {operation}")
        if target_column not in table.headers:
            raise ValueError(f"Sütun bulunamadı: {target_column}")
        contributing_cells: list[dict[str, Any]] = []
        values: list[Decimal] = []
        detected_unit: Optional[str] = None

        for idx, row in enumerate(table.rows, start=1):
            if filter_fn and not filter_fn(row):
                continue

            raw_val = row.get(target_column)
            num_val, unit = self.parse_numeric_value(raw_val)
            if unit and detected_unit and unit != detected_unit:
                raise ValueError("Farklı para birimleri/birimler aynı hesaplamada birleştirilemez.")
            if unit and not detected_unit:
                detected_unit = unit

            cell_coord = table.cell_coordinates.get(f"row_{idx}:{target_column}", f"Row_{idx}")

            if num_val is not None:
                values.append(Decimal(str(num_val)))
                contributing_cells.append({
                    "file_name": table.file_name,
                    "sheet_name": table.sheet_name,
                    "cell_address": cell_coord,
                    "raw_value": str(raw_val),
                    "parsed_value": num_val,
                    "row_data": row,
                })

        if not values:
            return CalculationResult(
                operation=op,
                target_column=target_column,
                result_value=0.0,
                currency_or_unit=detected_unit,
                row_count=0,
                contributing_cells=[],
                summary=f"'{target_column}' sütununda geçerli sayısal değer bulunamadı.",
                is_exact_math=True,
            )

        if op == "SUM":
            result = sum(values, Decimal("0"))
        elif op == "AVG":
            result = sum(values, Decimal("0")) / Decimal(len(values))
        elif op == "MIN":
            result = min(values)
        elif op == "MAX":
            result = max(values)
        elif op == "COUNT":
            result = Decimal(len(values))
        else:
            raise ValueError(f"Desteklenmeyen işlem türü: {operation}")

        unit_str = f" {detected_unit}" if detected_unit else ""
        formatted_res = f"{result:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        summary = (
            f"**{op} ({target_column}):** `{formatted_res}{unit_str}` "
            f"({len(values)} satır üzerinden tam doğrulukla hesaplandı)"
        )

        return CalculationResult(
            operation=op,
            target_column=target_column,
            result_value=float(round(result, 4)),
            currency_or_unit=detected_unit,
            row_count=len(values),
            contributing_cells=contributing_cells,
            summary=summary,
            is_exact_math=True,
        )

    def simulate_salary_raise(
        self,
        table: StructuredTableRecord,
        salary_column: str,
        name_column: str = "Ad_Soyad",
        role_column: str = "Gorev",
        inflation_rate: float = 0.35,  # %35 enflasyon
        senior_roles_bonus: float = 0.05,  # Mühendis/Yönetici kıdem payı +%5
        employer_overhead_multiplier: float = 1.225,  # SGK ve işveren maliyet katsayısı (%22.5 ek maliyet)
    ) -> dict[str, Any]:
        """Kullanıcının talep ettiği personel maaş projeksiyonu ve şirket toplam maliyet simülasyonu.

        Tüm hesaplama Python ile kuruşu kuruşuna yapılır ve her personelin hücre adresi belirtilir.
        """
        personnel_projections: list[dict[str, Any]] = []
        old_total_gross = 0.0
        new_total_gross = 0.0

        for idx, row in enumerate(table.rows, start=1):
            name = str(row.get(name_column, f"Personel_{idx}"))
            role = str(row.get(role_column, "Personel"))
            raw_salary = row.get(salary_column)

            current_salary, unit = self.parse_numeric_value(raw_salary)
            if current_salary is None or current_salary <= 0:
                continue

            cell_coord = table.cell_coordinates.get(f"row_{idx}:{salary_column}", f"Hücre_{idx}")

            # Görev bazlı zam oranı: Eğer 'mühendis', 'yönetici', 'şef' geçiyorsa ek bonus
            is_senior = any(k in role.lower() for k in ["muhendis", "mühendis", "yonetici", "yönetici", "sef", "şef"])
            applied_rate = inflation_rate + (senior_roles_bonus if is_senior else 0.0)

            raise_amount = current_salary * applied_rate
            new_salary = current_salary + raise_amount

            old_total_gross += current_salary
            new_total_gross += new_salary

            personnel_projections.append({
                "name": name,
                "role": role,
                "cell_address": f"{table.file_name}!{table.sheet_name}!{cell_coord}",
                "current_salary": round(current_salary, 2),
                "raise_rate_percent": round(applied_rate * 100, 1),
                "raise_amount": round(raise_amount, 2),
                "new_salary": round(new_salary, 2),
                "currency": unit or "TL",
            })

        old_total_company_cost = old_total_gross * employer_overhead_multiplier
        new_total_company_cost = new_total_gross * employer_overhead_multiplier
        total_additional_monthly_cost = new_total_company_cost - old_total_company_cost
        total_additional_annual_cost = total_additional_monthly_cost * 12

        return {
            "inflation_rate_percent": round(inflation_rate * 100, 1),
            "employer_overhead_multiplier": employer_overhead_multiplier,
            "personnel_count": len(personnel_projections),
            "personnel_details": personnel_projections,
            "summary_totals": {
                "old_total_gross_salary": round(old_total_gross, 2),
                "new_total_gross_salary": round(new_total_gross, 2),
                "old_monthly_company_cost": round(old_total_company_cost, 2),
                "new_monthly_company_cost": round(new_total_company_cost, 2),
                "additional_monthly_company_cost": round(total_additional_monthly_cost, 2),
                "additional_annual_company_cost": round(total_additional_annual_cost, 2),
                "currency": "TL",
            },
            "is_exact_math": True,
        }
