"""Optional, bounded PDF text-layer pilot using an existing PyMuPDF install."""

from literature.europe_pmc import ImportProblem
from literature.evidence import Evidence, replay_text


def pdf_settings():
    try:
        import pymupdf
    except ImportError as exc:
        raise ImportProblem("PDF requires an existing PyMuPDF installation") from exc
    return {"text": "pymupdf-blocks", "backend_version": pymupdf.VersionBind, "sorted": False}


def extract_pages(data, settings):
    if pdf_settings() != settings:
        raise ImportProblem("PDF backend/configuration no longer matches this parse")
    import pymupdf

    pages = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if document.needs_pass or not 1 <= len(document) <= 100:
                raise ImportProblem("Encrypted PDF or page count outside pilot limit")
            for physical, page in enumerate(document, 1):
                flags = pymupdf.TEXTFLAGS_BLOCKS & ~pymupdf.TEXT_PRESERVE_IMAGES
                blocks = [{"box": list(item[:4]), "text": item[4]} for item in
                          page.get_text("blocks", sort=False, flags=flags) if item[6] == 0 and item[4].strip()]
                pages.append({"physical_page": physical, "printed_label": page.get_label() or None,
                              "blocks": blocks, "page_size": list(page.rect)[2:],
                              "rotation": page.rotation})
    except (RuntimeError, ValueError) as exc:
        if isinstance(exc, ImportProblem):
            raise
        raise ImportProblem("PDF text-layer extraction failed") from exc
    return pages


def pdf_location(page, number, block):
    return {"physical_page": page["physical_page"], "printed_label": page["printed_label"],
            "block": number, "bbox": block["box"], "coordinates": "unrotated-page-top-left-points"}


def build_pdf(pages, identity):
    evidence = Evidence(identity)
    summaries = []
    issues = []
    for page in pages:
        anchors = [evidence.add("pdf_text_block", "body", pdf_location(page, i, b), b["text"])
                   for i, b in enumerate(page["blocks"], 1)]
        summary = {k: v for k, v in page.items() if k != "blocks"}
        summary.update(anchors=anchors, status="text_layer" if anchors else "no_text_layer")
        summaries.append(summary)
        if not anchors:
            issues.append({"physical_page": page["physical_page"], "reason": "no_text_layer"})
    return {"pages": summaries, "sections": [], "records": [], "tables": [],
            "anchors": evidence.anchors, "issues": issues,
            "status": "partial" if issues else "parsed",
            "stats": {"pages": len(pages), "anchors": len(evidence.anchors),
                      "sections": 0, "paragraphs": 0, "tables": 0}}


def replay_pdf_pages(pages, anchor, start=None, end=None):
    location = anchor["location"]
    try:
        page = pages[location["physical_page"] - 1]
        block = page["blocks"][location["block"] - 1]
    except IndexError as exc:
        raise ImportProblem("PDF block no longer available") from exc
    if pdf_location(page, location["block"], block) != location:
        raise ImportProblem("PDF page or region does not match recorded evidence")
    return replay_text(anchor, block["text"], start, end)
