# 里程碑 A 扩容与可用性整改验收

## 实际规模

| 指标 | 实测 |
| --- | --- |
| Europe PMC 候选 | 352 条去重来源记录，其中 323 条通过标题相关性筛选 |
| 原有摘要 | 保留 487 篇，其中 172 篇标题进入优先核查 |
| 可尝试获取 | 187 条，已按 PMCID 和 DOI 去重。元数据开放状态仍须通过 JATS 内许可和身份核验 |
| 候选仅有元数据、未进入当前索引 | 322 条，与原有摘要可能重叠，不可相加 |
| 许可排除 | 122 条相关候选在元数据阶段因许可类型不在白名单内被排除。已下载 JATS 的许可不符 0 条，本轮未取得 JATS |
| 真实全文登记、解析并发布 | 本轮新增分别为 0、0、0。既有 3 篇、135 个片段可用 |
| AI 专题 | 共 30 张带原始来源的书目卡片，新增 25 张为 C/D 类方法和可靠性评估。迁移方向均为待验假设，作者代码及再利用许可待核 |
| 本地存储 | 最后报告写入后试点目录约 4.67 MB，含原件、旧索引、候选和批次记录 |
| 模型成本 | 0 次模型 API 请求，费用 0 元 |

常规元数据探测遇到代理错误，经授权访问后成功。正式建设完成 38 个发现步骤，其中含优先 PMID 查询和专题分页。首次取全文遇到读取超时，随后使用既有检查点有限续跑，连续两次读取超时后停止。三次请求均未取得全文。50 篇和 100 篇目标尚未实现。候选清单和逐项进度在私有目录的 `manifests/build-expansion-a1.json` 及对应子批次清单，可保留现有数据继续。

建设仅接入 Europe PMC 官方 REST 的公开 JATS 通道。arXiv 和会议链接供卡片引用，bioRxiv 与其他渠道尚未接入全文写入。没有明确许可或原件身份无法核验时保留候选状态，不作全文索引。

## 负责人一条命令续跑

在项目根目录使用此前能访问 Europe PMC 的 Python。用同一运行号、目标和批准文字续跑现有清单。程序按收到的有效全文推进，到目标或网络/容量边界停止。目标 100 包含已有 3 篇。已有 300 MiB 容量限制继续生效。

```powershell
& E:\PYMOL\python.exe -X utf8 -m literature.build expansion-a1 --target 100 --basis '负责人批准里程碑 A 扩容，仅核验许可后的负责人本地解析、索引和检索。'
```

批量入口复用 JATS 许可与完整性校验、哈希存储和批次事务。检查点记录候选和游标，每组最多 10 件获取，符合授权的解析产物在一次版本发布中合并。若联网环境缺少 ChromaDB，发布时明确使用 FTS5，旧代仍在。未知许可、失败和剩余项可从报告核查。首批扩大后应重新抽样检查相关性和原文引文。

## 启动与网页

项目根目录执行 `./Start-Helix.ps1`。脚本自动寻找已有 Python，检查依赖和端口，显示回环地址和临时负责人口令。8511 占用时可以执行 `./Start-Helix.ps1 -Port 8512`。用原有网页登录，再在“智能问答”切换到“全文文献问答”输入临时口令。

实测默认端口占用提示和备用端口启动。真实浏览器验证普通登录、30 张专题入口、管线及试验页。内置浏览器网络身份触发本机读取限制，真实浏览器内的负责人全文列表、检索和引用展开尚未验收。全文和撤权交互由 Streamlit 自动化验证，另用现有真实索引执行 12 题评测。

## 回归与交接

禁出网副本运行全量自动化 **206/206**，含扩容与卡片新增 2 项，耗时 50.374 秒。历史评测 **46/50**。现有 3 篇真实索引在关键词和混合两路均覆盖 10/10 道可答题、拒答 2/2 道、重放 26/26 条引用。Recall@5 为 1.000，MRR@5 为 0.900。评测只覆盖现有小样本。日志在 `../output/helix-expansion-validation/`。最终实测试点占用 4,663,770 B。

本轮为里程碑 A 整改，负责人验收前暂停。后续小核酸结构化数据库和专利里程碑维持原计划。

## 2026-12-23 续建整改实测

**提前停止原因**：① `EuropePMC._get` 把 `ReadTimeout` 标记为 `stop=True`，单个成员超时即中止整批；② 批次任意 `paused/partial` 后 `construct` 直接跳出全部剩余批次；③ 无进程内有限重试、退避或熔断；④ 手动续建使用的 `E:\PYMOL\python.exe` 缺少 ChromaDB，混合索引被发布为 FTS-only 且仅记一条 failure。

**整改内容**：
- `literature/build.py` 支持无人值守连续建设：`--max-attempts`（默认 3）、`--retry-delay` / `--retry-max-delay`（指数退避 5→60 秒）、`--max-minutes`（默认 90）、`--max-new`（单次上限）、`--circuit-threshold`（默认 3）、`--circuit-cooldown`（默认 45 秒）、`--read-timeout`（默认 45 秒）、`--connect-timeout`（默认 10 秒）；逐候选输出 `start/batch/item/retry/wait/circuit/publish/done` 进度到 stderr，清单同步写入 `progress`。
- 瞬时网络失败只影响当前成员，批内继续；未恢复候选达到本次尝试上限后跳过并继续其他批次；`manifest` 保留 `plan`、`discovery_steps`、`cursor` 支持断点续传。连续瞬时失败打开熔断，冷却后只探测一次；探测失败则硬停止并保留可续跑状态。
- 默认要求 ChromaDB；若活动索引为 hybrid，`Library.publish` 拒绝降级为 FTS-only，除非显式 `--allow-fts-fallback`（此时 `mode_downgraded=true` 写入报告）。原 FTS-only 索引在本次真实续建中升级为 hybrid。
- 统一运行环境：`scripts/helix_runtime.ps1` 统一挑选含所需依赖的解释器，`Start-Helix.ps1` 与新增 `Start-LiteratureBuild.ps1` 共用；`my_agent/.venv` 目录联接指向 `output/phase6-supplement-e518b0b/venv`（Python 3.13.9 + ChromaDB 1.5.9，不入 Git）。
- 保留既有许可核验、原件哈希去重、目录 ACL、存储上限、预算为零等安全机制。

**离线验证**：新增 `tests/test_literature_build_resilience.py` 9 项（退避后成功、耗尽后不阻塞后续候选、连续下载超时熔断、熔断冷却探测失败硬停止、多批次连续、`max_new` 分次续跑、缺 ChromaDB 拒绝、hybrid 降级守卫及显式降级标记），定向通过；全量自动化 **215/215** 通过；`evaluation/eval.py` 仍为 **46/50**（与历史一致）。

**真实网络验证 1（续建）**：`./Start-LiteratureBuild.ps1 -MaxNew 2 -MaxMinutes 8 -MaxAttempts 2 -RetryDelay 4 -RetryMaxDelay 12 -CircuitThreshold 3 -CircuitCooldown 20 -ReadTimeout 30`。请求 18 次，其中全文请求 9 次，成功下载 2 篇（`PMC6765208`、`PMC8215415`），新增解析并索引 2 篇；发布 `mode=hybrid`、324 个片段、总计 6 篇，`stopped_reason=max_new_reached`。7 条读取超时记录保留可重试。

**真实网络验证 2（熔断）**：`./Start-LiteratureBuild.ps1 -MaxNew 1 -MaxMinutes 5 -MaxAttempts 1 -RetryDelay 1 -CircuitThreshold 3 -CircuitCooldown 8 -ReadTimeout 15 -ConnectTimeout 8`。3 次连续全文读取超时后 `circuit state=open`，等待约 8 秒后探测一次仍超时，`circuit state=open stopped=True`，`stopped_reason=circuit_open`、`circuit_hard_stopped=true`、`requests=8`（全文请求 4）；无新发布，活动索引保持 hybrid 6 篇 324 片段不变。

**当前状态**：全文索引 6 篇（hybrid），距 100 篇目标尚缺 94 篇；候选 352 条/相关 323 条/可尝试 187 条；模型 API 费用为零。后续一键命令：`./Start-LiteratureBuild.ps1`（默认同运行号、目标 100、上限 90 分钟），可随时中断并按检查点续跑。
