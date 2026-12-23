# Phase 7.1 全文原件登记验收

2026-12-22。以 `9b73e57` 为开发起点。首轮登记模块已实现并完成离线回归。首轮网络结果和 2026-12-23 的补充验收分别记录。

## 已实现功能

- 通过 Europe PMC REST 搜索候选元数据，按 DOI、PMID 或 PMCID 精确定位。每次查询最多返回 20 条，每批接受最多 10 个显式标识。首批原件走官方 `fullTextXML` 渠道。[Europe PMC REST 文档](https://dev.europepmc.org/RestfulWebService)
- 先核查来源的开放获取和许可证字段，试点接受有明确依据的 CC BY 或 CC0。接收原件后核对 UTF-8 JATS 结构、正文、文章标识、许可与 SHA-256，凭证缺失或冲突时不保存文件。阶段授权只覆盖获取、保存、完整性检查和登记。登记库支持同版本多格式，PDF 容器检查和共存用本地夹具验证，实际下载适配器提供 JATS。
- 独立 SQLite 分别登记作品、版本、外部标识、原件、许可修订和导入批次。相同字节共用存储，保留各来源及许可。原件替换新增身份。已完成批次重入复用结果，未完成批次逐项续跑。新批次重新核对来源许可，有 ETag 且旧文件哈希有效时可以用 304 验证缓存。完整快照及删除模式明确拒绝。
- 清单保存在 SQLite。可写入磁盘时另生成 `manifests/<批次 ID>.json`。逐项记录新增、已存在、更新、失败、跳过、许可拒绝、待复核及待处理状态，附校验后的原件哈希、尝试次数、请求和下载计数、读取字节、耗时及重跑信息。

## 首轮真实试点与存储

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

## Python 3.10 兼容性补充验收

Windows 路径检查改用 `GetFileAttributesW` 的重解析点标志，并在路径解析前拒绝符号链接及 Windows junction。非 Windows 保留 `lstat` 检查。规范化路径仍需通过仓库边界校验，Windows 根目录和子项继续检查实际 ACL。[Microsoft 文件属性说明](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfileattributesw)

| 验证 | 结果 |
| --- | --- |
| Python 3.13.9 原独立环境 | 全量 167/167 通过，0 跳过 |
| Python 3.10.20 现有本机解释器 | 文献模块 24/24 通过，含注册库打开、导入、报告和拒绝重解析点 |
| Windows 本机检查 | 真 junction 在访问登记库前被拒绝，目标目录未写入。现有试点目录 ACL 检查及登记库打开成功 |

日志在 `../output/phase7.1-python-compat-20261223-170616/` 中，最终文件为 `tests-python310-final.txt` 和 `tests-python313-final.txt`。两组测试均在禁出网副本中执行。真实试点继续只使用 Europe PMC，模型 API 调用 0 次。

常规连接报代理错误。经授权的执行路径成功取得候选，并用现有 Python 3.10.20 执行真实导入和报告。批次 `pilot-compat-01` 共登记 3 篇 JATS，合计 299,017 B。库完整性检查通过，逐件复算 SHA-256 与清单一致。整个试点目录实测 384,013 B。

| PMCID | 许可及实测结果 |
| --- | --- |
| PMC13859163 | CC BY 4.0，登记成功，103,746 B |
| PMC13807583 | CC BY 4.0，首次 HTTP 500，续跑登记成功，135,366 B |
| PMC13725365 | CC BY 3.0，首次读取超时，续跑登记成功，59,905 B |
| PMC13849150 | 正文已收到，JATS 许可未通过规则核验，待人工复核 |
| PMC13889578 | 读取超时，批次保留为暂停，待续跑 |

批次记录 7 次全文请求，收到 4 个完整响应，核验登记 3 篇。两次续跑均保留已完成记录和原件 ID。最终清单为 `../output/phase7.1-pilot/manifests/pilot-compat-01.json`。原 5–10 篇试点目标仍待补齐。

从仓库根目录复查或续跑本次真实批次。以下使用本机已实测的 3.10.20。也可使用负责人已验证网络可用的 Conda 解释器，先用 `python --version` 核对环境。续跑沿用同一批次 ID 和成员顺序。

```powershell
$pilotPython = 'E:\PYMOL\python.exe'
$pilotMembers = @('pmcid:PMC13859163', 'pmcid:PMC13807583', 'pmcid:PMC13849150', 'pmcid:PMC13725365', 'pmcid:PMC13889578')
& $pilotPython -X utf8 -m literature.cli report pilot-compat-01
& $pilotPython -X utf8 -m literature.cli import pilot-compat-01 @pilotMembers
& $pilotPython -X utf8 -m literature.cli report pilot-compat-01
```

## 最终收尾（2026-12-23）

复用 Python 3.10.20，按原成员顺序续跑 `pilot-compat-01` 一次。仅处理此前超时的 PMC13889578，接收正文后 JATS 许可仍未通过核验，转人工复核。PMC13849150 保持原复核状态。已登记三篇的原件 ID、下载次数和哈希保持一致。原批次状态为 `complete_with_exclusions`。

唯一的补充批次 `pilot-closeout-01` 包含两个 CC BY 候选。PMC13610838 的全文请求返回 HTTP 500，批次依约暂停，PMC13892893 未发出请求。按本次重试上限停止。本轮两批共发出 4 次 REST 请求，含 2 次全文请求，接收 1 个完整响应，新增登记 0 篇。模型 API 调用与费用均为 0。

| 原件 | 许可 | 完整性与字节数 |
| --- | --- | --- |
| PMC13859163 | CC BY 4.0 | JATS，SHA-256 和登记大小一致，103,746 B |
| PMC13807583 | CC BY 4.0 | JATS，SHA-256 和登记大小一致，135,366 B |
| PMC13725365 | CC BY 3.0 | JATS，SHA-256 和登记大小一致，59,905 B |

登记库 `PRAGMA integrity_check` 为 `ok`。累计 **3 篇**，原件合计 299,017 B，试点目录总计 385,118 B。两份批次清单位于 `../output/phase7.1-pilot/manifests/`。

[R05 证据对应规则及四个设计验例](LITERATURE_WORKFLOW.md#主张与原文证据r05)已冻结。纸面走查覆盖截断的限定语、跨页 PDF、表头与脚注依赖及摘要降级。另对 JATS 解码拼接后的字符范围和 PDF 双页码示例做了本地核对。业务代码沿用已验证的 167 项全量基线，本轮验证范围为文档、批次与登记库对账。

**Phase 7.2 开工条件尚未齐备。** R05 设计已就绪，累计真实样本低于 5 篇目标，仍需负责人验收并批准下一阶段。
