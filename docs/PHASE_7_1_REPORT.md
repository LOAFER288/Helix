# Phase 7.1 全文原件登记验收

2026-12-22。以 `9b73e57` 为开发起点。登记模块已实现并完成离线回归，真实论文试点受网络阻塞，等待负责人验收。

## 已实现功能

- 通过 Europe PMC REST 搜索候选元数据，按 DOI、PMID 或 PMCID 精确定位。每次查询最多返回 20 条，每批接受最多 10 个显式标识。首批原件走官方 `fullTextXML` 渠道。[Europe PMC REST 文档](https://dev.europepmc.org/RestfulWebService)
- 先核查来源的开放获取和许可证字段，试点接受有明确依据的 CC BY 或 CC0。接收原件后核对 UTF-8 JATS 结构、正文、文章标识、许可与 SHA-256，凭证缺失或冲突时不保存文件。阶段授权只覆盖获取、保存、完整性检查和登记。登记库支持同版本多格式，PDF 容器检查和共存用本地夹具验证，实际下载适配器提供 JATS。
- 独立 SQLite 分别登记作品、版本、外部标识、原件、许可修订和导入批次。相同字节共用存储，保留各来源及许可。原件替换新增身份。已完成批次重入复用结果，未完成批次逐项续跑。新批次重新核对来源许可，有 ETag 且旧文件哈希有效时可以用 304 验证缓存。完整快照及删除模式明确拒绝。
- 清单保存在 SQLite。可写入磁盘时另生成 `manifests/<批次 ID>.json`。逐项记录新增、已存在、更新、失败、跳过、许可拒绝、待复核及待处理状态，附校验后的原件哈希、尝试次数、请求和下载计数、读取字节、耗时及重跑信息。

## 真实试点与存储

| 项目 | 实测结果 |
| --- | --- |
| Europe PMC 查询 | 2 次元数据请求。常规请求代理连接约 8 秒超时，授权重试报 TLS `SSLError`。两次均未取得候选元数据 |
| 论文清单与许可 | 空。0 篇已下载，0 个版本和 0 条实际许可记录。没有候选进入下载资格核查 |
| 全文请求与缓存 | 0 次全文请求、0 字节正文、0 次缓存命中。网络失败 2 次 |
| SQLite 与清单 | `registry.sqlite3` 已初始化，`PRAGMA integrity_check` 为 `ok`，0 个真实批次 |
| 本地空间 | 实测总计 82,386 B，含登记库 81,920 B 和连接记录 466 B。无论文文件。单件 20 MiB、目录总额 300 MiB，预留少量登记库事务和清单写入空间 |
| 模型预算 | LLM、Embedding 均调用 0 次，模型费用为 0 |

实际目录为 `../output/phase7.1-pilot/`。原件目录按字节哈希保存，文件格式在登记库，日志放 `logs/europe-pmc-attempts.json`，在 `temp/` 中暂存原子写入所需文件。夹具只在临时目录运行。

检查了目录的 Windows ACL。试点根目录关闭继承，访问规则只允许当前所有者、SYSTEM 和本机管理员。初始化入口读取文件系统实际 ACL，同时核查子项所有者、访问规则及重解析点。初始继承过宽时拒绝初始化，权限收紧后实际初始化通过。该检查验证了登记目录和旧扫描域的隔离，以及 CLI 的许可边界。问答链路上的撤回、历史回看、索引过滤和出站检查仍需在接入前验证。

## 离线结果

在仓库外的验证副本中，使用 Phase 6 的 Python 3.13.9 环境和阻断出网的测试包装器，运行全量 unittest 与 `evaluation/eval.py`。

| 项目 | 实测 |
| --- | --- |
| 自动化测试 | 164/164，包含原有 143 项和新增 21 项，无失败或跳过 |
| 50 题离线评测 | 46/50，规则路由 50/50，与历史基线一致 |
| 夹具验证 | DOI/PMID/PMCID 去重、多版本、PDF/XML、字节替换、许可拒绝、异常正文、两级空间限制、批次中断恢复和旧数据隔离均通过 |

夹具中的副作用只进入临时 SQLite 和文件目录。测试日志、评测汇总与逐题 CSV 在 `../output/phase7.1-verification-20261222-215359/`，以 `tests-release.txt`、`eval-final.txt` 和 `eval-final.csv` 为准。BM25 对照沿用 Phase 6 记录。

## 使用

从仓库根目录使用已恢复的解释器。将下面的 ID 替换为已核对的候选。查询可用短标题、试点关键词与官方条件组合。保留原批次 ID 和成员顺序以恢复中断的批次。

```powershell
$pilotPython = '..\output\phase6-supplement-e518b0b\venv\Scripts\python.exe'
& $pilotPython -X utf8 -m literature.cli init
& $pilotPython -X utf8 -m literature.cli search 'TITLE_ABS:siRNA AND OPEN_ACCESS:Y AND IN_EPMC:Y AND HAS_FT:Y' --limit 16
& $pilotPython -X utf8 -m literature.cli lookup 'pmcid:PMC1234567'
& $pilotPython -X utf8 -m literature.cli import pilot-01 'pmcid:PMC1234567'
& $pilotPython -X utf8 -m literature.cli report pilot-01
```

首次运行需要预先准备受控目录，使用项目负责人对应的系统账号。Windows 根目录需关闭宽泛权限的继承，仅给当前所有者、SYSTEM 与管理员权限。连接错误或限额触发时暂停，先查看批次逐项状态。待正常连接恢复后，从获准的候选清单中逐篇核查，目标登记 5–10 篇。生产登记库的空清单与离线测试结果分别保存。

## 交付与下一阶段

- 新增 `literature/europe_pmc.py`、`literature/registry.py`、`literature/cli.py`、`tests/test_literature_pilot.py` 和本报告。更新 `TASKS.md`、`HANDOFF.md` 和开发日志。试点数据、校验日志和测试输出保存在仓库外。
- 7.2 的开工判断仍需真实获批样本、登记清单和负责人批准。R05 在解析前冻结实验主张到实际证据的对应规则，明确表头、单位、限定语、原始范围与缺上下文时的状态。7.2 解析及证据验证仍待实施。
