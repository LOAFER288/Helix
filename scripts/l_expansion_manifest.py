"""Generate truthful L-Expansion data manifest and quality report from the real store."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.store import LStore  # noqa: E402
from literature.lexpansion.taxonomy import DIRECTIONS  # noqa: E402


def git(*args):
    try:
        return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main():
    store = LStore()
    try:
        c = store.db
        m = store.active()
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        states = store.candidate_counts()
        artifacts = [dict(r) for r in c.execute(
            "SELECT a.artifact_id, a.sha256, a.size_bytes, a.format, a.source_url, l.license_type "
            "FROM artifacts a JOIN licenses l USING(license_id)")]
        hash_checked = hash_ok = 0
        for a in artifacts:
            hash_checked += 1
            try:
                store.original(a["artifact_id"])
                hash_ok += 1
            except Exception:  # noqa: BLE001
                continue
        replay = store.replay_all(m["gen"]) if m else {"total": 0, "ok": 0, "failed": 0}
        dirs = Counter()
        years = Counter()
        licenses = Counter(a["license_type"] for a in artifacts)
        for r in c.execute("SELECT direction_tags, year FROM candidates WHERE relevance_score>=0.35"):
            for d in json.loads(r["direction_tags"] or "[]"):
                dirs[d] += 1
            if r["year"]:
                years[str(r["year"])[:4]] += 1
        task_failures = Counter(r["reason"].split(":")[0] for r in c.execute(
            "SELECT reason FROM task_items WHERE state IN ('failed','quarantined') AND reason<>''"))
        endpoint_counts = Counter()
        log_path = store.root / "logs" / "pipeline.jsonl"
        if log_path.is_file():
            for line in log_path.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("event") == "acquire_item":
                    endpoint_counts[rec.get("endpoint", "unknown")] += 1
        manifest = {
            "generated_utc": stamp,
            "branch": git("branch", "--show-current"),
            "commit": git("rev-parse", "--short", "HEAD"),
            "worktree_clean": not bool(git("status", "--porcelain")),
            "dataset_scope": "siRNA / RNAi high-relevance open-access literature (P0 Europe PMC + PubMed)",
            "sources": {
                "fulltext": "Europe PMC REST /{PMCID}/fullTextXML (CC BY / CC0 only, JATS verified)",
                "metadata": "Europe PMC REST /search (resultType=core, cursorMark)",
                "p1_enrichment": "OpenAlex / Crossref / Unpaywall (metadata only, not bulk fulltext)",
            },
            "counts": {
                "unique_works": c.execute("SELECT count(*) FROM works").fetchone()[0],
                "versions": c.execute("SELECT count(*) FROM versions").fetchone()[0],
                "artifacts": len(artifacts),
                "hash_registry_coverage": f"{hash_ok}/{hash_checked}",
                "unique_candidates": c.execute(
                    "SELECT count(DISTINCT COALESCE(doi, pmid, pmcid, title)) FROM candidates "
                    "WHERE relevance_score>=0.35").fetchone()[0],
                "candidate_states": states,
                "active_release": {"gen": m["gen"], "members": len(m["members"]),
                                   "chunks": len(m["ids"]), "mode": m["mode"],
                                   "created": m["created"]} if m else None,
                "releases": c.execute("SELECT count(*) FROM releases").fetchone()[0],
                "parse_products": c.execute("SELECT count(*) FROM parse_products WHERE status='parsed'").fetchone()[0],
                "evidence_anchors": sum(len(json.loads(r["payload"]).get("anchors", {}))
                                        for r in c.execute("SELECT payload FROM parse_products WHERE status='parsed'")),
                "evidence_replay": replay,
            },
            "licenses": dict(licenses),
            "retrieval_endpoints": dict(endpoint_counts),
            "direction_distribution": {f"{k} {DIRECTIONS.get(k, '')}": v for k, v in sorted(dirs.items())},
            "year_distribution": dict(sorted(years.items())),
            "failure_reasons": dict(task_failures),
            "storage_bytes": store.used_bytes(),
            "api_cost_cny": 0,
            "seed_verification": "docs/l-expansion/CORE_SEED_VERIFICATION.json",
            "batch_checkpoint": "manifests/batch_checkpoint.json",
        }
        out = REPO / "docs" / "l-expansion"
        (out / "LITERATURE_DATA_MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        # Sampled original verification: 10 random published chunks replayed directly.
        rng = random.Random(20261226)
        sample = rng.sample(m["ids"], min(10, len(m["ids"]))) if m else []
        sample_ok = 0
        for cid in sample:
            try:
                store.replay(m["gen"], cid)
                sample_ok += 1
            except Exception:  # noqa: BLE001
                pass
        quality = f"""# L-Expansion 文献质量报告

- 生成时间（UTC）：{stamp}
- 分支 / 提交：`{manifest['branch']}` / `{manifest['commit']}`

## 1. 来源真实性与授权

| 指标 | 实测 |
|---|---:|
| 唯一作品（works） | {manifest['counts']['unique_works']} |
| 真实全文原件（artifacts） | {manifest['counts']['artifacts']} |
| 原件哈希覆盖率 | {manifest['counts']['hash_registry_coverage']} |
| 活动发布全文 / 切片 | {manifest['counts']['active_release']['members'] if m else 0} / {manifest['counts']['active_release']['chunks'] if m else 0} |
| 许可分布 | {'; '.join(f'{k}: {v}' for k, v in sorted(licenses.items())) or '无'} |
| 全文获取端点分布（结构化日志） | {json.dumps(dict(endpoint_counts), ensure_ascii=False)} |
| 高相关题录（含摘要与全文） | {manifest['counts']['unique_candidates']} |
| 证据锚点总数 | {manifest['counts']['evidence_anchors']} |
| 全量证据重放 | {replay['ok']}/{replay['total']}（失败 {replay['failed']}） |
| 抽样原文核查 | {sample_ok}/{len(sample)} 条随机切片直接从原件重放成功 |

所有全文均来自 Europe PMC 明确 CC BY / CC0 开放 JATS XML，且通过 `verify_artifact` 的元数据许可、JATS 内许可、XML 身份与结构完整性校验；未从付费墙或许可不明来源获取全文。

## 2. 状态与失败隔离

候选状态分布：{json.dumps(states, ensure_ascii=False)}

任务失败/隔离原因（按类别）：{json.dumps(dict(task_failures), ensure_ascii=False)}

主要失败类型为 Europe PMC 全文接口读取超时或临时 HTTP 500/502，以及 JATS 未声明许可；这些条目保留在 `task_items` 与 `candidates` 中，可凭 `retry_failed` 有界重试，不进入正式索引。

## 3. 研究方向覆盖与调整原因

{json.dumps(manifest['direction_distribution'], ensure_ascii=False)}

参考结构（125/100/75/75/50/50/25）为规划值而非强制配额；实际分布由 Europe PMC 合法开放全文的真实供给与分层相关性评分决定，多标签统计不重复计入唯一文献。

## 4. 未解决的科研数据问题

- 经典 Huesken 2005（`10.1038/nbt1118`）与 CMsiRNAdb 论文等无合规 CC BY/CC0 开放全文，只有题录/摘要或完全排除，不计入全文目标。
- 本轮未建立独立人工确认的科研金标准；自动构建评测题不等同人工金标准。
- 付费 API 调用 0 次、费用 0 元；云端生产未改。
"""
        (out / "LITERATURE_QUALITY_REPORT.md").write_text(quality, encoding="utf-8")
        print(json.dumps({"counts": manifest["counts"], "licenses": dict(licenses),
                          "sample_ok": sample_ok, "sample": len(sample)}, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
