#!/usr/bin/env python3
"""Fetch PubMed literature abstracts via NCBI E-utilities and clean them to Markdown.

Outputs:
  - crawler/raw/pubmed/esearch_<topic>.json   raw esearch responses
  - data/literature/<pmid>.md                 cleaned documents (YAML front matter + body)
  - data/cleaning_literature.json             cleaning statistics

Only Python standard library + PyYAML are used.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "crawler" / "raw" / "pubmed"
DATA_DIR = ROOT / "data"
LIT_DIR = DATA_DIR / "literature"
STATS_PATH = DATA_DIR / "cleaning_literature.json"

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
TOOL = "sirna_rag_course"
EMAIL = "2040352501@qq.com"
USER_AGENT = "sirna-rag-course/0.1"
TIMEOUT_SECONDS = 60
MIN_REQUEST_INTERVAL = 0.5
MAX_RETRIES = 3
EFETCH_BATCH_SIZE = 50
EFETCH_FALLBACK_BATCH_SIZE = 10
MAX_AUTHORS = 6
RETMAX = 100

# Final queries actually used for this crawl (PubMed query syntax).
TOPICS: list[tuple[str, str]] = [
    (
        "clinical",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '("clinical trial"[Title/Abstract] OR "phase 1"[Title/Abstract] OR '
        '"phase 2"[Title/Abstract] OR "phase 3"[Title/Abstract] OR '
        '"FDA-approved"[Title/Abstract] OR "approved"[Title/Abstract]) AND 2019:2026[dp]',
    ),
    (
        "modification",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '("chemical modification"[Title/Abstract] OR "2\'-O-methyl"[Title/Abstract] OR '
        '"2\'-fluoro"[Title/Abstract] OR phosphorothioate[Title/Abstract] OR '
        '"chemically modified"[Title/Abstract]) AND 2019:2026[dp]',
    ),
    (
        "delivery",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '(GalNAc[Title/Abstract] OR "lipid nanoparticle"[Title/Abstract] OR '
        'LNP[Title/Abstract] OR delivery[Title/Abstract] OR conjugate[Title/Abstract]) '
        'AND 2019:2026[dp]',
    ),
    (
        "offtarget_immuno",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '("off-target"[Title/Abstract] OR immunogenicity[Title/Abstract] OR '
        '"immune response"[Title/Abstract] OR "innate immune"[Title/Abstract] OR '
        'toxicity[Title/Abstract]) AND 2019:2026[dp]',
    ),
    (
        "pk_safety",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '(pharmacokinetics[Title/Abstract] OR pharmacodynamics[Title/Abstract] OR '
        '"plasma stability"[Title/Abstract] OR safety[Title/Abstract] OR '
        'hepatotoxicity[Title/Abstract]) AND 2019:2026[dp]',
    ),
    (
        "review",
        '(siRNA[Title/Abstract] OR "small interfering RNA"[Title/Abstract]) AND '
        '(review[pt] OR "review article"[Title/Abstract] OR perspective[Title/Abstract] OR '
        '"therapeutic oligonucleotide"[Title/Abstract]) AND 2019:2026[dp]',
    ),
]

_last_request_at = 0.0


def log(message: str) -> None:
    print(message, flush=True)


def _throttle() -> None:
    """Keep at least MIN_REQUEST_INTERVAL seconds between request starts."""
    global _last_request_at
    wait = MIN_REQUEST_INTERVAL - (time.monotonic() - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def _get_once(url: str, params: dict[str, str]) -> bytes:
    _throttle()
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(full_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read()


def with_retries(description: str, func):
    """Run func with up to MAX_RETRIES retries using exponential backoff (2s, 4s, 8s)."""
    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - network/parse errors all retryable here
            last_error = exc
            if attempt < MAX_RETRIES:
                delay = 2 ** (attempt + 1)
                log(
                    f"[retry] {description} failed ({type(exc).__name__}: {exc}); "
                    f"retry {attempt + 1}/{MAX_RETRIES} in {delay}s"
                )
                time.sleep(delay)
    raise RuntimeError(f"{description} failed after {MAX_RETRIES} retries: {last_error}") from last_error


def esearch_topic(topic: str, query: str) -> tuple[int, list[str]]:
    """Run esearch for one topic, persist the raw JSON, return (count, pmids)."""
    params = {
        "db": "pubmed",
        "term": query,
        "retmax": str(RETMAX),
        "retmode": "json",
        "sort": "relevance",
        "tool": TOOL,
        "email": EMAIL,
    }

    def _call() -> tuple[int, list[str], str]:
        raw = _get_once(ESEARCH_URL, params)
        text = raw.decode("utf-8")
        data = json.loads(text)
        result = data.get("esearchresult")
        if not isinstance(result, dict):
            raise ValueError("esearch response missing esearchresult")
        if "ERROR" in result:
            raise ValueError(f"esearch error: {result['ERROR']}")
        if "idlist" not in result:
            raise ValueError(f"esearch response missing idlist: {text[:200]}")
        count = int(result.get("count") or 0)
        ids = [str(x).strip() for x in result.get("idlist", []) if str(x).strip().isdigit()]
        return count, ids, text

    count, ids, text = with_retries(f"esearch[{topic}]", _call)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (RAW_DIR / f"esearch_{topic}.json").write_text(text, encoding="utf-8", newline="\n")
    return count, ids


def fetch_xml_root(pmids: list[str]) -> ET.Element:
    """Fetch efetch XML for a batch of PMIDs (<= 50) and return the parsed XML root."""
    params = {
        "db": "pubmed",
        "id": ",".join(pmids),
        "retmode": "xml",
        "tool": TOOL,
        "email": EMAIL,
    }

    def _call() -> ET.Element:
        raw = _get_once(EFETCH_URL, params)
        if not raw.strip():
            raise ValueError("empty efetch response")
        return ET.fromstring(raw)

    return with_retries(f"efetch[{len(pmids)} pmids]", _call)


def clean_text(value: str | None) -> str:
    """Strip HTML tags and collapse whitespace."""
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_year(article: ET.Element) -> int | str:
    art = article.find("MedlineCitation/Article")
    if art is not None:
        pub_date = art.find("Journal/JournalIssue/PubDate")
        if pub_date is not None:
            year_text = (pub_date.findtext("Year") or "").strip()
            if year_text[:4].isdigit():
                return int(year_text[:4])
            medline_date = pub_date.findtext("MedlineDate") or ""
            match = re.search(r"\d{4}", medline_date)
            if match:
                return int(match.group(0))
        for article_date in art.findall("ArticleDate"):
            year_text = (article_date.findtext("Year") or "").strip()
            if year_text[:4].isdigit():
                return int(year_text[:4])
    # Last resort: PubMed history entry.
    for hist in article.findall("PubmedData/History/PubMedPubDate"):
        if hist.get("PubStatus") == "pubmed":
            year_text = (hist.findtext("Year") or "").strip()
            if year_text[:4].isdigit():
                return int(year_text[:4])
    return ""


def parse_pubmed_article(article: ET.Element) -> dict | None:
    citation = article.find("MedlineCitation")
    if citation is None:
        return None
    pm_el = citation.find("PMID")
    pmid = (pm_el.text or "").strip() if pm_el is not None else ""
    if not pmid:
        return None

    art = citation.find("Article")
    title = ""
    abstract_paragraphs: list[str] = []
    journal = ""
    authors_list: list[str] = []

    if art is not None:
        title_el = art.find("ArticleTitle")
        if title_el is not None:
            title = clean_text("".join(title_el.itertext()))

        for seg in art.findall("Abstract/AbstractText"):
            seg_text = clean_text("".join(seg.itertext()))
            if not seg_text:
                continue
            label = clean_text(seg.get("Label"))
            if label:
                seg_text = f"**{label}:** {seg_text}"
            abstract_paragraphs.append(seg_text)

        journal = clean_text(art.findtext("Journal/Title")) or clean_text(
            art.findtext("Journal/ISOAbbreviation")
        )

        for author in art.findall("AuthorList/Author"):
            last_name = clean_text(author.findtext("LastName"))
            initials = clean_text(author.findtext("Initials"))
            collective = clean_text(author.findtext("CollectiveName"))
            if last_name:
                authors_list.append(f"{last_name} {initials}".strip())
            elif collective:
                authors_list.append(collective)

    abstract = "\n\n".join(abstract_paragraphs)

    if len(authors_list) > MAX_AUTHORS:
        authors = ", ".join(authors_list[:MAX_AUTHORS]) + " et al."
    else:
        authors = ", ".join(authors_list)

    doi = ""
    for article_id in article.findall("PubmedData/ArticleIdList/ArticleId"):
        if (article_id.get("IdType") or "").lower() == "doi" and (article_id.text or "").strip():
            doi = article_id.text.strip()
            break

    return {
        "pmid": pmid,
        "title": title,
        "abstract": abstract,
        "journal": journal,
        "year": extract_year(article),
        "authors": authors,
        "doi": doi,
    }


def fetch_records(pmids: list[str]) -> tuple[list[dict], set[str]]:
    """Parse PubmedArticle nodes; also return PMIDs that were PubmedBookArticle records."""
    root = fetch_xml_root(pmids)
    records: list[dict] = []
    for article in root.findall("PubmedArticle"):
        try:
            record = parse_pubmed_article(article)
        except Exception as exc:  # noqa: BLE001 - skip malformed single record
            log(f"[parse] skipped one article: {type(exc).__name__}: {exc}")
            continue
        if record is not None:
            records.append(record)
    book_pmids: set[str] = set()
    for book in root.findall("PubmedBookArticle"):
        book_pmid = (book.findtext("BookDocument/PMID") or "").strip()
        if book_pmid:
            book_pmids.add(book_pmid)
    return records, book_pmids


def build_document(record: dict, topic_field: str) -> tuple[str, str]:
    """Return (full markdown file content, body markdown)."""
    meta = {
        "doc_id": f"pmid:{record['pmid']}",
        "pmid": record["pmid"],
        "doi": record["doi"],
        "title": record["title"],
        "journal": record["journal"],
        "year": record["year"],
        "authors": record["authors"],
        "source_type": "literature",
        "topic": topic_field,
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{record['pmid']}/",
        "license": "PubMed abstract via NCBI E-utilities",
    }
    front_matter = yaml.safe_dump(
        meta,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=10**9,
    )
    body = (
        f"# {record['title']}\n\n"
        f"**Journal:** {record['journal']} ({record['year']})  \n"
        f"**Authors:** {record['authors']}\n\n"
        f"## Abstract\n\n"
        f"{record['abstract']}\n"
    )
    return f"---\n{front_matter}---\n\n{body}", body


def clear_old_literature() -> None:
    """Remove previously generated <pmid>.md files in data/literature only."""
    LIT_DIR.mkdir(parents=True, exist_ok=True)
    for path in LIT_DIR.iterdir():
        if path.is_file() and path.suffix.lower() == ".md" and path.stem.isdigit():
            path.unlink()


def main() -> int:
    started = time.monotonic()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    LIT_DIR.mkdir(parents=True, exist_ok=True)

    errors: list[str] = []
    query_stats: dict[str, dict] = {}
    topic_ids: dict[str, list[str]] = {}
    total_pmids_fetched = 0

    for topic, query in TOPICS:
        entry = {"query": query, "count": 0, "retrieved": 0, "final_docs": 0}
        try:
            count, ids = esearch_topic(topic, query)
            entry["count"] = count
            entry["retrieved"] = len(ids)
            topic_ids[topic] = ids
            total_pmids_fetched += len(ids)
            log(f"[esearch] {topic}: count={count}, retrieved={len(ids)}")
        except Exception as exc:  # noqa: BLE001
            topic_ids[topic] = []
            message = f"esearch[{topic}]: {exc}"
            errors.append(message)
            log(f"[esearch] {topic}: FAILED: {exc}")
        query_stats[topic] = entry

    # Deduplicate PMIDs across topics, preserving topic order (TOPICS order, then relevance order).
    pmid_topics: dict[str, list[str]] = {}
    ordered_pmids: list[str] = []
    for topic, _ in TOPICS:
        for pmid in topic_ids.get(topic, []):
            if pmid not in pmid_topics:
                pmid_topics[pmid] = []
                ordered_pmids.append(pmid)
            if topic not in pmid_topics[pmid]:
                pmid_topics[pmid].append(topic)

    log(
        f"[dedup] ids fetched (with duplicates across topics)={total_pmids_fetched}, "
        f"unique PMIDs={len(ordered_pmids)}"
    )

    records_by_pmid: dict[str, dict] = {}
    book_pmids: set[str] = set()
    for start in range(0, len(ordered_pmids), EFETCH_BATCH_SIZE):
        chunk = ordered_pmids[start : start + EFETCH_BATCH_SIZE]
        batch_no = start // EFETCH_BATCH_SIZE + 1

        try:
            records, books = fetch_records(chunk)
        except Exception as exc:  # noqa: BLE001
            log(
                f"[efetch] batch {batch_no} ({len(chunk)} pmids) failed: {exc}; "
                f"falling back to sub-batches of {EFETCH_FALLBACK_BATCH_SIZE}"
            )
            records, books = [], set()
            for sub_start in range(0, len(chunk), EFETCH_FALLBACK_BATCH_SIZE):
                sub_chunk = chunk[sub_start : sub_start + EFETCH_FALLBACK_BATCH_SIZE]
                try:
                    sub_records, sub_books = fetch_records(sub_chunk)
                    records.extend(sub_records)
                    books |= sub_books
                except Exception as sub_exc:  # noqa: BLE001
                    errors.append(f"efetch[{','.join(sub_chunk)}]: {sub_exc}")
                    log(f"[efetch] sub-batch failed ({len(sub_chunk)} pmids): {sub_exc}")

        for record in records:
            records_by_pmid[record["pmid"]] = record
        book_pmids |= books
        log(
            f"[efetch] batch {batch_no}: requested={len(chunk)}, "
            f"parsed_journal={len(records)}, book_articles={len(books)}"
        )

    kept: list[dict] = []
    skipped_no_abstract = 0
    skipped_other = 0
    skipped_book_article = 0
    not_returned = 0
    for pmid in ordered_pmids:
        record = records_by_pmid.get(pmid)
        if record is None:
            skipped_other += 1
            if pmid in book_pmids:
                skipped_book_article += 1
            else:
                not_returned += 1
            continue
        if not record["title"]:
            skipped_other += 1
            continue
        if not record["abstract"].strip():
            skipped_no_abstract += 1
            continue
        kept.append(record)

    clear_old_literature()
    final_chars = 0
    for record in kept:
        topics = pmid_topics.get(record["pmid"], [])
        topic_field = ",".join(topics)
        markdown, body = build_document(record, topic_field)
        (LIT_DIR / f"{record['pmid']}.md").write_text(
            markdown, encoding="utf-8", newline="\n"
        )
        final_chars += len(body)
        for topic in topics:
            query_stats[topic]["final_docs"] += 1

    elapsed = round(time.monotonic() - started, 2)
    stats = {
        "source": "NCBI E-utilities (PubMed)",
        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "queries": query_stats,
        "total_pmids_fetched": total_pmids_fetched,
        "unique_pmids": len(ordered_pmids),
        "skipped_no_abstract": skipped_no_abstract,
        "skipped_other": skipped_other,
        "final_docs": len(kept),
        "final_chars": final_chars,
        "skipped_book_article": skipped_book_article,
        "not_returned_by_efetch": not_returned,
        "errors": errors,
        "elapsed_seconds": elapsed,
    }
    STATS_PATH.write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    log(
        f"[done] unique={len(ordered_pmids)}, no_abstract={skipped_no_abstract}, "
        f"other_skips={skipped_other}, final_docs={len(kept)}, final_chars={final_chars}, "
        f"elapsed={elapsed}s, errors={len(errors)}"
    )
    for error in errors:
        log(f"[error] {error}")
    return 0 if not errors else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
