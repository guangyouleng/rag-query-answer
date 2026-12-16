import asyncio
import logging
import time
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from docx import Document as read_docx
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader
from sqlalchemy import delete, or_, select, update

from .config import load_settings
from .models import Models, terms
from .store import Chunk, Document, database, uid

logger = logging.getLogger(__name__)
REMOVING = ("deleting", "deleted")


def delete_document(sessions, directory, doc_id):
    with sessions.begin() as session:
        row = session.execute(update(Document).where(
            Document.id == doc_id, Document.status.not_in(REMOVING),
        ).values(status="deleting", lease_id=None, lease_until=None).returning(Document.id)).first()
        if row:
            session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        else:
            current = session.get(Document, doc_id)
            if current is None:
                return False
            if current.status == "deleted":
                return True

    # The tombstone preserves version lineage and allows retry after a filesystem error.
    (directory / doc_id).unlink(missing_ok=True)
    with sessions.begin() as session:
        session.execute(update(Document).where(
            Document.id == doc_id, Document.status == "deleting",
        ).values(status="deleted", error="", warnings=[]))
    return True


def identify(path, filename, max_decoded_bytes):
    kind = Path(filename).suffix.lower().removeprefix(".")
    with path.open("rb") as file:
        header = file.read(1024)
    if kind == "pdf" and b"%PDF-" in header:
        return kind
    if kind == "docx" and header.startswith(b"PK"):
        try:
            with ZipFile(path) as archive:
                entries = archive.infolist()
                if sum(entry.file_size for entry in entries) > max_decoded_bytes:
                    raise ValueError("DOCX 解压后超过大小限制")
                if {"[Content_Types].xml", "word/document.xml"} <= set(archive.namelist()):
                    return kind
        except BadZipFile as error:
            raise ValueError("DOCX 文件损坏") from error
    if kind in {"txt", "md"} and b"\x00" not in header:
        try:
            path.read_text(encoding="utf-8-sig")
            return kind
        except UnicodeDecodeError as error:
            raise ValueError("TXT 和 Markdown 文件需要使用 UTF-8 编码") from error
    raise ValueError("文件内容和扩展名不符，或格式不受支持。支持 PDF、DOCX、TXT 和 Markdown")


def docx_blocks(path):
    section = ""
    for index, item in enumerate(read_docx(path).iter_inner_content(), 1):
        if isinstance(item, Paragraph) and item.style and item.style.name.startswith("Heading"):
            section = item.text.strip()
        location = f"{section[:160]} · 第 {index} 段" if section else f"第 {index} 段"
        yield location, item


def extract(path, kind):
    warnings = []
    if kind == "pdf":
        blocks = []
        for number, page in enumerate(PdfReader(path).pages, 1):
            body = (page.extract_text() or "").strip()
            if body:
                blocks.append((f"第 {number} 页", body))
            else:
                warnings.append(f"第 {number} 页未提取到文字，可能需要 OCR")
        return blocks, warnings
    if kind == "docx":
        blocks = []
        for location, item in docx_blocks(path):
            if isinstance(item, Paragraph):
                text = item.text
            elif isinstance(item, Table):
                text = "\n".join(" | ".join(cell.text for cell in row.cells) for row in item.rows)
            else:
                continue
            blocks.append((location, text))
        return blocks, warnings
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [
        (f"第 {offset + 1}–{min(offset + 20, len(lines))} 行", "\n".join(lines[offset:offset + 20]))
        for offset in range(0, len(lines), 20)
    ], warnings


def split_blocks(blocks, size, overlap):
    for location, body in blocks:
        body = body.strip()
        for offset in range(0, len(body), size - overlap):
            content = body[offset:offset + size].strip()
            if content:
                yield location, content
            if offset + size >= len(body):
                break


def claim(sessions, lease_seconds):
    now = time.time()
    available = or_(Document.status == "queued",
                    (Document.status == "processing") & (Document.lease_until < now))
    with sessions.begin() as session:
        candidate = session.scalar(
            select(Document.id).where(available).order_by(Document.created_at).limit(1)
        )
        if candidate is None:
            return None
        lease = uid()
        row = session.execute(
            update(Document).where(Document.id == candidate, available)
            .values(status="processing", lease_id=lease, lease_until=now + lease_seconds)
            .returning(Document.id, Document.kind, Document.replaces_id)
        ).first()
        return (row.id, row.kind, row.replaces_id, lease) if row else None


async def process_one(sessions, settings, models):
    claimed = claim(sessions, settings.server.job_lease_seconds)
    if claimed is None:
        return False
    doc_id, kind, replaces_id, lease = claimed
    owned = (Document.id == doc_id) & (Document.lease_id == lease) & (Document.status == "processing")
    try:
        blocks, warnings = extract(settings.server.storage_dir / doc_id, kind)
        pieces = list(split_blocks(blocks, settings.retrieval.chunk_chars, settings.retrieval.overlap_chars))
        if not pieces:
            raise ValueError("未提取到可索引文字，扫描版 PDF 需要 OCR")
        chunks = []
        for offset in range(0, len(pieces), 32):
            batch = pieces[offset:offset + 32]
            vectors = await models.embed([body for _, body in batch])
            for (location, body), vector in zip(batch, vectors, strict=True):
                chunks.append(Chunk(
                    document_id=doc_id, location=location, body=body, search_text=" ".join(terms(body)),
                    profile=settings.model.embedding_profile, embedding=vector,
                ))
            with sessions.begin() as session:
                refreshed = session.execute(update(Document).where(owned).values(
                    lease_until=time.time() + settings.server.job_lease_seconds
                )).rowcount
            if not refreshed:
                return True
        with sessions.begin() as session:
            updated = session.execute(update(Document).where(owned).values(
                status="ready", error="", warnings=warnings, lease_id=None, lease_until=None
            )).rowcount
            if updated:
                if replaces_id:
                    replaced = session.execute(update(Document).where(
                        Document.id == replaces_id, Document.status == "ready",
                    ).values(status="superseded")).rowcount
                    if not replaced:
                        raise ValueError("原文档已经被替换，请从当前有效版本重新上传")
                session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
                session.add_all(chunks)
    except Exception as error:
        logger.warning("文档 %s 入库失败 (%s)", doc_id, type(error).__name__)
        known = ("未提取", "原文档已经被替换")
        reason = (str(error) if isinstance(error, ValueError) and str(error).startswith(known)
                  else "解析或向量化失败，请检查文件和模型服务后重试")
        with sessions.begin() as session:
            session.execute(update(Document).where(owned).values(
                status="failed", error=reason, lease_id=None, lease_until=None
            ))
    return True


async def run_worker():
    settings = load_settings()
    sessions = database(settings.database_connection())
    models = Models(settings.model, settings.credentials)
    while True:
        if not await process_one(sessions, settings, models):
            await asyncio.sleep(settings.server.worker_poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
