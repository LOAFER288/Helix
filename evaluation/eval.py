"""50 题离线回归。仓库根目录运行 python evaluation/eval.py --out evaluation/results.csv。

按标准路由单独考查各组件，另算整题通过率。列表比较指定列的全部值，忽略顺序、保留重复。
文献以 BM25 前 5 个片段包含任一标准文档为命中。混合题还需同时查表正确。
使用随仓库提供的数据快照，三期试验含联合分期。没有调用模型，不评价生成答案和引用质量。
"""

import argparse
import csv
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ingest import ingest_documents
from rag.qa import retrieve
from rag.router import classify_route
from rag.sql_agent import answer_sql_question, match_template
from scripts.load_data import load_all


def questions():
    path = Path(__file__).with_name("qa_set.jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line.strip()]


def score(item, db_path):
    query = item["query"]
    route = classify_route(query, allow_llm=False)["route"]
    row = dict(id=item["id"], query=query, expected_route=item["route"], actual_route=route,
               route_ok=route == item["route"], column="", expected_values="", actual_values="",
               sql_ok=None, error="", expected_docs="", bm25_top5="", hit=None)
    if item["route"] in ("sql", "hybrid"):
        column = item["column"]
        row.update(column=column, expected_values=json.dumps(item["expected"], ensure_ascii=False), sql_ok=False)
        if match_template(query) is None:
            row["error"] = "无离线模板"
        else:
            result = answer_sql_question(query, db_path=db_path, log=False, llm=object())
            values = [record.get(column) for record in result["rows"]]
            row["actual_values"] = json.dumps(values, ensure_ascii=False)
            row["error"] = result["error"]
            row["sql_ok"] = (result["ok"] and not result["truncated"] and column in result["columns"]
                             and Counter(values) == Counter(item["expected"]))
    if item["route"] in ("rag", "hybrid"):
        hits, _ = retrieve(db_path, query, top_k=5, use_vector=False)
        ids = [hit["doc_id"] for hit in hits]
        refs = item["expected_doc_ids"]
        row.update(expected_docs=" ".join(refs), bm25_top5=" ".join(ids), hit=bool(set(ids).intersection(refs)))
    row["passed"] = row["route_ok"] and row["sql_ok"] is not False and row["hit"] is not False
    return row


def metrics(rows):
    for label, key, group in (
        ("规则路由", "route_ok", None),
        ("文献题 BM25 Hit@5", "hit", "rag"),
        ("查表题 SQL 结果", "sql_ok", "sql"),
        ("混合题 SQL 结果", "sql_ok", "hybrid"),
        ("混合题 BM25 Hit@5", "hit", "hybrid"),
        ("混合题全部环节", "passed", "hybrid"),
        ("整题通过", "passed", None),
    ):
        values = [row[key] for row in rows if group is None or row["expected_route"] == group]
        yield label, sum(values), len(values)


def run():
    with tempfile.TemporaryDirectory() as temp:
        path = str(Path(temp) / "evaluation.db")
        data = ROOT / "data"
        loaded = load_all(data, path)
        if any(loaded[k] for k in ("trials_skipped", "pipeline_skipped", "documents_skipped")):
            raise ValueError("数据装载不完整，已停止评测。")
        ingest_documents(db_path=path, data_dir=str(data), rebuild=True)
        return [score(item, path) for item in questions()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="逐题 CSV 输出位置，默认只打印汇总")
    args = parser.parse_args()
    rows = run()
    for name, n, total in metrics(rows):
        print(f"{name}  {n}/{total}")
    if args.out:
        with args.out.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
