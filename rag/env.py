#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地配置读取：从 `.env` 与环境变量取密钥和路径。

规则：
1. 环境变量优先（例如部署时由 systemd/面板注入）；没有时才读仓库根目录下的
   `.env`（模板见 `.env.example`，该文件已被 `.gitignore` 忽略，不会提交）。
2. 本模块不打印、不返回任何密钥内容到日志；调用方只在自己需要时读取。
3. 未安装 python-dotenv 时退化为一个极简的 `KEY=VALUE` 解析器，保证脚本在
   只有标准库的环境也能给出可理解的“未配置密钥”提示。
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"

_LOADED = False


def _parse_env_file(path: Path) -> dict[str, str]:
    """极简 .env 解析：忽略空行与 # 注释，去掉成对引号，不处理复杂转义。"""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_env(path: Path | None = None, override: bool = False) -> None:
    """加载 .env 到 os.environ（幂等；环境变量已存在且 override=False 时不覆盖）。"""
    global _LOADED
    target = path or ENV_FILE
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(target, override=override)
    except Exception:
        for key, value in _parse_env_file(target).items():
            if override or key not in os.environ:
                os.environ[key] = value
    _LOADED = True


def get_env(name: str, default: str = "") -> str:
    """读取配置项；首次调用时自动加载 .env。值为空串时返回 default。"""
    if not _LOADED:
        load_env()
    value = os.environ.get(name, "")
    return value.strip() if value and value.strip() else default


def has_env(name: str) -> bool:
    return bool(get_env(name))
