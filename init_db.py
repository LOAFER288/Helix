#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""初始化 SQLite 数据库：建表、建索引，并打印数据库绝对路径与表清单。

用法（在仓库根目录）：
    python init_db.py [--db PATH]

未指定 --db 时遵循 database.py 的默认规则：优先环境变量 SIRNA_DB_PATH，
否则使用仓库根目录下的 system_logs.db。
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

import database


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="初始化小核酸药物研发知识库的 SQLite 数据库（8 张表与索引）。"
    )
    parser.add_argument(
        "--db",
        default=None,
        help="数据库文件路径；默认取环境变量 SIRNA_DB_PATH，未设置时为仓库根目录下 system_logs.db",
    )
    args = parser.parse_args(argv)

    database.init_database(args.db)

    db_path = database.resolve_db_path(args.db)
    tables = database.list_tables(args.db)
    print(f"数据库绝对路径：{db_path}")
    print(f"表清单（共 {len(tables)} 张）：{', '.join(tables)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
