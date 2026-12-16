"""Joint triage of compact records, with checked links to the original evidence."""
import json

from services.improvement_service import save

TEXT = {"type": "string"}
NUMBERS = {"type": "array", "items": {"type": "integer"}}
FIELDS = {"title": TEXT, "groups": NUMBERS, "priority": {"type": "integer"}, "previous": TEXT}
RESULT = {"type": "object", "properties": {
    "issues": {"type": "array", "items": {"type": "object", "properties": FIELDS, "required": list(FIELDS)}},
    "clear": NUMBERS, "limitations": TEXT}, "required": ["issues", "clear", "limitations"]}
LIMIT = 165000


class InventoryError(ValueError):
    pass


def clip(value, size):
    text = " ".join(str(value or "").split())
    return text if len(text) <= size else text[:size//2] + " … " + text[-size//2:]


def digest(number, record, prior):
    messages = record["messages"]
    last = messages[-12:]
    steps = [s for s in record["steps"] if s.get("error_message") or s.get("status") == "failed"]
    tasks = [t for t in record["tasks"] if t.get("status") in ("partial", "failed", "running")]
    return {"group": number, "source": f"input-{number-1:04d}/evidence.json",
            "manual": record.get("manual"), "feedback": clip(record["feedback"], 800),
            "incidents": clip(record["incidents"], 650),
            "tasks": clip([(t.get("query"), t.get("status")) for t in record["tasks"]], 650),
            "steps": clip([(s.get("step_name"), s.get("status")) for s in record["steps"]], 350),
            "errors": clip([t.get("error_message") or t.get("status") for t in tasks + steps], 550),
            "chat": [str(m.get("role")) + ": " + clip(m.get("content"), 500) for m in last],
            "messages": len(messages), "files": clip([f["name"] for f in record["files"]], 420),
            "prior": [clip(v, 1200) for v in prior],
            "required": bool(record.get("manual") or record["feedback"] or record["incidents"] or tasks or steps or prior)}


def chunks(rows):
    part, size = [], 0
    for row in rows:
        length = len(json.dumps(row, ensure_ascii=False))
        if part and size + length > LIMIT:
            yield part
            part, size = [], 0
        part.append(row)
        size += length
    if part:
        yield part


def validate(result, rows, previous, merge=False):
    expected = {row["group"] for row in rows}
    required = {row["group"] for row in rows if row["required"]}
    def refs(numbers):
        if not isinstance(numbers, list) or any(type(i) is not int or i not in expected for i in numbers):
            raise InventoryError("Geçersiz grup numarası.")
        return set(numbers)
    clear = refs(result.get("clear"))
    covered, unique = set(), {}
    for entry in result["issues"]:
        if not isinstance(entry, dict):
            raise InventoryError("Geçersiz sorun.")
        groups = refs(entry.get("groups"))
        title, level = entry.get("title"), entry.get("priority")
        if not groups or not isinstance(title, str) or not title.strip() or type(level) is not int or not 1 <= level <= 4:
            raise InventoryError("Başlık, öncelik veya kaynak eksik.")
        covered.update(groups)
        if merge:
            groups = {i for row in rows if row["group"] in groups for i in row["sources"]}
        key = " ".join(title.lower().split())
        job = unique.setdefault(key, {"title": title.strip()[:1200], "priority": level, "inputs": []})
        job["priority"] = min(job["priority"], level)
        job["inputs"] = sorted(set(job["inputs"]) | {n-1 for n in groups})
        if entry.get("previous") in previous:
            job["previous"] = entry["previous"]
    if clear & covered or not required <= covered or clear | covered != expected:
        missed = sorted((expected - covered - clear) | (required - covered) | (clear & covered))
        raise InventoryError("Eksik veya çelişkili gruplar " + str(missed))
    return sorted(unique.values(), key=lambda job: (job["priority"], -len(job["inputs"]), job["inputs"][0]))


def analyze(chief, root, rows, previous, name, merge=False):
    # Small UTF-8 files avoid both the Windows command length limit and truncated tool responses.
    files = []
    page, size = [], 0
    for row in rows:
        line = json.dumps(row, ensure_ascii=False)
        if page and size + len(line) > 14500:
            files.append(page)
            page, size = [], 0
        page.append(line)
        size += len(line)
    if page:
        files.append(page)
    paths = []
    for i, lines in enumerate(files):
        path = root / f"{name}-{i+1}.jsonl"
        path.write_text("\n".join(lines), encoding="utf-8")
        paths.append(path.name)
    prompt = ("Toplu hata analizi. Şu dosyaların HER satırını oku: " + ", ".join(paths) +
              ". Tüm kayıtları birlikte değerlendir. Aynı kök neden ve düzeltmeye sahip bulguları tek başlıkta "
              "birleştir, benzer belirti ama farklı nedenleri ayır. Her bağımsız sorun için title alanında neden, "
              "belirti ve beklenen davranışı kısaca açıkla. groups alanında ilgili tüm group numaralarını ver. "
              "Bir grup birden çok soruna bağlanabilir. Kanıtı yetersiz grupları limitations metninde numaraları ile belirt. Somut hata bulunmayan grup numaralarını yalnız clear dizisine yaz. "
              "required=true olanları mutlaka sorunlara bağla. priority 1 kritik, 2 yüksek, 3 orta, 4 düşük. "
              "previous alanına tekrarlanan onaylı sorunun kimliğini, yoksa boş metin yaz. limitations metninde "
              "inceleme sınırlarını belirt. ")
    if previous:
        prompt += "Önceki onaylar için approved.json dosyasına bak. "
    if merge:
        prompt += "Bunlar alt listelerin maddeleridir. groups için sadece group kullan, sources değerlerini kullanma."
    else:
        prompt += "Özetler kısaltılmıştır. Gerektiğinde source yolundaki tam kaydı ve ekleri incele. Manuel bildirimleri ve önceki bulguları koru."
    for attempt in range(2):
        result = chief(root, prompt, RESULT)
        try:
            return validate(result, rows, previous, merge), result["limitations"]
        except InventoryError as exc:
            if attempt:
                raise
            prompt += " Önceki sonuç geçersiz. Tüm listeyi yeniden üret. " + str(exc)


def inventory(chief, root, rows, previous, batch, publish, interrupted):
    parts = list(chunks(rows))
    if previous:
        save(root / "approved.json", previous)
    partial = batch.setdefault("partial", [])
    for i, part in enumerate(parts):
        if i < len(partial):
            continue
        if interrupted():
            return False
        jobs, note = analyze(chief, root, part, previous, f"summary-{i+1}")
        partial.append({"jobs": jobs, "note": note, "count": len(part)})
        publish()
    jobs = [j for part in partial for j in part["jobs"]]
    notes = [part["note"] for part in partial if part["note"]]
    if len(parts) > 1 and len(jobs) > 1:
        if interrupted():
            return False
        candidates = [{"group": i+1, "title": j["title"], "priority": j["priority"], "required": True,
                       "sources": [n+1 for n in j["inputs"]]} for i, j in enumerate(jobs)]
        jobs, note = analyze(chief, root, candidates, previous, "merge", True)
        if note:
            notes.append(note)
    for i, job in enumerate(jobs):
        job.update(id=f"{batch['id']}-{i+1:04d}", input=job["inputs"][0], state="queued")
    batch.update(issues=jobs, consolidated=True, notes=notes)
    batch.pop("partial")
    for item in batch["items"]:
        item["limitations"] = ""
    publish()
    return True
