from base64 import b64encode
from contextlib import closing
from io import BytesIO
from math import isfinite
from threading import Lock

from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdfium2 import PdfDocument

from .documents import docx_blocks, extract, split_blocks

PDF_LOCK = Lock()
TEXT_PAGE_CHARS = 12_000


class PreviewPageMissing(ValueError):
    pass


def table_previews(table):
    rows = []
    length = 0
    for row in table.rows:
        cells = [cell.text for cell in row.cells]
        size = sum(map(len, cells)) + 3 * len(cells)
        if rows and (length + size > TEXT_PAGE_CHARS or len(rows) >= 80):
            yield rows
            rows, length = [], 0
        rows.append(cells)
        length += size
    if rows:
        yield rows


def preview_blocks(path, kind):
    if kind == "docx":
        for location, item in docx_blocks(path):
            if isinstance(item, Table):
                for rows in table_previews(item):
                    text = "\n".join(" | ".join(row) for row in rows)
                    yield {"location": location, "text": text, "rows": rows}
            elif isinstance(item, Paragraph):
                for where, text in split_blocks([(location, item.text)], TEXT_PAGE_CHARS, 0):
                    yield {"location": where, "text": text}
        return
    blocks, _ = extract(path, kind)
    for location, text in split_blocks(blocks, TEXT_PAGE_CHARS, 0):
        yield {"location": location, "text": text}


def preview(path, kind, page_number):
    if kind == "pdf":
        pages, image = pdf_page(path, page_number)
        return {"page": page_number, "pages": pages, "image": image}

    pages = [[]]
    length = 0
    for block in preview_blocks(path, kind):
        size = len(block["text"])
        if len(pages[-1]) >= 80 or (pages[-1] and length + size > TEXT_PAGE_CHARS):
            pages.append([])
            length = 0
        pages[-1].append(block)
        length += size
    if page_number > len(pages):
        raise PreviewPageMissing
    return {"page": page_number, "pages": len(pages), "format": kind, "blocks": pages[page_number - 1]}


def pdf_page(path, page_number):
    # PDFium requires serialization even for pages from different documents.
    with PDF_LOCK, closing(PdfDocument(path)) as pdf:
        pages = len(pdf)
        if page_number > pages:
            raise PreviewPageMissing
        with closing(pdf[page_number - 1]) as page:
            width, height = page.get_size()
            if not all(isfinite(value) and value > 0 for value in (width, height)):
                raise ValueError("无效的 PDF 页面尺寸")
            scale = min(3, 1600 / max(width, height))
            with closing(page.render(scale=scale)) as bitmap, BytesIO() as output:
                with bitmap.to_pil() as image:
                    image.save(output, format="PNG")
                return pages, b64encode(output.getvalue()).decode("ascii")
