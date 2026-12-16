import hashlib
import logging
import time

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from typing import Literal

from .models import ModelError
from .retrieval import retrieve, sample_sources
from .store import Attempt, KnowledgeBase, Practice, Question, public

logger = logging.getLogger(__name__)


class ProposedQuestion(BaseModel):
    prompt: str = Field(min_length=3, max_length=2000)
    reference: str = Field(min_length=1, max_length=6000)
    rubric: list[str] = Field(min_length=1, max_length=6)
    source: int = Field(ge=1)


class Item(BaseModel):
    status: Literal["met", "missing", "contradicted", "uncertain"]
    feedback: str = Field(max_length=1000)


class Evaluation(BaseModel):
    items: list[Item] = Field(min_length=1, max_length=6)


def public_question(question):
    return public(question, "id", "prompt", "created_at")


def public_attempt(attempt):
    return public(attempt, "id", "question_id", "answer", "result")


def unfinished(session, practice_id):
    return session.scalar(select(Question).outerjoin(Attempt, Attempt.question_id == Question.id)
        .where(Question.practice_id == practice_id, Attempt.id.is_(None))
        .order_by(Question.created_at.desc()).limit(1))


def get_session(session, practice_id):
    practice = session.get(Practice, practice_id)
    if practice is None:
        raise HTTPException(404, "练习不存在")
    return practice


def state(session, practice_id):
    practice = get_session(session, practice_id)
    rows = session.execute(
        select(Question, Attempt).outerjoin(Attempt, Attempt.question_id == Question.id)
        .where(Question.practice_id == practice_id)
        .order_by(Question.created_at.desc()).limit(50)
    ).all()
    return {
        **public(practice, "id", "kb_id", "topic", "updated_at"),
        "questions": [
            {**public_question(question), "attempt": public_attempt(attempt) if attempt else None}
            for question, attempt in rows
        ],
    }


def remove(sessions, practice_id):
    with sessions.begin() as session:
        # Serialize deletion with writers before removing the existing foreign-key children.
        locked = session.execute(update(Practice).where(Practice.id == practice_id)
                                 .values(updated_at=Practice.updated_at)).rowcount
        if not locked:
            return
        questions = select(Question.id).where(Question.practice_id == practice_id)
        session.execute(delete(Attempt).where(Attempt.question_id.in_(questions)))
        session.execute(delete(Question).where(Question.practice_id == practice_id))
        session.execute(delete(Practice).where(Practice.id == practice_id))


def select_evidence(sessions, settings, kb_id, topic, vector, used):
    with sessions() as session:
        sources = retrieve(session, settings, kb_id, topic, vector) if topic else []
        if not sources:
            sources = (sample_sources(session, settings, kb_id, used)
                       or sample_sources(session, settings, kb_id, set()))
        return [source for source in sources if source["chunk_id"] not in used] or sources


async def propose_question(sessions, settings, models, prompts, kb_id, topic, previous):
    used = {source["chunk_id"] for question in previous for source in question.sources}
    try:
        vector = (await models.embed([topic]))[0] if topic else None
        sources = await run_in_threadpool(
            select_evidence, sessions, settings, kb_id, topic, vector, used,
        )
        if not sources:
            raise HTTPException(422, "知识库还没有可用于出题的资料")
        if models.demo:
            source = sources[0]
            sentence = next((line.strip() for line in source["excerpt"].splitlines()
                             if len(line.strip()) >= 8), source["excerpt"])[:260]
            words = sentence.split()
            hint = (" ".join(words[:3]) if len(words) >= 5 else sentence[:min(12, len(sentence) // 3)])
            payload = {
                "prompt": f"请复述《{source['document']}》{source['location']}中以「{hint}」开头的要点。",
                "reference": sentence, "rubric": [sentence], "source": source["index"],
            }
        else:
            payload = await models.structured(prompts["question"], {
                "topic": topic, "sources": sources,
                "previous": [row.prompt for row in previous],
            })
            if not payload:
                raise HTTPException(422, "当前资料不足以生成有依据的题目")
        proposed = ProposedQuestion.model_validate(payload)
        evidence = next((item for item in sources if item["index"] == proposed.source), None)
        if evidence is None or any(not item.strip() or len(item) > 1000 for item in proposed.rubric):
            raise ModelError("评分要点或引用不符合要求")
    except (httpx.HTTPError, ValueError, ModelError, KeyError, IndexError) as error:
        logger.warning("知识库 %s 出题失败 (%s)", kb_id, type(error).__name__)
        raise HTTPException(502, "出题失败，请检查资料或模型服务后重试") from error
    return proposed, evidence


def save_question(session, practice_id, proposed, evidence, template):
    touch_session(session, practice_id)
    if existing := unfinished(session, practice_id):
        return public_question(existing)
    question = Question(
        practice_id=practice_id, prompt=proposed.prompt, reference=proposed.reference,
        rubric=proposed.rubric, sources=[evidence],
        template_version=hashlib.sha256(template.encode()).hexdigest(),
    )
    session.add(question)
    session.flush()
    return public_question(question)


def touch_session(session, practice_id):
    updated = session.execute(update(Practice).where(Practice.id == practice_id)
                              .values(updated_at=time.time())).rowcount
    if not updated:
        raise HTTPException(404, "练习不存在")


async def next_question(sessions, settings, models, prompts, practice_id, *, all_libraries=False):
    with sessions() as session:
        practice = get_session(session, practice_id)
        if current := unfinished(session, practice_id):
            return public_question(current)
        previous = list(session.scalars(select(Question).where(Question.practice_id == practice_id)
                                        .order_by(Question.created_at.desc()).limit(20)))
    proposed, evidence = await propose_question(
        sessions, settings, models, prompts, None if all_libraries else practice.kb_id, practice.topic, previous,
    )
    with sessions.begin() as session:
        return save_question(session, practice_id, proposed, evidence, prompts["question"])


async def start(sessions, settings, models, prompts, kb_id, topic, *, all_libraries=False):
    matching = (select(Practice).where(Practice.topic == topic)
                .order_by(Practice.updated_at.desc(), Practice.id.desc()).limit(1))
    if not all_libraries:
        matching = matching.where(Practice.kb_id == kb_id)
    with sessions() as session:
        if session.get(KnowledgeBase, kb_id) is None:
            raise HTTPException(404, "知识库不存在")
        current = session.scalar(matching)
    if current is not None:
        question = await next_question(sessions, settings, models, prompts, current.id, all_libraries=all_libraries)
        return {"practice": public(current, "id", "topic"), "question": question}

    proposed, evidence = await propose_question(sessions, settings, models, prompts,
                                                None if all_libraries else kb_id, topic, [])
    with sessions.begin() as session:
        # Serialize the lookup and creation even when two windows start the same topic.
        storage_id = session.scalar(select(KnowledgeBase.id).order_by(KnowledgeBase.id).limit(1)) if all_libraries else kb_id
        session.execute(update(KnowledgeBase).where(KnowledgeBase.id == storage_id).values(name=KnowledgeBase.name))
        current = session.scalar(matching)
        if current is None:
            current = Practice(kb_id=storage_id, topic=topic)
            session.add(current)
            session.flush()
        question = save_question(session, current.id, proposed, evidence, prompts["question"])
        return {"practice": public(current, "id", "topic"), "question": question}


def existing_attempt(session, question_id, answer):
    existing = session.scalar(select(Attempt).where(Attempt.question_id == question_id))
    if existing and existing.answer != answer:
        raise HTTPException(409, "这道题已有已提交的答案，请继续下一题")
    return public_attempt(existing) if existing else None


async def grade(sessions, models, prompts, question_id, answer):
    with sessions() as session:
        question = session.get(Question, question_id)
        if question is None:
            raise HTTPException(404, "题目不存在")
        if existing := existing_attempt(session, question_id, answer):
            return existing
    try:
        if models.demo:
            items = []
            for point in question.rubric:
                met = normalize_text(point) in normalize_text(answer)
                items.append({"status": "met" if met else "missing",
                              "feedback": "已覆盖要点" if met else "未覆盖完整要点（演示模式按文字匹配）"})
            payload = {"items": items}
        else:
            payload = await models.structured(prompts["grade"], {
                "question": question.prompt, "answer": answer, "reference": question.reference,
                "rubric": question.rubric, "sources": question.sources,
            })
        evaluation = Evaluation.model_validate(payload)
        if len(evaluation.items) != len(question.rubric):
            raise ModelError("逐项评分数量不匹配")
    except (httpx.HTTPError, ValueError, ModelError, KeyError, IndexError) as error:
        logger.warning("题目 %s 评分失败 (%s)", question_id, type(error).__name__)
        raise HTTPException(502, "评分失败。保留原答案并重试") from error
    statuses = [item.status for item in evaluation.items]
    if "uncertain" in statuses:
        verdict = "无法判定"
    elif all(status == "met" for status in statuses):
        verdict = "正确"
    elif "met" in statuses:
        verdict = "部分正确"
    else:
        verdict = "错误"
    result = {
        "verdict": verdict, "reference": question.reference, "sources": question.sources,
        "template_version": hashlib.sha256(prompts["grade"].encode()).hexdigest(),
        "items": [
            {"point": point, **item.model_dump()}
            for point, item in zip(question.rubric, evaluation.items, strict=True)
        ],
    }
    try:
        with sessions.begin() as session:
            touch_session(session, question.practice_id)
            attempt = Attempt(question_id=question_id, answer=answer, result=result)
            session.add(attempt)
            session.flush()
            return public_attempt(attempt)
    except IntegrityError:
        with sessions() as session:
            if existing := existing_attempt(session, question_id, answer):
                return existing
        raise


def normalize_text(value):
    return "".join(character.lower() for character in value if character.isalnum())
