import asyncio
import json
import logging
import re
import time
from contextlib import aclosing, suppress

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from starlette.concurrency import run_in_threadpool

from .retrieval import retrieve
from .store import Chat, Turn, public, uid

logger = logging.getLogger(__name__)


def turn_data(turn):
    return public(turn, "id", "request_id", "question", "answer", "sources", "status", "error", "created_at")


def remove(sessions, chat_id):
    with sessions.begin() as session:
        # Claim the same row that reserve() locks, so a new turn cannot race the deletion.
        claimed = session.execute(update(Chat).where(
            Chat.id == chat_id,
            or_(Chat.active_turn_id.is_(None), Chat.active_until < time.time()),
        ).values(updated_at=Chat.updated_at).returning(Chat.id)).first()
        if not claimed:
            if session.get(Chat, chat_id) is None:
                return
            raise HTTPException(409, "会话正在生成回复，停止或等待完成后再删除")
        session.execute(delete(Turn).where(Turn.chat_id == chat_id))
        session.execute(delete(Chat).where(Chat.id == chat_id))


def reserve(sessions, chat_id, request_id, question, deadline):
    now = time.time()
    with sessions.begin() as session:
        chat = session.get(Chat, chat_id)
        if chat is None:
            raise HTTPException(404, "会话不存在")
        turn_id = uid()
        claim = session.execute(update(Chat).where(
            Chat.id == chat_id,
            or_(Chat.active_turn_id.is_(None), Chat.active_until < now),
        ).values(
            active_turn_id=turn_id, active_until=now + deadline + 10, updated_at=now,
        ).returning(Chat.id)).first()
        existing = session.scalar(select(Turn).where(
            Turn.chat_id == chat_id, Turn.request_id == request_id,
        ))
        if claim:
            session.execute(update(Turn).where(
                Turn.chat_id == chat_id, Turn.status == "streaming",
            ).values(status="interrupted", error="上次连接已中断"))
        if existing:
            if existing.question != question:
                raise HTTPException(409, "同一个提交标识不能用于不同问题")
            if claim:
                session.execute(update(Chat).where(Chat.id == chat_id).values(
                    active_turn_id=None, active_until=None
                ))
            elif existing.status == "streaming":
                raise HTTPException(409, "这条消息仍在生成，请稍后刷新会话")
            return existing, chat.kb_id, False
        if not claim:
            raise HTTPException(409, "当前会话已有回答在生成，可切换到其他会话")
        row = Turn(id=turn_id, chat_id=chat_id, request_id=request_id, question=question)
        session.add(row)
        session.flush()
        return row, chat.kb_id, True


def history(sessions, turn, limit):
    with sessions() as session:
        rows = list(session.scalars(
            select(Turn).where(Turn.chat_id == turn.chat_id, Turn.id != turn.id, Turn.status == "completed")
            .order_by(Turn.created_at.desc(), Turn.id.desc()).limit(limit)
        ))
    messages = []
    for row in reversed(rows):
        messages += [
            {"role": "user", "content": row.question},
            {"role": "assistant", "content": row.answer[:3000]},
        ]
    return messages


def persist(sessions, turn, status, answer, sources, error):
    with sessions.begin() as session:
        released = session.execute(update(Chat).where(
            Chat.id == turn.chat_id, Chat.active_turn_id == turn.id,
        ).values(active_turn_id=None, active_until=None, updated_at=time.time())).rowcount
        if released:
            session.execute(update(Turn).where(Turn.id == turn.id).values(
                status=status, answer=answer, sources=sources, error=error,
            ))


def reconcile(sessions, chat_id):
    now = time.time()
    with sessions.begin() as session:
        row = session.execute(update(Chat).where(
            Chat.id == chat_id, Chat.active_until < now,
        ).values(active_turn_id=None, active_until=None).returning(Chat.id)).first()
        if row:
            session.execute(update(Turn).where(Turn.chat_id == chat_id, Turn.status == "streaming")
                            .values(status="interrupted", error="生成已中断"))


def event(kind, **data):
    return (f"event: {kind}\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode()


async def replay(turn):
    yield event("start", turn_id=turn.id)
    if turn.answer:
        yield event("delta", text=turn.answer)
    yield event("done", turn=turn_data(turn))


def load_context(sessions, settings, kb_id, query, vector):
    with sessions() as session:
        return retrieve(session, settings, kb_id, query, vector)


async def generation(sessions, settings, models, prompts, turn, kb_id):
    past = await run_in_threadpool(history, sessions, turn, settings.server.history_turns)
    current = {"role": "user", "content": turn.question}
    query = turn.question
    if past:
        if models.demo:
            query = past[-2]["content"] + " " + query
        else:
            query = (await models.complete([
                {"role": "system", "content": prompts["rewrite"]}, *past, current,
            ])).strip()[:4000] or query
    vector, = await models.embed([query])
    sources = await run_in_threadpool(load_context, sessions, settings, kb_id, query, vector)
    yield "context", sources
    if not sources:
        yield "delta", "当前知识库没有检索到足以回答这个问题的资料。可以补充文档，或换一种更具体的问法。"
        return
    if models.demo:
        yield "delta", "演示模式 · 检索到的相关资料摘录\n\n"
        for source in sources[:2]:
            yield "delta", f"[{source['index']}] {source['excerpt'][:450]}\n"
            await asyncio.sleep(0.06)
        return
    evidence = json.dumps(sources, ensure_ascii=False)
    message = {"role": "user", "content": f"问题：{turn.question}\n资料（JSON）：{evidence}"}
    async with aclosing(models.stream([
        {"role": "system", "content": prompts["answer"]}, *past, message,
    ])) as stream:
        async for text in stream:
            yield "delta", text


async def with_heartbeat(stream):
    pending = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(stream))
            completed, _ = await asyncio.wait({pending}, timeout=8)
            if not completed:
                yield "heartbeat", None
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            finally:
                pending = None
            yield item
    finally:
        if pending is not None:
            pending.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await pending


async def stream_turn(sessions, settings, models, prompts, turn, kb_id):
    status, error = "interrupted", "连接已中断或用户停止生成"
    answer, sources = "", []
    try:
        yield event("start", turn_id=turn.id)
        async with asyncio.timeout(settings.server.chat_deadline_seconds):
            async with aclosing(generation(sessions, settings, models, prompts, turn, kb_id)) as stream:
                async with aclosing(with_heartbeat(stream)) as progress:
                    async for kind, value in progress:
                        if kind == "heartbeat":
                            yield b": keepalive\n\n"
                        elif kind == "context":
                            sources = value
                        else:
                            remaining = settings.server.max_answer_chars - len(answer)
                            answer += value[:remaining]
                            yield event("delta", text=value[:remaining])
                            if len(answer) >= settings.server.max_answer_chars:
                                raise ValueError("生成结果超过配置的长度限制")
        if not answer.strip():
            raise ValueError("生成结果为空")
        status, error = "completed", ""
    except Exception as exc:
        logger.warning("会话 %s 生成失败 (%s)", turn.chat_id, type(exc).__name__)
        status, error = "failed", "生成未完成，请检查网络或模型服务后重试"
    finally:
        numbers = set(re.findall(r"\[(\d+)\]", answer))
        cited = [source for source in sources if str(source["index"]) in numbers]
        persist(sessions, turn, status, answer, cited, error)
    turn.status, turn.answer, turn.sources, turn.error = status, answer, cited, error
    yield event("done", turn=turn_data(turn))
