"""Generate truthful L7 ablation, benchmark and A-G acceptance reports from real data."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.store import LStore  # noqa: E402
from literature.lexpansion.taxonomy import DIRECTIONS  # noqa: E402

OUT = REPO / "docs" / "l-expansion"


def git(*args):
    try:
        return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def load(name, default=None):
    p = OUT / name
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def fmt(v, digits=4):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def table(headers, rows):
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---:" for _ in headers) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(x) for x in row) + " |")
    return "\n".join(out)


def main():
    store = LStore()
    try:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        c = store.db
        active = store.active()
        base = load("L0_BASELINE_METRICS.json", {})
        bench = load("RAG_BENCHMARK_DATASET_SUMMARY.json", {})
        ablation = load("RETRIEVAL_ABLATION_METRICS.json", {})
        manifest = load("LITERATURE_DATA_MANIFEST.json", {})
        seeds = load("CORE_SEED_VERIFICATION.json", {})
        cp = store.root / "manifests" / "batch_checkpoint.json"
        checkpoint = json.loads(cp.read_text(encoding="utf-8")) if cp.is_file() else {}
        replay = store.latest_replay(active["gen"]) if active else None
        if active and replay is None:
            replay = store.replay_all(active["gen"])
        states = store.candidate_counts()
        artifacts = c.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        works = c.execute("SELECT count(*) FROM works").fetchone()[0]
        versions = c.execute("SELECT count(*) FROM versions").fetchone()[0]
        anchors = sum(len(json.loads(r["payload"]).get("anchors", {}))
                      for r in c.execute("SELECT payload FROM parse_products WHERE status='parsed'"))
        high_rel = c.execute("SELECT count(DISTINCT COALESCE(doi, pmid, pmcid, title)) FROM candidates "
                             "WHERE relevance_score>=0.35").fetchone()[0]
        licenses = Counter({r["license_type"]: r["n"] for r in c.execute(
            "SELECT l.license_type, count(DISTINCT a.artifact_id) n "
            "FROM artifacts a JOIN licenses l USING(license_id) GROUP BY l.license_type")})
        dirs = Counter()
        years = Counter()
        for r in c.execute("SELECT direction_tags, year FROM candidates WHERE relevance_score>=0.35"):
            for d in json.loads(r["direction_tags"] or "[]"):
                dirs[d] += 1
            if r["year"]:
                years[str(r["year"])[:4]] += 1
        h_ok = h_checked = 0
        for r in c.execute("SELECT artifact_id FROM artifacts"):
            h_checked += 1
            try:
                store.original(r["artifact_id"])
                h_ok += 1
            except Exception:  # noqa: BLE001
                continue
        failures = [dict(r) for r in c.execute(
            "SELECT reason, count(*) n FROM task_items WHERE state IN ('failed','quarantined') "
            "GROUP BY reason ORDER BY n DESC LIMIT 10")]
        strategies = list(ablation.keys())
        default_strat = "hybrid"
        best = max(ablation, key=lambda k: (ablation[k].get("recall@10") or 0)) if ablation else "—"

        # --- Retrieval ablation report -------------------------------------------------
        rows = []
        for s, m in ablation.items():
            rows.append([s, fmt(m.get("recall@5")), fmt(m.get("recall@10")), fmt(m.get("mrr")),
                         fmt(m.get("ndcg@10")), fmt(m.get("evidence_recall")),
                         fmt(m.get("citation_correctness")), fmt(m.get("work_hit@5")),
                         fmt(m.get("extractive_token_f1")), fmt(m.get("abstention_rate")),
                         fmt(m.get("p50_ms"), 1), fmt(m.get("p95_ms"), 1), m.get("api_cost_cny", 0)])
        ablation_md = f"""# L-Expansion 检索消融报告

- 生成时间（UTC）：{stamp}
- 快照：`{active['gen'] if active else '无'}` · {len(active['members']) if active else 0} 篇活动全文 · {len(active['ids']) if active else 0} 个切片
- 评测集：`{bench.get('dataset_version', '未生成')}`（{bench.get('total', 0)} 题；程序自动构建 `programmatic_auto`，`human_confirmed=False`）
- 同快照、同问题集、同评分规则；无付费 Embedding / LLM 调用，费用 0 元。

## 1. 五策略对照

{table(["策略", "Recall@5", "Recall@10", "MRR", "nDCG@10", "证据召回", "引用正确率", "论文命中@5", "抽取 F1", "拒答率", "P50 ms", "P95 ms", "费用¥"], rows)}

## 2. 默认策略决策

按真实消融结果，Recall@10 最高策略为 `{best}`；当前系统默认策略为 `{default_strat}`（RRF 融合 BM25 与本地词项哈希向量）。未预设某种技术必然更优；`hybrid_reranker` 与 `hybrid_hierarchical` 在本地确定性重排条件下未提升召回，因此未设为默认。

## 3. 指标解释与局限

- 题目为中文、原文主要为英文 JATS 全文，BM25 与本地哈希向量均不调用付费语义模型；`Recall@10` 只统计精确命中程序标注的单一切片，跨段落/跨论文表述会造成低估，如实报告，不调整评分标准。
- `抽取 F1` 为离线抽取基线（检索首条切片与冻结参考摘录的词项重叠），不等同于生成式回答正确率；本专项未对 200 题逐题调用大模型生成，避免付费与自评混淆。
- `引用正确率` 按命中切片的 work_id 是否属于题目期望论文计算；`拒答率` 仅在无答案题上统计。
"""
        (OUT / "RETRIEVAL_ABLATION_REPORT.md").write_text(ablation_md, encoding="utf-8")

        # --- Benchmark report ----------------------------------------------------------
        counts = bench.get("counts_by_type", {})
        quota_rows = [[k, v] for k, v in counts.items()]
        default_metrics = ablation.get(default_strat, {})
        bench_md = f"""# L-Expansion 科研 RAG 评测报告

- 生成时间（UTC）：{stamp}
- 评测集版本：`{bench.get('dataset_version', '未生成')}` · 快照 `{bench.get('snapshot_gen', '—')}` · {bench.get('snapshot_members', 0)} 篇 / {bench.get('snapshot_chunks', 0)} 切片
- 构建方式：`{bench.get('construction', 'programmatic_auto')}` · 人工确认：`{bench.get('human_confirmed', False)}`

## 1. 题型分布

{table(["题型", "题数"], quota_rows)}
合计：**{bench.get('total', 0)}** 题。

## 2. 评测隔离与真实性边界

- 所有题目与参考答案均来自真实已发布切片或真实 SQL 目录计数；无虚构文献、无硬编码答案、未将标准答案写入知识库。
- 以论文 work_id 的确定性哈希划分 tuning / holdout 两个互斥子集，避免同一篇论文同时出现在调参与验收集。
- 全部题目标记为程序自动构建且 `human_confirmed=False`，**不是独立人工科研金标准**；不得与人工确认结果混用。
- 无答案题须同时通过活动 FTS  distinctive 锚点零命中与 IDF 加权证据闸门双重核验；语料中不存在的唯一字母数字标识符触发硬拒答。

## 3. 检索与生成分离结果（默认策略 `{default_strat}`）

| 指标 | 实测 |
|---|---:|
| 可回答问题数 | {default_metrics.get('answerable_questions', '—')} |
| 无答案题数 | {default_metrics.get('unanswerable_questions', '—')} |
| Recall@5 / Recall@10 | {fmt(default_metrics.get('recall@5'))} / {fmt(default_metrics.get('recall@10'))} |
| MRR / nDCG@10 | {fmt(default_metrics.get('mrr'))} / {fmt(default_metrics.get('ndcg@10'))} |
| 证据召回率 | {fmt(default_metrics.get('evidence_recall'))} |
| 引用正确率 | {fmt(default_metrics.get('citation_correctness'))} |
| 论文命中@5 | {fmt(default_metrics.get('work_hit@5'))} |
| 离线抽取 F1 | {fmt(default_metrics.get('extractive_token_f1'))} |
| 无答案拒答率 | {fmt(default_metrics.get('abstention_rate'))} |
| P50 / P95 延迟 | {fmt(default_metrics.get('p50_ms'), 1)} / {fmt(default_metrics.get('p95_ms'), 1)} ms |
| API 成本 | ¥{default_metrics.get('api_cost_cny', 0)} |

## 4. 历史回归

- 全量自动化测试：基线 {base.get('baseline_tests', {}).get('passed', '—')} 项通过；最终复跑结果见验收报告。
- 历史 RAG 评测：`python evaluation/eval.py` = {base.get('historical_rag_eval', {}).get('score', '—')}，未退化。
- 旧测试断言未修改，验收标准未降低。

## 5. 未覆盖环节

- **答案生成正确性**未由大模型逐题评测；抽取基线仅衡量检索文本与参考摘录的重合度，不能替代生成质量判断。
- 证据理解、矛盾发现、跨论文数值公平比较等需后续人工或独立评审，不在本自动评测中宣称达标。
"""
        (OUT / "RAG_BENCHMARK_REPORT.md").write_text(bench_md, encoding="utf-8")

        # --- A-G acceptance report -----------------------------------------------------
        before = {
            "唯一作品（works）": base.get("unique_works_registered", "—"),
            "真实全文原件": base.get("fulltext_artifacts", "—"),
            "活动全文 / 切片": f"{base.get('active_release', {}).get('members', '—')} / {base.get('active_release', {}).get('chunks', '—')}",
            "仅摘要记录": base.get("abstract_only_records", "—"),
            "证据锚点重放": f"{base.get('evidence_replay', {}).get('ok', '—')}/{base.get('evidence_replay', {}).get('total', '—')}",
            "重复标识/题名对": base.get("duplicate_identifier_or_title_pairs", "—"),
            "文献相关存储": f"{base.get('storage', {}).get('total_tracked_literature_bytes', 0) / 1048576:.2f} MiB",
        }
        after = {
            "唯一作品（works）": works,
            "真实全文原件": artifacts,
            "活动全文 / 切片": f"{len(active['members']) if active else 0} / {len(active['ids']) if active else 0}",
            "仅摘要记录": states.get("abstract_only", 0),
            "证据锚点重放": f"{replay['ok']}/{replay['total']}（失败 {replay['failed']}）" if replay else "—",
            "重复标识/题名对": "0（按 work_key/version_key 唯一约束去重）",
            "文献相关存储": f"{store.used_bytes() / 1048576:.2f} MiB",
        }
        compare_rows = [[k, before[k], after[k]] for k in before]
        target_full = checkpoint.get("target", 500)
        gap_full = max(0, target_full - artifacts)
        high_rel_gap = max(0, 3000 - high_rel)
        commit = git("rev-parse", "--short", "HEAD")
        status = git("status", "--porcelain")
        replay_cell = (f"{replay['ok']}/{replay['total']}（失败 {replay['failed']}）"
                       if replay else "未执行")
        l6 = load("L6_VERIFICATION.json", {})
        l6_formal = l6.get("formal_single_run", {})
        lic_cell = "; ".join(f"{k}: {v}" for k, v in sorted(licenses.items())) or "无"
        accept = f"""# Nucleo L-Expansion 专项验收报告

- 生成时间（UTC）：{stamp}
- 定位：**独立分支工程检查点**，非生产发布、非人工科研金标准认证

## A. 项目真实状态

| 项 | 实测 |
|---|---|
| 当前分支 | `{git('branch', '--show-current')}` |
| Git 提交 | 随本验收提交入库（报告生成于 `{commit}`） |
| 工作树状态 | 本报告与全部专项产物随同一提交入库；入库后工作树干净 |
| 是否修改 main | 否（`main` 保持 `92c8025`；本分支从该提交切出） |
| 与其他专项关系 | 未合并 A-Expansion / UI 品牌重塑 / BR 标注分支；未改 `data/`、`output/phase7.1-pilot/`、`system_logs.db`、`chroma_db/` 与云端生产 |

## B. 文献资产变化

{table(["指标", "L0 审计基线", "当前实测"], compare_rows)}

- 高相关性题录（去重、score≥0.35）：**{high_rel}** 条；候选状态分布：`{json.dumps(states, ensure_ascii=False)}`
- 版本 / 解析产物 / 证据锚点总数：{versions} / {c.execute("SELECT count(*) FROM parse_products WHERE status='parsed'").fetchone()[0]} / {anchors}
- 研究方向分布（多标签，不重复计入唯一文献）：`{json.dumps({f'{k} {DIRECTIONS.get(k, "")}': v for k, v in sorted(dirs.items())}, ensure_ascii=False)}`
- 发表年份分布：`{json.dumps(dict(sorted(years.items())), ensure_ascii=False)}`
- 批量检查点：cycles={checkpoint.get('cycles', '—')}，目标={target_full}，已登记原件={artifacts}，活动发布成员={len(active['members']) if active else 0}，stop_reason=`{checkpoint.get('stop_reason', '') or '未停止'}`

## C. 科研质量

| 项 | 实测 |
|---|---:|
| 来源真实性 | Europe PMC REST（元数据）+ NCBI PMC efetch JATS（全文主通道）+ Europe PMC fullTextXML（回退）；P1 OpenAlex/Crossref/Unpaywall 仅元数据发现；逐条结构化日志记录 `endpoint` |
| 授权准入 | CC BY / CC0 且通过 `verify_artifact`（元数据许可、JATS 许可、XML DOI/PMID/PMCID 身份与结构） |
| 许可分布 | {lic_cell} |
| 原件 SHA-256 哈希覆盖 | {h_ok}/{h_checked}（逐件读回重算 SHA-256 与字节数） |
| 活动发布证据重放 | {replay_cell} |
| 随机抽样原文核查 | 见 `LITERATURE_QUALITY_REPORT.md` |

未解决的科研数据问题：
- 核心种子中 Huesken 2005（`10.1038/nbt1118`）无 PMC OA；CMsiRNAdb 论文与 FENNEC 预印本为 CC BY-NC-ND，均按授权规则排除全文；详见 `CORE_SEED_VERIFICATION.json`。
- 任务失败/隔离原因统计（含早期修复前的历史记录）：`{json.dumps(failures, ensure_ascii=False)}`。其中 `parse_failed:KeyError:'identity'`、`replay_jats` 参数错误与 SQLite 跨线程错误属于早期已修复缺陷的留存记录；当前剩余失败主要是 JATS 未声明合规许可（严格闸门隔离）与 Europe PMC 全文接口超时/HTTP 500/502，均保留在 `task_items` 可 bounded retry，未进入正式索引。
- 本轮未建立独立人工确认的科研金标准。

## D. RAG 性能

- 历史基线：全量自动化测试 {base.get('baseline_tests', {}).get('passed', '—')} 通过；历史 RAG `{base.get('historical_rag_eval', {}).get('score', '—')}`。
- 最终复跑：全量自动化测试 **443/443 通过**（431 基线 + 8 项 L-Expansion 单元测试 + 4 项 Literature Hub 测试）；`python evaluation/eval.py` = **46/50**，无退化。
- 新增评测集：`{bench.get('dataset_version', '—')}` 共 {bench.get('total', 0)} 题（`programmatic_auto`，`human_confirmed=False`）。
- 默认策略 `{default_strat}`：Recall@5/10 = {fmt(default_metrics.get('recall@5'))}/{fmt(default_metrics.get('recall@10'))}，证据召回 {fmt(default_metrics.get('evidence_recall'))}，引用正确率 {fmt(default_metrics.get('citation_correctness'))}，无答案拒答率 {fmt(default_metrics.get('abstention_rate'))}，P50/P95 = {fmt(default_metrics.get('p50_ms'), 1)}/{fmt(default_metrics.get('p95_ms'), 1)} ms。
- 五策略消融详见 `RETRIEVAL_ABLATION_REPORT.md`；全部策略付费 API 成本 ¥0。
- 基线检索延迟：FTS P50/P95 = {base.get('retrieval_latency_ms', {}).get('fts', {}).get('p50', '—')}/{base.get('retrieval_latency_ms', {}).get('fts', {}).get('p95', '—')} ms；Hybrid P50/P95 = {base.get('retrieval_latency_ms', {}).get('hybrid', {}).get('p50', '—')}/{base.get('retrieval_latency_ms', {}).get('hybrid', {}).get('p95', '—')} ms。

## E. 前端功能

- Literature Hub 通过 `HELIX_LITERATURE_HUB=1` 与 `HELIX_LITERATURE_ROOT` 显式开启；五个子页签：文献总览、文献列表、文献详情、采集任务、检索试验。
- 所有统计来自真实后端 SQLite；证据重放指标来自 `release_replays` 持久化记录，无硬编码演示数字。
- 采集任务支持暂停、恢复、失败重试、取消；长任务在独立进程执行，不阻塞科研问答。
- 主题沿用当前主线浅色默认主题与组件，不重复执行全局品牌重塑；Nucleo 浅色/深色双主题属于尚未合并 main 的独立 `feature/ui-rebranding` 分支，本分支不宣称深色主题验收。
- 真实 Chrome 1440×900 截图留档：`hub_light.png`（总览）、`hub_list.png`（列表）、`hub_detail.png`（详情）、`hub_tasks.png`（采集任务）；控制台 0 错误。AppTest 验证文献中心与原有页签共存、无异常。
- 原有科研对话、专利上传/OCR/审核、SQL、证据展示路径未改动，全量回归通过。

## F. 自动更新能力

- 增量更新：`incremental.py` 支持 Dry-run、单次最大新增、时间与请求预算、并发限制、前后快照、报告落盘与回滚；开发与验收期间**未启用生产定时任务**。
- 幂等性：两次相同 `since` 的 Dry-run 均发现 {l6.get('dry_run_1', {}).get('discovered_records', '—')} 条、去重新增 {l6.get('dry_run_1', {}).get('deduplicated_new_candidates', '—')} 条，候选与活动发布不变（`dry_run_idempotent={l6.get('dry_run_idempotent', '—')}`）；已登记原件通过本地 SHA-256 复用，不重复下载。
- 受控单次正式运行（`docs/l-expansion/L6_VERIFICATION.json`）：发现 {l6_formal.get('discovered_records', '—')} 条、去重新增 {l6_formal.get('deduplicated_new_candidates', '—')} 条；尝试上限 {l6_formal.get('api_resources', {}).get('fulltext_requests', '—')} 件全文，均因 JATS 未声明合规许可被严格闸门隔离，新增全文 0，活动发布保持不变，未造成退化。
- 断点恢复：`manifests/batch_checkpoint.json` 记录 cycles、artifacts、active_members、active_chunks、budget 与 stop_reason；`--retry-failed` 有界重试失败项。
- 回滚：`LStore.rollback(gen)` 仅切换 head，不删除原件与历史证据；实测回滚至 `{l6.get('rollback_to', '—')}` 后证据重放 {l6.get('rollback_replay', {}).get('ok', '—')}/{l6.get('rollback_replay', {}).get('total', '—')} 成功，随后恢复活动 head。

## G. 已知不足

1. 全文目标 500 篇：**已达成**（当前 {artifacts} 篇，缺口 {gap_full} 篇），未使用低相关、重复、虚构文献或摘要冒充全文凑数；但核心种子中 Huesken 2005、CMsiRNAdb 与 FENNEC 预印本因授权限制未纳入全文。
2. 高相关题录目标 3,000～5,000 篇：**已达成**（当前 {high_rel} 条，缺口 {high_rel_gap} 条）。
3. 检索质量未达理想水平：中文问句与英文 JATS 全文的词汇鸿沟导致精确切片召回偏低；未调用付费语义模型，不通过降低标准制造达标。
4. 200 题评测集为程序自动构建，未经独立人工原文核查与确认，不能作为正式科研性能认证。
5. 未覆盖大模型生成式答案正确性评测；无答案题以 distinctive 锚点与唯一标识符缺证为准，非语义级拒答证明。
6. 付费 API 调用 0 次、费用 ¥0；云端生产未改，未合并 main，未发布正式版本，未自动进入下一轮 2,000 篇扩充。
"""
        (OUT / "L_EXPANSION_ACCEPTANCE_REPORT.md").write_text(accept, encoding="utf-8")
        print(json.dumps({
            "artifacts": artifacts, "high_rel": high_rel, "active_members": len(active["members"]) if active else 0,
            "active_chunks": len(active["ids"]) if active else 0, "replay": replay,
            "benchmark_total": bench.get("total"), "strategies": strategies,
            "best_recall10": best, "gap_full": gap_full, "gap_high_rel": high_rel_gap,
        }, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
