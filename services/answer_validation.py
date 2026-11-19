"""Conservative numeric grounding guard; not a semantic truth verifier."""
import re
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r'(?<!\w)\d+(?:[.,]\d+)*(?!\w)')


def unsupported_numbers(answer: str, source: str) -> list[str]:
    # Ignore numbered list labels, markdown heading ordinals (e.g. "### 2. ..."), and bare numeric citation markers.
    answer = re.sub(r'^\s*(?:[-*•]\s+)?(?:#{1,6}\s+)?(?:\*{1,2})?\d+[.)]\s+', '', answer, flags=re.MULTILINE)
    answer = re.sub(r'\[\d+\]', '', answer)
    def variants(token):
        result = {token}
        if re.fullmatch(r'\d{1,3}(?:[.,]\d{3})+', token):
            result.add(token.replace('.', '').replace(',', ''))
        if '.' in token and ',' in token:
            decimal_mark = '.' if token.rfind('.') > token.rfind(',') else ','
            grouping_mark = ',' if decimal_mark == '.' else '.'
            token = token.replace(grouping_mark, '').replace(decimal_mark, '.')
        else:
            token = token.replace(',', '.')
        try:
            result.add(str(Decimal(token).normalize()))
        except InvalidOperation:
            pass
        return result
    allowed = set()
    for token in _NUMBER.findall(source):
        allowed.update(variants(token))
    # Tablo/formlarda satırlara veya boşluklara bölünmüş rakam dizileri (ör. dikey yazılmış T.C. Kimlik / SGK Sicil No)
    for m in re.finditer(r'(?<![\w.,:/-])\d{1,7}(?:[ \t\r\n]+\d{1,7}){1,25}(?![\w.,:/-])', source):
        groups = re.findall(r'\d+', m.group(0))
        if 2 <= len(groups) <= 26:
            for i in range(len(groups)):
                for j in range(i + 2, len(groups) + 1):
                    allowed.add(''.join(groups[i:j]))
    # Virgülle ayrılmış kanun/madde numaraları (ör. 5510,4857,5953,854ve) ve kelimeye bitişik rakamlar (ör. 13üncü)
    for m in re.finditer(r'(?<!\w)\d+(?:,\d+)+', source):
        raw_seq = m.group(0)
        if not re.fullmatch(r'\d{1,3}(?:,\d{3})+', raw_seq):
            for part in raw_seq.split(','):
                allowed.update(variants(part))
    for num in re.findall(r'(?<!\d)(\d+)(?=[a-zA-ZçğıöşüÇĞİÖŞÜ])', source):
        allowed.update(variants(num))
    for y, m, d in re.findall(r'\b(\d{4})-(\d{2})-(\d{2})\b', source):
        allowed.update({
            f"{d}.{m}.{y}", f"{int(d)}.{int(m)}.{y}", f"{d}/{m}/{y}", f"{y}.{m}.{d}",
            y, m, str(int(m)), d, str(int(d)),
        })
    for d, m, y in re.findall(r'\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b', source):
        allowed.update({
            f"{int(d):02d}.{int(m):02d}.{y}", f"{int(d)}.{int(m)}.{y}",
            f"{int(d):02d}/{int(m):02d}/{y}", f"{y}-{int(m):02d}-{int(d):02d}",
            y, m, str(int(m)), d, str(int(d)),
        })
    return sorted({n for n in _NUMBER.findall(answer) if not variants(n) & allowed})


def require_numeric_grounding(answer: str, source: str) -> None:
    if unsupported_numbers(answer, source):
        raise ValueError('Model yanıtında kaynakta bulunmayan sayısal iddia var; analiz kaydedilmedi.')
