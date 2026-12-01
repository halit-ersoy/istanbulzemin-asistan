"""Local PDF and image OCR conversion worker; supports CPU/GPU accelerator selection."""
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
# noinspection PyUnresolvedReferences,PyPackageRequirements
from docling.document_converter import DocumentConverter, PdfFormatOption
# noinspection PyUnresolvedReferences,PyPackageRequirements
from docling.datamodel.base_models import InputFormat
# noinspection PyUnresolvedReferences,PyPackageRequirements
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions

ImageFormatOption: Any
try:
    # noinspection PyPackageRequirements
    from docling.document_converter import ImageFormatOption
except ImportError:  # pragma: no cover - older docling compatibility
    ImageFormatOption = None

AcceleratorDevice: Any
AcceleratorOptions: Any
try:
    # noinspection PyPackageRequirements
    from docling.datamodel.pipeline_options import AcceleratorDevice, AcceleratorOptions
except ImportError:  # pragma: no cover
    AcceleratorDevice = None
    AcceleratorOptions = None

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}


def _resolve_accelerator(requested_device: str, requested_threads: int):
    warnings: list[str] = []
    req = (requested_device or "auto").strip().lower()
    try:
        # noinspection PyUnresolvedReferences,PyPackageRequirements
        import torch
        cuda_ok = bool(torch.cuda.is_available())
    except Exception:
        cuda_ok = False

    if req in {"gpu", "cuda"}:
        if cuda_ok:
            device_used = "cuda"
        else:
            device_used = "cpu"
            warnings.append(
                "OCR için GPU (CUDA) seçildi ancak Docling Python ortamında CUDA destekli PyTorch etkin değil; CPU kullanıldı."
            )
    elif req == "cpu":
        device_used = "cpu"
    else:
        device_used = "cuda" if cuda_ok else "cpu"

    acc_opts = None
    if AcceleratorOptions is not None and AcceleratorDevice is not None:
        dev_enum = AcceleratorDevice.CUDA if device_used == "cuda" else AcceleratorDevice.CPU
        acc_opts = AcceleratorOptions(num_threads=max(1, int(requested_threads or 4)), device=dev_enum)
    return device_used, acc_opts, warnings


def _extract_image_direct(source: Path, options: PdfPipelineOptions, acc_opts: Any, read_oriented_fn: Any):
    # noinspection PyUnresolvedReferences,PyPackageRequirements
    import PIL.Image
    # noinspection PyUnresolvedReferences,PyPackageRequirements
    from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel

    ocr_model = RapidOcrModel(
        enabled=True,
        artifacts_path=None,
        options=options.ocr_options,
        accelerator_options=acc_opts or options.accelerator_options,
    )
    img = PIL.Image.open(source)
    try:
        if img.mode not in ("RGB", "L"):
            rgb = img.convert("RGB")
            img.close()
            img = rgb
        lines, rotation = read_oriented_fn(img, lambda im: ocr_model._read(im), ocr_model.options.text_score)
        useful = [line for line in (lines or []) if len(line) >= 3 and float(line[2]) >= ocr_model.options.text_score]
        text = "\n".join(str(line[1]).strip() for line in useful if str(line[1]).strip())
        regions = [
            {"box": [[float(x), float(y)] for x, y in box], "text": str(content), "confidence": float(score)}
            for box, content, score in useful
        ]
        return text, rotation, regions
    finally:
        img.close()


def main():
    source, destination, ocr = sys.argv[1:4]
    selected = json.loads(sys.argv[4]) if len(sys.argv) > 4 else None
    req_device = (sys.argv[5] if len(sys.argv) > 5 else os.environ.get("ISTANBULZEMIN_OCR_DEVICE", "auto")).strip().lower()
    try:
        req_threads = int(sys.argv[6]) if len(sys.argv) > 6 and str(sys.argv[6]).strip() else int(os.environ.get("ISTANBULZEMIN_OCR_THREADS", "0") or 0)
    except ValueError:
        req_threads = 0
    if req_threads <= 0:
        req_threads = min(8, max(2, os.cpu_count() or 4))

    source_path = Path(source)
    is_image = ocr == "image" or source_path.suffix.lower() in IMAGE_EXTENSIONS
    need_ocr = (ocr == "1") or is_image
    device_used, acc_opts, init_warnings = _resolve_accelerator(req_device, req_threads)

    options_kwargs: dict[str, Any] = dict(do_ocr=need_ocr, do_table_structure=True, enable_remote_services=False)
    if acc_opts is not None:
        options_kwargs["accelerator_options"] = acc_opts
    options = PdfPipelineOptions(**options_kwargs)
    options.ocr_options = RapidOcrOptions(
        backend="torch",
        lang=["latin"],
        detect_orientation=False,
        force_full_page_ocr=need_ocr,
    )

    # noinspection PyUnresolvedReferences,PyPackageRequirements
    from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
    from ocr_orientation import read_oriented

    original_read = RapidOcrModel._read
    rotations = []

    def read_with_recovery(model, image):
        lines, rotation = read_oriented(image, lambda im: original_read(model, im), model.options.text_score)
        if rotation:
            rotations.append(rotation)
        return lines

    RapidOcrModel._read = read_with_recovery

    pages, documents, errors, fallback_regions, statuses = [], {}, list(init_warnings), [], []

    if is_image:
        text = ""
        used_direct = False
        if ImageFormatOption is not None and source_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp"}:
            try:
                converter = DocumentConverter(
                    format_options={InputFormat.IMAGE: ImageFormatOption(pipeline_options=options)}
                )
                result = converter.convert(source_path, raises_on_error=True)
                document = result.document
                statuses.append(result.status.value)
                errors.extend(str(error) for error in result.errors)
                documents["image"] = document.export_to_dict()
                text = re.sub(r"<!--.*?-->", "", document.export_to_markdown(), flags=re.S).strip()
            except Exception as exc:
                errors.append(f"Docling görsel yerleşimi doğrudan OCR ile tamamlandı ({exc}).")
                used_direct = True
        else:
            used_direct = True

        if used_direct or not text.strip():
            # Doğrudan RapidOCR + yön kurtarma (özellikle döndürülmüş ekran görüntüsü / webp / dağınık görseller)
            RapidOcrModel._read = original_read
            direct_text, rotation, regions = _extract_image_direct(source_path, options, acc_opts, read_oriented)
            if direct_text.strip():
                text = direct_text
                if rotation and rotation not in rotations:
                    rotations.append(rotation)
                if regions:
                    fallback_regions.append(
                        {
                            "page_number": 1,
                            "rotation": rotation,
                            "coordinate_system": "original_image_top_left_pixels",
                            "regions": regions,
                        }
                    )
                if not statuses:
                    statuses.append("success")
            elif not statuses:
                statuses.append("success")
        pages.append((1, text))
    else:
        converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
        for requested in selected or [None]:
            kwargs = {"page_range": (requested, requested)} if requested else {}
            result = converter.convert(source_path, raises_on_error=True, **kwargs)
            document = result.document
            statuses.append(result.status.value)
            errors.extend(str(error) for error in result.errors)
            documents[str(requested or "all")] = document.export_to_dict()
            for number in sorted(document.pages):
                original_number = requested or number
                text = re.sub(r"<!--.*?-->", "", document.export_to_markdown(page_no=number), flags=re.S).strip()
                if ocr == "1" and not text:
                    # noinspection PyUnresolvedReferences,PyPackageRequirements
                    import pypdfium2 as pdfium

                    model = next(iter(converter.initialized_pipelines.values())).ocr_model
                    pdf = pdfium.PdfDocument(source)
                    page = pdf[int(str(original_number)) - 1]
                    bitmap = page.render(scale=2)
                    image = bitmap.to_pil()
                    try:
                        lines, rotation = read_oriented(image, lambda im: original_read(model, im), model.options.text_score)
                        useful = [line for line in lines if line[2] >= model.options.text_score]
                        text = "\n".join(line[1] for line in useful)
                        fallback_regions.append(
                            {
                                "page_number": original_number,
                                "rotation": rotation,
                                "coordinate_system": "original_page_top_left_points",
                                "regions": [
                                    {"box": [[x / 2, y / 2] for x, y in box], "text": content, "confidence": float(score)}
                                    for box, content, score in useful
                                ],
                            }
                        )
                    finally:
                        image.close()
                        bitmap.close()
                        page.close()
                        pdf.close()
                pages.append((original_number, text))
        if fallback_regions:
            errors.append("Layout dışında kalan OCR bölgeleri kullanıldı; tablo yapısı kontrol edilmeli.")

    payload = {
        "status": "success" if all(s == "success" for s in statuses) else "partial_success",
        "pages": pages,
        "ocr_enabled": need_ocr,
        "device_requested": req_device,
        "device_used": device_used,
        "num_threads": req_threads,
        "errors": errors,
        "document": {
            "page_documents": documents,
            "ocr_fallback_regions": fallback_regions,
            "orientation_recoveries": rotations,
            "selected_pages": selected,
            "device_used": device_used,
        },
    }
    Path(destination).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
