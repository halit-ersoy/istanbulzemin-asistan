"""Decode versioned extraction snapshots without re-reading PDF/Office content."""
from typing import Any

from models.schemas import (ExtractionResult,FileHealthStatus,StructuralElementType,
    DocumentSection,ExtractedChunk,ExtractedCell,ExtractedTable,ExcelSheetSchema)


def decode_extraction(payload):
    data:dict[str,Any]=dict(payload)
    data['health_status']=FileHealthStatus(data['health_status'])
    data['sections']=[DocumentSection(**dict(s,element_type=StructuralElementType(s['element_type']))) for s in data.get('sections',[])]
    for key,cls in [('chunks',ExtractedChunk),('cells',ExtractedCell),('tables',ExtractedTable),('excel_schemas',ExcelSheetSchema)]:
        data[key]=[cls(**item) for item in data.get(key,[])]
    return ExtractionResult(**data)


def link_heading_only_sections(result):
    """A title-only section still has exact, searchable evidence in canonical text."""
    linked={chunk.section_id for chunk in result.chunks}
    for section in result.sections:
        if section.section_id in linked:continue
        start=section.char_start-len(section.title)-1
        end=section.char_start-1
        if start<0 or result.full_text[start:end]!=section.title:
            raise ValueError('Başlık kaynak aralığı doğrulanamadı')
        result.chunks.append(ExtractedChunk(chunk_index=len(result.chunks),
            text=f'[Bölüm: {section.section_path}]\n{section.title}',
            char_start=start,char_end=end,page_number=section.page_start or None,
            section_title=section.title,section_id=section.section_id,
            section_path=section.section_path,element_type=section.element_type.value))
    result.chunks.sort(key=lambda chunk:(chunk.char_start,chunk.char_end))
    for index,chunk in enumerate(result.chunks):chunk.chunk_index=index
    return result
