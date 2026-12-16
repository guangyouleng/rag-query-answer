import time
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON, Column, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
    create_engine, event,
)
from sqlalchemy import text as sql
from sqlalchemy.orm import DeclarativeBase, sessionmaker


def uid():
    return uuid4().hex


class Base(DeclarativeBase):
    pass


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"
    id = Column(String(32), primary_key=True, default=uid)
    name = Column(String(160), nullable=False, unique=True)


class Document(Base):
    __tablename__ = "documents"
    id = Column(String(32), primary_key=True, default=uid)
    kb_id = Column(ForeignKey("knowledge_bases.id"), index=True, nullable=False)
    name = Column(String(255), nullable=False)
    kind = Column(String(12), nullable=False)
    status = Column(String(20), nullable=False, default="queued")
    replaces_id = Column(ForeignKey("documents.id"), index=True)
    error = Column(Text, nullable=False, default="")
    warnings = Column(JSON, nullable=False, default=list)
    lease_id = Column(String(32))
    lease_until = Column(Float)
    created_at = Column(Float, nullable=False, default=time.time)


class Chunk(Base):
    __tablename__ = "chunks"
    id = Column(String(32), primary_key=True, default=uid)
    document_id = Column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    location = Column(String(240), nullable=False)
    body = Column(Text, nullable=False)
    search_text = Column(Text, nullable=False)
    profile = Column(Text, nullable=False)
    embedding = Column(JSON().with_variant(Vector(), "postgresql"), nullable=False)


class Chat(Base):
    __tablename__ = "chats"
    id = Column(String(32), primary_key=True, default=uid)
    kb_id = Column(ForeignKey("knowledge_bases.id"), index=True, nullable=False)
    title = Column(String(120), nullable=False)
    updated_at = Column(Float, nullable=False, default=time.time)
    active_turn_id = Column(String(32))
    active_until = Column(Float)


class Turn(Base):
    __tablename__ = "turns"
    __table_args__ = (UniqueConstraint("chat_id", "request_id"),)
    id = Column(String(32), primary_key=True, default=uid)
    chat_id = Column(ForeignKey("chats.id"), index=True, nullable=False)
    request_id = Column(String(36), nullable=False)
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False, default="")
    sources = Column(JSON, nullable=False, default=list)
    status = Column(String(20), nullable=False, default="streaming")
    error = Column(Text, nullable=False, default="")
    created_at = Column(Float, nullable=False, default=time.time)


class Practice(Base):
    __tablename__ = "practice_sessions"
    id = Column(String(32), primary_key=True, default=uid)
    kb_id = Column(ForeignKey("knowledge_bases.id"), index=True, nullable=False)
    topic = Column(String(300), nullable=False)
    updated_at = Column(Float, nullable=False, default=time.time)


class Question(Base):
    __tablename__ = "questions"
    id = Column(String(32), primary_key=True, default=uid)
    practice_id = Column(ForeignKey("practice_sessions.id"), index=True, nullable=False)
    prompt = Column(Text, nullable=False)
    reference = Column(Text, nullable=False)
    rubric = Column(JSON, nullable=False)
    sources = Column(JSON, nullable=False)
    template_version = Column(String(64), nullable=False)
    created_at = Column(Float, nullable=False, default=time.time)


class Attempt(Base):
    __tablename__ = "attempts"
    id = Column(String(32), primary_key=True, default=uid)
    question_id = Column(ForeignKey("questions.id"), unique=True, nullable=False)
    answer = Column(Text, nullable=False)
    result = Column(JSON, nullable=False)


def database(url):
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(sql("CREATE EXTENSION IF NOT EXISTS vector"))
    elif engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def configure_sqlite(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    else:
        raise ValueError("数据库需要 PostgreSQL 或本地开发用的 SQLite")
    Base.metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(sql(
                "CREATE INDEX IF NOT EXISTS ix_chunks_fts ON chunks "
                "USING gin (to_tsvector('simple', search_text))"
            ))
    return sessionmaker(engine, expire_on_commit=False)


def public(row, *fields):
    return {key: getattr(row, key) for key in fields}
