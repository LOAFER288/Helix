"""Local JATS passages. All quotable text is a projection of recorded ranges."""
import re

from literature.evidence import checksum, identity_hash
from literature.europe_pmc import ImportProblem

CONFIG = {"split": "jats-paragraph-v1", "tokenizer": "porter unicode61",
          "table": "cell-context-v1", "projection": "title-section-range-v1"}

# Keep query expansion small and inspectable. Unknown Chinese terms stay literal.
TERMS = {
    "统计分析": "statistical analysis", "统计方法": "statistical analysis",
    "统计学": "statistical", "纳米凝胶": "nanogel", "阿霉素": "doxorubicin",
    "内异症": "endometriosis", "子宫内膜异位": "endometriosis", "多肽": "peptide",
    "生物正交": "bioorthogonal", "失活": "deactivating", "化学": "chemistry",
    "结论": "conclusions", "凋亡": "apoptosis", "数据集": "dataset",
    "模型": "model", "显著性": "significance", "表格": "table",
}
STOP = set("the and or in of is a an for how what which to were was are this with does".split())


def terms(query):
    words = [w.lower() for w in re.findall(r"[a-zA-Z0-9α-ωΑ-Ω]+", query) if w.lower() not in STOP]
    words += [v for k, v in TERMS.items() if k in query]
    if not words:
        words = re.findall(r"[\u4e00-\u9fff]+", query)
    return list(dict.fromkeys(words))[:15]


def passage_id(item):
    return identity_hash([CONFIG, {k: v for k, v in item.items() if k != "chunk_id"}])


def passages(product, title):
    anchors = product["anchors"]
    sections = {s["path"]: s["title"] for s in product["sections"]}
    seen = set()

    def make(primary, kind, layer, related=(), gaps=(), grid=None):
        first = anchors[primary]
        gaps = list(gaps)
        path = [sections[p] for p in first["section_path"]]
        parts, ranges = [], []
        for role, aid in [("primary", primary), *related]:
            if not aid or any(r["anchor_id"] == aid for r in ranges):
                continue
            a = anchors[aid]
            if a["status"] == "missing_text" and role != "primary" and not a["text"].strip():
                gaps.append(f"{role}_empty")
                continue
            if a["status"] != "located" or checksum(a["text"]) != a["text_sha256"]:
                raise ImportProblem("Missing or damaged evidence")
            parts.append(a["text"])
            ranges.append({"anchor_id": aid, "role": role, "range": a["range"],
                           "sha256": a["text_sha256"], "location": a["location"]})
        body = "\n".join(parts)
        item = dict(product["identity"], layer=layer, kind=kind, section=path,
                    title=title, ranges=ranges, gaps=list(gaps), grid=grid,
                    text=body, input="\n".join([title, *path, body]))
        item["chunk_id"] = passage_id(item)
        return item

    records = product["records"]
    # Prefer body over an identical abstract, and abstract paragraphs over their wrapper.
    for scope in ("body", "abstract"):
        chosen = [r for r in records if r["scope"] == scope and r["kind"] == "paragraph"]
        if scope == "abstract" and not chosen:
            chosen = [r for r in records if r["kind"] == "abstract"]
        for rec in chosen:
            a = anchors[rec["anchor_id"]]
            text = " ".join(a["text"].split())
            if not text or (scope == "abstract" and text in seen):
                continue
            seen.add(text)
            yield make(a["anchor_id"], "paragraph", "L2" if scope == "body" else "L1")

    for table in product["tables"]:
        if anchors[table["raw_anchor"]]["scope"] != "body":
            continue
        for cell in table["cells"]:
            if cell["is_header"] or not cell["text"].strip():
                continue
            related = [("table", table["label_anchor"]), ("caption", table["caption_anchor"])]
            related += [("header", k) for k in cell["headers"]]
            related += [("footnote", k) for k in cell["footnotes"]]
            related += [("notes", k) for k in table["footer_anchors"]]
            grid = {k: cell[k] for k in ("row", "column", "row_end", "column_end", "unit_candidates")}
            grid["label"] = table["label"]
            issues = list(cell["context_issues"])
            # A spanning td can supply a row label, but is not a declared th.
            candidates = [c for c in table["cells"] if not c["is_header"] and
                          c["column"] == 1 and c["row"] <= cell["row"] <= c["row_end"]
                          and c["column_end"] < cell["column"]]
            if candidates:
                related.extend(("row_candidate", c["anchor_id"]) for c in candidates)
                issues.append("row_label_unconfirmed")
            if not table["caption_anchor"]:
                issues.append("caption_missing")
            if not cell["footnotes"] and table["note_anchors"]:
                issues.append("note_applicability_unconfirmed")
            yield make(cell["anchor_id"], "table", "L2", related, issues, grid)
