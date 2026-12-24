"""B7/序列精确校验：核酸序列原始表示、标准化碱基与严格校验。

核心原则（见任务书第 7 节）：
- 保留原始字符串，不自动 T→U、不自动反转方向、不自动生成互补链、不补齐缺失碱基、
  不自动删除未知修饰、不自动纠正疑似 OCR 错误。
- 严格区分 RNA / DNA / 真实非标准核苷酸 / 未知字符 / OCR 无法辨认字符 / 模型 padding。
- X 仅记为 ambiguous_or_abasic，绝不解释为模型 padding；纠正只能生成建议并保留审核状态。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

RNA_BASES = set("AUGC")
DNA_BASES = set("ATGC")
AMBIGUOUS_BASES = set("RYSWKMBDHVN")
NONSTANDARD_NUCLEOTIDES = {
    "I": "inosine",
    "Ψ": "pseudouridine",
    "ψ": "pseudouridine",
    "m6A": "N6-methyladenosine",
}
ABASIC_SYMBOLS = {"/", "X", "x", "dSpacer", "Abasic"}
UNKNOWN_SYMBOLS = {"?", "*", "#", "_", "O", "Z"}


def classify_char(ch: str) -> str:
    """单字符类别；用于逐字符审计，不做任何推断性替换。"""
    if ch in RNA_BASES and ch in DNA_BASES:  # A, G, C
        return "rna_dna_shared_base"
    if ch == "U":
        return "rna_base"
    if ch == "T":
        return "dna_base"
    if ch in AMBIGUOUS_BASES:
        return "ambiguous_iupac_base"
    if ch in NONSTANDARD_NUCLEOTIDES:
        return "nonstandard_nucleotide"
    if ch in ABASIC_SYMBOLS:
        return "ambiguous_or_abasic"
    if ch in UNKNOWN_SYMBOLS or not ch.isalpha():
        return "unknown_or_ocr_uncertain"
    return "unclassified_symbol"


def detect_direction(raw: str, declared: str | None = None) -> str:
    """仅依据明确的 5'/3' 标记或声明判断方向，不根据互补性猜测。"""
    if declared in ("5_to_3", "3_to_5", "unknown"):
        return declared
    text = raw.replace("′", "'").replace("’", "'")
    m5 = list(re.finditer(r"(?i)(?:^|[^A-Za-z0-9])5\s*['’′]", text))
    m3 = list(re.finditer(r"(?i)(?:^|[^A-Za-z0-9])3\s*['’′]", text))
    if m5 and m3 and m5[0].start() < m3[0].start():
        return "5_to_3"
    if m3 and m5 and m3[0].start() < m5[0].start():
        return "3_to_5"
    return "unknown"


def analyze_sequence(
    raw: str,
    *,
    declared_moltype: str | None = None,
    declared_direction: str | None = None,
    declared_length: int | None = None,
    notation: str | None = None,
    source_kind: str = "native",
) -> dict[str, Any]:
    """对单条核酸序列做确定性校验，返回原始值、标准化候选值与问题清单。"""
    if raw is None:
        raw = ""
    compact = re.sub(r"\s+", "", raw).upper()
    # 去除仅表示链端的 5'/3' 标签（保留标签的存在用于方向判定）
    compact = re.sub(r"^[53]['′’]-?", "", compact)
    compact = re.sub(r"-?[53]['′’]$", "", compact)
    direction = detect_direction(raw, declared_direction)
    classes = Counter(classify_char(ch) for ch in compact)
    rna_only = classes["rna_base"]
    dna_only = classes["dna_base"]
    shared = classes["rna_dna_shared_base"]
    ambiguous = classes["ambiguous_iupac_base"] + classes["ambiguous_or_abasic"]
    unusual = classes["nonstandard_nucleotide"] + classes["unknown_or_ocr_uncertain"] + classes["unclassified_symbol"]

    if declared_moltype and declared_moltype.upper() in ("RNA", "DNA", "DNA/RNA"):
        polymer_type = declared_moltype.upper()
    elif rna_only and not dna_only:
        polymer_type = "RNA"
    elif dna_only and not rna_only:
        polymer_type = "DNA"
    elif rna_only and dna_only:
        polymer_type = "DNA/RNA"
    elif not compact:
        polymer_type = "unknown"
    else:
        polymer_type = "modified_or_unknown"

    issues: list[dict[str, Any]] = []

    def add(code: str, severity: str, message: str, position: int | None = None) -> None:
        issues.append({"code": code, "severity": severity, "message": message, "position": position})

    for idx, ch in enumerate(compact, start=1):
        kind = classify_char(ch)
        if kind in ("unknown_or_ocr_uncertain", "unclassified_symbol"):
            add("UNKNOWN_CHAR", "blocker", f"第 {idx} 位字符 '{ch}' 无法确认为核苷酸（可能为 OCR 不确定字符）", idx)
        elif kind == "ambiguous_or_abasic":
            add("ABASIC_OR_UNKNOWN", "warning", f"第 {idx} 位 '{ch}' 记为无碱基或未知符号，禁止解释为模型 padding", idx)
        elif kind == "nonstandard_nucleotide":
            add("NONSTANDARD_NUCLEOTIDE", "warning", f"第 {idx} 位 '{ch}' 为非标准核苷酸，需证据核实", idx)
        elif kind == "ambiguous_iupac_base":
            add("AMBIGUOUS_IUPAC", "warning", f"第 {idx} 位 '{ch}' 为 IUPAC 不确定碱基", idx)

    if rna_only and dna_only:
        add("MIXED_RNA_DNA", "warning", "链中同时出现 U 与 T；按原文保留，不得统一替换")
    if direction == "unknown":
        add("DIRECTION_UNKNOWN", "warning", "缺少明确 5'/3' 标记，方向未知，禁止自动反转")
    elif direction == "3_to_5":
        add("DIRECTION_3_TO_5", "warning", "原文声明为 3'→5'，仅生成方向核查建议，不自动反转")
    if declared_length is not None and declared_length != len(compact):
        add("LENGTH_MISMATCH", "blocker", f"声称长度 {declared_length} 与解析长度 {len(compact)} 不一致")
    if source_kind == "ocr_low_confidence":
        add("OCR_LOW_CONFIDENCE", "blocker", "来源为低置信度 OCR / 扫描件，不得作为可信科研数据")

    # 标准化碱基序列：仅大写紧凑表示，不执行 T→U 或补缺。
    normalized = compact
    status = "valid" if not issues else ("needs_review" if all(i["severity"] != "blocker" for i in issues) else "invalid")

    return {
        "raw_sequence": raw,
        "normalized_sequence": normalized,
        "length": len(compact),
        "direction": direction,
        "polymer_type": polymer_type,
        "char_classes": dict(classes),
        "rna_count": rna_only + shared,
        "dna_count": dna_only + shared,
        "issues": issues,
        "status": status,
        "notation": notation,
        "suggestions": suggest_corrections(normalized, direction, polymer_type),
    }


def suggest_corrections(sequence: str, direction: str, polymer_type: str) -> list[dict[str, Any]]:
    """只输出候选修正建议，绝不自动应用；每条建议保留依据与审核状态。"""
    out: list[dict[str, Any]] = []
    if direction == "3_to_5":
        out.append({
            "kind": "direction_reversal",
            "proposal": sequence[::-1],
            "basis": "原文明确标注 3'→5'；按 5'→3' 统一方向的候选操作",
            "status": "suggestion_pending_review",
        })
    if polymer_type == "RNA" and "T" in sequence:
        out.append({
            "kind": "t_to_u_candidate",
            "proposal": sequence.replace("T", "U"),
            "basis": "上下文声明为 RNA 但出现 T；可能为 DNA/RNA 混合或誊写差异，需原文证据核实",
            "status": "suggestion_pending_review",
        })
    for idx, ch in enumerate(sequence, start=1):
        if classify_char(ch) in ("unknown_or_ocr_uncertain", "unclassified_symbol"):
            out.append({
                "kind": "ocr_character_review",
                "position": idx,
                "proposal": None,
                "basis": f"第 {idx} 位 '{ch}' 无法辨认，需对照原文图像人工核对，禁止自动补写",
                "status": "suggestion_pending_review",
            })
    return out


# CMsiRNAdb 真实记法中的偶联核苷酸组，如 (-)hmpNA(C)；括号内碱基对应展开序列中的一个核苷酸
# （依据：CMsiRNA_data_update.tsv 中 4 种已观测模式 (-)hmpNA(A/C/G/U) 与官方 Antisense_seqence 逐位对齐）
_CONJUGATE_BASE_RE = re.compile(r"\([+-]\)hmpNA\(([AUGCTI])\)", re.IGNORECASE)

# 修饰表示中的常见核苷酸 token（按最长优先匹配）
_MOD_TOKEN_RE = re.compile(
    r"\([+-]\)hmpNA\([AUGCTI]\)"            # 偶联核苷酸组，如 (-)hmpNA(C)
    r"|\[[^\]]{1,40}\][AUGCTI]?"             # 方括号修饰前缀，如 [2'OMe]A
    r"|\([^)]{1,40}\)"                       # 括号组合，如 (mU)、(NAG0052')
    r"|(?:dSpacer|Abasic|[dmfr][AUGCTI])[s+*]?"  # 前缀修饰碱基，如 mC、fU、dT、mCs
    r"|[AUGCTI][msfd+*]?"                   # 普通碱基 + 修饰/硫代后缀
    r"|<[^>]{1,40}>[AUGCTI]?"
    r"|[^\sAUGCTI]"                         # 其他单字符标记
    , re.IGNORECASE)

_BASE_RE = re.compile(r"[AUGCTI]", re.IGNORECASE)


def strip_modification_notation(notation: str | None) -> dict[str, Any]:
    """把带修饰记法的序列拆成 token，并尝试还原未修饰碱基串。

    不修改原始记法；若还原碱基与另给的未修饰序列不一致，由上层 QC 标记冲突。
    """
    if not notation:
        return {"notation": "", "tokens": [], "plain_bases": "", "status": "empty"}
    tokens: list[dict[str, Any]] = []
    plain: list[str] = []
    pos = 0
    for match in _MOD_TOKEN_RE.finditer(notation):
        if match.start() > pos:
            gap = notation[pos:match.start()]
            if gap.strip():
                tokens.append({"raw": gap, "start": pos, "end": match.start(),
                               "base": None, "modifiers": ["unknown_gap"], "status": "unknown"})
                for ch in gap:
                    if _BASE_RE.fullmatch(ch) and not ch.isspace():
                        plain.append(ch.upper())
        raw = match.group(0)
        conj = _CONJUGATE_BASE_RE.fullmatch(raw)
        bases = _BASE_RE.findall(raw)
        base = conj.group(1).upper() if conj else (bases[-1].upper() if bases else None)
        if base:
            plain.append(base)
        modifiers: list[str] = []
        low = raw.lower()
        if conj:
            modifiers.append("conjugate_hmpNA")
        elif low.startswith("m") or "o-me" in low or "omethyl" in low:
            modifiers.append("2'-O-methyl")
        if low.startswith("f") or "2'-f" in low or "fluoro" in low and "trifluoro" not in low:
            modifiers.append("2'-fluoro")
        if low.startswith("d") or "deoxy" in low:
            modifiers.append("DNA")
        if low.endswith("s") or low.endswith("+") or low.endswith("*") or "phosphorothioate" in low:
            modifiers.append("phosphorothioate")
        if "(" in raw and not bases and not conj:
            modifiers.append("special_group")
        status = "parsed" if base else ("special_group" if "(" in raw else "unknown")
        tokens.append({"raw": raw, "start": match.start(), "end": match.end(),
                       "base": base, "modifiers": modifiers, "status": status})
        pos = match.end()
    if pos < len(notation):
        tail = notation[pos:]
        tokens.append({"raw": tail, "start": pos, "end": len(notation),
                       "base": None, "modifiers": ["unknown_gap"], "status": "unknown"})
        plain.extend(ch.upper() for ch in tail if _BASE_RE.fullmatch(ch))
    unknown = [t for t in tokens if t["status"] == "unknown"]
    return {
        "notation": notation,
        "tokens": tokens,
        "plain_bases": "".join(plain),
        "status": "needs_review" if unknown else "parsed",
    }


def reverse_complement_edit_distance(left: str, right: str, max_distance: int = 6) -> int | None:
    """仅用于双链配对/靶标匹配的候选关系证据；绝不把结果写回为真实专利序列。

    比较时把 T 与 U 归一为同一碱基符号（仅限比较运算，原始记录不变）。
    """
    def canon(s: str) -> str:
        return re.sub(r"\s+", "", s.upper()).replace("T", "U")

    comp = {"A": "U", "U": "A", "G": "C", "C": "G"}
    a = canon(left)
    b = "".join(comp.get(ch, ch) for ch in canon(right)[::-1])
    # 带界 Levenshtein，避免长序列 O(n*m) 过高
    if abs(len(a) - len(b)) > max_distance:
        return None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i] + [0] * len(b)
        low = max(1, i - max_distance)
        high = min(len(b), i + max_distance)
        for j in range(1, low):
            cur[j] = i
        for j in range(low, high + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != b[j - 1]))
        for j in range(high + 1, len(b) + 1):
            cur[j] = max_distance + 1
        if min(cur) > max_distance:
            return None
        prev = cur
    return prev[-1] if prev[-1] <= max_distance else None


def reverse_complement_sequence(sequence: str) -> str:
    """仅用于展示互补链方向（如导出列），绝不写回为真实专利序列记录。"""
    comp = {"A": "U", "U": "A", "T": "A", "G": "C", "C": "G"}
    return "".join(comp.get(ch.upper(), ch) for ch in reversed(re.sub(r"\s+", "", sequence)))


def sequence_fingerprint(sequence: str) -> str:
    """规范化指纹，仅用于疑似重复候选，不作为合并依据。"""
    import hashlib
    canon = re.sub(r"\s+", "", sequence.upper()).replace("T", "U")
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
