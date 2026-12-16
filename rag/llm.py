#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek 对话模型客户端（OpenAI 兼容接口）。

配置项（环境变量或仓库根目录 `.env`）：
- `DEEPSEEK_API_KEY`：必填，DeepSeek 控制台申请的密钥；
- `DEEPSEEK_BASE_URL`：默认 `https://api.deepseek.com`；
- `DEEPSEEK_MODEL`：默认 `deepseek-chat`。

职责边界：本模块只负责“把消息发给模型并取回文本与用量”，不做检索、不拼接
提示词、不写数据库日志。重试只针对网络异常与 429/5xx，最多 2 次（间隔 2/4 秒），
避免课程演示时因偶发抖动直接失败。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional, Sequence

from rag.env import get_env

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    """调用对话模型失败（未配置密钥、接口报错、返回为空等）。"""


class DeepSeekClient:
    """DeepSeek Chat 的薄封装。

    参数：
        api_key / base_url / model：为空时读环境变量（自动加载 `.env`）。
        timeout：单次请求超时秒数。
        max_retries：网络异常或 429/5xx 时的重试次数。
        client：可注入的 OpenAI 兼容客户端对象（测试用），需提供
            `chat.completions.create(...)`。
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 60.0,
        max_retries: int = 2,
        client: Any = None,
    ) -> None:
        key = (api_key if api_key is not None else get_env("DEEPSEEK_API_KEY")).strip()
        if client is None and not key:
            raise LLMError(
                "未配置 DEEPSEEK_API_KEY：问答需要 DeepSeek 密钥。"
                "请在项目根目录的 .env 中填写 DEEPSEEK_API_KEY（模板见 .env.example）。"
            )
        self.api_key = key
        self.base_url = (base_url or get_env("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL)).strip()
        self.model = (
            model
            or get_env("DEEPSEEK_MODEL")
            or get_env("DEEPSEEK_CHAT_MODEL", DEFAULT_DEEPSEEK_MODEL)
        ).strip()
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            from openai import OpenAI  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise LLMError(
                f"缺少 openai 依赖，无法调用 DeepSeek：{exc}。请先执行 python -m pip install -r requirements.txt"
            ) from exc
        self._client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
            max_retries=0,  # 重试由本类统一控制
        )
        return self._client

    def chat(
        self,
        messages: Sequence[dict],
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict] = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> dict:
        """发送一轮对话消息，返回 {content, model, prompt_tokens, completion_tokens, latency_ms}。

        messages 为标准 OpenAI 格式（[{"role": "system"/"user"/"assistant", "content": ...}]）。
        response_format 传 {"type": "json_object"} 时要求模型输出 JSON 对象
        （提示词里需出现 "json" 字样，这是 DeepSeek 的要求）。
        """
        if not messages:
            raise ValueError("messages 不能为空")
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = int(max_tokens)
        if response_format is not None:
            kwargs["response_format"] = response_format
        if on_delta is not None:
            kwargs.update(stream=True, stream_options={"include_usage": True})

        client = self._get_client()
        started = time.time()
        for attempt in range(self.max_retries + 1):
            fragments: list[str] = []
            model = self.model
            usage = None
            stream_error = ""
            try:
                response = client.chat.completions.create(**kwargs)
                if on_delta is None:
                    fragments.append(response.choices[0].message.content or "")
                    model = getattr(response, "model", None) or model
                    usage = getattr(response, "usage", None)
                else:
                    finished = False
                    try:
                        for chunk in response:
                            usage = getattr(chunk, "usage", None) or usage
                            model = getattr(chunk, "model", None) or model
                            if not chunk.choices:  # 末尾可能只有用量信息
                                continue
                            choice = chunk.choices[0]
                            delta = getattr(choice.delta, "content", None)
                            if delta:
                                fragments.append(delta)
                                on_delta(delta)
                            finished = finished or getattr(choice, "finish_reason", None) == "stop"
                    finally:
                        if callable(getattr(response, "close", None)):
                            response.close()
                    if not finished or not fragments:
                        raise LLMError("模型未返回完整回答")
            except Exception as exc:  # 网络/超时/服务端错误统一重试，最终抛出可读错误
                if fragments and on_delta is not None:
                    # 已经送到页面的内容不能重放。保留部分答案，并将中断提示一起记入日志。
                    stream_error = "回答生成中断，以上内容不完整，请重试。"
                    fragments.append(f"\n\n⚠️ {stream_error}")
                elif attempt < self.max_retries:
                    time.sleep(2 ** (attempt + 1))
                    continue
                else:
                    last_error = f"{type(exc).__name__}: {exc}"
                    raise LLMError(f"调用 DeepSeek 失败（重试 {self.max_retries} 次后）：{last_error}") from exc
            return {
                "content": "".join(fragments),
                "model": str(model),
                "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                "latency_ms": int((time.time() - started) * 1000),
                "stream_error": stream_error,
            }
