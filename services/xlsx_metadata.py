"""Streaming metadata inspection without loading worksheet cell objects twice."""
from zipfile import ZipFile
from xml.etree import ElementTree as ET
import posixpath


def merged_ranges(path):
    main='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    rel='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    result={}
    with ZipFile(path) as package:
        relations={r.get('Id'):r.get('Target') for r in ET.fromstring(package.read('xl/_rels/workbook.xml.rels'))}
        workbook=ET.fromstring(package.read('xl/workbook.xml'))
        sheets_el = workbook.find(main + 'sheets')
        if sheets_el is None:
            return result
        for sheet in sheets_el:
            rel_id = sheet.get(rel + 'id')
            target = relations.get(rel_id) if rel_id else None
            if not isinstance(target, str) or not target:
                continue
            name=target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/'+target)
            ranges=[]
            with package.open(name) as xml:
                for _,element in ET.iterparse(xml,events=['end']):
                    if element.tag==main+'mergeCell': ranges.append(element.get('ref'))
                    element.clear()
            result[sheet.get('name')]=ranges
    return result
