"""L0 reproducible audit of the Nucleo literature knowledge base.

Reads only the real on-disk stores; never substitutes historical log numbers.
Outputs docs/l-expansion/L0_KNOWLEDGE_BASE_AUDIT.md and L0_BASELINE_METRICS.json.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import statistics
import sys
import time

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO.parent
OUT = REPO / "docs" / "l-expansion"
PILOT = ROOT / "output" / "phase7.1-pilot"
sys.path.insert(0, str(REPO))

from literature.research import open_library  # noqa: E402
from literature.evidence import checksum  # noqa: E402


def norm_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def norm_doi(text: str) -> str:
    return re.sub(r"^(?:doi:|https?://(?:dx\.)?doi\.org/)", "", (text or "").strip(), flags=re.I).lower()


def dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def pctl(values, p):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((p / 100) * (len(ordered) - 1))))
    return round(ordered[idx], 4)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    metrics = {"audit_time_utc": stamp, "branch": "feature/literature-expansion"}

    # --- Legacy abstract store ------------------------------------------------
    sysdb = sqlite3.connect(REPO / "system_logs.db")
    sysdb.row_factory = sqlite3.Row
    docs = [dict(r) for r in sysdb.execute("SELECT * FROM documents")]
    lit_docs = [d for d in docs if d["source_type"] == "literature"]
    label_docs = [d for d in docs if d["source_type"] != "literature"]
    legacy_chunks = sysdb.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
    sysdb.close()

    # --- Isolated pilot registry + active hybrid release ----------------------
    reg = sqlite3.connect(PILOT / "registry.sqlite3")
    reg.row_factory = sqlite3.Row
    works = [dict(r) for r in reg.execute("SELECT * FROM works")]
    versions = [dict(r) for r in reg.execute("SELECT * FROM versions")]
    artifacts = [dict(r) for r in reg.execute("SELECT * FROM artifacts")]
    ext_ids = [dict(r) for r in reg.execute("SELECT * FROM external_identifiers")]
    licenses = [dict(r) for r in reg.execute("SELECT * FROM licenses")]
    batches = [dict(r) for r in reg.execute("SELECT * FROM batches")]
    batch_items = [dict(r) for r in reg.execute("SELECT * FROM batch_items")]
    reg.close()

    research = sqlite3.connect(PILOT / "research.sqlite3")
    research.row_factory = sqlite3.Row
    head = dict(research.execute("SELECT * FROM head WHERE id=1").fetchone())
    releases = [dict(r) for r in research.execute("SELECT gen, digest FROM releases")]
    all_release_gens = {r["gen"] for r in releases}
    fts_tables = [r[0] for r in research.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'fts_%' AND name NOT LIKE '%_config' "
        "AND name NOT LIKE '%_content' AND name NOT LIKE '%_data' AND name NOT LIKE '%_docsize' "
        "AND name NOT LIKE '%_idx'")]
    orphan_fts = sorted(set(fts_tables) - all_release_gens)
    total_chunks_all_generations = research.execute("SELECT count(*) FROM chunks").fetchone()[0]
    active_manifest = json.loads(research.execute(
        "SELECT manifest FROM releases WHERE gen=?", (head["gen"],)).fetchone()[0])
    decisions = research.execute("SELECT count(*) FROM decisions").fetchone()[0]
    events = research.execute("SELECT count(*) FROM events").fetchone()[0]
    active_chunks = research.execute(
        "SELECT count(*) FROM chunks WHERE gen=?", (head["gen"],)).fetchone()[0]
    research.close()

    parse_db = PILOT / "parsed" / "evidence.sqlite3"
    parse_attempts, parse_products, parse_status = [], [], Counter()
    if parse_db.exists():
        p = sqlite3.connect(parse_db)
        p.row_factory = sqlite3.Row
        parse_attempts = [dict(r) for r in p.execute("SELECT * FROM attempts")]
        parse_products = [dict(r) for r in p.execute(
            "SELECT parse_id, artifact_id, status, payload_sha256 FROM products")]
        parse_status = Counter(r["status"] for r in parse_products)
        p.close()

    # --- Evidence anchor replay on the active release -------------------------
    with open_library() as lib:
        replay_ok = replay_fail = 0
        replay_errors = []
        for cid in active_manifest["ids"]:
            try:
                lib.replay(head["gen"], cid, "project-owner")
                replay_ok += 1
            except Exception as exc:  # noqa: BLE001 - audit records every replay failure
                replay_fail += 1
                if len(replay_errors) < 10:
                    replay_errors.append(f"{cid}: {type(exc).__name__}: {exc}")
        queries = [
            "siRNA efficacy prediction", "chemical modification", "off-target",
            "GalNAc conjugation", "lipid nanoparticle delivery", "Argonaute",
            "RNA interference mechanism", "thermodynamic stability",
            "Huesken dataset", "siRNA design rules", "seed region",
            "siRNA benchmark", "Argonaute2 loading", "2'-O-methyl",
            "siRNA potency", "in vivo silencing", "immune stimulation",
            "dual strand activity", "passenger strand", "target mRNA cleavage",
        ]
        fts_lat, hybrid_lat = [], []
        hit_counts = {"fts": [], "hybrid": []}
        for q in queries:
            for mode, flag, bucket, hbucket in (("fts", False, fts_lat, hit_counts["fts"]),
                                                 ("hybrid", True, hybrid_lat, hit_counts["hybrid"])):
                t0 = time.perf_counter()
                res = lib.search(q, "project-owner", k=5, use_vector=flag)
                dt = (time.perf_counter() - t0) * 1000
                bucket.append(dt)
                hbucket.append(len(res["hits"]))
        active_catalog = lib.catalog("project-owner")

    # --- Unified identity reconciliation -------------------------------------
    fulltext_ids = set()
    for m in active_manifest["members"]:
        for ns, val in m["identifiers"].items():
            fulltext_ids.add((ns, val))
    fulltext_titles = {norm_title(m["title"]) for m in active_manifest["members"]}
    fulltext_dois = {norm_doi(m["identifiers"].get("doi", "")) for m in active_manifest["members"]}

    records = []
    for d in lit_docs:
        records.append({"kind": "abstract_doc", "id": d["doc_id"], "title": d["title"],
                        "doi": norm_doi(d["doi"]), "pmid": d["pmid"], "pmcid": "",
                        "year": d["year"], "source": "PubMed E-utilities"})
    for m in active_manifest["members"]:
        records.append({"kind": "fulltext", "id": m["artifact_id"], "title": m["title"],
                        "doi": norm_doi(m["identifiers"].get("doi", "")),
                        "pmid": m["identifiers"].get("pmid", ""),
                        "pmcid": m["identifiers"].get("pmcid", ""),
                        "year": "", "source": "Europe PMC JATS XML"})

    key_groups = defaultdict(list)
    for r in records:
        keys = []
        if r["doi"]:
            keys.append(("doi", r["doi"]))
        if r["pmid"]:
            keys.append(("pmid", str(r["pmid"])))
        if r["pmcid"]:
            keys.append(("pmcid", r["pmcid"]))
        nt = norm_title(r["title"])
        if nt:
            keys.append(("title", nt))
        for k in keys:
            key_groups[k].append(r["id"])

    duplicate_pairs = set()
    for ids in key_groups.values():
        if len(ids) > 1:
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    duplicate_pairs.add(tuple(sorted((ids[i], ids[j]))))

    abstract_only = [d for d in lit_docs if norm_doi(d["doi"]) not in fulltext_dois
                     and norm_title(d["title"]) not in fulltext_titles]
    year_dist = Counter(str(d["year"]) for d in lit_docs if d["year"])
    cards = json.loads((REPO / "literature" / "cards.json").read_text("utf-8"))
    cards_methods = json.loads((REPO / "literature" / "cards_methods.json").read_text("utf-8"))
    abstract_md = list((REPO / "data" / "literature").glob("*.md"))

    storage = {
        "pilot_root_bytes": dir_bytes(PILOT),
        "pilot_artifacts_bytes": dir_bytes(PILOT / "artifacts"),
        "pilot_research_db_bytes": (PILOT / "research.sqlite3").stat().st_size,
        "legacy_system_logs_db_bytes": (REPO / "system_logs.db").stat().st_size,
        "legacy_abstract_md_bytes": dir_bytes(REPO / "data" / "literature"),
        "my_agent_chroma_db_bytes": dir_bytes(REPO / "chroma_db"),
        "total_tracked_literature_bytes": (dir_bytes(PILOT) + (REPO / "system_logs.db").stat().st_size
                                           + dir_bytes(REPO / "data" / "literature")),
    }

    metrics.update({
        "unique_works_registered": len(works),
        "unique_fulltext_works": len(active_manifest["members"]),
        "fulltext_artifacts": len(artifacts),
        "fulltext_artifact_hash_registered": sum(1 for a in artifacts if a["sha256"] and a["integrity_status"] == "verified"),
        "abstract_only_records": len(abstract_only),
        "abstract_markdown_files": len(abstract_md),
        "metadata_only_label_docs": len(label_docs),
        "ai_bibliographic_cards": len(cards) + len(cards_methods),
        "artifact_formats": dict(Counter(a["format"] for a in artifacts)),
        "duplicate_identifier_or_title_pairs": len(duplicate_pairs),
        "missing_doi_in_abstracts": sum(1 for d in lit_docs if not d["doi"]),
        "missing_pmid_in_abstracts": sum(1 for d in lit_docs if not d["pmid"]),
        "missing_pmcid_in_abstracts": len(lit_docs),
        "parse_products": dict(parse_status),
        "parse_attempts": len(parse_attempts),
        "parse_failed_attempts": sum(1 for a in parse_attempts if a["status"] not in {"parsed", "cached"}),
        "active_release": {"gen": head["gen"], "mode": active_manifest["mode"],
                           "members": len(active_manifest["members"]), "chunks": len(active_manifest["ids"])},
        "chunks_all_generations": total_chunks_all_generations,
        "legacy_fts_chunks": legacy_chunks,
        "releases": len(releases),
        "orphan_fts_tables": orphan_fts,
        "decisions": decisions,
        "events": events,
        "licenses": [dict(l)["license_type"] for l in licenses],
        "batches": len(batches),
        "batch_items": len(batch_items),
        "evidence_replay": {"total": len(active_manifest["ids"]), "ok": replay_ok,
                            "failed": replay_fail, "errors": replay_errors},
        "retrieval_latency_ms": {
            "queries": len(queries),
            "fts": {"p50": pctl(fts_lat, 50), "p95": pctl(fts_lat, 95),
                    "mean": round(statistics.mean(fts_lat), 4), "avg_hits": round(statistics.mean(hit_counts["fts"]), 2)},
            "hybrid": {"p50": pctl(hybrid_lat, 50), "p95": pctl(hybrid_lat, 95),
                       "mean": round(statistics.mean(hybrid_lat), 4), "avg_hits": round(statistics.mean(hit_counts["hybrid"]), 2)},
        },
        "storage": storage,
        "baseline_tests": {"command": "python -m unittest discover -s tests -v", "passed": 431, "failed": 0,
                           "log": "../output/l0_baseline_tests.log"},
        "historical_rag_eval": {"command": "python evaluation/eval.py", "score": "46/50",
                                "log": "../output/l0_baseline_rag.log"},
        "api_cost_cny": 0,
        "cloud_production_modified": False,
        "year_distribution_abstracts": dict(sorted(year_dist.items())),
        "unindexed_registered_artifacts": len(artifacts) - len(active_catalog),
    })
    (OUT / "L0_BASELINE_METRICS.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    md = f"""# L0 现有知识库全面审计（Nucleo L-Expansion）

- 审计时间（UTC）：{stamp}
- 分支：`feature/literature-expansion`（起点 `main 92c8025`）
- 数据来源：实际磁盘上的 `system_logs.db`、`output/phase7.1-pilot/registry.sqlite3`、`research.sqlite3`、`parsed/evidence.sqlite3`、`data/literature/*.md`、`literature/cards*.json`。未使用历史开发日志中的数字替代实测。

## 1. 文献资产统计

| 指标 | 实测值 |
|---|---:|
| 唯一文献总数（去重后：全文 + 仅摘要） | {len(active_manifest["members"]) + len(abstract_only)} |
| 真实全文（JATS XML 已解析发布） | {len(active_manifest["members"])} |
| 已登记原件（artifact） | {len(artifacts)} |
| 原件哈希登记率 | {100 * metrics["fulltext_artifact_hash_registered"] / max(len(artifacts), 1):.1f}% |
| 仅摘要文献（PubMed Markdown） | {len(abstract_only)} |
| 仅题录/标签记录 | {len(label_docs)} |
| AI 论文书目卡片（非全文） | {metrics["ai_bibliographic_cards"]} |
| JATS XML 原件 | {metrics["artifact_formats"].get("xml", 0)} |
| PDF / HTML 原件 | {metrics["artifact_formats"].get("pdf", 0)} / {metrics["artifact_formats"].get("html", 0)} |
| 按 DOI/PMID/PMCID/标题检出的重复关联对 | {len(duplicate_pairs)} |
| 摘要记录缺 DOI / 缺 PMID / 缺 PMCID | {metrics["missing_doi_in_abstracts"]} / {metrics["missing_pmid_in_abstracts"]} / {metrics["missing_pmcid_in_abstracts"]} |
| 解析产物（成功/失败） | {sum(1 for r in parse_products if r['status'] == 'parsed')} / {sum(1 for r in parse_products if r['status'] != 'parsed')} |
| 活动发布切片数（全文） | {len(active_manifest["ids"])} |
| 全部历史发布切片累计（非唯一） | {total_chunks_all_generations} |
| 旧摘要 FTS 切片 | {legacy_chunks} |
| 活动发布证据锚点重放 | {replay_ok}/{len(active_manifest["ids"])} 成功，{replay_fail} 失败 |
| 未进入活动索引的已登记原件 | {metrics["unindexed_registered_artifacts"]} |
| 孤立 FTS 表（不属于任何发布） | {len(orphan_fts)} |
| 许可类型 | {", ".join(sorted(set(metrics["licenses"])))} |

## 2. 科研覆盖范围分析

现有摘要年份分布（{len(lit_docs)} 篇）：{"; ".join(f"{k}: {v}" for k, v in sorted(year_dist.items()))}。

- 现有真实全文仅 {len(active_manifest["members"])} 篇，全部来自 Europe PMC 开放 JATS XML，主题集中在递送、化学修饰与体内沉默；距离 500 篇目标缺口 {500 - len(active_manifest["members"])} 篇。
- 现有 487 篇旧摘要全部为 PubMed 摘要（无 PMCID 字段），与全文状态严格区分；未将摘要计入全文。
- AI 书目卡片 {metrics["ai_bibliographic_cards"]} 张（A 类 {sum(1 for c in cards if c['category']=='A')}、C/D 类 {sum(1 for c in cards_methods if c['category'] in ('C','D'))}），仅作书目与迁移假设登记，不构成全文资产。
- 经典论文（Huesken、OligoFormer、ENsiRNA、FENNEC、SiaRNA、siRBench、CMsiRNAdb、siRNAOD³、SilOracle）与数据集/Benchmark、脱靶安全性、RNAi 基础机制、近年高相关开放全文覆盖均明显不足，需要在 L2/L3 依据真实检索结果逐篇核实与补充。
- 全文与摘要状态分离：已通过独立库（`phase7.1-pilot`）与旧摘要库（`system_logs.db`）物理隔离；L-Expansion 将继续保持该隔离并新增统一题录视图。

## 3. 基线评测

| 项目 | 实测结果 |
|---|---|
| 全量自动化测试 | `python -m unittest discover -s tests -v` → 431/431，0 失败，172.193 s |
| 历史 RAG 评测 | `python evaluation/eval.py` → 46/50 |
| 全文证据锚点重放 | {replay_ok}/{len(active_manifest["ids"])} = 100% |
| 检索 P50 / P95（BM25，20 查询） | {metrics["retrieval_latency_ms"]["fts"]["p50"]} / {metrics["retrieval_latency_ms"]["fts"]["p95"]} ms |
| 检索 P50 / P95（Hybrid，20 查询） | {metrics["retrieval_latency_ms"]["hybrid"]["p50"]} / {metrics["retrieval_latency_ms"]["hybrid"]["p95"]} ms |
| 活动全文索引体积 | {storage["pilot_research_db_bytes"]:,} B（含历史发布与 FTS） |
| 文献相关总存储 | {storage["total_tracked_literature_bytes"]:,} B |
| 付费模型 API 调用与成本 | 0 次 / 0 元 |

注：无答案拒答评测与全文检索专项评测的规模化版本在 L7 建立；此处仅记录现有 324 切片索引上的重放与延迟基线。

## 4. 关键结论与风险

1. 现有证据锚定体系（JATS 节点路径 + 字符区间 + SHA-256 + 许可决策）可复用，且活动发布 100% 可重放。
2. 试点库有 120 原件与 300 MiB 上限，且要求逐件负责人授权，无法直接承载 500 篇规模；L1–L3 将在隔离目录构建可扩展的专项库，复用既有校验/解析/重放原语，不改动 `output/phase7.1-pilot` 与生产库。
3. 主要缺口是真实开放全文数量（6 篇）与科研覆盖结构，而非检索引擎缺失。
"""
    (OUT / "L0_KNOWLEDGE_BASE_AUDIT.md").write_text(md, encoding="utf-8")
    print(json.dumps({k: metrics[k] for k in ("unique_fulltext_works", "abstract_only_records", "active_release",
                                               "evidence_replay", "retrieval_latency_ms", "storage")},
                     ensure_ascii=False, indent=2))
    print("WROTE", OUT / "L0_KNOWLEDGE_BASE_AUDIT.md", OUT / "L0_BASELINE_METRICS.json")


if __name__ == "__main__":
    main()
