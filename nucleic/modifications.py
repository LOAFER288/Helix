"""B3：可扩展化学修饰词典与 Trie 最长前缀规则解析。

词典条目来自两类已核实资料，并显式标注来源，不编造官方映射：
- CMsiRNAdb 官网 browse.html / 官网下载 TSV（ModMapper 使用 Trie 最长前缀匹配）
- FENNEC 论文 Methods 2.3.2（2'-F、2'-OMe、PS、GNA、vinylphosphonate、GalNAc 等术语）
内部简写（m/f/d/s/+ 等）标记为 Helix 约定，并绑定词典版本与审核状态。
未知修饰保留原始 token 并标记待审核，不使用 LLM 编造映射。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import re

from nucleic import DICT_VERSION

# 真实 CMsiRNAdb TSV 中观测到的偶联核苷酸组：(-)hmpNA(A/C/G/U)
# 括号内碱基与官方展开序列中对应位置的核苷酸一致；此为基于官方 TSV 对齐的 Helix 候选规则（provisional）
CONJUGATE_BASE_RE = re.compile(r"\([+-]\)hmpNA\(([AUGCTI])\)", re.IGNORECASE)

DICT_SOURCE_CMSIRNADB = "CMsiRNAdb browse.html + paper (BMC Bioinformatics 2026;27:33)"
DICT_SOURCE_FENNEC = "FENNEC bioRxiv v1 Methods 2.3.2"
DICT_SOURCE_HELIX = "Helix internal notation convention (not an official database field)"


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
    # 1) 碱基糖环修饰（与 CMsiRNAdb 官网修饰类型表核对）
    sugar = [
        ("2'-O-Methyladenosine", "2OMe_A", ("mA", "mC?no"), DICT_SOURCE_CMSIRNADB),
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

    # 2) 骨架与核苷酸类型
    backbone = [
        ("Phosphorothioate", "PS", ("phosphorothioate", "3'-phosphorothioate", "s"), DICT_SOURCE_FENNEC),
        ("Vinylphosphonate", "VP", ("5'-Vinyl-(E)-phosphonate", "vinyl phosphonate"), DICT_SOURCE_FENNEC),
        ("2'-phosphate", "2P", (), DICT_SOURCE_FENNEC),
        ("Standard phosphate", "PO4", ("phosphodiester",), DICT_SOURCE_FENNEC),
        ("Adenosine-glycol nucleic acid", "GNA_A", (), DICT_SOURCE_CMSIRNADB),
        ("Cytidine-glycol nucleic acid", "GNA_C", (), DICT_SOURCE_CMSIRNADB),
        ("Guanosine-glycol nucleic acid", "GNA_G", (), DICT_SOURCE_CMSIRNADB),
        ("Uridine-glycol nucleic acid", "GNA_U", (), DICT_SOURCE_CMSIRNADB),
        ("2'-Deoxy-3'-Phosphorothioate thymidine", "DNA_PS_T", ("dTs",), DICT_SOURCE_CMSIRNADB),
        ("Reverse deoxythymidine", "INV_dT", ("inverted dT",), DICT_SOURCE_CMSIRNADB),
        ("Reverse deoxyadenosine", "INV_dA", ("inverted dA",), DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, src in backbone:
        cat = "backbone_type" if sid.startswith("GNA") else "backbone"
        terms.append(ModTerm(name, sid, cat, tuple(syn), "inter_nucleotide_or_residue", src))

    # 3) 碱基修饰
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

    # 4) 无碱基位点与末端/偶联物
    special = [
        ("Abasic", "ABASIC", (" ", "dSpacer"), "abasic", DICT_SOURCE_CMSIRNADB),
        ("Abasic-3'-Phosphorothioate", "ABASIC_PS", (), "abasic", DICT_SOURCE_CMSIRNADB),
        ("Inverted abasic", "INV_ABASIC", (), "abasic", DICT_SOURCE_CMSIRNADB),
        ("5'-Phosphate ribose", "5P_RIBOSE", (), "terminal", DICT_SOURCE_CMSIRNADB),
        ("GalNAc3-Phosphorothioate", "GALNAC_PS", ("GalNAc", "L96", "NAG0052"), "conjugate", DICT_SOURCE_CMSIRNADB),
        ("Targeting group-3'-Phosphorothioate", "TARGETING_PS", (), "conjugate", DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, cat, src in special:
        terms.append(ModTerm(name, sid, cat, tuple(syn), "terminal_or_attachment", src))

    # 4b) 不依赖碱基的通用修饰类别（来自 FENNEC 2.3.2 编码维度）
    generic = [
        ("2'-O-methyl", "2OMe", ("o-me", "2'-o-me"), DICT_SOURCE_FENNEC),
        ("2'-fluoro", "2F", ("2'-f",), DICT_SOURCE_FENNEC),
        ("2'-deoxy(DNA)", "DNA", ("deoxy",), DICT_SOURCE_FENNEC),
        ("2'-O-methoxyethyl", "2MOE", ("moe",), DICT_SOURCE_CMSIRNADB),
    ]
    for name, sid, syn, src in generic:
        terms.append(ModTerm(name, sid, "sugar_or_backbone_type", tuple(syn),
                             "nucleotide_position", src, review_status="provisional"))

    # 5) Helix 内部简写映射（明确标注非官方字段，作为候选解析，保留复核状态）
    internal = [
        ("m", "2OMe_PREFIX", "sugar", "prefix"),
        ("f", "2F_PREFIX", "sugar", "prefix"),
        ("d", "DNA_PREFIX", "backbone_type", "prefix"),
        ("ms", "2OMe_PS", "sugar+backbone", "token"),
        ("fs", "2F_PS", "sugar+backbone", "token"),
        ("s", "PS_SUFFIX", "backbone", "suffix"),
        ("+", "PS_SUFFIX", "backbone", "suffix"),
        ("*", "PS_SUFFIX", "backbone", "suffix"),
        ("(+)hmpNA(C)", "GALNAC_HMP", "conjugate", "group"),
        ("(-)hmpNA(C)", "GALNAC_HMP", "conjugate", "group"),
    ]
    for base in "ACGU":
        terms.append(ModTerm(f"(-)hmpNA({base})", f"GALNAC_HMP_{base}", "conjugate", (),
                             "terminal_or_attachment", DICT_SOURCE_HELIX, review_status="provisional"))
    for raw, sid, cat, kind in internal:
        terms.append(ModTerm(raw, sid, cat, (), f"notation_{kind}", DICT_SOURCE_HELIX,
                             review_status="provisional"))
    return terms


class Trie:
    """确定性最长前缀匹配树。"""

    def __init__(self, terms: list[ModTerm]):
        self.root: dict[str, Any] = {}
        self.longest: dict[str, ModTerm] = {}
        for term in terms:
            candidates = [term.raw_name, *term.synonyms]
            for key in candidates:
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


@dataclass
class ModificationParser:
    """Trie + 括号正则组合解析器；输出位置与原始字符范围对应关系。"""

    terms: list[ModTerm] = field(default_factory=build_dictionary)
    version: str = DICT_VERSION

    def __post_init__(self) -> None:
        self.trie = Trie(self.terms)
        self.exact = self.trie.longest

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
                    "status": "empty", "plain_bases": ""}
        annotations: list[dict[str, Any]] = []
        unknowns: list[dict[str, Any]] = []
        i = 0
        position = 0
        while i < len(notation):
            ch = notation[i]
            if ch.isspace():
                i += 1
                continue
            if ch in "-'′’/5'3'":
                i += 1
                continue
            # 偶联核苷酸组优先整体识别（括号内碱基计入展开序列）
            conj = CONJUGATE_BASE_RE.match(notation, i)
            if conj:
                token = conj.group(0)
                position += 1
                term = self.exact.get(token.lower())
                if term is None:
                    term = ModTerm(token, "GALNAC_HMP", "conjugate", (),
                                   "terminal_or_attachment", DICT_SOURCE_HELIX,
                                   review_status="provisional")
                annotations.append(self._annotation(term, token, i, conj.end(),
                                                    position, "terminal_or_attachment",
                                                    conj.group(1).upper()))
                i = conj.end()
                continue
            # 括号结构优先整体识别
            if ch == "(":
                depth = 0
                j = i
                while j < len(notation):
                    if notation[j] == "(":
                        depth += 1
                    elif notation[j] == ")":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
                token = notation[i:j]
                term = self.exact.get(token.strip().lower())
                if term and term.category == "conjugate":
                    annotations.append(self._annotation(term, token, i, j, position, "terminal_or_attachment"))
                else:
                    unknowns.append({"raw_token": token, "start": i, "end": j,
                                     "reason": "bracketed_group_not_in_dictionary"})
                i = j
                continue
            # 先尝试整词（CMsiRNAdb 修饰全称）
            matched = self.trie.match(notation, i)
            if matched and len(matched[0].raw_name) >= 8 and matched[0].category != "unknown":
                term, end = matched
                annotations.append(self._annotation(term, notation[i:end], i, end, position, term.applicable_position))
                i = end
                continue
            # 单核苷酸 token：前缀修饰 + 碱基 + 可选硫代后缀
            m = self._match_nucleotide_token(notation, i)
            if m:
                token, base, mods, end = m
                position += 1
                for mod in mods:
                    term = self.exact.get(mod.lower())
                    if term is None:
                        term = ModTerm(mod, mod.upper().replace("-", "_"), "unknown", (),
                                       "nucleotide_position", DICT_SOURCE_HELIX, review_status="pending_review")
                    coordinate = "inter_nucleotide" if term.category == "backbone" else "nucleotide_position"
                    pos = position if coordinate == "nucleotide_position" else max(1, position - 1)
                    annotations.append(self._annotation(term, token, i, end, pos, coordinate, base))
                i = end
                continue
            # 词典前缀匹配（如 GalNAc）
            if matched:
                term, end = matched
                annotations.append(self._annotation(term, notation[i:end], i, end, position, term.applicable_position))
                i = end
                continue
            unknowns.append({"raw_token": ch, "start": i, "end": i + 1, "reason": "unrecognized_symbol"})
            i += 1

        plain_bases = self._extract_plain_bases(notation)
        if plain_sequence is not None:
            coverage = "match" if plain_bases.upper() == plain_sequence.upper().replace(" ", "") else "mismatch"
        else:
            coverage = "not_checked"
        status = "parsed" if not unknowns and coverage != "mismatch" else "needs_review"
        return {
            "annotations": annotations, "unknowns": unknowns, "plain_bases": plain_bases,
            "coverage": coverage, "dict_version": self.version, "status": status,
        }

    @staticmethod
    def _extract_plain_bases(notation: str) -> str:
        """按核苷酸 token 还原碱基串；偶联组括号内碱基计入，其余括号不计入。"""
        out: list[str] = []
        parser = ModificationParser._match_nucleotide_token
        i = 0
        while i < len(notation):
            conj = CONJUGATE_BASE_RE.match(notation, i)
            if conj:
                out.append(conj.group(1).upper())
                i = conj.end()
                continue
            m = parser(notation, i)
            if m and m[1]:
                out.append(m[1].upper())
                i = m[3]
            else:
                i += 1
        return "".join(out)

    @staticmethod
    def _match_nucleotide_token(text: str, start: int) -> tuple[str, str, list[str], int] | None:
        """匹配标准简写核苷酸 token，如 mCs、fU、dT、A+。"""
        # 括号包裹的修饰碱基 (mU)
        if text[start] == "(":
            j = text.find(")", start + 1)
            if j != -1 and j - start <= 20:
                inner = text[start + 1:j]
                core = ModificationParser._match_core(inner)
                if core:
                    base, mods, consumed = core
                    return text[start:j + 1], base, mods, j + 1
            return None
        core = ModificationParser._match_core(text[start:start + 12])
        if not core:
            return None
        base, mods, consumed = core
        end = start + consumed
        return text[start:end], base, mods, end

    @staticmethod
    def _match_core(chunk: str) -> tuple[str, list[str], int] | None:
        if not chunk:
            return None
        prefix = ""
        idx = 0
        while idx < len(chunk) and chunk[idx].lower() in "mfd":
            prefix += chunk[idx].lower()
            idx += 1
        if idx >= len(chunk):
            return None
        base = chunk[idx].upper()
        if base not in "AUGCTI":
            return None
        idx += 1
        # 后修饰字母（CMsiRNAdb 习惯如 Cms = 2'-OMe + PS；标准如 mCs）
        post = ""
        while idx < len(chunk) and chunk[idx].lower() in "mfd":
            post += chunk[idx].lower()
            idx += 1
        suffix = ""
        while idx < len(chunk) and chunk[idx] in "s+*":
            suffix += chunk[idx]
            idx += 1
        all_mods = prefix + post
        mods: list[str] = []
        if all_mods:
            if "m" in all_mods:
                mods.append("2'-O-methyl")
            if "f" in all_mods:
                mods.append("2'-fluoro")
            if "d" in all_mods:
                mods.append("2'-deoxy(DNA)")
            unknown_letter = all_mods.strip("mfd")
            if unknown_letter:
                mods.append(f"unknown_modifier_letter:{unknown_letter}")
        if suffix:
            mods.append("phosphorothioate")
        return base, mods, idx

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
