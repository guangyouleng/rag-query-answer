import hashlib
import json
import math
import os
import re
from functools import lru_cache

import httpx
import jieba


@lru_cache(maxsize=512)
def terms(text):
    return tuple(dict.fromkeys(
        word.lower() for word in jieba.cut(text)
        if re.fullmatch(r"[\w-]+", word) and len(word) > 1
    ))


class ModelError(RuntimeError):
    pass


class Models:
    def __init__(self, settings, credentials=None, use_environment=True):
        self.settings = settings
        self.credentials = credentials
        self.use_environment = use_environment
        self.demo = settings.provider == "demo"

    def _headers(self, purpose):
        setting = getattr(self.credentials, f"{purpose.lower()}_api_key", None)
        key = setting.get_secret_value() if setting else ""
        if self.use_environment:
            key = os.environ.get(f"AITRAIN_{purpose}_API_KEY", key)
        return {"Authorization": f"Bearer {key}"} if key else {}

    def generation_body(self, messages, stream=False):
        payload = {"model": self.settings.generation_model, "messages": messages, "stream": stream}
        if self.settings.disable_thinking:
            payload["thinking"] = {"type": "disabled"}
        return payload

    async def embed(self, passages):
        size = self.settings.embedding_dimensions
        if self.settings.uses_local_embedding:
            return [self.demo_vector(passage, size) for passage in passages]
        async with httpx.AsyncClient(timeout=self.settings.timeout_seconds) as client:
            response = await client.post(
                self.settings.embedding_url,
                headers=self._headers("EMBEDDING"),
                json={"model": self.settings.embedding_model, "input": passages},
            )
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda row: row["index"])
        vectors = [row["embedding"] for row in rows]
        if len(vectors) != len(passages) or any(
            len(vector) != size or not all(math.isfinite(value) for value in vector)
            for vector in vectors
        ):
            raise ModelError("向量服务返回了不匹配的结果，请检查向量维度和模型配置")
        return vectors

    @staticmethod
    def demo_vector(passage, size):
        vector = [0.0] * size
        for token in terms(passage):
            digest = hashlib.blake2b(token.encode(), digest_size=4).digest()
            position = int.from_bytes(digest, "big")
            vector[position % size] += -1 if position & 256 else 1
        length = math.sqrt(sum(value * value for value in vector))
        return [value / length for value in vector] if length else vector

    async def complete(self, messages):
        async with httpx.AsyncClient(timeout=self.settings.timeout_seconds) as client:
            response = await client.post(
                self.settings.generation_url,
                headers=self._headers("GENERATION"),
                json=self.generation_body(messages),
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ModelError("生成模型返回了空内容")
        return content

    async def structured(self, template, data):
        value = (await self.complete([
            {"role": "system", "content": template},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ])).strip()
        if value.startswith("```") and value.endswith("```"):
            value = value.split("\n", 1)[-1][:-3].strip()
        return json.loads(value)

    async def stream(self, messages):
        async with httpx.AsyncClient(timeout=self.settings.timeout_seconds) as client:
            async with client.stream(
                "POST", self.settings.generation_url,
                headers=self._headers("GENERATION"),
                json=self.generation_body(messages, stream=True),
            ) as response:
                response.raise_for_status()
                finished = False
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        finished = True
                        break
                    event = json.loads(payload)
                    if event.get("error"):
                        raise ModelError("生成模型中断了输出")
                    for choice in event.get("choices", []):
                        text = choice.get("delta", {}).get("content")
                        if isinstance(text, str) and text:
                            yield text
                        reason = choice.get("finish_reason")
                        if reason == "stop":
                            finished = True
                        elif reason:
                            raise ModelError("生成模型提前结束了输出")
                if not finished:
                    raise ModelError("生成模型的输出意外中断")
