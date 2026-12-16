import asyncio
import json
import os
import socket
import tempfile
import traceback
from pathlib import Path
from secrets import token_urlsafe
from shutil import copyfile
from threading import Event, Thread

import uvicorn
from pydantic import SecretStr
from sqlalchemy.engine import URL, make_url

from aitrain.server.api import create_app
from aitrain.server.config import ModelSettings, load_settings
from aitrain.server.documents import process_one
from aitrain.server.models import Models
from aitrain.server.store import database

ASSETS = Path(__file__).resolve().parents[2]


def prepare_settings(data_dir, config_path):
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = config_path or data_dir / "server.toml"
    if not config.exists() and config_path is None:
        copyfile(ASSETS / "server.example.toml", config)
    settings = load_settings(config)
    settings.server.prompt_dir.mkdir(parents=True, exist_ok=True)
    for source in (ASSETS / "aitrain" / "server" / "prompts").glob("*.txt"):
        target = settings.server.prompt_dir / source.name
        if not target.exists():
            copyfile(source, target)
    configured = settings.database_url.get_secret_value()
    url = make_url(configured) if configured else URL.create("sqlite", database=str(data_dir / "aitrain.db"))
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise ValueError("单机版需要本地 SQLite 数据库文件")
    db_path = (config.parent / url.database).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return settings, url.set(database=str(db_path))


class LocalRuntime:
    def __init__(self, data_dir, config_path=None, *, diagnose_startup=False):
        self.data_dir = Path(data_dir)
        self.config_path = config_path
        self.diagnose_startup = diagnose_startup
        self.preferences = self.data_dir / "model.json"
        self.thread = None
        self.stopped = Event()
        self.ready = None
        self.error = ""
        self.models = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopped.clear()
        self.ready = None
        self.models = None
        self.error = ""
        self.thread = Thread(target=self.run, name="aitrain-local", daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=4)

    def make_models(self, base, credentials, provider, key):
        if provider not in {"demo", "openai_compatible"}:
            raise ValueError("模型模式无效")
        key = key.strip()
        if provider == "openai_compatible" and not key:
            raise ValueError("请输入 API Key，或选择演示模式")
        if key and (not key.isascii() or any(character.isspace() for character in key)):
            raise ValueError("API Key 格式无效，请检查是否包含空格")
        model = base.model_dump()
        model["embedding_provider"] = "local_hash" if base.uses_local_embedding else "openai_compatible"
        model["provider"] = provider
        secrets = credentials.model_copy(update={"generation_api_key": SecretStr(key)})
        return Models(ModelSettings.model_validate(model), secrets, use_environment=False)

    def model_settings(self):
        current = self.models
        if current is None:
            return None
        return current.settings.provider, bool(current.credentials.generation_api_key.get_secret_value())

    def save_model(self, provider, new_key):
        current = self.models
        if current is None:
            raise ValueError("本机服务还在初始化，请稍后再试")
        key = current.credentials.generation_api_key.get_secret_value() if new_key is None else new_key.strip()
        replacement = self.make_models(current.settings, current.credentials, provider, key)
        fd, filename = tempfile.mkstemp(prefix=".model-", dir=self.data_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"provider": provider, "api_key": key}, handle)
            os.replace(filename, self.preferences)
        finally:
            Path(filename).unlink(missing_ok=True)
        self.models = replacement

    def run(self):
        try:
            asyncio.run(self.serve())
        except Exception:
            if self.diagnose_startup:
                traceback.print_exc()
            self.error = "本机服务启动或运行失败。请检查数据目录和模型配置，然后重试。"
        finally:
            self.ready = None
            self.stopped.set()

    async def serve(self):
        settings, db_url = prepare_settings(self.data_dir, self.config_path)
        sessions = database(db_url)
        options = json.loads(self.preferences.read_text(encoding="utf-8")) if self.preferences.exists() else {}
        base_key = settings.credentials.generation_api_key.get_secret_value()
        self.models = self.make_models(settings.model, settings.credentials,
                                       options.get("provider", settings.model.provider),
                                       options.get("api_key", base_key))
        token = token_urlsafe(32)
        api = create_app(settings, sessions, token=token, model_factory=lambda: self.models)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            service = uvicorn.Server(uvicorn.Config(
                api, host="127.0.0.1", port=port, http="h11", ws="none", lifespan="off",
                access_log=False, log_config=None, timeout_graceful_shutdown=2,
            ))
            api_task = asyncio.create_task(service.serve(sockets=[listener]))
            worker = asyncio.create_task(self.ingest(sessions, settings))
            try:
                while not service.started and not api_task.done() and not self.stopped.is_set():
                    await asyncio.sleep(0.02)
                if service.started:
                    self.ready = (f"http://127.0.0.1:{port}", token)
                while not self.stopped.is_set():
                    if api_task.done():
                        await api_task
                        raise RuntimeError("Local API stopped")
                    if worker.done():
                        await worker
                        raise RuntimeError("Local ingestion stopped")
                    await asyncio.sleep(0.05)
            finally:
                self.stopped.set()
                service.should_exit = True
                await asyncio.gather(api_task, worker, return_exceptions=True)
                sessions.kw["bind"].dispose()

    async def ingest(self, sessions, settings):
        def run_one():
            return asyncio.run(process_one(sessions, settings, self.models))

        while not self.stopped.is_set():
            if not await asyncio.to_thread(run_one):
                await asyncio.to_thread(self.stopped.wait, settings.server.worker_poll_seconds)
