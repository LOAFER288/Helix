"""JATS structure, text and table extraction without semantic rewriting."""

from collections import Counter
import re

from literature.evidence import Evidence, article_xml, indexed_nodes, local, path_label, projection, xml_id
from literature.europe_pmc import ImportProblem


XLINK = "{http://www.w3.org/1999/xlink}href"
KINDS = {"article-title": "article_title", "abstract": "abstract", "p": "paragraph",
         "caption": "caption", "fn": "footnote", "ref": "reference",
         "supplementary-material": "supplement"}
SCOPES = {"abstract": "abstract", "body": "body", "back": "back", "ref-list": "reference",
          "supplementary-material": "supplement"}
UNIT = re.compile(r"(?<!\w)(?:[µμmunp]g/[mµμ]?L|(?:mg|µg|μg|ng|g|mm|µm|μm|nm|ms|s|min|h|mM|µM|μM|nM|°C)\b|%)")
MARKER = re.compile(r"[*†‡]")


def own(node, tag):
    return [child for child in node if local(child.tag) == tag]


def section_kind(node, title):
    key = node.get("sec-type") or re.sub(r"^\s*\d+(?:\.\d+)*\.?\s*", "", title)
    key = key.strip().lower()
    if key.startswith("intro"):
        return "introduction"
    if "method" in key or key.startswith("material"):
        return "methods"
    if key.startswith("result"):
        return "results_discussion" if "discussion" in key else "results"
    if key.startswith("discuss"):
        return "discussion"
    if key.startswith("conclu"):
        return "conclusion"
    return "other"


class JatsParser:
    def __init__(self, data, identity):
        self.root = article_xml(data)
        self.paths = dict(indexed_nodes(self.root, [[self.root.tag, 1]]))
        self.evidence = Evidence(identity)
        self.sections = []
        self.records = []
        self.tables = []
        self.issues = []

    def add(self, node, kind, scope, sections):
        path = self.paths[node]
        return self.evidence.add(kind, scope, {
            "xml_id": xml_id(node), "path": path, "display_path": path_label(path),
        }, projection(node), sections)

    def visit(self, node, scope="front", sections=(), parent_tag="", in_container=False):
        tag = local(node.tag)
        scope = SCOPES.get(tag, scope)
        if node is not self.root and tag in {"article", "sub-article", "response"}:
            self.issues.append({"location": path_label(self.paths[node]), "reason": "secondary_article_excluded"})
            return
        if tag == "sec":
            title = next(iter(own(node, "title")), None)
            name = projection(title) if title is not None else ""
            section_path = path_label(self.paths[node])
            section_id = (self.add(title, "section_title", scope, (*sections, section_path))
                          if title is not None else None)
            entry = {"path": section_path, "xml_id": xml_id(node), "title": name,
                     "kind": section_kind(node, name), "title_anchor": section_id,
                     "parent": sections[-1] if sections else None, "scope": scope}
            self.sections.append(entry)
            sections = (*sections, entry["path"])
        if (tag in KINDS and not (tag == "p" and in_container)
                and not (tag == "article-title" and (scope != "front" or parent_tag != "title-group"))):
            kind = KINDS[tag]
            if tag == "caption":
                kind = {"fig": "figure_caption", "table-wrap": "table_caption"}.get(parent_tag, kind)
            record = {"anchor_id": self.add(node, kind, scope, sections), "kind": kind, "scope": scope}
            if tag in {"ref", "supplementary-material"}:
                record["links"] = [{"kind": local(child.tag), "id_type": child.get("pub-id-type"),
                                    "value": child.get(XLINK) or child.get("href") or projection(child)}
                                   for child in node.iter() if local(child.tag) == "pub-id"
                                   or child.get(XLINK) or child.get("href")]
            self.records.append(record)
        if tag == "table-wrap":
            self.tables.append(self.extract_table(node, scope, sections))
        in_container |= tag in {"caption", "table-wrap", "fn", "ref"}
        for child in node:
            self.visit(child, scope, sections, tag, in_container)

    def extract_table(self, wrapper, scope, sections):
        label = next(iter(own(wrapper, "label")), None)
        caption = next(iter(own(wrapper, "caption")), None)
        notes = [note for footer in own(wrapper, "table-wrap-foot")
                 for note in footer.iter() if local(note.tag) == "fn"]
        note_anchors = {xml_id(node): self.add(node, "footnote", scope, sections)
                        for node in notes if xml_id(node)}
        footers = [self.add(node, "table_notes", scope, sections) for node in own(wrapper, "table-wrap-foot")]
        table = {"xml_id": xml_id(wrapper), "label": projection(label) if label is not None else "",
                 "raw_anchor": self.add(wrapper, "table_original", scope, sections),
                 "label_anchor": self.add(label, "table_label", scope, sections) if label is not None else None,
                 "caption_anchor": self.add(caption, "table_caption", scope, sections) if caption is not None else None,
                 "note_anchors": [self.add(node, "footnote", scope, sections) for node in notes],
                 "footer_anchors": footers, "cells": [], "status": "located"}
        source = own(wrapper, "table")
        if len(source) != 1:
            table.update(status="context_missing", reason="missing_or_ambiguous_table_grid")
            return table
        try:
            grid = self.table_grid(source[0], scope, sections)
        except ValueError as exc:
            table.update(status="context_missing", reason=str(exc))
            return table
        headers = [cell for cell in grid if cell["is_header"]]
        ids_count = Counter(cell["xml_id"] for cell in headers if cell["xml_id"])
        by_id = {cell["xml_id"]: cell for cell in headers if ids_count[cell["xml_id"]] == 1}
        for cell in grid:
            node = cell.pop("node")
            if cell["is_header"]:
                continue
            ids = (node.get("headers") or "").split()
            relevant = ([by_id[key] for key in ids if key in by_id] if ids else
                        [h for h in headers if (
                            h["group"] == "thead" and h["row"] < cell["row"] and
                            h["column"] <= cell["column_end"] and h["column_end"] >= cell["column"]
                        ) or (
                            h["group"] == cell["group"] and h["scope_hint"] not in {"col", "colgroup"} and
                            h["row"] <= cell["row"] <= h["row_end"] and h["column_end"] < cell["column"]
                        )])
            cell["headers"] = [h["anchor_id"] for h in relevant]
            refs = [ref for sub in node.iter() if local(sub.tag) == "xref"
                    and sub.get("ref-type") in {"table-fn", "fn"}
                    for ref in (sub.get("rid") or "").split()]
            cell["footnotes"] = [note_anchors[key] for key in refs if key in note_anchors]
            cell["unresolved_footnotes"] = [key for key in refs if key not in note_anchors]
            cell["unit_candidates"] = [{"label": match.group(), "anchor_id": h["anchor_id"]}
                                       for h in [*relevant, cell] for match in UNIT.finditer(h["text"])]
            issues = []
            if not relevant or any(key not in by_id for key in ids):
                issues.append("header_missing")
            if cell["unresolved_footnotes"] or (not refs and (MARKER.search(cell["text"]) or
                    any(local(child.tag) == "sup" for child in node.iter()))):
                issues.append("footnote_unresolved")
            if re.match(r"^\s*[<>=~±+-]?\s*\d", cell["text"]) and not cell["unit_candidates"]:
                issues.append("unit_unconfirmed")
            if len({candidate["label"] for candidate in cell["unit_candidates"]}) > 1:
                issues.append("unit_ambiguous")
            cell["context_issues"] = issues
            cell["status"] = "context_missing" if issues else "located"
        table["cells"] = grid
        return table

    def table_grid(self, table, scope, sections):
        rows = [(local(group.tag), row) for group in table
                for row in ([group] if local(group.tag) == "tr" else
                            own(group, "tr") if local(group.tag) in {"thead", "tbody", "tfoot"} else [])]
        if not rows or len(rows) > 1000:
            raise ValueError("unsupported_table_rows")
        occupied = set()
        cells = []
        for number, (group, row) in enumerate(rows, 1):
            column = 1
            for node in (n for n in row if local(n.tag) in {"td", "th"}):
                while (number, column) in occupied:
                    column += 1
                height = int(node.get("rowspan", "1"))
                width = int(node.get("colspan", "1"))
                row_end, column_end = number + height - 1, column + width - 1
                if height < 1 or width < 1 or row_end > len(rows) or column_end > 256:
                    raise ValueError("invalid_or_unsupported_cell_span")
                area = {(i, j) for i in range(number, row_end + 1) for j in range(column, column_end + 1)}
                if area & occupied:
                    raise ValueError("overlapping_cell_spans")
                occupied.update(area)
                cells.append({"row": number, "column": column, "row_end": row_end, "column_end": column_end,
                              "is_header": local(node.tag) == "th" or group == "thead",
                              "scope_hint": node.get("scope"), "group": group, "xml_id": xml_id(node),
                              "text": projection(node), "node": node,
                              "anchor_id": self.add(node, "table_cell", scope, sections)})
                column = column_end + 1
        return cells

    def parse(self):
        self.visit(self.root)
        counts = Counter(record["kind"] for record in self.records)
        body_paragraphs = sum(r["kind"] == "paragraph" and r["scope"] == "body" for r in self.records)
        for kind in ("article_title", "abstract"):
            if not counts[kind]:
                self.issues.append({"reason": f"missing_{kind}"})
        if not body_paragraphs:
            self.issues.append({"reason": "missing_body_paragraphs"})
        return {"sections": self.sections, "records": self.records, "tables": self.tables,
                "anchors": self.evidence.anchors, "issues": self.issues,
                "status": "parsed" if body_paragraphs else "partial",
                "stats": {**counts, "sections": len(self.sections), "paragraphs": counts["paragraph"],
                          "body_paragraphs": body_paragraphs, "tables": len(self.tables),
                          "anchors": len(self.evidence.anchors)}}
