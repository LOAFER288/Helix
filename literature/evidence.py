"""Deterministic text projections and replayable evidence anchors."""

from collections import Counter
from hashlib import sha256
import json
import re
from xml.etree import ElementTree as ET

from literature.europe_pmc import ImportProblem


def checksum(text):
    return sha256(text.encode("utf-8")).hexdigest()


def identity_hash(value):
    return checksum(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def local(tag):
    return tag.rsplit("}", 1)[-1]


def xml_id(node):
    return node.get("{http://www.w3.org/XML/1998/namespace}id") or node.get("id")


def projection(node):
    return "".join(node.itertext())


def article_xml(data):
    try:
        text = data.decode("utf-8-sig")
        if re.search(r"<!ENTITY\b|<!DOCTYPE[^>]*\[", text, re.I):
            raise ImportProblem("Unsupported XML entity declaration or internal DTD")
        root = ET.fromstring(text)
    except (ET.ParseError, UnicodeError, LookupError) as exc:
        raise ImportProblem("Invalid JATS XML") from exc
    if local(root.tag) != "article":
        raise ImportProblem("JATS root must be article")
    return root


def indexed_nodes(node, path):
    yield node, path
    counts = Counter()
    for child in node:
        counts[child.tag] += 1
        yield from indexed_nodes(child, [*path, [child.tag, counts[child.tag]]])


def find_node(root, path):
    if not path or path[0] != [root.tag, 1]:
        raise ImportProblem("JATS root locator does not match")
    node = root
    for tag, number in path[1:]:
        siblings = [child for child in node if child.tag == tag]
        if not 1 <= number <= len(siblings):
            raise ImportProblem("JATS node cannot be replayed")
        node = siblings[number - 1]
    return node


def path_label(path):
    return "/" + "/".join(f"{local(tag)}[{number}]" for tag, number in path)


class Evidence:
    def __init__(self, identity):
        self.identity = identity
        self.anchors = {}

    def add(self, kind, scope, location, text, sections=()):
        span = [0, len(text)]
        anchor_id = identity_hash([self.identity["parse_id"], kind, location, span])
        self.anchors[anchor_id] = {
            **self.identity, "anchor_id": anchor_id, "kind": kind, "scope": scope,
            "section_path": list(sections), "location": location, "range": span,
            "text_sha256": checksum(text), "status": "located" if text.strip() else "missing_text",
            "text": text,
        }
        return anchor_id


def replay_text(anchor, text, start=None, end=None):
    left, right = anchor["range"]
    if not 0 <= left <= right <= len(text):
        raise ImportProblem("Recorded Unicode range is invalid")
    if checksum(text[left:right]) != anchor["text_sha256"]:
        raise ImportProblem("Original evidence checksum does not match")
    start = left if start is None else start
    end = right if end is None else end
    if not left <= start <= end <= right:
        raise ImportProblem("Requested range lies outside the anchor")
    return {"anchor": anchor, "range": [start, end], "text": text[start:end],
            "text_sha256": checksum(text[start:end]),
            "context_status": "located" if [start, end] == [left, right] else "context_unverified"}


def replay_jats(data, anchor, start=None, end=None):
    location = anchor["location"]
    node = find_node(article_xml(data), location["path"])
    if xml_id(node) != location["xml_id"]:
        raise ImportProblem("JATS node ID does not match recorded evidence")
    return replay_text(anchor, projection(node), start, end)


def context_status(anchors, provided, required, *, require_fulltext=False):
    """Check manually declared R05 ranges, without inferring semantic support."""
    provided = list(provided)
    required = list(required)
    for anchor_id, start, end in (*provided, *required):
        anchor = anchors.get(anchor_id)
        if not anchor or not anchor["range"][0] <= start < end <= anchor["range"][1]:
            raise ImportProblem("Invalid evidence selection")
    if not required or not provided or (require_fulltext and not any(
            anchors[aid]["scope"] == "body" for aid, _, _ in provided)):
        return "insufficient_evidence"
    missing = [need for need in required if not any(
        aid == need[0] and start <= need[1] and end >= need[2] for aid, start, end in provided)]
    return "context_missing" if missing else "declared_context_present"
