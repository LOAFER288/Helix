#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文本向量化客户端：默认调用阿里云 DashScope 的 text-embedding-v3。

为什么需要单独一个模块：
- 对话模型用 DeepSeek，但 DeepSeek 不提供 Embedding 接口，向量化必须走另一家
  服务，因此密钥与客户端是两套（`DEEPSEEK_API_KEY` 与 `DASHSCOPE_API_KEY`）；
- 入库（ingest）与问答检索都要向量化，统一封装请求格式、批量上限（v3 单次
  最多 10 条）、重试与错误信息，避免两处各写一份。

另外提供一个 `HashingEmbedder`：不联网、结果确定的哈希词袋向量，**只用于
单元测试和离线演练**，没有语义理解能力，不能用来评估检索质量。
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from typing import Callable, Optional, Sequence

from rag.env import get_env

DASHSCOPE_EMBED_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/embeddings/text-embedding/text-embedding"
)
DEFAULT_EMBED_MODEL = "text-embedding-v3"
DEFAULT_EMBED_DIM = 1024
DEFAULT_BATCH_SIZE = 10

Transport = Callable[[str, dict, dict, float], tuple[int, object]]


class EmbeddingError(RuntimeError):
    """向量化失败（未配置密钥、接口报错、返回结构异常等）。"""


def _requests_transport(url: str, headers: dict, payload: dict, timeout: float) -> tuple[int, object]:
    """默认 HTTP 传输：用 requests 发 POST，返回 (状态码, 解析后的 JSON 或文本)。"""
    try:
        import requests  # type: ignore
    except Exception as exc:  # pragma: no cover - 环境缺包时给出可读提示
        raise EmbeddingError(f"缺少 requests 依赖，无法调用 DashScope：{exc}") from exc
    response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    try:
        body: object = response.json()
    except ValueError:
        body = response.text[:500]
    return response.status_code, body


class DashScopeEmbedder:
    """DashScope text-embedding-v3 客户端。

    参数：
        api_key: 为空时读环境变量 `DASHSCOPE_API_KEY`（自动加载 `.env`）。
        model: 模型名，默认 `text-embedding-v3`。
        dimension: 输出向量维度，默认 1024（v3 支持 64–1024）。
        base_url: 接口地址，可用环境变量 `DASHSCOPE_EMBED_URL` 覆盖。
        batch_size: 单次请求文本数上限，默认 10（DashScope v3 的限制）。
        timeout: 单次请求超时秒数。
        max_retries: 网络异常或 429/5xx 时的重试次数（指数退避 2/4/8 秒）。
        transport: 可注入的传输函数（测试用），签名见 `Transport`。
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        dimension: int = DEFAULT_EMBED_DIM,
        base_url: Optional[str] = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        timeout: float = 60.0,
        max_retries: int = 3,
        transport: Optional[Transport] = None,
    ) -> None:
        key = (api_key if api_key is not None else get_env("DASHSCOPE_API_KEY")).strip()
        if not key:
            raise EmbeddingError(
                "未配置 DASHSCOPE_API_KEY：向量化需要阿里云 DashScope 密钥。"
                "请在项目根目录的 .env 中填写 DASHSCOPE_API_KEY（模板见 .env.example）。"
            )
        if dimension <= 0:
            raise ValueError("dimension 必须为正整数")
        if batch_size <= 0:
            raise ValueError("batch_size 必须为正整数")
        self.api_key = key
        self.model = (
            model
            or get_env("DASHSCOPE_EMBED_MODEL")
            or get_env("EMBEDDING_MODEL", DEFAULT_EMBED_MODEL)
        ).strip()
        self.dimension = dimension
        self.base_url = (base_url or get_env("DASHSCOPE_EMBED_URL", DASHSCOPE_EMBED_URL)).strip()
        self.batch_size = batch_size
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self._transport: Transport = transport or _requests_transport

    # ------------------------------------------------------------------
    def _post(self, batch: Sequence[str]) -> dict:
        payload = {
            "model": self.model,
            "input": {"texts": [text if text.strip() else " " for text in batch]},
            "parameters": {"dimension": self.dimension},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        last_error = ""
        for attempt in range(self.max_retries + 1):
            try:
                status, body = self._transport(self.base_url, headers, payload, self.timeout)
            except EmbeddingError:
                raise
            except Exception as exc:  # 网络层异常，可重试
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise EmbeddingError(f"调用 DashScope 向量接口失败（重试 {self.max_retries} 次后）：{last_error}") from exc

            if status == 200 and isinstance(body, dict):
                return body
            if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                time.sleep(2 ** (attempt + 1))
                continue
            detail = body if isinstance(body, dict) else str(body)
            raise EmbeddingError(f"DashScope 向量接口返回 HTTP {status}：{str(detail)[:300]}")
        raise EmbeddingError(f"调用 DashScope 向量接口失败：{last_error}")

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """批量向量化，返回与输入等长、顺序一致的向量列表。"""
        items = [str(text) for text in texts]
        if not items:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            body = self._post(batch)
            output = body.get("output") if isinstance(body, dict) else None
            embeddings = output.get("embeddings") if isinstance(output, dict) else None
            if not isinstance(embeddings, list) or len(embeddings) != len(batch):
                raise EmbeddingError(
                    f"DashScope 返回的向量条数异常：期望 {len(batch)}，实际 "
                    f"{len(embeddings) if isinstance(embeddings, list) else '非列表'}"
                )
            ordered = sorted(
                embeddings,
                key=lambda item: int(item.get("text_index", 0)) if isinstance(item, dict) else 0,
            )
            for item in ordered:
                vector = item.get("embedding") if isinstance(item, dict) else None
                if not isinstance(vector, list) or len(vector) != self.dimension:
                    raise EmbeddingError(
                        f"DashScope 返回的向量维度异常：期望 {self.dimension}，实际 "
                        f"{len(vector) if isinstance(vector, list) else '非列表'}"
                    )
                vectors.append([float(value) for value in vector])
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """把单条查询向量化。"""
        vectors = self.embed_texts([text])
        if not vectors:
            raise EmbeddingError("查询向量化返回为空")
        return vectors[0]

    @property
    def identity(self) -> str:
        """写入向量库元数据的模型标识（换模型/换维度后需要重建索引）。"""
        return f"{self.model}:{self.dimension}"


_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


class HashingEmbedder:
    """离线测试用哈希词袋向量（无语义能力，仅保证结果确定、可复现）。

    把文本拆成英文单词/数字与单个汉字，映射到固定维度并做 L2 归一化；
    同一段文本永远得到同一个向量，词重叠越多余弦相似度越高。
    """

    def __init__(self, dimension: int = 256) -> None:
        if dimension <= 0:
            raise ValueError("dimension 必须为正整数")
        self.dimension = dimension
        self.model = "hashing-test"
        self.batch_size = 100

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = _TOKEN_RE.findall((text or "").lower())
        for token in tokens:
            digest = hashlib.md5(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            return vector
        return [value / norm for value in vector]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(str(text)) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)

    @property
    def identity(self) -> str:
        return f"{self.model}:{self.dimension}"


def create_embedder() -> DashScopeEmbedder:
    """按环境变量创建真实向量化客户端；缺密钥时抛 EmbeddingError。"""
    return DashScopeEmbedder()
