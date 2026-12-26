# L-Expansion 持续增量更新指南

## 1. 设计边界

- 默认建议每周一次，但**开发与验收期间不启用生产定时任务**；任何定时启用须负责人批准。
- `incremental.py` 支持 Dry-run、单次最大新增量、时间预算、并发限制、更新前后快照与索引回滚；重复运行幂等。
- 增量更新不覆盖历史发布，不删除已有文献或证据；活动索引切换失败时回到更新前 generation。

## 2. Dry-run 验证

```bash
python -X utf8 -c "
import sys; sys.path.insert(0,'.')
from literature.lexpansion.store import LStore
from literature.lexpansion.incremental import incremental_update
s=LStore()
print(incremental_update(s, since='2026-12-19', max_new=0, dry_run=True, pages=3))
s.close()
"
```

输出报告包含：发现文献数、去重后候选数、高相关性文献数、新增全文数、新增摘要数、更新版本数、失败原因、值得关注新增论文、API 资源消耗、待人工审核事项。报告落盘于 `../output/l-expansion/manifests/incremental_*.json`。

## 3. 正式单次增量（受控上限）

```bash
python -X utf8 -c "
import sys; sys.path.insert(0,'.')
from literature.lexpansion.store import LStore
from literature.lexpansion.incremental import incremental_update
s=LStore()
print(incremental_update(s, since='2026-12-19', max_new=10, dry_run=False, pages=3, max_minutes=20))
s.close()
"
```

## 4. 幂等性与回滚

- 第二次以相同 `since` 运行 Dry-run，`deduplicated_new_candidates` 应为 0（证明去重与幂等）。
- 回滚到任意历史 generation：`LStore().rollback('<gen>')`；回滚后 `head` 指向目标世代，所有证据仍可按原件重放。
- 若需按源清单重跑采集：`scripts/l_expansion_run.py discover --pages 12` 与 `discover_broad --pages 120` 均从 `tasks.checkpoint_json` 的 cursor 续跑。

## 5. 告警与失败隔离

- 单篇下载或解析失败只写入 `task_items`，不中断批次；连续失败达到熔断阈值时暂停并保留检查点。
- 结构化日志：`../output/l-expansion/logs/pipeline.jsonl`、`incremental.jsonl`。
- 更新前后的活动发布 generation 与切片数写入报告，可用于核对是否发生异常退化。
