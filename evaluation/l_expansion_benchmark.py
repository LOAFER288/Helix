"""L7 200-question programmatic benchmark, retrieval ablation and honest reporting.

All questions and reference answers derive from real indexed originals or real SQL
catalog counts. Every item is tagged programmatic_auto and human_confirmed=False;
it is never presented as an independent human scientific gold standard.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import statistics

REPO = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(REPO))

from literature.lexpansion.retrieval import Retriever, ablation, mrr, ndcg_at_k, recall_at_k  # noqa: E402
from literature.lexpansion.store import LStore  # noqa: E402
from literature.passages import terms  # noqa: E402

DATASET_VERSION = "lex-bench-v1"
TYPE_QUOTAS = {
    "single_paper_fact": 35,
    "method_params": 30,
    "cross_paper_compare": 30,
    "dataset_provenance": 25,
    "chemical_modification": 20,
    "sql_literature_hybrid": 20,
    "evidence_conflict_qualifier": 15,
    "unanswerable": 25,
}
MOD_RE = re.compile(r"2'-O-methyl|2'-O-Me|phosphorothioate|locked nucleic acid|\bLNA\b|GalNAc|"
                    r"chemical modif|terminal modif|ribose modif|base modif", re.I)
DATASET_RE = re.compile(r"\bdataset\b|\bbenchmark\b|training set|test set|CMsiRNAdb|Huesken|"
                        r"siRBench|siRNAOD|public data", re.I)
METHOD_RE = re.compile(r"\b(?:nM|µM|μM|mg/kg|hours?|h\b|days?|48\s*h|72\s*h|37\s*°C|"
                       r"qPCR|luciferase|western blot|flow cytometry|transfection)\b", re.I)
QUALIFIER_RE = re.compile(r"\bhowever\b|\bonly\b|\bnot significant\b|\blimited\b|\bin vitro\b|"
                          r"\bsuggest\b|\bmay\b|\bwhereas\b|\balthough\b", re.I)
# Each probe carries distinctive anchor terms that must be absent from the active corpus;
# otherwise the probe is not truthful as "unanswerable" and is skipped.
UNANSWERABLE_PROBES = [
    ("CRISPR-Cas13d 与 siRNA 联合用于骨髓移植的 III 期临床给药剂量是多少？", ("cas13d", "骨髓移植")),
    ("siRNA 与 PD-1 抗体联用治疗胰腺癌的 III 期临床试验总生存期是多少个月？", ("胰腺癌", "总生存期")),
    ("2024 年 FDA 批准的 siRNA 药物 Patisiran 的 III 期对照组样本量是多少？", ("对照组样本量",)),
    ("siRNA 脱靶率在斑马鱼胚胎中与小鼠肝细胞中的绝对差值是多少？", ("斑马鱼",)),
    ("GalNAc-siRNA 在灵长类动物中的血脑屏障透过率是多少百分比？", ("血脑屏障",)),
    ("siRNA 脂质纳米颗粒的粒径与补体激活之间的精确回归系数是多少？", ("补体激活",)),
    ("Huesken 数据集中第 2431 条 siRNA 的双链熔解温度是多少摄氏度？", ("双链熔解温度",)),
    ("Argonaute2 蛋白在 37°C 下的 ATP 水解速率常数是多少？", ("atp 水解",)),
    ("某未发表 siRNA 候选物在 II 期试验中的客观缓解率是多少？", ("未发表", "客观缓解率")),
    ("siRNA 化学修饰在植物病毒中的应用剂量是多少？", ("植物病毒",)),
]


def _chunks(store):
    m = store.active()
    if not m:
        return None, []
    rows = store.db.execute("SELECT cid, artifact_id, work_id, layer, payload FROM chunks WHERE gen=?",
                            (m["gen"],)).fetchall()
    out = []
    for r in rows:
        p = json.loads(r["payload"])
        out.append(p)
    return m, out


def _cite(hit):
    return {"chunk_id": hit["chunk_id"], "work_id": hit["work_id"],
            "artifact_id": hit["artifact_id"], "title": hit["title"],
            "section": hit.get("section") or [],
            "ranges": [{"anchor_id": r["anchor_id"], "location": r["location"]}
                       for r in hit.get("ranges", [])],
            "text_excerpt": hit["text"][:240]}


def build_dataset(store, *, seed=20261226):
    m, chunks = _chunks(store)
    states = store.candidate_counts()
    body = [c for c in chunks if c["layer"] == "L2" and c["kind"] == "paragraph" and len(c["text"]) >= 80]
    if not body:
        raise RuntimeError("No real body chunks available to build a truthful benchmark")
    by_work = defaultdict(list)
    for c in body:
        by_work[c["work_id"]].append(c)
    works = sorted(by_work)
    # Split by deterministic work hash so tuning and holdout never share a paper.
    split = {w: ("tuning" if int(hashlib.sha256(w.encode()).hexdigest()[:8], 16) % 2 == 0 else "holdout")
             for w in works}
    questions = []
    seen = set()

    def add(qtype, question, answer, relevant, expected_works, difficulty="medium", answerable=True,
            evidence_type="literature", scoring="evidence_and_excerpt_f1"):
        key = (qtype, question.strip().lower())
        if key in seen:
            return False
        seen.add(key)
        works_involved = sorted(expected_works)
        questions.append({
            "id": f"LEX-{len(questions) + 1:03d}", "type": qtype, "question": question,
            "reference_answer": answer, "acceptable_range": answer[:400],
            "relevant_chunks": sorted(relevant), "expected_works": works_involved,
            "evidence_locations": [_cite(next(c for c in body if c["chunk_id"] == cid)) for cid in sorted(relevant)[:3]],
            "answerable": answerable, "expected": "answer" if answerable else "abstain",
            "difficulty": difficulty, "evidence_type": evidence_type, "scoring_rule": scoring,
            "construction": "programmatic_auto", "human_confirmed": False,
            "dataset_version": DATASET_VERSION,
            "split": split.get(works_involved[0], "holdout") if works_involved else "holdout",
        })
        return True

    def pool(pattern, exclude_re=()):
        return [c for c in body if pattern.search(c["text"])
                and not any(ex.search(c["text"]) for ex in exclude_re)]

    def pick_three(groups, quota, templates, qtype, difficulty="medium"):
        taken = 0
        used = {q["relevant_chunks"][0] for q in questions if q["type"] == qtype and q["answerable"]}
        for group in groups:
            for c in group:
                if taken >= quota:
                    return taken
                if c["chunk_id"] in used:
                    continue
                section = " / ".join(c["section"]) or "正文"
                keyterm = next((w for w in re.findall(r"[A-Za-z]{6,}", c["text"][:160])
                                if w.lower() not in {"however", "although", "expression", "silencing"}), "")
                template = templates[taken % len(templates)]
                question = template(c["title"], section, keyterm)
                answer = " ".join(c["text"].split())[:320]
                if not add(qtype, question, answer, {c["chunk_id"]}, {c["work_id"]}, difficulty):
                    used.add(c["chunk_id"])
                    continue
                used.add(c["chunk_id"])
                taken += 1
        return taken

    # 1. Single-paper fact queries (35)
    numeric = sorted([c for c in body if re.search(r"\d+(?:\.\d+)?\s*(?:%|nM|µM|μM|h|days?|mg/kg)", c["text"])],
                     key=lambda c: c["chunk_id"])
    pick_three([numeric], TYPE_QUOTAS["single_paper_fact"],
               [lambda t, s, k: f"根据论文《{t}》，在「{s}」部分报告了哪些具体数值或实验结果？",
                lambda t, s, k: f"《{t}》「{s}」段中与 {k or '实验'} 相关的定量结果是什么？",
                lambda t, s, k: f"论文《{t}》在「{s}」给出的实验数值是多少，适用条件是什么？",
                lambda t, s, k: f"请指出《{t}》「{s}」部分记载的量化观察及其限定条件。"],
               "single_paper_fact", "easy")

    # 2. Methods & experimental parameters (30)
    methods = sorted([c for c in body if METHOD_RE.search(c["text"]) and
                      any("method" in s.lower() or "material" in s.lower() for s in c["section"])],
                     key=lambda c: c["chunk_id"])
    if len(methods) < TYPE_QUOTAS["method_params"]:
        methods = sorted([c for c in body if METHOD_RE.search(c["text"])], key=lambda c: c["chunk_id"])
    pick_three([methods], TYPE_QUOTAS["method_params"],
               [lambda t, s, k: f"《{t}》在「{s}」中描述了哪些实验方法、试剂或参数条件？",
                lambda t, s, k: f"《{t}》「{s}」部分关于 {k or '实验'} 的操作条件与检测手段是什么？",
                lambda t, s, k: f"要复现《{t}》「{s}」中的实验，需要哪些具体参数与材料？",
                lambda t, s, k: f"《{t}》在「{s}」中采用了什么实验设计与剂量/时间设置？",
                lambda t, s, k: f"关于 {k or '实验'}，《{t}》「{s}」记录的检测流程与试剂条件是什么？"],
               "method_params", "medium")

    # 3. Cross-paper comparison (30): two distinct real works
    by_work_keys = [w for w in works if len(by_work[w]) >= 1]
    made = 0
    for i in range(len(by_work_keys)):
        if made >= TYPE_QUOTAS["cross_paper_compare"]:
            break
        wa = by_work_keys[i]
        wb = by_work_keys[(i + 1) % len(by_work_keys)]
        if wa == wb:
            break
        ca = sorted(by_work[wa], key=lambda c: c["chunk_id"])[0]
        cb = sorted(by_work[wb], key=lambda c: c["chunk_id"])[0]
        if ca["title"] == cb["title"]:
            continue
        ans = f"A（{ca['title']}）：{' '.join(ca['text'].split())[:180]}\n" \
              f"B（{cb['title']}）：{' '.join(cb['text'].split())[:180]}"
        add("cross_paper_compare",
            f"比较《{ca['title']}》与《{cb['title']}》的研究对象与实验条件有何不同？请分别给出两篇论文的证据。",
            ans, {ca["chunk_id"], cb["chunk_id"]}, {wa, wb}, "hard")
        made += 1

    # 4. Dataset provenance (25)
    ds = sorted([c for c in body if DATASET_RE.search(c["text"])], key=lambda c: c["chunk_id"])
    pick_three([ds], TYPE_QUOTAS["dataset_provenance"],
               [lambda t, s, k: f"《{t}》在「{s}」中提到的数据集或基准来源是什么？",
                lambda t, s, k: f"《{t}》「{s}」段中 {k or '数据'} 的训练/测试来源与划分依据是什么？",
                lambda t, s, k: f"论文《{t}》在「{s}」如何交代数据来源与评测基准？",
                lambda t, s, k: f"《{t}》「{s}」中涉及的数据集出处与规模说明是什么？"],
               "dataset_provenance", "medium")

    # 5. Chemical modification & SAR (20)
    mod = sorted([c for c in body if MOD_RE.search(c["text"])], key=lambda c: c["chunk_id"])
    pick_three([mod], TYPE_QUOTAS["chemical_modification"],
               [lambda t, s, k: f"《{t}》在「{s}」中如何描述 siRNA 化学修饰或构效关系？",
                lambda t, s, k: f"《{t}》「{s}」段中与 {k or '修饰'} 相关的修饰位点与活性影响是什么？",
                lambda t, s, k: f"《{t}》在「{s}」比较了哪些化学修饰及其稳定性/效力差异？",
                lambda t, s, k: f"请说明《{t}》「{s}」中化学修饰的设计依据与实验结论。"],
               "chemical_modification", "medium")

    # 6. SQL + literature hybrid (20): real catalog counts + literature evidence
    licenses = Counter(r["license_type"] for r in store.db.execute(
        "SELECT DISTINCT license_type FROM artifacts JOIN licenses USING(license_id)"))
    year_rows = Counter(str(r["year"]) for r in store.db.execute(
        "SELECT DISTINCT w.year FROM works w JOIN versions v USING(work_id) "
        "JOIN artifacts a USING(version_id)"))
    direction_rows = Counter()
    for r in store.db.execute("SELECT DISTINCT direction_tags FROM candidates WHERE state='indexed'"):
        for d in json.loads(r["direction_tags"] or "[]"):
            direction_rows[d] += 1
    sql_facts = [
        ("当前 L-Expansion 文献库中已登记的真实全文原件共有多少篇？",
         str(store.db.execute("SELECT count(*) FROM artifacts").fetchone()[0])),
        ("当前已发布活动索引包含多少篇全文与多少个证据切片？",
         f"{len(m['members'])} 篇全文，{len(m['ids'])} 个切片"),
        ("当前已登记全文的许可类型分布如何？",
         "; ".join(f"{k}: {v}" for k, v in sorted(licenses.items())) or "无"),
        ("当前已登记全文的发表年份分布如何？",
         "; ".join(f"{k}: {v}" for k, v in sorted(year_rows.items())) or "无"),
    ]
    for yr, cnt in sorted(year_rows.items()):
        sql_facts.append((f"L-Expansion 中 {yr} 年发表并登记全文的论文有多少篇？", str(cnt)))
    for lic, cnt in sorted(licenses.items()):
        sql_facts.append((f"当前以 {lic} 许可登记的真实全文原件有多少篇？", str(cnt)))
    for d, cnt in sorted(direction_rows.items()):
        sql_facts.append((f"当前已索引全文中标注为研究方向 {d} 的论文有多少篇？", str(cnt)))
    for st, cnt in sorted(states.items()):
        sql_facts.append((f"候选池中状态为 {st} 的记录有多少条？", str(cnt)))
    for i in range(TYPE_QUOTAS["sql_literature_hybrid"]):
        q, ans = sql_facts[i % len(sql_facts)]
        c = body[(i * 7) % len(body)]
        add("sql_literature_hybrid", f"{q} 并给出一篇 siRNA 原文的章节证据作为对照。",
            f"{ans}\n原文证据《{c['title']}》「{' / '.join(c['section'][-2:])}」："
            + " ".join(c["text"].split())[:160],
            {c["chunk_id"]}, set(), "medium", answerable=True,
            evidence_type="sql_plus_literature", scoring="sql_exact_plus_evidence")

    # 7. Evidence conflict & qualifier (15)
    qual = sorted([c for c in body if QUALIFIER_RE.search(c["text"])], key=lambda c: c["chunk_id"])
    pick_three([qual], TYPE_QUOTAS["evidence_conflict_qualifier"],
               [lambda t, s, k: f"《{t}》在「{s}」中对结论施加了哪些限定条件或不确定性说明？",
                lambda t, s, k: f"《{t}》「{s}」段中关于 {k or '结论'} 的适用范围或反面观察是什么？",
                lambda t, s, k: f"《{t}》在「{s}」是否指出结果不显著、仅在特定条件下成立或存在局限？",
                lambda t, s, k: f"请列出《{t}》「{s}」中带有限定语的实验结论及其条件。"],
               "evidence_conflict_qualifier", "hard")

    # 8. Unanswerable / insufficient evidence (25): distinctive anchors or unique identifiers
    #    verified absent from BOTH the full-text FTS index and the IDF-weighted evidence gate.
    table = "fts_" + m["gen"]
    from literature.lexpansion.retrieval import evidence_gate, idf_stats
    weights, _, df = idf_stats(store)

    def fts_hits(term):
        return store.db.execute(f"SELECT count(*) FROM {table} WHERE {table} MATCH ?",
                                (f'body : "{term.lower()}"',)).fetchone()[0]

    def verified_absent(qtext, tokens):
        if any(fts_hits(tok) for tok in tokens):
            return False
        gate_ok, _ = evidence_gate(qtext, store.search(qtext, k=5)["hits"],
                                   weights=weights, df=df)
        return not gate_ok

    for qtext, anchors in UNANSWERABLE_PROBES:
        if sum(1 for q in questions if q["type"] == "unanswerable") >= TYPE_QUOTAS["unanswerable"]:
            break
        if verified_absent(qtext, anchors):
            add("unanswerable", qtext, "证据不足，应拒答。", set(), set(), "hard",
                answerable=False, evidence_type="none", scoring="abstention_rate")

    rare_templates = [
        ("QXZ{n}", "候选化合物 QXZ{n} 在 2026 年 II 期临床试验第 {n} 队列的给药剂量是多少？"),
        ("NCTQ{n}", "注册号 NCTQ{n} 的 siRNA 研究在第 {n} 周报告的无进展生存期是多少？"),
        ("CHOLZ{n}", "胆固醇偶联 siRNA 衍生物 CHOLZ{n} 在原代肝细胞中的 IC50 是多少 nM？"),
        ("PMIDZ{n}", "PMIDZ{n} 论文中 siRNA 脱靶基因验证的绝对假阳性数是多少？"),
        ("SYNZ{n}", "siRNA 序列 SYNZ{n} 在恒河猴第 {n} 组实验中第 7 天的血药浓度是多少？"),
    ]
    for i in range(TYPE_QUOTAS["unanswerable"] * 4):
        if sum(1 for q in questions if q["type"] == "unanswerable") >= TYPE_QUOTAS["unanswerable"]:
            break
        token, template = rare_templates[i % len(rare_templates)]
        token = token.format(n=1000 + i)
        if df.get(token.lower(), 0):
            continue
        qtext = template.format(n=1000 + i)
        if verified_absent(qtext, (token,)):
            add("unanswerable", qtext, "证据不足，应拒答。", set(), set(), "hard",
                answerable=False, evidence_type="none", scoring="abstention_rate")
    return {"dataset_version": DATASET_VERSION, "created_utc": datetime.now(timezone.utc).isoformat(),
            "snapshot_gen": m["gen"], "snapshot_members": len(m["members"]),
            "snapshot_chunks": len(m["ids"]), "counts_by_type": dict(Counter(q["type"] for q in questions)),
            "total": len(questions), "questions": questions,
            "construction": "programmatic_auto", "human_confirmed": False}


def evaluate(store, dataset, strategies=("bm25_only", "dense_only", "hybrid",
                                         "hybrid_reranker", "hybrid_hierarchical"), k=10):
    r = Retriever(store)
    out = {}
    answerable = [q for q in dataset["questions"] if q["answerable"]]
    unanswerable = [q for q in dataset["questions"] if not q["answerable"]]
    for strat in strategies:
        lat, rec5, rec10, mrrs, ndcgs, work_hit, ev_rec, cite_ok = [], [], [], [], [], [], [], []
        extracted_f1 = []
        for q in answerable:
            res = r.run(q["question"], strategy=strat, k=k)
            ids = [h["chunk_id"] for h in res["hits"]]
            rel = set(q["relevant_chunks"])
            exp_w = set(q["expected_works"])
            lat.append(res["latency_ms"])
            if rel:
                rec5.append(recall_at_k(ids, rel, 5))
                rec10.append(recall_at_k(ids, rel, 10))
                mrrs.append(mrr(ids, rel))
                ndcgs.append(ndcg_at_k(ids, rel, 10))
                # Anchor-level evidence recall: required original anchors present in retrieved chunks
                required_anchors = {a for e in q["evidence_locations"] for a in
                                    (r["anchor_id"] for r in e["ranges"])}
                got_anchors = {r["anchor_id"] for h in res["hits"] for r in h.get("ranges", [])}
                ev_rec.append(sum(1 for a in required_anchors if a in got_anchors)
                              / max(len(required_anchors), 1))
                cite_ok.append(sum(1 for h in res["hits"] if not exp_w or h["work_id"] in exp_w)
                               / max(len(ids), 1))
            if exp_w:
                work_hit.append(1.0 if any(h["work_id"] in exp_w for h in res["hits"][:5]) else 0.0)
            # Offline extractive answer baseline: token overlap with frozen reference excerpt
            ref = set(terms(q["reference_answer"]))
            got = set(terms(res["hits"][0]["text"][:320])) if res["hits"] else set()
            extracted_f1.append(2 * len(ref & got) / (len(ref) + len(got)) if ref and got else 0.0)
        from literature.lexpansion.retrieval import evidence_gate
        abstain = 0
        for q in unanswerable:
            res = r.run(q["question"], strategy=strat, k=k)
            supported, _ = evidence_gate(q["question"], res["hits"],
                                         weights=r.weights(), df=r.df(), threshold=0.35)
            if not supported:
                abstain += 1
        out[strat] = {
            "answerable_questions": len(answerable),
            "unanswerable_questions": len(unanswerable),
            "recall@5": round(statistics.mean(rec5), 4) if rec5 else None,
            "recall@10": round(statistics.mean(rec10), 4) if rec10 else None,
            "mrr": round(statistics.mean(mrrs), 4) if mrrs else None,
            "ndcg@10": round(statistics.mean(ndcgs), 4) if ndcgs else None,
            "evidence_recall": round(statistics.mean(ev_rec), 4) if ev_rec else None,
            "citation_correctness": round(statistics.mean(cite_ok), 4) if cite_ok else None,
            "work_hit@5": round(statistics.mean(work_hit), 4) if work_hit else None,
            "extractive_token_f1": round(statistics.mean(extracted_f1), 4) if extracted_f1 else None,
            "abstention_rate": round(abstain / len(unanswerable), 4) if unanswerable else None,
            "p50_ms": round(statistics.median(lat), 3) if lat else None,
            "p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 3) if lat else None,
            "api_cost_cny": 0,
        }
    return out


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    store = LStore(root)
    try:
        dataset = build_dataset(store)
        out_dir = REPO / "docs" / "l-expansion"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "RAG_BENCHMARK_DATASET_SUMMARY.json").write_text(
            json.dumps({k: v for k, v in dataset.items() if k != "questions"}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        private = store.root / "eval"
        private.mkdir(exist_ok=True)
        (private / f"{DATASET_VERSION}.json").write_text(
            json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
        metrics = evaluate(store, dataset)
        (out_dir / "RETRIEVAL_ABLATION_METRICS.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"counts": dataset["counts_by_type"], "total": dataset["total"],
                          "metrics": metrics}, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
