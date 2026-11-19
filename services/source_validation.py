"""Reject internally inconsistent source coordinates before committing a version."""
def validate_extraction(result):
    text=result.full_text
    sections={section.section_id:section for section in result.sections}
    if len(sections)!=len(result.sections):raise ValueError('Tekrarlanan bölüm kimliği')
    for section in result.sections:
        if section.parent_section_id and section.parent_section_id not in sections:
            raise ValueError('Bölümün üst kaydı yok')
        if not 0<=section.char_start<=section.char_end<=len(text) or text[section.char_start:section.char_end]!=section.content:
            raise ValueError('Bölüm kaynak konumu tutarsız')
    for chunk in result.chunks:
        if chunk.section_id and chunk.section_id not in sections:raise ValueError('Parçanın bölümü yok')
        if not 0<=chunk.char_start<=chunk.char_end<=len(text):raise ValueError('Parça kaynak sınırı geçersiz')
        if text[chunk.char_start:chunk.char_end] not in chunk.text:raise ValueError('Parça kaynak metniyle eşleşmiyor')
    for table in result.tables:
        if table.section_id not in sections:raise ValueError('Tablonun bölümü yok')
        if text[table.char_start:table.char_end]!=table.markdown_text:raise ValueError('Tablo kaynak konumu tutarsız')
    for element in result.structural_elements:
        if text[element['char_start']:element['char_end']]!=element['text']:
            raise ValueError('Yapısal öğenin kaynak konumu tutarsız')
    addresses=set()
    for cell in result.cells:
        address=(cell.sheet_name,cell.cell_address)
        if address in addresses:raise ValueError('Tekrarlanan hücre adresi')
        addresses.add(address)
    return {'sections':len(sections),'chunks':len(result.chunks),'tables':len(result.tables),
            'cells':len(result.cells),'coordinate_validation':'passed'}
