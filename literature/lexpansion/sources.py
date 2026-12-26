"""Decoupled literature source adapters (P0 primary, P1 metadata enrichment)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from literature.europe_pmc import Article, BASE as EPMC_BASE, ImportProblem, normalize_id, normalize_license

MAX_CANDIDATES = 20


def parse_epmc_row(row):
    """Normalize a Europe PMC core record without dropping usable bibliographic data."""
    ids = {}
    for key in ("doi", "pmid", "pmcid"):
        val = row.get(key)
        if val:
            try:
                ids[key] = normalize_id(key, str(val))
            except ImportProblem:
                pass
    pub_types = (row.get("pubTypeList") or {}).get("pubType", [])
    if isinstance(pub_types, str):
        pub_types = [pub_types]
    abstract = row.get("abstractText") or ""
    return {
        "source": "europe-pmc",
        "source_record": f"{row.get('source', '')}:{row.get('id', '')}",
        "ids": ids,
        "title": (row.get("title") or "").strip(),
        "authors": (row.get("authorString") or "").strip(),
        "year": str(row.get("pubYear") or ""),
        "first_pdate": row.get("firstPublicationDate") or "",
        "pub_types": pub_types,
        "abstract": abstract,
        "journal": (row.get("journalTitle") or "").strip(),
        "license_declared": row.get("license") or "",
        "is_open_access": row.get("isOpenAccess") == "Y",
        "is_retracted": row.get("isRetracted") == "Y" or "retracted publication" in {t.lower() for t in pub_types},
        "cited_by": row.get("citedByCount"),
        "origin": row.get("source", ""),
        "version": str(row.get("versionNumber") or ""),
        "raw": row,
    }


class SourceAdapter(ABC):
    name = "base"

    @abstractmethod
    def search(self, query, *, cursor="*", page_size=MAX_CANDIDATES):
        ...

    def lookup(self, namespace, value):
        raise NotImplementedError

    def fulltext(self, record):
        return None


class EuropePMCAdapter(SourceAdapter):
    name = "europe-pmc"

    def __init__(self, http):
        self.http = http

    def search(self, query, *, cursor="*", page_size=MAX_CANDIDATES):
        if not 1 <= page_size <= MAX_CANDIDATES:
            raise ImportProblem("Europe PMC pageSize must be 1..20")
        raw = self.http.get(f"{EPMC_BASE}/search", params={
            "query": query, "format": "json", "resultType": "core",
            "pageSize": page_size, "cursorMark": cursor,
        }, cacheable=True, max_bytes=4 * 1024 * 1024)
        import json
        payload = json.loads(raw)
        rows = [parse_epmc_row(r) for r in payload["resultList"]["result"]]
        next_cursor = payload.get("nextCursorMark")
        if next_cursor == cursor:
            next_cursor = None
        return {"rows": rows, "hit_count": payload.get("hitCount", 0),
                "next_cursor": next_cursor, "query": query}

    def lookup(self, namespace, value):
        value = normalize_id(namespace, value)
        q = {"doi": f'DOI:"{value}"', "pmid": f"EXT_ID:{value} AND SRC:MED",
             "pmcid": f"PMCID:{value}"}[namespace]
        page = self.search(q, page_size=5)
        matched = [r for r in page["rows"] if r["ids"].get(namespace) == value]
        if not matched:
            return None
        return matched[0]

    def fulltext(self, record):
        pmcid = record["ids"].get("pmcid")
        if not pmcid:
            return None
        url = f"{EPMC_BASE}/{pmcid}/fullTextXML"
        try:
            return self.http.get(url, fulltext=True, cacheable=False)
        except ImportProblem:
            return None

    def article(self, record):
        """Build the legacy Article object for the existing verify_artifact primitive."""
        return Article.from_record(record["raw"])


class PubMedAdapter(SourceAdapter):
    """P0 NCBI E-utilities adapter for metadata, abstracts and date-based delta discovery."""
    name = "pubmed"

    def __init__(self, http, email="nucleo-research@example.org"):
        self.http = http
        self.base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        self.params_common = {"db": "pubmed", "retmode": "json", "tool": "nucleo_l_expansion", "email": email}

    def search(self, query, *, cursor="*", page_size=MAX_CANDIDATES):
        import json
        try:
            retstart = int(cursor)
        except (TypeError, ValueError):
            retstart = 0
        raw = self.http.get(f"{self.base}/esearch.fcgi", params={
            **self.params_common, "term": query, "retmax": min(page_size, 200),
            "retstart": retstart, "sort": "pub date",
        }, cacheable=True, max_bytes=2 * 1024 * 1024)
        payload = json.loads(raw)["esearchresult"]
        idlist = payload.get("idlist", [])
        next_cursor = str(retstart + len(idlist)) if int(payload.get("count", 0)) > retstart + len(idlist) else None
        return {"rows": [{"source": "pubmed", "ids": {"pmid": i}, "pmid": i} for i in idlist],
                "hit_count": int(payload.get("count", 0)), "next_cursor": next_cursor, "query": query}

    def fetch_summaries(self, pmids):
        """Fetch core metadata + abstract XML for a bounded PMID list."""
        if not pmids or len(pmids) > 100:
            raise ImportProblem("Provide 1–100 PMIDs")
        raw = self.http.get(f"{self.base}/efetch.fcgi", params={
            "db": "pubmed", "id": ",".join(str(p) for p in pmids),
            "retmode": "xml", "tool": "nucleo_l_expansion",
        }, cacheable=True, max_bytes=8 * 1024 * 1024)
        root = ET.fromstring(raw)
        rows = []
        for art in root.findall(".//PubmedArticle"):
            pmid = art.findtext(".//MedlineCitation/PMID") or ""
            title = "".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else ""
            abstract_parts = []
            for node in art.findall(".//Abstract/AbstractText"):
                label = node.get("Label")
                text = "".join(node.itertext()).strip()
                abstract_parts.append(f"{label}: {text}" if label else text)
            authors = []
            for node in art.findall(".//AuthorList/Author"):
                last = node.findtext("LastName")
                fore = node.findtext("ForeName")
                if last:
                    authors.append(f"{fore} {last}".strip())
            doi = ""
            pmc = ""
            for aid in art.findall(".//ArticleIdList/ArticleId"):
                if aid.get("IdType") == "doi":
                    doi = (aid.text or "").strip()
                elif aid.get("IdType") == "pmc":
                    pmc = (aid.text or "").strip()
            year = art.findtext(".//PubDate/Year") or art.findtext(".//PubDate/MedlineDate") or ""
            ids = {"pmid": normalize_id("pmid", pmid)}
            if doi:
                try:
                    ids["doi"] = normalize_id("doi", doi)
                except ImportProblem:
                    pass
            if pmc:
                try:
                    ids["pmcid"] = normalize_id("pmcid", pmc)
                except ImportProblem:
                    pass
            pub_types = [n.text or "" for n in art.findall(".//PublicationType")]
            rows.append({
                "source": "pubmed", "source_record": f"MED:{pmid}", "ids": ids,
                "title": title.strip(), "authors": ", ".join(authors), "year": year[:4],
                "first_pdate": "", "pub_types": pub_types, "abstract": "\n".join(abstract_parts),
                "journal": art.findtext(".//Journal/Title") or "",
                "license_declared": "", "is_open_access": bool(pmc), "is_retracted": False,
                "cited_by": None, "origin": "MED", "version": "", "raw": {},
            })
        return rows

    def lookup(self, namespace, value):
        value = normalize_id(namespace, value)
        if namespace == "pmid":
            rows = self.fetch_summaries([value])
            return rows[0] if rows else None
        q = {"doi": f'{value}[DOI]', "pmcid": f'{value}[PMC]'}[namespace]
        page = self.search(q, page_size=5)
        ids = [r["ids"]["pmid"] for r in page["rows"] if "pmid" in r["ids"]]
        for row in self.fetch_summaries(ids[:5]):
            if row["ids"].get(namespace) == value:
                return row
        return None

    def fulltext(self, record):
        """P0 PubMed Central OA JATS fallback via NCBI efetch.

        Returns the unwrapped <article> element so the existing verify_artifact and
        JatsParser primitives apply identical identity/license/anchor checks.
        """
        pmcid = record["ids"].get("pmcid")
        if not pmcid:
            return None
        try:
            raw = self.http.get(f"{self.base}/efetch.fcgi", params={
                "db": "pmc", "id": pmcid, "rettype": "xml", "retmode": "xml",
                "tool": "nucleo_l_expansion",
            }, fulltext=True, cacheable=False)
            root = ET.fromstring(raw)
            art = root if root.tag.rsplit("}", 1)[-1] == "article" else root.find(".//article")
            if art is None:
                return None
            return ET.tostring(art, encoding="utf-8")
        except (ImportProblem, ET.ParseError, UnicodeError, LookupError):
            return None


class OpenAlexAdapter(SourceAdapter):
    """P1 metadata/citation enrichment; never used as a fulltext source."""
    name = "openalex"

    def __init__(self, http, mailto="nucleo-research@example.org"):
        self.http = http
        self.base = "https://api.openalex.org/works"
        self.mailto = mailto

    def search(self, query, *, cursor="*", page_size=MAX_CANDIDATES):
        import json
        params = {"search": query, "per-page": min(page_size, MAX_CANDIDATES), "mailto": self.mailto}
        if cursor != "*":
            params["cursor"] = cursor
        raw = self.http.get(self.base, params=params, cacheable=True, max_bytes=4 * 1024 * 1024)
        payload = json.loads(raw)
        rows = []
        for item in payload.get("results", []):
            doi = (item.get("doi") or "").replace("https://doi.org/", "")
            ids = {}
            if doi:
                ids["doi"] = normalize_id("doi", doi)
            loc = item.get("primary_location") or {}
            src = loc.get("source") or {}
            rows.append({
                "source": self.name, "source_record": item.get("id", ""), "ids": ids,
                "title": item.get("title") or "", "authors": "",
                "year": str(item.get("publication_year") or ""),
                "first_pdate": item.get("publication_date") or "",
                "pub_types": [item.get("type") or ""], "abstract": "",
                "journal": src.get("display_name") or "", "license_declared": "",
                "is_open_access": bool(item.get("open_access", {}).get("is_oa")),
                "is_retracted": bool(item.get("is_retracted")),
                "cited_by": item.get("cited_by_count"), "origin": "P1", "version": "", "raw": {},
            })
        return {"rows": rows, "hit_count": payload.get("meta", {}).get("count", 0),
                "next_cursor": payload.get("meta", {}).get("next_cursor"), "query": query}

    def by_doi(self, doi):
        import json
        doi = normalize_id("doi", doi)
        raw = self.http.get(f"{self.base}/https://doi.org/{doi}",
                            params={"mailto": self.mailto}, cacheable=True)
        return json.loads(raw)
