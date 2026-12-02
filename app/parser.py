"""Docling: PDF -> danh sách block (heading / text / table / picture) + cắt ảnh + mô tả ảnh."""
import io

import pypdfium2 as pdfium
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import PictureItem, SectionHeaderItem, TableItem, TextItem, TitleItem

from . import llm, storage

_converter = None


def _get_converter() -> DocumentConverter:
    global _converter
    if _converter is None:
        opts = PdfPipelineOptions()
        opts.do_ocr = False                  # PDF scan đi nhánh PaddleOCR (làm sau)
        opts.do_table_structure = True
        opts.generate_picture_images = True  # để cắt ảnh ra khỏi PDF
        opts.images_scale = 2.0
        _converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
        )
    return _converter


def needs_ocr(pdf_path: str, min_chars_per_page: int = 30) -> bool:
    """PDF cần OCR? -> trung bình mỗi trang có quá ít text layer."""
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        n = len(pdf)
        total = sum(len(pdf[i].get_textpage().get_text_range().strip()) for i in range(n))
    finally:
        pdf.close()
    return n == 0 or total / n < min_chars_per_page


def _table_md(item: TableItem, doc) -> str:
    try:
        return item.export_to_markdown(doc=doc)
    except TypeError:  # docling-core bản cũ
        return item.export_to_markdown()


def parse_pdf(pdf_path: str, doc_id: int) -> tuple[list[dict], dict]:
    doc = _get_converter().convert(pdf_path).document
    blocks: list[dict] = []
    last_text = ""
    n_pictures = 0

    for item, _ in doc.iterate_items():
        prov = item.prov[0] if getattr(item, "prov", None) else None
        page = prov.page_no if prov else None

        if isinstance(item, PictureItem):
            n_pictures += 1
            image_id = f"img_{n_pictures:03d}"
            caption = item.caption_text(doc) or ""
            pil = item.get_image(doc)
            uri, desc = None, caption
            if pil is not None:
                buf = io.BytesIO()
                pil.save(buf, format="PNG")
                uri = storage.put(f"images/{doc_id}/{image_id}.png", buf.getvalue())
                desc = llm.describe_image(pil, caption, last_text)
            bbox = None
            if prov:
                b = prov.bbox
                bbox = {"l": b.l, "t": b.t, "r": b.r, "b": b.b}
            blocks.append({"type": "picture", "page": page, "image_id": image_id, "bbox": bbox,
                           "s3_uri": uri, "caption": caption, "description": desc})

        elif isinstance(item, TableItem):
            blocks.append({"type": "table", "page": page, "text": _table_md(item, doc)})

        elif isinstance(item, (SectionHeaderItem, TitleItem)):
            text = item.text.strip()
            if text:
                blocks.append({"type": "heading", "page": page, "text": text,
                               "level": getattr(item, "level", 1) or 1})

        elif isinstance(item, TextItem):
            text = item.text.strip()
            if text:
                blocks.append({"type": "text", "page": page, "text": text})
                last_text = text

    stats = {"pages": len(doc.pages), "tables": len(doc.tables), "pictures": len(doc.pictures)}
    return blocks, stats
