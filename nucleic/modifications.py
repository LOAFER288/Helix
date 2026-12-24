"""B3/B+：可扩展化学修饰词典与 Trie/规则解析。

词典条目来自已核实资料并显式标注来源，不编造官方映射：
- CMsiRNAdb 官网 browse.html / 官方下载 TSV 实测记法（ModMapper 使用 Trie 最长前缀匹配）
- FENNEC 论文 Methods 2.3.2（2'-F、2'-OMe、PS、GNA、vinylphosphonate、GalNAc 等）
- 对官方 TSV 记录中括号碱基基团（如 (Agn)/(Chd)/(VPmU)/[mG]）与 UNA 记法
  (AunA/UunA) 的解析规则来自官方 TSV 记法-序列逐位对齐推断，标记为 provisional。
内部简写（m/f/d/s/+ 等）标记为 Helix 约定；未知修饰保留原始 token 并标记待审核。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from nucleic import DICT_VERSION

# 真实 CMsiRNAdb TSV 中观测到的偶联核苷酸组：(-)hmpNA(A/C/G/U)
CONJUGATE_BASE_RE = re.compile(r"\([+-]\)hmpNA\(([AUGCTI])\)", re.IGNORECASE)

DICT_SOURCE_CMSIRNADB = "CMsiRNAdb browse.html + paper (BMC Bioinformatics 2026;27:33)"
DICT_SOURCE_FENNEC = "FENNEC bioRxiv v1 Methods 2.3.2"
DICT_SOURCE_HELIX = "Helix internal notation convention (not an official database field)"
DICT_SOURCE_INFERRED = "CMsiRNAdb notation grammar inferred from official TSV row alignment (provisional)"


@dataclass(frozen=True)
class ModTerm:
    raw_name: str
    standard_id: str
    category: str                 # sugar / base / backbone / terminal / conjugate / backbone_type / abasic
    synonyms: tuple[str, ...] = ()
    applicable_position: str = "any"
    rule_source: str = DICT_SOURCE_HELIX
    dict_version: str = DICT_VERSION
    review_status: str = "verified"   # verified / pending_review / provisional

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_name": self.raw_name, "standard_id": self.standard_id,
            "category": self.category, "synonyms": list(self.synonyms),
            "applicable_position": self.applicable_position,
            "rule_source": self.rule_source, "dict_version": self.dict_version,
            "review_status": self.review_status,
        }


def build_dictionary() -> list[ModTerm]:
    """内置词典；允许外部追加条目而不修改原始记录。"""
    terms: list[ModTerm] = []
    sugar = [
        ("2'-O-Methyladenosine", "2OMe_A", ("mA",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-Methyluridine", "2OMe_U", ("mU",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-Methylcytidine", "2OMe_C", ("mC",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-Methylguanosine", "2OMe_G", ("mG",), DICT_SOURCE_CMSIRNADB),
        ("2'-Fluoroadenosine", "2F_A", ("fA",), DICT_SOURCE_CMSIRNADB),
        ("2'-Fluorouridine", "2F_U", ("fU",), DICT_SOURCE_CMSIRNADB),
        ("2'-Fluorocytidine", "2F_C", ("fC",), DICT_SOURCE_CMSIRNADB),
        ("2'-Fluoroguanosine", "2F_G", ("fG",), DICT_SOURCE_CMSIRNADB),
        ("2'-Methoxyethyl adenosine", "2MOE_A", ("MOE-A",), DICT_SOURCE_CMSIRNADB),
        ("2'-Methoxyethyl cytidine", "2MOE_C", ("MOE-C",), DICT_SOURCE_CMSIRNADB),
        ("2'-Methoxyethyl uridine", "2MOE_U", ("MOE-U",), DICT_SOURCE_CMSIRNADB),
        ("2'-Methoxyethyl guanosine", "2MOE_G", ("MOE-G",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-hexadecyl adenosine", "2C16_A", ("C16-A",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-hexadecyl uridine", "2C16_U", ("C16-U",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-hexadecyl cytidine", "2C16_C", ("C16-C",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-hexadecyl guanosine", "2C16_G", ("C16-G",), DICT_SOURCE_CMSIRNADB),
        ("2'-O-N-Methylacetamide adenosine", "2NMA_A", (), DICT_SOURCE_CMSIRNADB),
        ("2'-O-N-Methylacetamide thymidine", "2NMA_T", (), DICT_SOURCE_CMSIRNADB),
        ("2'-O-N-Methylacetamide cytidine", "2NMA_C", (), DICT_SOURCE_CMSIRNADB),
        ("2'-O-N-Methylacetamide guanosine", "2NMA_G", (), DICT_SOURCE_CMSIRNADB),
        ("Locked Nucleic Acid in Adenosine monophosphate", "LNA_A", ("LNA-A",), DICT_SOURCE_CMSIRNADB),
        ("Locked Nucleic Acid in Cytidine monophosphate", "LNA_C", ("LNA-C",), DICT_SOURCE_CMSIRNADB),
        ("Locked Nucleic Acid in Guanosine monophosphate", "LNA_G", ("LNA-G",), DICT_SOURCE_CMSIRNADB),
        ("Locked Nucleic Acid in Thymidine monophosphate", "LNA_T", ("LNA-T",), DICT_SOURCE_CMSIRNADB),
        ("Adenosine modified with Unlocked Nucleic Acid", "UNA_A", ("UNA-A",), DICT_SOURCE_CMSIRNADB),
        ("Cytidine modified with Unlocked Nucleic Acid", "UNA_C", ("UNA-C",), DICT_SOURCE_CMSIRNADB),
        ("Guanosine modified with Unlocked Nucleic Acid", "UNA_G", ("UNA-G",), DICT_SOURCE_CMSIRNADB),
        ("Uridine modified with Unlocked Nucleic Acid", "UNA_U", ("UNA-U",), DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, src in sugar:
        terms.append(ModTerm(name, sid, "sugar", tuple(syn), "nucleotide_position", src))

    backbone = [
        ("Phosphorothioate", "PS", ("phosphorothioate", "3'-phosphorothioate", "s"), DICT_SOURCE_FENNEC),
        ("Vinylphosphonate", "VP", ("5'-Vinyl-(E)-phosphonate", "vinyl phosphonate"), DICT_SOURCE_FENNEC),
        ("2'-phosphate", "2P", (), DICT_SOURCE_FENNEC),
        ("Standard phosphate", "PO4", ("phosphodiester",), DICT_SOURCE_FENNEC),
        ("Adenosine-glycol nucleic acid", "GNA_A", (), DICT_SOURCE_CMSIRNADB),
        ("Cytidine-glycol nucleic acid", "GNA_C", (), DICT_SOURCE_CMSIRNADB),
        ("Guanosine-glycol nucleic acid", "GNA_G", (), DICT_SOURCE_CMSIRNADB),
        ("Uridine-glycol nucleic acid", "GNA_U", (), DICT_SOURCE_CMSIRNADB),
        ("Thymidine-glycol nucleic acid", "GNA_T", (), DICT_SOURCE_INFERRED),
        ("2'-Deoxy-3'-Phosphorothioate thymidine", "DNA_PS_T", ("dTs",), DICT_SOURCE_CMSIRNADB),
        ("Reverse deoxythymidine", "INV_dT", ("inverted dT",), DICT_SOURCE_CMSIRNADB),
        ("Reverse deoxyadenosine", "INV_dA", ("inverted dA",), DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, src in backbone:
        cat = "backbone_type" if sid.startswith("GNA") else "backbone"
        terms.append(ModTerm(name, sid, cat, tuple(syn), "inter_nucleotide_or_residue", src))

    for name, sid in [
        ("2'-O-Methylinosine", "2OMe_I"),
        ("3'-Thiophosphate-2'-O-Methylinosine", "2OMe_I_3TP"),
        ("(R)-2'-deoxy-2'-fluoro-4'-thioadenosine", "F4S_A"),
        ("(R)-2'-deoxy-2'-fluoro-4'-thiocytidine", "F4S_C"),
        ("(R)-2'-deoxy-2'-fluoro-4'-thioguanosine", "F4S_G"),
        ("(R)-2'-deoxy-2'-fluoro-4'-thio-5-methyluridine", "F4S_5mU"),
        ("(L)-α-threofuranosyl Uridine", "TNA_U"),
    ]:
        terms.append(ModTerm(name, sid, "base", (), "nucleotide_position", DICT_SOURCE_CMSIRNADB))

    special = [
        ("Abasic", "ABASIC", ("dSpacer",), "abasic", DICT_SOURCE_CMSIRNADB),
        ("Abasic-3'-Phosphorothioate", "ABASIC_PS", (), "abasic", DICT_SOURCE_CMSIRNADB),
        ("Inverted abasic", "INV_ABASIC", (), "abasic", DICT_SOURCE_CMSIRNADB),
        ("5'-Phosphate ribose", "5P_RIBOSE", (), "terminal", DICT_SOURCE_CMSIRNADB),
        ("GalNAc3-Phosphorothioate", "GALNAC_PS", ("GalNAc", "L96", "NAG0052"), "conjugate", DICT_SOURCE_CMSIRNADB),
        ("Targeting group-3'-Phosphorothioate", "TARGETING_PS", (), "conjugate", DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, cat, src in special:
        terms.append(ModTerm(name, sid, cat, tuple(syn), "terminal_or_attachment", src))

    generic = [
        ("2'-O-methyl", "2OMe", ("o-me", "2'-o-me"), DICT_SOURCE_FENNEC),
        ("2'-fluoro", "2F", ("2'-f",), DICT_SOURCE_FENNEC),
        ("2'-deoxy(DNA)", "DNA", ("deoxy",), DICT_SOURCE_FENNEC),
        ("2'-O-methoxyethyl", "2MOE", ("moe",), DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, src in generic:
        terms.append(ModTerm(name, sid, "sugar_or_backbone_type", tuple(syn),
                             "nucleotide_position", src, review_status="provisional"))

    internal = [
        ("m", "2OMe_PREFIX", "sugar", "prefix"),
        ("f", "2F_PREFIX", "sugar", "prefix"),
        ("d", "DNA_PREFIX", "backbone_type", "prefix"),
        ("ms", "2OMe_PS", "sugar+backbone", "token"),
        ("fs", "2F_PS", "sugar+backbone", "token"),
        ("s", "PS_SUFFIX", "backbone", "suffix"),
        ("+", "PS_SUFFIX", "backbone", "suffix"),
        ("*", "PS_SUFFIX", "backbone", "suffix"),
    ]
    for raw, sid, cat, kind in internal:
        terms.append(ModTerm(raw, sid, cat, (), f"notation_{kind}", DICT_SOURCE_HELIX,
                             review_status="provisional"))
    # 括号碱基基团解析规则（来自官方 TSV 记法-序列对齐推断，provisional）
    for base in "ACGU":
        terms.append(ModTerm(f"(-)hmpNA({base})", f"GALNAC_HMP_{base}", "conjugate", (),
                             "terminal_or_attachment", DICT_SOURCE_INFERRED, review_status="provisional"))
        terms.append(ModTerm(f"({base}gn)", f"GNA_{base}", "backbone_type", (),
                             "nucleotide_position", DICT_SOURCE_INFERRED, review_status="provisional"))
        terms.append(ModTerm(f"({base}hd)", f"HD_{base}", "sugar", (),
                             "nucleotide_position", DICT_SOURCE_INFERRED, review_status="provisional"))
        terms.append(ModTerm(f"({base}2p)", f"2P_{base}", "backbone", (),
                             "nucleotide_position", DICT_SOURCE_INFERRED, review_status="provisional"))
        terms.append(ModTerm(f"({base})", f"PAREN_{base}", "base", (),
                             "nucleotide_position", DICT_SOURCE_INFERRED, review_status="provisional"))
    terms.append(ModTerm("(Tgn)", "GNA_T", "backbone_type", (), "nucleotide_position",
                         DICT_SOURCE_INFERRED, review_status="provisional"))
    return terms


class Trie:
    """确定性最长前缀匹配树。"""

    def __init__(self, terms: list[ModTerm]):
        self.root: dict[str, Any] = {}
        self.longest: dict[str, ModTerm] = {}
        for term in terms:
            for key in (term.raw_name, *term.synonyms):
                key = key.strip()
                if not key:
                    continue
                self.longest[key.lower()] = term
                node = self.root
                for ch in key.lower():
                    node = node.setdefault(ch, {})
                node["$"] = term

    def match(self, text: str, start: int) -> tuple[ModTerm, int] | None:
        node = self.root
        best: tuple[ModTerm, int] | None = None
        for idx in range(start, len(text)):
            ch = text[idx].lower()
            if ch not in node:
                break
            node = node[ch]
            if "$" in node:
                best = (node["$"], idx + 1)
        return best


# ---- 统一 token 扫描：所有碱基还原与注释均来自同一分词结果 ----
_UNA_RE = re.compile(r"([AUGCT])unA")
_INV_D_RE = re.compile(r"\(invd([ATCGU])\)?", re.IGNORECASE)
_INVAB_RE = re.compile(r"\(invAb\)?", re.IGNORECASE)
_AB_TOKEN_RE = re.compile(r"Ab(?:s|[+*])?")
# 方括号/圆括号内带前缀标签的核苷酸（来自官方 TSV 对齐：(LNA-T)/(LNA-mC)/(GNA-A)/(UNA-U) 占一个碱基位）
_PAREN_LABELED_BASE_RE = re.compile(r"\(\s*(s?LNA|GNA|UNA|TNA)\s*[-_ ]?\s*(?:m\s*)?([AUGCTI])\s*\)", re.IGNORECASE)
# 5' 端环丙基膦酸酯前缀（官方记法 cPrp...，不占碱基位）
_CPRP_PREFIX_RE = re.compile(r"cPrp", re.IGNORECASE)
# 后缀 UNA 记法：(uUNA) 等占一个碱基位，碱基取 UNA 前的字母
_PAREN_UNA_SUFFIX_RE = re.compile(r"\(\s*([AUGCTI])\s*UNA\s*\)", re.IGNORECASE)
# 2'-O-甲基核苷缩写 (moc)/(mou)/(mog)/(moa)
_PAREN_MO_RE = re.compile(r"\(\s*mo([acgu])\s*\)", re.IGNORECASE)
# 方括号 GalNAc 偶联腺苷 [ademA-GalNAc]
_SQ_ADEM_RE = re.compile(r"\[\s*adem([AUGCT])\s*-\s*GalNAc\s*\]", re.IGNORECASE)
# 裸写的端基偶联标签前缀（官方 TSV 中无括号，如 NAG37s-IBs-），不占碱基位
_BARE_LABEL_RE = re.compile(r"NAG\d+(?:s-IBs-)?")
_PAREN_BASE_RE = re.compile(
    r"\(\s*(?:(?:VP|MOE|LNA|UNA)\s*)?(?:m|f|d)?\s*([AUGCTI])\s*(gn|hd|2p|p|s|\+|\*)?\s*\)",
    re.IGNORECASE)
_SQ_BASE_RE = re.compile(r"\[\s*(?:m|f|d)?\s*([AUGCTI])\s*(?:s|p|\+|\*)?\s*\]", re.IGNORECASE)
_SQ_PREFIX_RE = re.compile(r"\[[^\]\n]{1,40}\]")
_TOKEN_CHARS = set("AUGCTI")
# 官方 TSV 序列列末尾偶联字面注解（如 "(INVAB)"），属于结构标注而非核苷酸字母
_TERMINAL_PAREN_ANNOT_RE = re.compile(r"\((?:INVAB|INVD[ACGTU]?|INVABASE)\)$", re.IGNORECASE)
# 无碱基残基在 Helix 内部使用独立占位符 X，绝不与普通腺苷 A 混淆
ABASIC_BASE_SYMBOL = "X"


def normalize_official_sequence(seq: str, *, notation: str | None = None) -> str:
    """仅按官方字段有明确依据的规则规范化官方 TSV 序列列。

    - 去除末尾字面结构注解（如 "(INVAB)" / 末尾 "AB" 且记法含 invAb）；
    - 当修饰记法明确含 Ab（无碱基残基）时，把序列列字面占位 "AB" 映射为单个独立符号 X；
    - 不做任何 T/U 互换或末端 TT/UU 等价处理：末端碱基与糖环差异是真实化学差异。
    """
    s = "".join(seq.split()).upper()
    s = _TERMINAL_PAREN_ANNOT_RE.sub("", s)
    if notation:
        if _INVAB_RE.search(notation):
            s = re.sub(r"AB$", "", s)
        if re.search(r"Ab(?:s|[+*])?", notation):
            s = s.replace("AB", ABASIC_BASE_SYMBOL)
    return s


def _scan_notation(notation: str) -> Iterator[dict[str, Any]]:
    i = 0
    pos = 0
    n = len(notation)
    while i < n:
        ch = notation[i]
        if ch.isspace() or ch in "-'′’.*":
            # '.' 与独立 '*' 为官方 TSV 中常见的分隔符（如 mU*fC.mA 写法），不占碱基位
            i += 1
            continue
        # 0) 裸写的端基偶联标签（如 NAG37s-IBs-）或 5' 端基修饰前缀，不占碱基位
        m = _BARE_LABEL_RE.match(notation, i) or _CPRP_PREFIX_RE.match(notation, i)
        if m:
            yield {"kind": "conjugate_label", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": None, "plain": "", "position": pos}
            i = m.end()
            continue
        # 1) 偶联核苷酸组 (-)hmpNA(C)
        m = CONJUGATE_BASE_RE.match(notation, i)
        if m:
            pos += 1
            yield {"kind": "conjugate", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": m.group(1).upper(), "plain": m.group(1).upper(),
                   "position": pos, "code": "GALNAC_HMP_" + m.group(1).upper()}
            i = m.end()
            continue
        # 2) 反向脱氧核苷酸 (invdT)/(invdT 缺失右括号
        m = _INV_D_RE.match(notation, i)
        if m:
            base = m.group(1).upper().replace("U", "T")
            pos += 1
            yield {"kind": "inv_base", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": base, "plain": base, "position": pos,
                   "code": "INV_d" + base}
            i = m.end()
            continue
        # 3) 反向无碱基 (invAb)
        m = _INVAB_RE.match(notation, i)
        if m:
            yield {"kind": "abasic", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": None, "plain": "", "position": pos, "code": "INV_ABASIC"}
            i = m.end()
            continue
        # 4) UNA 记法 Base+unA（如 AunA/UunA；来自官方 TSV 对齐）
        m = _UNA_RE.match(notation, i)
        if m:
            base = m.group(1).upper()
            pos += 1
            yield {"kind": "base_group", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": base, "plain": base, "position": pos, "code": "UNA_" + base}
            i = m.end()
            continue
        # 5) 无碱基 Ab：内部语义上以独立占位符 X 表示，严禁与普通 A 碱基混同
        if notation.startswith("Ab", i):
            m = _AB_TOKEN_RE.match(notation, i)
            pos += 1
            yield {"kind": "abasic", "raw": m.group(0), "start": i, "end": m.end(),
                   "base": None, "plain": ABASIC_BASE_SYMBOL, "position": pos, "code": "ABASIC"}
            i = m.end()
            continue
        # 6) 括号结构：先整体取出（含未闭合到行尾），再分类
        if ch == "(":
            depth = 0
            j = i
            while j < n:
                if notation[j] == "(":
                    depth += 1
                elif notation[j] == ")":
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
                j += 1
            token = notation[i:j]
            m = _PAREN_LABELED_BASE_RE.fullmatch(token)
            if m:
                label = m.group(1).upper()
                base = m.group(2).upper()
                pos += 1
                yield {"kind": "base_group", "raw": token, "start": i, "end": j,
                       "base": base, "plain": base, "position": pos, "code": f"{label}_{base}",
                       "category": "backbone_type" if label in ("GNA", "TNA") else "sugar"}
                i = j
                continue
            m = _PAREN_UNA_SUFFIX_RE.fullmatch(token)
            if m:
                base = m.group(1).upper()
                pos += 1
                yield {"kind": "base_group", "raw": token, "start": i, "end": j,
                       "base": base, "plain": base, "position": pos, "code": f"UNA_{base}"}
                i = j
                continue
            m = _PAREN_MO_RE.fullmatch(token)
            if m:
                base = m.group(1).upper()
                pos += 1
                yield {"kind": "base_group", "raw": token, "start": i, "end": j,
                       "base": base, "plain": base, "position": pos, "code": f"2OMe_{base}"}
                i = j
                continue
            m = _PAREN_BASE_RE.fullmatch(token)
            if m:
                base = m.group(1).upper()
                suffix = (m.group(2) or "").lower()
                pos += 1
                code = {"gn": f"GNA_{base}", "hd": f"HD_{base}", "2p": f"2P_{base}",
                        "p": f"2P_{base}", "s": f"2OMe_{base}" if base != "T" else "DNA_PS_T"}.get(
                    suffix, f"PAREN_{base}")
                yield {"kind": "base_group", "raw": token, "start": i, "end": j,
                       "base": base, "plain": base, "position": pos, "code": code,
                       "category": "sugar_or_base_modified"}
            else:
                yield {"kind": "unknown_group", "raw": token, "start": i, "end": j,
                       "base": None, "plain": "", "position": pos,
                       "reason": "bracketed_group_not_in_dictionary"}
            i = j
            continue
        # 7) 方括号结构
        if ch == "[":
            m = _SQ_PREFIX_RE.match(notation, i)
            if m:
                token = m.group(0)
                am = _SQ_ADEM_RE.fullmatch(token)
                if am:
                    base = am.group(1).upper()
                    pos += 1
                    yield {"kind": "base_group", "raw": token, "start": i, "end": m.end(),
                           "base": base, "plain": base, "position": pos, "code": f"2OMe_{base}"}
                    i = m.end()
                    continue
                bm = _SQ_BASE_RE.fullmatch(token)
                if bm:
                    base = bm.group(1).upper()
                    pos += 1
                    yield {"kind": "base_group", "raw": token, "start": i, "end": m.end(),
                           "base": base, "plain": base, "position": pos, "code": f"2OMe_{base}"}
                    i = m.end()
                    continue
                nxt = notation[m.end()] if m.end() < n else ""
                if nxt and nxt.upper() in _TOKEN_CHARS:
                    pos += 1
                    yield {"kind": "base_group", "raw": token + nxt, "start": i,
                           "end": m.end() + 1, "base": nxt.upper(), "plain": nxt.upper(),
                           "position": pos, "code": "BRACKET_" + nxt.upper()}
                    i = m.end() + 1
                    continue
                yield {"kind": "unknown_group", "raw": token, "start": i, "end": m.end(),
                       "base": None, "plain": "", "position": pos,
                       "reason": "square_bracket_group_not_in_dictionary"}
                i = m.end()
                continue
        # 8) 单核苷酸 token：前缀修饰 + 碱基 + 后修饰/硫代后缀
        tok = _match_core_at(notation, i)
        if tok:
            base, mods, end, raw_base = tok
            pos += 1
            plain = base
            yield {"kind": "nucleotide", "raw": notation[i:end], "start": i, "end": end,
                   "base": base, "plain": plain, "position": pos, "mods": mods,
                   "raw_base": raw_base}
            i = end
            continue
        yield {"kind": "unknown_char", "raw": ch, "start": i, "end": i + 1,
               "base": None, "plain": "", "position": pos, "reason": "unrecognized_symbol"}
        i += 1


def _match_core_at(text: str, start: int) -> tuple[str, list[str], int, str] | None:
    chunk = text[start:start + 16]
    idx = 0
    prefix = ""
    while idx < len(chunk) and chunk[idx].lower() in "mfd":
        prefix += chunk[idx].lower()
        idx += 1
    if idx >= len(chunk):
        return None
    raw_base = chunk[idx]
    base = raw_base.upper()
    if base not in _TOKEN_CHARS:
        return None
    idx += 1
    post = ""
    while idx < len(chunk):
        ch = chunk[idx]
        if ch == "M" or ch == "f":
            # 官方 TSV 实测：f / M 作为后缀（Af、Ufs、TMs），m 多为前缀（mC mA）
            post += ch
            idx += 1
            continue
        if ch in "md":
            # 前缀优先：若后接碱基，则留给下一个核苷酸作前缀（mC、dT）
            if idx + 1 < len(chunk) and chunk[idx + 1].upper() in _TOKEN_CHARS:
                break
            post += ch
            idx += 1
            continue
        break
    suffix = ""
    while idx < len(chunk) and chunk[idx] in "s+*":
        suffix += chunk[idx]
        idx += 1
    mods: list[str] = []
    if raw_base.islower():
        mods.append("2'-O-methyl")
    letters = prefix + post
    if "m" in letters and "2'-O-methyl" not in mods:
        mods.append("2'-O-methyl")
    if "f" in letters:
        mods.append("2'-fluoro")
    if "d" in letters:
        mods.append("2'-deoxy(DNA)")
    if "M" in letters:
        mods.append("2'-O-methoxyethyl")
    unknown = letters.replace("m", "").replace("f", "").replace("d", "").replace("M", "")
    if unknown:
        mods.append(f"unknown_modifier_letter:{unknown}")
    if suffix:
        mods.append("phosphorothioate")
    return base, mods, start + idx, raw_base


# 核苷酸 token 的修饰词映射到词典 token 条目，保持类别口径（sugar / backbone）与旧版一致
_MOD_TERM_ALIASES = {
    "2'-O-methyl": "m",
    "2'-fluoro": "f",
    "2'-deoxy(DNA)": "d",
    "2'-O-methoxyethyl": "2'-O-methoxyethyl",
    "phosphorothioate": "s",
}


def _synthetic_term(code: str, raw: str, category: str, source: str,
                    review: str = "provisional") -> ModTerm:
    return ModTerm(raw, code, category, (), "nucleotide_position", source,
                   DICT_VERSION, review)


@dataclass
class ModificationParser:
    """统一分词的修饰解析器；输出与原始字符范围一一对应的位置注释。"""

    terms: list[ModTerm] = field(default_factory=build_dictionary)
    version: str = DICT_VERSION

    def __post_init__(self) -> None:
        self.trie = Trie(self.terms)
        self.exact = self.trie.longest

    def scan(self, notation: str) -> list[dict[str, Any]]:
        return list(_scan_notation(notation or ""))

    def parse_notation(
        self,
        notation: str,
        plain_sequence: str | None = None,
        *,
        direction: str = "5_to_3",
    ) -> dict[str, Any]:
        """解析修饰记法；返回逐位置注释、未知 token 与覆盖核对结果。"""
        if not notation:
            return {"annotations": [], "unknowns": [], "coverage": "empty", "dict_version": self.version,
                    "status": "empty", "plain_bases": "", "tokens": []}
        annotations: list[dict[str, Any]] = []
        unknowns: list[dict[str, Any]] = []
        plain_parts: list[str] = []
        tokens: list[dict[str, Any]] = []
        for ev in _scan_notation(notation):
            tokens.append(ev)
            plain_parts.append(ev.get("plain") or "")
            kind = ev["kind"]
            if kind == "unknown_group":
                unknowns.append({"raw_token": ev["raw"], "start": ev["start"], "end": ev["end"],
                                 "reason": ev.get("reason", "bracketed_group_not_in_dictionary")})
            elif kind == "unknown_char":
                unknowns.append({"raw_token": ev["raw"], "start": ev["start"], "end": ev["end"],
                                 "reason": ev.get("reason", "unrecognized_symbol")})
            elif kind in ("conjugate", "inv_base", "abasic"):
                category = {"conjugate": "conjugate", "inv_base": "terminal", "abasic": "abasic"}[kind]
                raw = ev["raw"]
                key = raw.strip().lower()
                term = self.exact.get(key)
                if term is None:
                    term = _synthetic_term(ev["code"], raw, category, DICT_SOURCE_INFERRED)
                coord = "terminal_or_attachment" if kind == "conjugate" else "nucleotide_position"
                annotations.append(self._annotation(term, raw, ev["start"], ev["end"],
                                                    ev["position"], coord, ev.get("base")))
            elif kind == "base_group":
                raw = ev["raw"]
                key = raw.strip().lower()
                term = self.exact.get(key)
                if term is None:
                    term = _synthetic_term(ev["code"], raw, ev.get("category", "sugar_or_base_modified"),
                                           DICT_SOURCE_INFERRED)
                annotations.append(self._annotation(term, raw, ev["start"], ev["end"],
                                                    ev["position"], "nucleotide_position", ev.get("base")))
            elif kind == "nucleotide":
                base = ev["base"]
                for mod in ev.get("mods") or []:
                    term = self.exact.get(_MOD_TERM_ALIASES.get(mod, mod).lower())
                    if term is None:
                        term = ModTerm(mod, mod.upper().replace("-", "_").replace(" ", "_"),
                                       "unknown", (), "nucleotide_position", DICT_SOURCE_HELIX,
                                       DICT_VERSION, "pending_review")
                    coordinate = "inter_nucleotide" if term.category == "backbone" else "nucleotide_position"
                    pos = ev["position"] if coordinate == "nucleotide_position" else max(1, ev["position"] - 1)
                    annotations.append(self._annotation(term, ev["raw"], ev["start"], ev["end"],
                                                        pos, coordinate, base))
        plain_bases = "".join(plain_parts)
        if plain_sequence is not None:
            coverage = "match" if plain_bases.upper() == plain_sequence.upper().replace(" ", "") else "mismatch"
        else:
            coverage = "not_checked"
        status = "parsed" if not unknowns and coverage != "mismatch" else "needs_review"
        return {
            "annotations": annotations, "unknowns": unknowns, "plain_bases": plain_bases,
            "coverage": coverage, "dict_version": self.version, "status": status,
            "tokens": tokens,
        }

    @staticmethod
    def _extract_plain_bases(notation: str) -> str:
        """与 parse_notation 共用同一分词器，避免未知括号内字母被误计为碱基。"""
        return "".join((ev.get("plain") or "") for ev in _scan_notation(notation or ""))

    @staticmethod
    def _annotation(term: ModTerm, token: str, start: int, end: int,
                    position: int | None, coordinate: str, base: str | None = None) -> dict[str, Any]:
        return {
            "raw_token": token, "token_start": start, "token_end": end,
            "base": base, "standard_code": term.standard_id, "category": term.category,
            "coordinate_type": coordinate, "position": position,
            "dict_version": term.dict_version, "rule_source": term.rule_source,
            "review_status": term.review_status,
        }
