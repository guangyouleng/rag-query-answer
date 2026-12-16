import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator


class ServerSettings(BaseModel):
    storage_dir: Path
    prompt_dir: Path
    max_upload_mib: int = Field(ge=1, le=100)
    max_answer_chars: int = Field(ge=100, le=100_000)
    history_turns: int = Field(ge=1, le=30)
    chat_deadline_seconds: int = Field(ge=5, le=1800)
    job_lease_seconds: int = Field(ge=10)
    worker_poll_seconds: float = Field(gt=0)


class RetrievalSettings(BaseModel):
    chunk_chars: int = Field(ge=80, le=8000)
    overlap_chars: int = Field(ge=0)
    top_k: int = Field(ge=1, le=30)
    semantic_min_score: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def validate_overlap(self):
        if self.overlap_chars >= self.chunk_chars:
            raise ValueError("overlap_chars 必须小于 chunk_chars")
        return self


class ModelSettings(BaseModel):
    provider: Literal["demo", "openai_compatible"]
    embedding_provider: Literal["local_hash", "openai_compatible"] | None = None
    generation_url: str
    generation_model: str
    disable_thinking: bool = False
    embedding_url: str
    embedding_model: str
    embedding_dimensions: int = Field(ge=8, le=4096)
    timeout_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_provider(self):
        endpoints = []
        if self.provider == "openai_compatible":
            endpoints.append((self.generation_url, self.generation_model))
        if not self.uses_local_embedding:
            endpoints.append((self.embedding_url, self.embedding_model))
        if any(not url.startswith(("http://", "https://")) or not name for url, name in endpoints):
            raise ValueError("远程模型需要配置 HTTP(S) 地址和模型名称")
        return self

    @property
    def uses_local_embedding(self):
        return self.embedding_provider == "local_hash" or (
            self.embedding_provider is None and self.provider == "demo"
        )

    @property
    def embedding_profile(self):
        if self.uses_local_embedding:
            return f"demo:::{self.embedding_dimensions}"
        return f"openai_compatible:{self.embedding_url}:{self.embedding_model}:{self.embedding_dimensions}"


class Credentials(BaseModel):
    api_token: SecretStr = SecretStr("")
    generation_api_key: SecretStr = SecretStr("")
    embedding_api_key: SecretStr = SecretStr("")


class Settings(BaseModel):
    server: ServerSettings
    retrieval: RetrievalSettings
    model: ModelSettings
    database_url: SecretStr = SecretStr("")
    credentials: Credentials = Field(default_factory=Credentials)

    def database_connection(self):
        return resolved_secret("AITRAIN_DATABASE_URL", self.database_url)

    def access_token(self):
        return resolved_secret("AITRAIN_API_TOKEN", self.credentials.api_token)


def resolved_secret(name, configured):
    value = os.environ.get(name, configured.get_secret_value()).strip()
    if not value:
        raise RuntimeError(f"服务器配置缺少 {name} 对应的设置")
    return value


def load_settings(config_path=None):
    path = Path(config_path or os.environ.get("AITRAIN_SERVER_CONFIG", "server.toml")).expanduser().resolve()
    with path.open("rb") as config:
        data = tomllib.load(config)
    settings = Settings.model_validate(data)
    for name in ("storage_dir", "prompt_dir"):
        value = getattr(settings.server, name)
        setattr(settings.server, name, (path.parent / value).resolve())
    return settings
