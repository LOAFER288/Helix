"""Deterministic work/version identity and deduplication across sources."""
from __future__ import annotations

from hashlib import sha256
import re

from literature.evidence import identity_hash
from literature.europe_pmc import normalize_id


def norm_title(text):
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def title_key(text):
    nt = norm_title(text)
    return "title:" + sha256(nt.encode("utf-8")).hexdigest()[:24] if nt else ""


def work_key(ids, title=""):
    for ns in ("doi", "pmid", "pmcid"):
        if ids.get(ns):
            return f"{ns}:{ids[ns]}"
    return title_key(title)


def canonical_ids(ids):
    out = {}
    for ns in ("doi", "pmid", "pmcid"):
        val = (ids or {}).get(ns)
        if not val:
            continue
        try:
            out[ns] = normalize_id(ns, val)
        except Exception:  # noqa: BLE001 - malformed identifier is ignored, not fabricated
            continue
    return out


def version_key(record, work_id):
    src = record.get("source_record") or record.get("source") or "unknown"
    ver = record.get("version") or ""
    return identity_hash([work_id, src, ver, (record.get("first_pdate") or "")[:10]])
