"""RAG 核心模块：分块、混合检索、向量库与带引用问答。

阶段 2 包含：
- `chunking`：把 Markdown 正文按章节/段落切成 400–600 token 左右的片段；
- `retrieve`：SQLite FTS5 关键词召回（BM25）、中文查询词扩展与 RRF 融合；
- `env`：从 `.env`/环境变量读取配置；
- `embed`：DashScope `text-embedding-v3` 向量化客户端（含离线测试用哈希向量）；
- `vector_store`：ChromaDB 集合读写与向量检索；
- `vector_sync`：把片段增量同步进向量库；
- `llm`：DeepSeek 对话模型客户端；
- `prompts` / `qa`：带编号引用的检索问答链路与日志记录。
"""
