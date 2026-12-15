"""Targeted replacements in a DOCX package without rebuilding the document."""

from copy import copy
import re
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from lxml import etree


WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
STORY = re.compile(r"word/(?:document|header\d+|footer\d+)\.xml$")
BLOCKED = {WORD + tag for tag in ("fldChar", "fldSimple", "instrText", "ins", "del", "moveFrom", "moveTo", "sdt")}


def _stories(package):
    if len(package.namelist()) != len(set(package.namelist())):
        raise ValueError("Word dosyasında yinelenen paket parçaları var.")
    if any(name.startswith("_xmlsignatures/") for name in package.namelist()):
        raise ValueError("Dijital imzalı Word dosyası düzenlenemiyor.")
    return {
        name: etree.fromstring(package.read(name), etree.XMLParser(resolve_entities=False, no_network=True))
        for name in package.namelist() if STORY.fullmatch(name)
    }


def _text_groups(root):
    for index, paragraph in enumerate(root.iter(WORD + "p"), start=1):
        # Fields, tracked revisions and content controls need their own editing semantics.
        if any(node.tag in BLOCKED for node in paragraph.iter()) or any(
            node.tag in BLOCKED for node in paragraph.iterancestors()
        ):
            continue
        group = []
        for child in paragraph:
            if child.tag == WORD + "pPr":
                continue
            if child.tag == WORD + "r" and all(node.tag in {WORD + "rPr", WORD + "t"} for node in child):
                group.extend(child.findall(WORD + "t"))
                continue
            if group:
                yield index, group
                group = []
        if group:
            yield index, group


def inspect_word_document(source: Path, query: str = "") -> list[dict]:
    with ZipFile(source) as package:
        matches = []
        for part, root in _stories(package).items():
            for paragraph, nodes in _text_groups(root):
                content = "".join(node.text or "" for node in nodes)
                if not content.strip():
                    continue
                offset = content.casefold().find(query.casefold()) if query else 0
                if offset >= 0:
                    start = max(0, offset - 180)
                    matches.append({"part": part, "paragraph": paragraph, "text": content[start:start + 360]})
                    if len(matches) == 30:
                        return matches
        return matches


def edit_word_document(source: Path, output: Path, operations: list[dict]) -> int:
    if source.resolve() == output.resolve():
        raise ValueError("Word düzenlemesi ayrı bir çalışma kopyası gerektirir.")
    changed = 0
    changed_parts = set()
    with ZipFile(source) as original:
        stories = _stories(original)
        for operation in operations:
            old, new = operation.get("old_text"), operation.get("new_text")
            if not isinstance(old, str) or not old.strip() or not isinstance(new, str) or old == new:
                raise ValueError("Her değişiklik için farklı eski ve yeni metin belirtin.")
            if any(char in old or char in new for char in "\r\n\t"):
                raise ValueError("Metin değişiklikleri tek paragraf içindeki düz metni kapsamalı.")
            part_filter = operation.get("part")
            paragraph_filter = operation.get("paragraph")
            hits = []
            for part, root in stories.items():
                if part_filter and part != part_filter:
                    continue
                for paragraph, nodes in _text_groups(root):
                    if paragraph_filter is not None and paragraph != paragraph_filter:
                        continue
                    content = "".join(node.text or "" for node in nodes)
                    offsets = [m.start() for m in re.finditer(re.escape(old), content)]
                    if offsets:
                        hits.append((part, nodes, offsets))
            count = sum(len(offsets) for _, _, offsets in hits)
            if count == 0:
                raise ValueError("Eski metin seçilen Word alanında düzenlenebilir düz metin olarak bulunamadı.")
            if count > 1 and operation.get("replace_all") is not True:
                raise ValueError(f"Eski metin {count} yerde geçiyor. Hedef paragrafı seçin veya tümünü değiştirmeyi belirtin.")
            for part, nodes, offsets in hits:
                for start in reversed(offsets):
                    position = 0
                    remaining = new
                    match_end = start + len(old)
                    for node in nodes:
                        content = node.text or ""
                        end = position + len(content)
                        if position < match_end and end > start:
                            left = max(0, start - position)
                            right = min(len(content), match_end - position)
                            take = len(remaining) if end >= match_end else right - left
                            node.text = content[:left] + remaining[:take] + content[right:]
                            remaining = remaining[take:]
                            if node.text != node.text.strip():
                                node.set(XML_SPACE, "preserve")
                        position = end
                changed_parts.add(part)
            changed += count

        updated = {part: etree.tostring(stories[part], encoding="UTF-8", xml_declaration=True) for part in changed_parts}
        with ZipFile(output, "w") as edited:
            for item in original.infolist():
                edited.writestr(copy(item), updated[item.filename] if item.filename in updated else original.read(item))
        with ZipFile(output) as edited:
            if edited.namelist() != original.namelist() or any(
                edited.read(name) != (updated[name] if name in updated else original.read(name))
                for name in original.namelist()
            ):
                raise ValueError("Word kopyasında beklenmeyen paket değişikliği saptandı.")
    Document(output)
    return changed
