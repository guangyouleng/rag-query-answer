import hmac
import shutil
import time
from contextlib import aclosing
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID
from zipfile import BadZipFile

from docx.opc.exceptions import OpcError
from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from lxml.etree import XMLSyntaxError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from . import chat, practice
from .config import load_settings
from .documents import REMOVING, delete_document, identify
from .models import Models
from .previews import PreviewPageMissing, preview
from .store import Chat, Chunk, Document, KnowledgeBase, Practice, Turn, database, public, uid


class Payload(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class Name(Payload):
    name: str = Field(min_length=1, max_length=120)


class ChatInput(Payload):
    title: str = Field(default="新会话", min_length=1, max_length=120)


class MessageInput(Payload):
    request_id: UUID
    question: str = Field(min_length=1, max_length=4000)


class PracticeInput(Payload):
    topic: str = Field(default="", max_length=300)


class AnswerInput(Payload):
    answer: str = Field(min_length=1, max_length=6000)


class ChatStream(StreamingResponse):
    async def stream_response(self, send):
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


def create_app(settings=None, sessions=None, models=None, token=None, model_factory=None):
    settings = settings or load_settings()
    token = token or settings.access_token()
    sessions = sessions or database(settings.database_connection())
    if model_factory is None:
        models = models or Models(settings.model, settings.credentials)

        def model_factory():
            return models
    prompts = {
        name: (settings.server.prompt_dir / f"{name}.txt").read_text(encoding="utf-8")
        for name in ("answer", "rewrite", "question", "grade")
    }
    settings.server.storage_dir.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="AITrain")
    bearer = HTTPBearer(auto_error=False)

    def authorize(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if credentials is None or not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
            raise HTTPException(401, "服务器访问令牌无效", headers={"WWW-Authenticate": "Bearer"})

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(authorize)])

    def get(session, table, row_id):
        row = session.get(table, row_id)
        if row is None:
            raise HTTPException(404, "记录不存在")
        return row

    def doc_data(doc):
        return public(doc, "id", "name", "kind", "status", "error", "warnings", "created_at")

    def chat_data(row):
        return public(row, "id", "title", "kb_id", "updated_at")

    @router.get("/health")
    def health():
        return {"status": "ok", "demo": model_factory().demo}

    @router.get("/knowledge-bases")
    def knowledge_bases():
        with sessions() as session:
            return [public(row, "id", "name") for row in session.scalars(
                select(KnowledgeBase).order_by(KnowledgeBase.name)
            )]

    @router.post("/knowledge-bases", status_code=201)
    def create_kb(payload: Name):
        try:
            with sessions.begin() as session:
                row = KnowledgeBase(name=payload.name)
                session.add(row)
                session.flush()
                return public(row, "id", "name")
        except IntegrityError as error:
            raise HTTPException(409, "知识库名称已存在") from error

    @router.get("/knowledge-bases/{kb_id}/documents")
    def documents(kb_id: str):
        with sessions() as session:
            get(session, KnowledgeBase, kb_id)
            return [doc_data(row) for row in session.scalars(select(Document)
                .where(Document.kb_id == kb_id, Document.status != "deleted")
                .order_by(Document.created_at.desc()))]

    @router.post("/knowledge-bases/{kb_id}/documents", status_code=202)
    def upload(kb_id: str, file: Annotated[UploadFile, File()], replaces: str | None = None):
        with sessions() as session:
            get(session, KnowledgeBase, kb_id)
            if replaces:
                predecessor = get(session, Document, replaces)
                if predecessor.kb_id != kb_id or predecessor.status != "ready":
                    raise HTTPException(409, "请选择同一知识库中可用的文档进行替换")
        filename = Path((file.filename or "").replace("\\", "/")).name
        if not filename or len(filename) > 255:
            raise HTTPException(422, "文件名无效")
        max_bytes = settings.server.max_upload_mib * 1024 * 1024
        if file.size is not None and file.size > max_bytes:
            raise HTTPException(413, "文件超过上传大小限制")
        doc_id = uid()
        path = settings.server.storage_dir / doc_id
        try:
            with path.open("xb") as target:
                shutil.copyfileobj(file.file, target)
            if path.stat().st_size > max_bytes:
                raise HTTPException(413, "文件超过上传大小限制")
            kind = identify(path, filename, max_bytes)
            with sessions.begin() as session:
                row = Document(id=doc_id, kb_id=kb_id, name=filename, kind=kind, replaces_id=replaces)
                session.add(row)
                session.flush()
                return doc_data(row)
        except ValueError as error:
            path.unlink(missing_ok=True)
            raise HTTPException(422, str(error)) from error
        except Exception:
            path.unlink(missing_ok=True)
            raise

    @router.get("/documents/{doc_id}")
    def document(doc_id: str):
        with sessions() as session:
            row = get(session, Document, doc_id)
            if row.status == "deleted":
                raise HTTPException(404, "文档已删除")
            return doc_data(row)

    @router.get("/documents/{doc_id}/preview")
    def document_preview(doc_id: str, response: Response, page: Annotated[int, Query(ge=1)] = 1):
        with sessions() as session:
            row = get(session, Document, doc_id)
            if row.status in REMOVING:
                raise HTTPException(404, "文档已删除")
        try:
            result = preview(settings.server.storage_dir / row.id, row.kind, page)
        except FileNotFoundError as error:
            raise HTTPException(404, "原文件已移除") from error
        except PreviewPageMissing as error:
            raise HTTPException(404, "预览页不存在") from error
        except (OSError, RuntimeError, ValueError, BadZipFile, OpcError, XMLSyntaxError) as error:
            raise HTTPException(422, "无法打开预览，请确认文件未加密且可以正常打开") from error
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.delete("/documents/{doc_id}", status_code=204)
    def remove_document(doc_id: str):
        try:
            if not delete_document(sessions, settings.server.storage_dir, doc_id):
                raise HTTPException(404, "文档不存在")
        except OSError as error:
            raise HTTPException(503, "已移除检索索引，但原文件清理失败，请重试删除") from error
        return Response(status_code=204)

    @router.post("/documents/{doc_id}/retry", status_code=202)
    def retry_document(doc_id: str):
        with sessions.begin() as session:
            session.execute(update(Document).where(Document.id == doc_id, Document.status == "failed")
                            .values(status="queued", error=""))
            row = get(session, Document, doc_id)
            if row.status in REMOVING:
                raise HTTPException(404, "文档已删除")
            return doc_data(row)

    @router.get("/chunks/{chunk_id}")
    def chunk(chunk_id: str):
        with sessions() as session:
            row = get(session, Chunk, chunk_id)
            return {**public(row, "id", "location", "body"),
                    "document": get(session, Document, row.document_id).name}

    @router.get("/chats")
    @router.get("/knowledge-bases/{kb_id}/chats")
    def chats(kb_id: str | None = None):
        with sessions() as session:
            query = select(Chat).order_by(Chat.updated_at.desc())
            if kb_id is not None:
                get(session, KnowledgeBase, kb_id)
                query = query.where(Chat.kb_id == kb_id)
            return [chat_data(row) for row in session.scalars(query)]

    @router.post("/knowledge-bases/{kb_id}/chats", status_code=201)
    def create_chat(kb_id: str, payload: ChatInput):
        with sessions.begin() as session:
            get(session, KnowledgeBase, kb_id)
            row = Chat(kb_id=kb_id, title=payload.title)
            session.add(row)
            session.flush()
            return chat_data(row)

    @router.patch("/chats/{chat_id}")
    def rename_chat(chat_id: str, payload: Name):
        with sessions.begin() as session:
            row = get(session, Chat, chat_id)
            row.title, row.updated_at = payload.name, time.time()
            return chat_data(row)

    @router.delete("/chats/{chat_id}", status_code=204)
    def remove_chat(chat_id: str):
        chat.remove(sessions, chat_id)
        return Response(status_code=204)

    @router.get("/chats/{chat_id}")
    def get_chat(chat_id: str, before: str | None = None,
                 limit: Annotated[int, Query(ge=1, le=100)] = 60):
        chat.reconcile(sessions, chat_id)
        with sessions() as session:
            row = get(session, Chat, chat_id)
            query = select(Turn).where(Turn.chat_id == chat_id)
            if before:
                cursor = get(session, Turn, before)
                if cursor.chat_id != chat_id:
                    raise HTTPException(404, "当前会话中没有此历史位置")
                query = query.where(or_(
                    Turn.created_at < cursor.created_at,
                    (Turn.created_at == cursor.created_at) & (Turn.id < cursor.id),
                ))
            turns = list(session.scalars(query.order_by(Turn.created_at.desc(), Turn.id.desc()).limit(limit + 1)))
            return {**chat_data(row), "has_more": len(turns) > limit,
                    "turns": [chat.turn_data(turn) for turn in reversed(turns[:limit])]}

    @router.post("/chats/{chat_id}/messages")
    def send(chat_id: str, payload: MessageInput, scope: Literal["library", "all"] = "library"):
        turn, kb_id, pending = chat.reserve(
            sessions, chat_id, str(payload.request_id), payload.question, settings.server.chat_deadline_seconds,
        )
        events = (
            chat.stream_turn(sessions, settings, model_factory(), prompts, turn, kb_id if scope == "library" else None)
            if pending else chat.replay(turn)
        )
        return ChatStream(events, media_type="text/event-stream",
                          headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    @router.get("/practice-sessions")
    @router.get("/knowledge-bases/{kb_id}/practice-sessions")
    def practices(kb_id: str | None = None):
        with sessions() as session:
            query = select(Practice).order_by(Practice.updated_at.desc(), Practice.id.desc())
            if kb_id is not None:
                get(session, KnowledgeBase, kb_id)
                query = query.where(Practice.kb_id == kb_id).limit(30)
            return [public(row, "id", "topic", "updated_at") for row in session.scalars(
                query
            )]

    @router.post("/knowledge-bases/{kb_id}/practice-sessions", status_code=201)
    def create_practice(kb_id: str, payload: PracticeInput):
        with sessions.begin() as session:
            get(session, KnowledgeBase, kb_id)
            row = Practice(kb_id=kb_id, topic=payload.topic)
            session.add(row)
            session.flush()
            return public(row, "id", "topic", "updated_at")

    @router.post("/knowledge-bases/{kb_id}/practice-sessions/start")
    async def start_practice(kb_id: str, payload: PracticeInput, scope: Literal["library", "all"] = "library"):
        return await practice.start(sessions, settings, model_factory(), prompts, kb_id, payload.topic,
                                    all_libraries=scope == "all")

    @router.get("/practice-sessions/{practice_id}")
    def get_practice(practice_id: str):
        with sessions() as session:
            return practice.state(session, practice_id)

    @router.delete("/practice-sessions/{practice_id}", status_code=204)
    def remove_practice(practice_id: str):
        practice.remove(sessions, practice_id)
        return Response(status_code=204)

    @router.post("/practice-sessions/{practice_id}/questions", status_code=201)
    async def next_question(practice_id: str, scope: Literal["library", "all"] = "library"):
        return await practice.next_question(sessions, settings, model_factory(), prompts, practice_id,
                                            all_libraries=scope == "all")

    @router.post("/questions/{question_id}/attempts")
    async def grade(question_id: str, payload: AnswerInput):
        return await practice.grade(sessions, model_factory(), prompts, question_id, payload.answer)

    app.include_router(router)
    return app
