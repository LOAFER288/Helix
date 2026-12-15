"""RAG 核心模块：分块、混合检索与后续的检索问答组件。

当前阶段（第 2 周）包含：
- `chunking`：把 Markdown 正文按章节/段落切成 400–600 token 左右的片段；
- `retrieve`：SQLite FTS5 关键词召回（BM25）、中文查询词扩展与 RRF 融合。
"""
