"""Bounded access to metadata and open JATS from the Europe PMC REST API."""

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests


BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
SOURCE = "europe-pmc"
MAX_ARTIFACT = 20 * 1024 * 1024
MAX_METADATA = 2 * 1024 * 1024
MAX_CANDIDATES = 20


class ImportProblem(ValueError):
    def __init__(self, message, *, status="failed", retryable=False, stop=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.stop = stop


def normalize_id(namespace, value):
    value = str(value).strip()
    if namespace == "doi":
        value = re.sub(r"^(?:doi:|https?://(?:dx\.)?doi\.org/)", "", value, flags=re.I).lower()
        pattern = r'10\.\d{4,9}/[^\s"\\]+'
    elif namespace == "pmcid":
        value = value.upper()
        pattern = r"PMC[1-9]\d*"
    elif namespace == "pmid":
        pattern = r"[1-9]\d*"
    else:
        raise ImportProblem("Unsupported identifier namespace")
    if len(value) > 300 or not re.fullmatch(pattern, value):
        raise ImportProblem(f"Invalid {namespace.upper()}")
    return value


def normalize_license(value):
    value = (value or "").strip().lower()
    url = urlsplit(value)
    if url.scheme in {"http", "https"} and url.netloc == "creativecommons.org":
        parts = url.path.strip("/").split("/")
        if len(parts) in {3, 4} and (len(parts) == 3 or parts[3] in {"legalcode", "deed.en"}):
            if parts[:2] == ["licenses", "by"] and parts[2] in {"2.0", "2.5", "3.0", "4.0"}:
                return "CC BY", parts[2]
            if parts[:3] == ["publicdomain", "zero", "1.0"]:
                return "CC0", "1.0"
    match = re.fullmatch(r"(cc[ -]by|cc0)(?:\s+([1234]\.\d))?", value)
    if match:
        family = "CC0" if match[1] == "cc0" else "CC BY"
        allowed_versions = {"1.0"} if family == "CC0" else {"2.0", "2.5", "3.0", "4.0"}
        if match[2] is None or match[2] in allowed_versions:
            return family, match[2]
    return None


@dataclass(frozen=True)
class Article:
    identifiers: dict
    source_record: str
    version_key: str
    version_type: str
    date: str
    academic_status: str
    title: str
    authors: str
    year: str
    license_basis: str
    open_access: bool
    url: str
    format: str = "xml"
    work_key: str = ""

    @classmethod
    def from_record(cls, row):
        identifiers = {key: normalize_id(key, row[key]) for key in ("doi", "pmid", "pmcid")
                       if row.get(key)}
        origin = row.get("source", "")
        external = str(row.get("id", ""))
        if not origin or not external or not identifiers:
            raise ImportProblem("Metadata has no usable source identity", status="review")
        record = f"{origin}:{external}"
        publications = {s.lower() for s in (row.get("pubTypeList") or {}).get("pubType", [])}
        if "retracted publication" in publications or row.get("isRetracted") == "Y":
            status = "retracted"
        elif "retraction of publication" in publications:
            status = "retraction_notice"
        elif "published erratum" in publications or "correction" in publications:
            status = "correction"
        else:
            status = "no_notice_in_metadata"
        version = str(row.get("versionNumber") or "")
        version_type = "preprint" if origin == "PPR" else "published"
        if origin == "PPR" and version.isdigit() and int(version) > 1:
            version_type = "revision"
        pmcid = identifiers.get("pmcid")
        return cls(
            identifiers, record, f"{record}:{version}", version_type,
            row.get("firstPublicationDate") or "", status, row.get("title") or "",
            row.get("authorString") or "", str(row.get("pubYear") or ""),
            row.get("license") or "", row.get("isOpenAccess") == "Y",
            f"{BASE}/{pmcid}/fullTextXML" if pmcid else "",
        )


class EuropePMC:
    source = SOURCE

    def __init__(self, session=None, *, connect_timeout=10.0, read_timeout=45.0):
        if not 1 <= connect_timeout <= 120 or not 1 <= read_timeout <= 300:
            raise ImportProblem("Connection timeouts are outside the supported range")
        self.session = session or requests.Session()
        self.timeout = (float(connect_timeout), float(read_timeout))
        self.requests = self.fulltext_requests = self.downloads = self.bytes_read = 0

    def _get(self, url, limit, *, params=None, etag=None, fulltext=False):
        if not url.startswith(BASE + "/"):
            raise ImportProblem("URL is outside the Europe PMC REST endpoint")
        self.requests += 1
        self.fulltext_requests += int(fulltext)
        headers = {"If-None-Match": etag} if etag else {}
        try:
            with self.session.get(url, params=params, headers=headers, stream=True,
                                  allow_redirects=False, timeout=self.timeout) as response:
                code = response.status_code
                if code == 304 and etag:
                    return None, etag
                if code != 200:
                    transient = code in {408, 425, 429, 500, 502, 503, 504}
                    # Transient responses fail only this member. The build layer
                    # retries with backoff and owns the circuit breaker.
                    raise ImportProblem(f"Europe PMC HTTP {code}", retryable=transient,
                                        stop=code in {401, 403})
                size = response.headers.get("Content-Length", "")
                if size.isdigit() and int(size) >= limit:
                    raise ImportProblem("Response reaches the size limit", stop=True)
                data = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if fulltext:
                        self.bytes_read += len(chunk)
                    if len(data) + len(chunk) >= limit:
                        raise ImportProblem("Response reaches the size limit", stop=True)
                    data.extend(chunk)
                self.downloads += int(fulltext)
                return bytes(data), response.headers.get("ETag")
        except requests.RequestException as exc:
            # Keep proxy URLs, credentials and raw response content out of audit output.
            # Timeouts and resets stay retryable without aborting the batch; the
            # build layer bounds attempts and opens its circuit breaker.
            raise ImportProblem(f"Europe PMC connection failed ({type(exc).__name__})",
                                retryable=True) from exc

    def search(self, query, limit=10):
        if not query.strip() or len(query) > 500 or not 1 <= limit <= MAX_CANDIDATES:
            raise ImportProblem("Provide a short search query and limit between 1 and 20")
        raw, _ = self._get(f"{BASE}/search", MAX_METADATA, params={
            "query": query, "format": "json", "resultType": "core", "pageSize": limit,
        })
        try:
            rows = json.loads(raw)["resultList"]["result"]
            return [Article.from_record(row) for row in rows[:limit]]
        except (KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError) as exc:
            raise ImportProblem("Invalid Europe PMC metadata response") from exc

    def lookup(self, namespace, value):
        value = normalize_id(namespace, value)
        query = {"doi": f'DOI:"{value}"', "pmid": f"EXT_ID:{value} AND SRC:MED",
                 "pmcid": f"PMCID:{value}"}[namespace]
        matches = [row for row in self.search(query) if row.identifiers.get(namespace) == value]
        if len(matches) != 1:
            raise ImportProblem(f"Expected one exact identifier match, got {len(matches)}",
                                status="review")
        return matches[0]

    def search_page(self, query, cursor="*"):
        raw, _ = self._get(f"{BASE}/search", MAX_METADATA, params={
            "query": query, "format": "json", "resultType": "core",
            "pageSize": MAX_CANDIDATES, "cursorMark": cursor,
        })
        try:
            payload = json.loads(raw)
            rows = []
            for item in payload["resultList"]["result"]:
                try:
                    rows.append(Article.from_record(item))
                except ImportProblem:
                    continue
            following = payload.get("nextCursorMark")
            return rows, following if following != cursor else None
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ImportProblem("Invalid Europe PMC search page") from exc

    def download(self, article, limit, etag=None):
        return self._get(article.url, limit, etag=etag, fulltext=True)


def verify_artifact(article, data):
    """Validate an original without extracting or indexing sections."""
    declared = normalize_license(article.license_basis)
    if article.format == "pdf":
        # For extra trusted sources, PDF verification here is a container check.
        if not re.match(rb"%PDF-[12]\.\d\b", data) or not data.rstrip().endswith(b"%%EOF"):
            raise ImportProblem("Invalid PDF container")
        return article.license_basis, declared
    if article.format != "xml":
        raise ImportProblem("Unsupported artifact format")
    try:
        xml = data.decode("utf-8-sig")
        if re.search(r"<!ENTITY\b|<!DOCTYPE[^>]*\[", xml, re.I):
            raise ImportProblem("XML entity declarations or internal DTD are unsupported")
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, UnicodeError, LookupError) as exc:
        raise ImportProblem("Invalid JATS XML") from exc
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    meta = root.find("./front/article-meta")
    body = root.find("./body")
    if (root.tag != "article" or meta is None or meta.find("./title-group/article-title") is None
            or body is None or not any("".join(node.itertext()).strip() for node in body.iter("p"))):
        raise ImportProblem("Response lacks article metadata or a nonempty JATS body")
    xml_ids = {}
    for node in meta.findall("./article-id"):
        namespace = node.get("pub-id-type")
        if namespace in {"pmc", "pmcid"}:
            namespace = "pmcid"
            value = (node.text or "").strip()
            value = f"PMC{value}" if value.isascii() and value.isdigit() else value
        else:
            value = node.text or ""
        if namespace in {"doi", "pmid", "pmcid"}:
            xml_ids.setdefault(namespace, set()).add(normalize_id(namespace, value))
    common = xml_ids.keys() & article.identifiers.keys()
    if not common or any(xml_ids[key] != {article.identifiers[key]} for key in common):
        raise ImportProblem("JATS identifiers do not match source metadata", status="review")
    evidence = []
    for node in meta.findall("./permissions/license"):
        raw = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")
        if not raw:
            links = [child.get("{http://www.w3.org/1999/xlink}href") for child in node.iter("ext-link")]
            raw = next((link for link in links if link and "creativecommons.org" in link), None)
        if raw:
            evidence.append(raw)
    licenses = [normalize_license(item) for item in evidence]
    if (declared is None or not licenses or any(
            item is None or item[0] != declared[0] or not item[1]
            or (declared[1] and item[1] != declared[1]) for item in licenses)
            or len(set(licenses)) != 1):
        raise ImportProblem("JATS license absent, unsupported or conflicting", status="review")
    return evidence[0], licenses[0]


def digest(data):
    return sha256(data).hexdigest()
