import re
from collections import defaultdict

from pgvector.sqlalchemy import Vector
from sqlalchemy import Float, and_, cast, func, literal_column, or_, select

from .models import terms
from .store import Chunk, Document


QUESTION_WORDS = frozenset({"如何", "怎么", "怎样", "应该", "请问", "什么", "哪些", "是否", "能否", "一下"})
DOCX_PARAGRAPH = re.compile(r"(.+) · 第 ([0-9]+) 段")


def retrieve(session, settings, kb_id, query, vector):
    base = (select(Chunk, Document.name)
            .join(Document, Document.id == Chunk.document_id)
            .where(Document.status == "ready",
                   Chunk.profile == settings.model.embedding_profile))
    if kb_id is not None:
        base = base.where(Document.kb_id == kb_id)
    k = settings.retrieval.top_k
    query_words = set(terms(query))
    specific_words = query_words - QUESTION_WORDS
    words = specific_words or query_words
    if session.bind.dialect.name == "postgresql":
        semantic = []
        if any(vector):
            distance = Chunk.embedding.op("<=>", return_type=Float)(cast(vector, Vector()))
            semantic = session.execute(base.where(
                distance <= 1 - settings.retrieval.semantic_min_score
            ).order_by(distance, Chunk.id).limit(3 * k)).all()
        lexical = []
        if words:
            lexemes = func.to_tsvector(literal_column("'simple'"), Chunk.search_text)
            query_text = " | ".join(word for word in words if re.fullmatch(r"\w+", word))
            if query_text:
                matches = func.to_tsquery(literal_column("'simple'"), query_text)
                lexical = session.execute(base.where(lexemes.op("@@")(matches))
                    .order_by(func.ts_rank(lexemes, matches).desc(), Chunk.id).limit(3 * k)).all()
    else:
        ranked = [(row, similarity(row[0].embedding, vector),
                   len(words.intersection(row[0].search_text.split())))
                  for row in session.execute(base)]
        semantic = [row for row, score, _ in sorted(ranked, key=lambda item: (-item[1], item[0][0].id))
                    if score >= settings.retrieval.semantic_min_score][:3 * k]
        lexical = [row for row, _, hits in sorted(ranked, key=lambda item: (-item[2], item[0][0].id))
                   if hits][:3 * k]
    scores = defaultdict(float)
    candidates = {}
    for ranking in (semantic, lexical):
        for rank, (chunk, doc_name) in enumerate(ranking, 1):
            scores[chunk.id] += 1 / (60 + rank)
            candidates[chunk.id] = (chunk, doc_name)
    rows = [candidates[chunk_id] for chunk_id in sorted(scores, key=lambda key: (-scores[key], key))]
    return format_sources(prefer_section_text(session, base, rows, specific_words, k))


def prefer_section_text(session, base, ranked, words, limit):
    # Existing DOCX indexes identify a section and paragraph in each chunk's location.
    headings = {}
    for chunk, _ in ranked[:limit]:
        location = DOCX_PARAGRAPH.fullmatch(chunk.location)
        if location and chunk.body == location[1] and words.intersection(terms(chunk.body)):
            headings[chunk.id] = ((chunk.document_id, location[1]), int(location[2]))
    if not headings:
        return ranked[:limit]

    sections = {key for key, _ in headings.values()}
    matches = [and_(Chunk.document_id == document_id,
                    Chunk.location.startswith(f"{title} · 第 ", autoescape=True))
               for document_id, title in sorted(sections)]
    paragraphs = defaultdict(dict)
    for chunk, name in session.execute(base.where(or_(*matches)).order_by(Chunk.id)):
        location = DOCX_PARAGRAPH.fullmatch(chunk.location)
        if location:
            paragraphs[chunk.document_id, location[1]].setdefault(int(location[2]), (chunk, name))

    preferred = []
    for row in ranked[:limit]:
        heading = headings.get(row[0].id)
        if not heading:
            preferred.append(row)
            continue
        key, start = heading
        nearby = []
        for number, candidate in sorted(paragraphs[key].items()):
            if not start < number <= start + 6:
                continue
            if candidate[0].body == key[1]:
                break
            nearby.append(candidate)
            if len(nearby) == 2:
                break
        preferred.extend(nearby or [row])

    unique = {}
    for row in preferred + ranked:
        unique.setdefault(row[0].id, row)
        if len(unique) == limit:
            break
    return list(unique.values())


def similarity(left, right):
    numerator = sum(x * y for x, y in zip(left, right))
    denom = (sum(x * x for x in left) * sum(y * y for y in right)) ** 0.5
    return numerator / denom if denom else 0


def sample_sources(session, settings, kb_id, excluded):
    query = (select(Chunk, Document.name).join(Document, Document.id == Chunk.document_id)
             .where(Document.status == "ready", Chunk.id.not_in(excluded)))
    if kb_id is not None:
        query = query.where(Document.kb_id == kb_id)
    rows = session.execute(query.order_by(Chunk.id).limit(settings.retrieval.top_k)).all()
    return format_sources(rows)


def format_sources(rows):
    return [
        {
            "index": i, "chunk_id": chunk.id, "document": doc_name,
            "location": chunk.location, "excerpt": chunk.body,
        }
        for i, (chunk, doc_name) in enumerate(rows, 1)
    ]
