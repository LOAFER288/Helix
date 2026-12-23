"""Curated bibliographic records. No paper text, model weights or executable code."""
from pathlib import Path
import json

CATEGORIES = {"A": "小核酸应用", "B": "基础模型", "C": "跨领域方法", "D": "数据与可靠性"}
LEVELS = {"E1": "有小核酸领域实证", "E2": "仅有其他任务实证", "E3": "迁移假设", "E4": "适用性未知"}
FIELDS = {"model": "模型", "task": "任务", "algorithm": "算法", "dataset": "数据集", "transfer": "迁移方向"}
DETAILS = {"io": "输入与输出", "metric": "指标", "result": "来源报告", "limit": "局限与边界"}
CATALOG = Path(__file__).with_name("cards.json")


def cards(path=CATALOG):
    records = json.loads(Path(path).read_text("utf-8"))
    if Path(path) == CATALOG:
        records.extend(json.loads(CATALOG.with_name("cards_methods.json").read_text("utf-8")))
    ids = set()
    for item in records:
        key = (item["paper"], item["version"], item["revision"])
        if key in ids or item["category"] not in CATEGORIES or item["level"] not in LEVELS:
            raise ValueError("Invalid or duplicate card revision")
        if not all(item.get(f) for f in (*FIELDS, *DETAILS, "title", "code_license", "license",
                                        "locator", "paper", "version", "revision")):
            raise ValueError("Missing source or card field")
        if not item["paper"].startswith("https://") or (item["code"] and not item["code"].startswith("https://")):
            raise ValueError("Missing secure source link")
        ids.add(key)
    return records


def find_cards(query="", category=None, field=None, level=None):
    keys = [field] if field in FIELDS else [*FIELDS, "title", "metric", "result"]
    words = query.lower().split()
    results = []
    for card in cards():
        if (category and card["category"] != category) or (level and card["level"] != level):
            continue
        if all(word in " ".join(card[k] for k in keys).lower() for word in words):
            results.append(card)
    return results
