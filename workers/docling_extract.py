"""Local PDF conversion worker; only requested pages enter the OCR pipeline."""
import json,re,sys
from pathlib import Path
from docling.document_converter import DocumentConverter,PdfFormatOption
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions,RapidOcrOptions


def main():
    source,destination,ocr=sys.argv[1:4]
    selected=json.loads(sys.argv[4]) if len(sys.argv)>4 else None
    options=PdfPipelineOptions(do_ocr=ocr=='1',do_table_structure=True,enable_remote_services=False)
    options.ocr_options=RapidOcrOptions(backend='torch',lang=['latin'],detect_orientation=False,
                                      force_full_page_ocr=ocr=='1')
    from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
    from ocr_orientation import read_oriented
    original_read=RapidOcrModel._read
    rotations=[]
    def read_with_recovery(model,image):
        lines,rotation=read_oriented(image,lambda im:original_read(model,im),model.options.text_score)
        if rotation:rotations.append(rotation)
        return lines
    RapidOcrModel._read=read_with_recovery
    converter=DocumentConverter(format_options={InputFormat.PDF:PdfFormatOption(pipeline_options=options)})
    pages,documents,errors,fallback_regions,statuses=[],{},[],[],[]
    for requested in selected or [None]:
        kwargs={'page_range':(requested,requested)} if requested else {}
        result=converter.convert(Path(source),raises_on_error=True,**kwargs)
        document=result.document
        statuses.append(result.status.value)
        errors.extend(str(error) for error in result.errors)
        documents[str(requested or 'all')]=document.export_to_dict()
        for number in sorted(document.pages):
            original_number=requested or number
            text=re.sub(r'<!--.*?-->','',document.export_to_markdown(page_no=number),flags=re.S).strip()
            if ocr=='1' and not text:
                import pypdfium2 as pdfium
                model=next(iter(converter.initialized_pipelines.values())).ocr_model
                pdf=pdfium.PdfDocument(source);page=pdf[original_number-1];bitmap=page.render(scale=2);image=bitmap.to_pil()
                try:
                    lines,rotation=read_oriented(image,lambda im:original_read(model,im),model.options.text_score)
                    useful=[line for line in lines if line[2]>=model.options.text_score]
                    text='\n'.join(line[1] for line in useful)
                    fallback_regions.append({'page_number':original_number,'rotation':rotation,
                        'coordinate_system':'original_page_top_left_points',
                        'regions':[{'box':[[x/2,y/2] for x,y in box],'text':content,'confidence':float(score)}
                                   for box,content,score in useful]})
                finally:
                    image.close();bitmap.close();page.close();pdf.close()
            pages.append((original_number,text))
    if fallback_regions:errors.append('Layout dışında kalan OCR bölgeleri kullanıldı; tablo yapısı kontrol edilmeli.')
    payload={'status':'success' if all(s=='success' for s in statuses) else 'partial_success',
             'pages':pages,'ocr_enabled':ocr=='1','errors':errors,
             'document':{'page_documents':documents,'ocr_fallback_regions':fallback_regions,
                         'orientation_recoveries':rotations,'selected_pages':selected}}
    Path(destination).write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')


if __name__=='__main__':main()
