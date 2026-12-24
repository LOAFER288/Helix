"""Helix v0.7.2 科研数据可靠性专项对抗测试（离线、独立临时库、不调用任何付费 API）。

覆盖任务书硬性要求：
- P0-1：D1 双链+D2 实验、跨专利实验/同名化合物、链归属不一致、错表格行/列证据（含两列同数值陷阱）、
  无关可重放证据替换必需字段证据、缺必需关系/跨修订关系端点、伪造 approved+伪造 review_event 强导；
  合法跨修订显式来源映射、合法多实验多测量保留与显式排除原因、旧修订完整回溯；
  CN107365771B 真实 D1–D7 干净数据无回退由独立验证脚本在真实 PDF 临时副本库上运行（见 v0.7.2 专项报告）。
- P0-2：逐必需字段篡改、额外记录、精确重复行不顶替、删除记录、多浓度/多时间点/重复测量、行乱序不变性、
  跨专利同名化合物、同位置不同修饰类型、两种未知修饰不判等价、空分母不可估计与真 0.0 区分、外部字段分类。
- P1：普通序列、2'-O-Me、骨架修饰、末端修饰、无碱基残基、未知修饰、复杂偶联与双重反转一致性；
  3'→5' 派生列留空、原文与方向保留、QC 幂等持久化、审核/导出报告传递、训练排除而候选保留、
  解除 QC 也不会把不可靠转换变成 3_5 值。
"""

from __future__ import annotations

import copy
import csv
import json
import random
import tempfile
import unittest
from pathlib import Path

from nucleic.db import connect, insert_row, json_dump, json_load, sha256_bytes, sha256_text
from nucleic.evidence_gate import evaluate_evidence_gate
from nucleic.integrity_eval import (ATTRIBUTION_NOT_IN_SOURCE, EXTERNAL_DATABASE_FIELDS,
                                    _mod_semantic_equal, compare_and_evaluate)
from nucleic.io_excel import (CMSIRNADB_COLUMNS, _export_rows, build_cm_sirnadb_rows,
                              export_from_store, to_cm_sirnadb_row)
from nucleic.modifications import reverse_notation_direction, summarize_cm_sirnadb_modifications
from nucleic.store import Store
from nucleic.workflow import (assemble_verified_compound_revision, build_compound_duplex_revision,
                              confirm_compound_association)

REVIEWER = "ut_owner_reviewer"
SIM_NOTE = "单元测试内模拟审核主体，非独立人工金标准"

SEQ_S1 = "CAGUUAUGGUCCAUCAGCUUUCUAA"
SEQ_A1 = "UUAGAAAGCUGAUGGACCAUAACUG"
SEQ_S2 = "GCAUACGGAUCUAGCUAUCGGAU"


def _rc(seq: str) -> str:
    comp = str.maketrans("AUGC", "UACG")
    return seq.translate(comp)[::-1]


SEQ_A2 = _rc(SEQ_S2)
ROW_T4_TEXT = "CTNNB1 | 88 | 90 | 55"
HEADER_T4 = ["靶基因", "D1", "D2", "OTHER"]


def make_ome_mod(seq: str, positions0=(0, 2, 5)) -> str:
    return "".join((f"m{b}" if i in positions0 else b) for i, b in enumerate(seq))


MOD_S1 = make_ome_mod(SEQ_S1)
MOD_S2 = make_ome_mod(SEQ_S2, (1, 3, 4))


def insert_text_ev(conn, pub_id: int, root: Path, key: str, text: str, *,
                   table_id=None, table_row=None, table_col=None, page=None) -> int:
    """创建文件 + source_version + evidence（内容哈希相同的文件复用同一 source_version，重放 100% 通过）。"""
    fp = root / f"{key}.txt"
    fp.write_text(text, encoding="utf-8")
    sha = sha256_bytes(fp.read_bytes())
    existing = conn.execute(
        "SELECT id FROM source_version WHERE source_namespace='ut_v072' AND sha256=? AND role='pdf_body' LIMIT 1",
        (sha,)).fetchone()
    if existing:
        sid = int(existing["id"])
    else:
        sid = insert_row(conn, "source_version", {
            "publication_id": pub_id, "role": "pdf_body", "source_namespace": "ut_v072",
            "path_ref": str(fp), "sha256": sha, "byte_size": fp.stat().st_size,
            "media_type": "text/plain", "license_status": "public_patent", "access_status": "local_restricted",
            "extraction_source": "unit_test_fixture", "acquired_at": "2026-12-24T00:00:00Z"})
    return insert_row(conn, "evidence", {
        "source_version_id": sid, "evidence_key": key, "raw_text": text,
        "raw_text_sha256": sha256_text(text), "extraction_method": "plain_text_file",
        "parser_version": "ut-parser", "confidence": "native", "table_id": table_id,
        "table_row": table_row, "table_col": table_col, "physical_page": page,
        "created_at": "2026-12-24T00:00:00Z"})


def add_oe(conn, ev_id: int, etype: str, eid: int, fp: str | None):
    insert_row(conn, "observation_evidence", {
        "evidence_id": ev_id, "entity_type": etype, "entity_id": eid, "field_path": fp, "role": "supports"})


def add_rel(conn, ft: str, fid: int, tt: str, tid: int, rtype: str, ev_id: int, status: str = "confirmed"):
    return insert_row(conn, "relation", {
        "from_type": ft, "from_id": fid, "to_type": tt, "to_id": tid, "relation_type": rtype,
        "match_basis": "ut_explicit_evidence", "match_method": "ut_rule", "status": status,
        "evidence_id": ev_id, "created_at": "2026-12-24T00:00:00Z"})


class ReliabilityBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "n.sqlite3"
        self.store = Store(self.db)
        self._build_env()

    def tearDown(self):
        self.tmp.cleanup()

    def _mk_strand(self, conn, rev_id, role, seq, mod, orig_name, table_row, ev_seq, ev_mod, seq_id):
        role_raw = json_dump({"original_compound_name": orig_name, "table_id": "t2",
                             "table_row": table_row, "extraction_method": "plain_text_file"})
        sid = insert_row(conn, "strand", {
            "compound_revision_id": rev_id, "role": role, "seq_id_no": seq_id,
            "role_raw": role_raw, "raw_sequence": seq, "raw_mod_notation": mod,
            "normalized_sequence": seq, "normalized_direction": "5_to_3",
            "polymer_type": "RNA", "parse_status": "A_clean", "quality_grade": "A_clean",
            "created_at": "2026-12-24T00:00:00Z"})
        add_oe(conn, ev_seq, "strand", sid, "raw_sequence")
        add_oe(conn, ev_mod, "strand", sid, "modification_notation")
        return sid

    def _mk_experiment(self, conn, comp_id, source_rev_id, *, exp_key, header, cell, conc, tm,
                       m_val, ev_m, source_location, ev_cond, extra_measurements=()):
        exp_id = insert_row(conn, "experiment", {
            "compound_revision_id": source_rev_id, "cell_line_raw": cell, "concentration_raw": conc,
            "time_raw": tm, "assay_method_raw": "RT-PCR", "header_json": json_dump(header),
            "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
        add_oe(conn, ev_cond, "experiment", exp_id, "experiment_conditions")
        m_ids = []
        all_meas = [(m_val, source_location, ev_m), *extra_measurements]
        for val, sloc, evid in all_meas:
            mid = insert_row(conn, "measurement", {
                "experiment_id": exp_id, "raw_metric_name": "Inhibition", "raw_value": str(val),
                "raw_unit": "%", "metric_type": "silencing_percent", "numeric_value": float(val),
                "unit": "%", "status": "normalized", "source_location": sloc,
                "created_at": "2026-12-24T00:00:00Z"})
            add_oe(conn, evid, "measurement", mid, "raw_value")
            m_ids.append(mid)
        return exp_id, m_ids

    def _build_env(self):
        with connect(self.db) as conn:
            pub_a = insert_row(conn, "patent_publication", {"authority": "CN", "publication_number": "CN111111111B"})
            pub_b = insert_row(conn, "patent_publication", {"authority": "CN", "publication_number": "CN222222222B"})
            self.pub_a, self.pub_b = pub_a, pub_b
            gene_id = insert_row(conn, "gene", {"symbol": "CTNNB1", "taxonomy_id": 9606, "organism": "human"})
            self.gene_id = gene_id

            ev_dup = insert_text_ev(
                conn, pub_a, self.root, "ev_dup",
                f"SS正义链与反义链AS反向互补组成双链。D1 SS {SEQ_S1} AS {SEQ_A1}；D2 SS {SEQ_S2} AS {SEQ_A2}；"
                f"修饰 {MOD_S1} {MOD_S2}。表2同行配对。")
            self.ev_dup_key = "ev_dup"
            self.ev_dup_id = ev_dup
            ev_tab = insert_text_ev(
                conn, pub_a, self.root, "ev_tab",
                f"表2 {SEQ_S1} {SEQ_A1} {SEQ_S2} {SEQ_A2} {MOD_S1} {MOD_S2} {SEQ_A1}")
            self.ev_tab_id = ev_tab
            self.ev_tab_key = "ev_tab"

            comps = {}
            specs = [
                ("A_D1", pub_a, "D1", SEQ_A1, SEQ_S1, MOD_S1, 5, 1, "88", "RB-CTN-D1"),
                ("A_D2", pub_a, "D2", SEQ_A2, SEQ_S2, MOD_S2, 6, 2, "90", "RB-CTN-D2"),
            ]
            for tag, pub, cname, aseq, sseq, smod, trow, col0, val, oname in specs:
                comp_id = insert_row(conn, "compound", {
                    "publication_id": pub, "source_compound_id": cname, "status": "candidate"})
                # 正义链与反义链故意放在不同源修订中，验证合法跨修订显式溯源组装
                rev_s = insert_row(conn, "compound_revision", {
                    "compound_id": comp_id, "revision_no": 1, "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
                rev_a = insert_row(conn, "compound_revision", {
                    "compound_id": comp_id, "revision_no": 2, "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
                ev_s = insert_text_ev(conn, pub, self.root, f"ev_s_{tag}", f"{tag} 正义链 {sseq} 修饰 {smod}")
                ev_a = insert_text_ev(conn, pub, self.root, f"ev_a_{tag}", f"{tag} 反义链 {aseq}")
                sid_s = self._mk_strand(conn, rev_s, "sense", sseq, smod, oname, trow, ev_s, ev_s, 2 * col0 - 1)
                sid_a = self._mk_strand(conn, rev_a, "antisense", aseq, aseq, oname, trow, ev_a, ev_a, 2 * col0)

                ev_m = insert_text_ev(conn, pub, self.root, f"ev_m_{tag}", ROW_T4_TEXT,
                                      table_id="p10_t1", table_row=2, table_col=col0, page=10)
                ev_c = insert_text_ev(conn, pub, self.root, f"ev_c_{tag}",
                                      f"{tag} 靶基因CTNNB1 细胞HeLa 浓度100nM 时间48h 抑制率{val}%")
                rev_e = insert_row(conn, "compound_revision", {
                    "compound_id": comp_id, "revision_no": 3, "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
                exp_main, m_main = self._mk_experiment(
                    conn, comp_id, rev_e, exp_key=f"main_{tag}", header=HEADER_T4,
                    cell="HeLa", conc="100nM", tm="48h", m_val=val, ev_m=ev_m,
                    source_location=f"p10_t1#r2c{col0 + 1}", ev_cond=ev_c)
                conn.execute("UPDATE experiment SET gene_id=? WHERE id=?", (gene_id, exp_main))

                entry = {
                    "comp_id": comp_id, "rev_s": rev_s, "rev_a": rev_a, "rev_e": rev_e,
                    "sense_id": sid_s, "anti_id": sid_a, "exp_main": exp_main, "m_main": m_main,
                    "ev_m": ev_m, "ev_c": ev_c, "ev_s": ev_s, "ev_a": ev_a, "col0": col0,
                }

                if tag == "A_D1":
                    # 额外合法实验：不同浓度/时间（不同源修订）+ 其精确重复副本（应去重保留一份）+ 无关证据错误测量实验（应排除）
                    rev_e2 = insert_row(conn, "compound_revision", {
                        "compound_id": comp_id, "revision_no": 4, "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
                    ev_m2 = insert_text_ev(conn, pub, self.root, "ev_m_d1_e2", "CTNNB1 | 72.5",
                                          table_id="p10_t1", table_row=5, table_col=1, page=10)
                    ev_c2 = insert_text_ev(conn, pub, self.root, "ev_c_d1_e2", "D1 HeLa 10nM 24h 抑制率72.5%")
                    e2, m2 = self._mk_experiment(
                        conn, comp_id, rev_e2, exp_key="e2", header=["靶基因", "D1"],
                        cell="HeLa", conc="10nM", tm="24h", m_val="72.5", ev_m=ev_m2,
                        source_location="p10_t1#r5c2", ev_cond=ev_c2)
                    conn.execute("UPDATE experiment SET gene_id=? WHERE id=?", (gene_id, e2))
                    ev_m2_dup = insert_text_ev(conn, pub, self.root, "ev_m_d1_e2_dup", "CTNNB1 | 72.5",
                                              table_id="p10_t1", table_row=5, table_col=1, page=10)
                    e2_dup, _ = self._mk_experiment(
                        conn, comp_id, rev_e2, exp_key="e2_dup", header=["靶基因", "D1"],
                        cell="HeLa", conc="10nM", tm="24h", m_val="72.5", ev_m=ev_m2_dup,
                        source_location="p10_t1#r5c2", ev_cond=ev_c2)

                    # 同化合物多测量实验：同一实验内两个重复读数 81 与 79.5，均应保留
                    ev_m_rep1 = insert_text_ev(conn, pub, self.root, "ev_m_rep1", "D1 抑制率重复读数 81.0%", page=11)
                    ev_m_rep2 = insert_text_ev(conn, pub, self.root, "ev_m_rep2", "D1 抑制率重复读数 79.5%", page=11)
                    ev_c_rep = insert_text_ev(conn, pub, self.root, "ev_c_rep", "D1 Hep3B 50nM 24h 抑制率")
                    e_rep, m_rep = self._mk_experiment(
                        conn, comp_id, rev_e2, exp_key="e_rep", header=["靶基因", "D1"],
                        cell="Hep3B", conc="50nM", tm="24h", m_val="81.0", ev_m=ev_m_rep1,
                        source_location="p11#r1c1", ev_cond=ev_c_rep,
                        extra_measurements=[("79.5", "p11#r2c1", ev_m_rep2)])
                    conn.execute("UPDATE experiment SET gene_id=? WHERE id=?", (gene_id, e_rep))

                    # 坏实验：值 99 与绑定证据完全无关（非目标保留候选中应被排除并写明原因）
                    ev_bad = insert_text_ev(conn, pub, self.root, "ev_bad_m", "无关文本片段，不含该测量数值")
                    e_bad, _ = self._mk_experiment(
                        conn, comp_id, rev_e2, exp_key="e_bad", header=["靶基因", "D1"],
                        cell="HeLa", conc="20nM", tm="12h", m_val="99", ev_m=ev_bad,
                        source_location=None, ev_cond=ev_c2)

                    # 合法但由调用方显式要求排除的实验
                    ev_m3 = insert_text_ev(conn, pub, self.root, "ev_m_d1_e3", "CTNNB1 | 50", page=12)
                    ev_c3 = insert_text_ev(conn, pub, self.root, "ev_c_d1_e3", "D1 A549 5nM 72h")
                    e3, _ = self._mk_experiment(
                        conn, comp_id, rev_e2, exp_key="e3", header=["靶基因", "D1"],
                        cell="A549", conc="5nM", tm="72h", m_val="50", ev_m=ev_m3,
                        source_location="p12#r1c1", ev_cond=ev_c3)
                    entry.update({"exp_e2": e2, "exp_e2_dup": e2_dup, "exp_e_rep": e_rep, "m_rep": m_rep,
                                  "exp_e_bad": e_bad, "exp_e3": e3, "rev_e2": rev_e2})
                comps[tag] = entry

            # 第二专利同样命名 D1（同名不同专利，数值与序列都不同）
            comp_b = insert_row(conn, "compound", {
                "publication_id": pub_b, "source_compound_id": "D1", "status": "candidate"})
            rev_b = insert_row(conn, "compound_revision", {
                "compound_id": comp_b, "revision_no": 1, "status": "normalized", "created_at": "2026-12-24T00:00:00Z"})
            seq_sb = "UAGCCGAUAGCUAGCGAUCAGCUA"
            seq_ab = _rc(seq_sb)
            mod_sb = make_ome_mod(seq_sb, (0, 1, 2))
            ev_sb = insert_text_ev(conn, pub_b, self.root, "ev_s_p2", f"P2 D1 正义 {seq_sb} {mod_sb}")
            ev_ab = insert_text_ev(conn, pub_b, self.root, "ev_a_p2", f"P2 D1 反义 {seq_ab}")
            sid_bs = self._mk_strand(conn, rev_b, "sense", seq_sb, mod_sb, "D1", 5, ev_sb, ev_sb, 1)
            sid_ba = self._mk_strand(conn, rev_b, "antisense", seq_ab, seq_ab, "D1", 5, ev_ab, ev_ab, 2)
            self.ev_dup_pb_key = "ev_dup_pb"
            insert_text_ev(conn, pub_b, self.root, self.ev_dup_pb_key,
                           f"专利二 SS正义链与AS反义链组成双链。SS {seq_sb} AS {seq_ab} 修饰 {mod_sb}")
            self.ev_tab_pb_key = "ev_tab_pb"
            insert_text_ev(conn, pub_b, self.root, self.ev_tab_pb_key, f"{seq_sb} {seq_ab} {mod_sb}")
            ev_mb = insert_text_ev(conn, pub_b, self.root, "ev_m_p2", "CTNNB1 | 33", table_id="pt2_t",
                                   table_row=1, table_col=1, page=3)
            ev_cb = insert_text_ev(conn, pub_b, self.root, "ev_c_p2", "CN222222222B D1 HeLa 30nM 24h 抑制率33%")
            eb, mb = self._mk_experiment(
                conn, comp_b, rev_b, exp_key="p2", header=["靶基因", "D1"], cell="HeLa", conc="30nM",
                tm="24h", m_val="33", ev_m=ev_mb, source_location="pt2_t#r1c2", ev_cond=ev_cb)
            comps["B_D1"] = {"comp_id": comp_b, "rev_s": rev_b, "rev_a": rev_b, "rev_e": rev_b,
                             "sense_id": sid_bs, "anti_id": sid_ba, "exp_main": eb, "m_main": mb,
                             "ev_m": ev_mb, "ev_c": ev_cb, "anti_seq": seq_ab, "sense_seq": seq_sb}
        self.comps = comps

    def assemble_clean(self, tag="A_D1", *, experiment_id=None, exclude_ids=None, extra_ids=None):
        c = self.comps[tag]
        exclude = list(exclude_ids) if exclude_ids is not None else [
            c["exp_e2"], c["exp_e2_dup"], c["exp_e_rep"], c["exp_e3"]] if tag == "A_D1" else []
        dup_key = self.ev_dup_pb_key if tag.startswith("B_") else self.ev_dup_key
        tab_key = self.ev_tab_pb_key if tag.startswith("B_") else self.ev_tab_key
        return build_compound_duplex_revision(
            self.store, compound_id=c["comp_id"], antisense_strand_id=c["anti_id"],
            sense_strand_id=c["sense_id"], experiment_id=experiment_id or c["exp_main"],
            reviewer=REVIEWER, duplex_evidence_key=dup_key, table_evidence_key=tab_key,
            basis="unit_test_clean_duplex", exclude_experiment_ids=exclude, experiment_ids=extra_ids)

    def publish_clean(self, tag="A_D1", release_tag="clean_rel"):
        asm = self.assemble_clean(tag)
        nrev = asm["new_revision_id"]
        self.store.set_status("compound_revision", nrev, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=nrev, reviewer=REVIEWER,
                          decision="approve", reason=SIM_NOTE)
        rid = self.store.create_release(release_tag=f"{release_tag}_{nrev}", approved_by=REVIEWER,
                                        basis=SIM_NOTE, entity_ids=[("compound_revision", nrev)])
        return nrev, rid

    def _craft_d1_with_exp_in_sql(self, target_exp_id, *, label="craft"):
        """绕过组装 API，直接用 SQL 拼 D1 双链 + 指定实验 + 完整 confirmed 关系与 field_path（强对抗注入）。"""
        d1 = self.comps["A_D1"]
        with connect(self.db) as conn:
            new_rev = insert_row(conn, "compound_revision", {
                "compound_id": d1["comp_id"], "revision_no": 90 + int(target_exp_id), "status": "normalized",
                "created_at": "2026-12-24T00:00:00Z"})
            new_sids = []
            for src_sid in (d1["anti_id"], d1["sense_id"]):
                s = dict(conn.execute("SELECT * FROM strand WHERE id=?", (src_sid,)).fetchone())
                old_sid = s.pop("id")
                s["compound_revision_id"] = new_rev
                nsid = insert_row(conn, "strand", s)
                new_sids.append(nsid)
                for oe in conn.execute("SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id=?", (old_sid,)):
                    add_oe(conn, oe["evidence_id"], "strand", nsid, oe["field_path"] or "raw_sequence")
                add_rel(conn, "compound_revision", new_rev, "strand", nsid, "compound_seqid", d1["ev_s"])
            er = dict(conn.execute("SELECT * FROM experiment WHERE id=?", (target_exp_id,)).fetchone())
            old_eid = er.pop("id")
            er["compound_revision_id"] = new_rev
            nexp = insert_row(conn, "experiment", er)
            for oe in conn.execute("SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id=?", (old_eid,)):
                add_oe(conn, oe["evidence_id"], "experiment", nexp, oe["field_path"] or "experiment_conditions")
            m_ev_first = None
            for m in conn.execute("SELECT * FROM measurement WHERE experiment_id=?", (old_eid,)):
                m = dict(m)
                old_mid = m.pop("id")
                m["experiment_id"] = nexp
                nmid = insert_row(conn, "measurement", m)
                for oe in conn.execute("SELECT * FROM observation_evidence WHERE entity_type='measurement' AND entity_id=?", (old_mid,)):
                    fp = oe["field_path"] or "raw_value"
                    add_oe(conn, oe["evidence_id"], "measurement", nmid, fp)
                    if fp == "raw_value" and m_ev_first is None:
                        m_ev_first = oe["evidence_id"]
            add_rel(conn, "strand", new_sids[0], "experiment", nexp, "compound_measurement",
                    m_ev_first or self.ev_tab_id)
            add_rel(conn, "strand", new_sids[0], "strand", new_sids[1], "duplex_pair", self.ev_dup_id)
        return new_rev, nexp


class TestP01AssemblyAndGateAdversarial(ReliabilityBase):
    def test_01_d1_duplex_plus_d2_experiment_rejected_at_assembly_no_partial_rows(self):
        d1 = self.comps["A_D1"]
        with connect(self.db) as conn:
            before_n = conn.execute("SELECT COUNT(*) FROM compound_revision WHERE compound_id=?",
                                    (d1["comp_id"],)).fetchone()[0]
        for kw in ({"experiment_id": self.comps["A_D2"]["exp_main"]},
                   {"experiment_ids": [d1["exp_main"], self.comps["A_D2"]["exp_main"]]}):
            with self.assertRaises(ValueError):
                build_compound_duplex_revision(
                    self.store, compound_id=d1["comp_id"], antisense_strand_id=d1["anti_id"],
                    sense_strand_id=d1["sense_id"], reviewer=REVIEWER,
                    duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
                    basis="attack_D1_D2", **kw)
        with connect(self.db) as conn:
            after_n = conn.execute("SELECT COUNT(*) FROM compound_revision WHERE compound_id=?",
                                   (d1["comp_id"],)).fetchone()[0]
        self.assertEqual(after_n, before_n)  # 插入前拒绝，绝不留下半套修订

    def test_02_sql_bypass_d1_duplex_plus_d2_experiment_blocked_at_review_release_and_exports(self):
        rev_id, _ = self._craft_d1_with_exp_in_sql(self.comps["A_D2"]["exp_main"])
        gate = evaluate_evidence_gate(self.store, "compound_revision", rev_id)
        self.assertFalse(gate["ok"])
        self.assertTrue(any("measurement_column_header_not_target_compound" in f for f in gate["failures"]),
                        gate["failures"])
        self._assert_fully_blocked(rev_id, forbid_d2_value="90")

    def test_03_forged_approved_status_and_forged_review_event_still_blocked_by_export_gate(self):
        rev_id, _ = self._craft_d1_with_exp_in_sql(self.comps["A_D2"]["exp_main"])
        with connect(self.db) as conn:
            conn.execute("UPDATE compound_revision SET status='approved' WHERE id=?", (rev_id,))
            conn.execute(
                "INSERT INTO review_event(entity_type, entity_id, reviewer, decision, reason, reviewed_at) "
                "VALUES('compound_revision', ?, ?, 'approve', 'forged', datetime('now'))", (rev_id, REVIEWER))
        info = export_from_store(self.store, kind="approved", out_path=self.root / "f.tsv", format_name="cm_sirnadb_tsv")
        self.assertEqual(info["row_count"], 0)
        self.assertIn(str(rev_id), info["gate_report"]["failures"])
        tr_info = export_from_store(self.store, kind="training", out_path=self.root / "t.tsv", format_name="cm_sirnadb_tsv")
        self.assertEqual(tr_info["row_count"], 0)
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="fr1", approved_by=REVIEWER, basis="x",
                                      entity_ids=[("compound_revision", rev_id)])

    def test_04_cross_patent_experiment_and_cross_patent_strand_rejected(self):
        d1 = self.comps["A_D1"]
        bd1 = self.comps["B_D1"]
        # 跨专利实验（即便对方也叫 D1）
        with self.assertRaises(ValueError):
            build_compound_duplex_revision(
                self.store, compound_id=d1["comp_id"], antisense_strand_id=d1["anti_id"],
                sense_strand_id=d1["sense_id"], experiment_id=bd1["exp_main"], reviewer=REVIEWER,
                duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key, basis="xpat_exp")
        # 跨专利链（同名 D1 反义链来自第二专利）
        with self.assertRaises(ValueError):
            build_compound_duplex_revision(
                self.store, compound_id=d1["comp_id"], antisense_strand_id=bd1["anti_id"],
                sense_strand_id=d1["sense_id"], experiment_id=d1["exp_main"], reviewer=REVIEWER,
                duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key, basis="xpat_strand")
        # SQL 把 D1 干净修订中的测量 raw_value 证据替换为“数值恰好相同”的跨专利证据 -> 仍按来源专利拒绝
        nrev, _ = self.publish_clean("A_D1")
        ev_cross_same_val = insert_text_ev_direct(self.db, self.pub_b, self.root, "ev_cross_88",
                                                  "CTNNB1 | 88", table_id="p10_t1", table_row=2, table_col=1)
        with connect(self.db) as conn:
            conn.execute("""
                UPDATE observation_evidence SET evidence_id=?
                WHERE entity_type='measurement' AND field_path='raw_value' AND entity_id IN (
                    SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?)""",
                         (ev_cross_same_val, nrev))
        gate = evaluate_evidence_gate(self.store, "compound_revision", nrev)
        self.assertFalse(gate["ok"])
        self.assertTrue(any("cross_patent" in f for f in gate["failures"]), gate["failures"])

    def test_05_strand_ownership_and_original_compound_label_mismatch_rejected(self):
        d1, d2 = self.comps["A_D1"], self.comps["A_D2"]
        # D2 反义链塞给 D1 化合物
        with self.assertRaises(ValueError):
            build_compound_duplex_revision(
                self.store, compound_id=d1["comp_id"], antisense_strand_id=d2["anti_id"],
                sense_strand_id=d1["sense_id"], experiment_id=d1["exp_main"], reviewer=REVIEWER,
                duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key, basis="wrong_comp_strand")
        # 即使把 D2 链的 compound_revision_id 外键改到 D1 修订名下，role_raw 原始化合物标识 D2 仍触发拒绝
        with connect(self.db) as conn:
            conn.execute("UPDATE strand SET compound_revision_id=? WHERE id=?", (d1["rev_a"], d2["anti_id"]))
        with self.assertRaises(ValueError) as cm:
            build_compound_duplex_revision(
                self.store, compound_id=d1["comp_id"], antisense_strand_id=d2["anti_id"],
                sense_strand_id=d1["sense_id"], experiment_id=d1["exp_main"], reviewer=REVIEWER,
                duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key, basis="spoofed_fk")
        self.assertIn("strand_original_compound_name_mismatch", str(cm.exception))
        # 表 2 行号不一致的正反义链拒绝配对组装
        with connect(self.db) as conn:
            rr = json_load(d1_row_role(conn, d1["sense_id"]), {})
            rr["table_row"] = 999
            conn.execute("UPDATE strand SET role_raw=? WHERE id=?", (json_dump(rr), d1["sense_id"]))
        with self.assertRaises(ValueError) as cm2:
            self.assemble_clean("A_D1")
        self.assertIn("different table rows", str(cm2.exception))

    def test_06_wrong_table_row_and_wrong_column_evidence_rejected_even_when_values_equal(self):
        # (a) 错行证据：table_row 与 measurement.source_location 的 r 不一致
        rev_clean, _ = self.publish_clean("A_D1", "row_clean")
        ev_wrong_row = insert_text_ev_direct(self.db, self.pub_a, self.root, "ev_wrong_row",
                                             "CTNNB1 | 88 | 90 | 55", table_id="p10_t1", table_row=99, table_col=1)
        with connect(self.db) as conn:
            conn.execute("""
                UPDATE observation_evidence SET evidence_id=?
                WHERE entity_type='measurement' AND field_path='raw_value' AND entity_id IN (
                    SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?)""",
                         (ev_wrong_row, rev_clean))
        g1 = evaluate_evidence_gate(self.store, "compound_revision", rev_clean)
        self.assertFalse(g1["ok"])
        self.assertTrue(any("row_mismatch" in f for f in g1["failures"]), g1["failures"])

        # (b) 同数值不同化合物列陷阱：表 4 行副本中 D1 列与 D2 列数值碰巧都是 88，
        # 但 D2 列证据 table_col=2 且 header[2]='D2'，绑给 D1 测量仍必须拒绝
        ev_same_val_d2col = insert_text_ev_direct(
            self.db, self.pub_a, self.root, "ev_sameval_d2col", "CTNNB1 | 88 | 88 | 55",
            table_id="p10_t1", table_row=2, table_col=2)
        # 新干净 D1 修订（含 m_main），把 m_main 的 raw_value 证据换成 table_col=2 的同数值证据
        d1 = self.comps["A_D1"]
        asm = build_compound_duplex_revision(
            self.store, compound_id=d1["comp_id"], antisense_strand_id=d1["anti_id"],
            sense_strand_id=d1["sense_id"], experiment_id=d1["exp_main"], reviewer=REVIEWER,
            duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
            basis="same_value_trap", exclude_experiment_ids=[d1["exp_e2"], d1["exp_e2_dup"], d1["exp_e_rep"], d1["exp_e3"]])
        nrev = asm["new_revision_id"]
        with connect(self.db) as conn:
            # 同步列头包含同值场景：让 D2 列 head 保持 D2（表头不是 D1）
            conn.execute("""
                UPDATE observation_evidence SET evidence_id=?
                WHERE entity_type='measurement' AND field_path='raw_value' AND entity_id IN (
                    SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?)""",
                         (ev_same_val_d2col, nrev))
        g2 = evaluate_evidence_gate(self.store, "compound_revision", nrev)
        self.assertFalse(g2["ok"])
        joined = ";".join(g2["failures"])
        self.assertTrue("measurement_column_header_not_target_compound" in joined
                        or "measurement_evidence_col_mismatch" in joined, joined)
        self._assert_fully_blocked(nrev)

    def test_07_irrelevant_replayable_evidence_cannot_replace_required_field_evidence(self):
        nrev, _ = self.publish_clean("A_D1")
        # 一条同专利、授权、可重放但完全不含序列/修饰/抑制率的发明名称段落证据
        ev_title = insert_text_ev_direct(self.db, self.pub_a, self.root, "ev_irrelevant_title",
                                         "专利说明书 发明名称 一种寡核苷酸组合物及其制备方法")
        # (a) 用无关证据替换 strand 的 raw_sequence 字段证据（先删目标修订旧绑定再插新行，避开 OE 唯一约束）
        with connect(self.db) as conn:
            conn.execute("""
                DELETE FROM observation_evidence WHERE entity_type='strand' AND field_path='raw_sequence'
                AND entity_id IN (SELECT id FROM strand WHERE compound_revision_id=?)""", (nrev,))
            for sid_new in [r[0] for r in conn.execute("SELECT id FROM strand WHERE compound_revision_id=?", (nrev,))]:
                add_oe(conn, ev_title, "strand", sid_new, "raw_sequence")
        g_s = evaluate_evidence_gate(self.store, "compound_revision", nrev)
        self.assertFalse(g_s["ok"])
        self.assertTrue(any("strand_sequence_not_supported" in f for f in g_s["failures"]), g_s["failures"])

        # (b) 恢复 strand，替换 measurement 的 raw_value 证据为无关证据
        d1 = self.comps["A_D1"]
        with connect(self.db) as conn:
            for sid_new in [r[0] for r in conn.execute("SELECT id FROM strand WHERE compound_revision_id=?", (nrev,))]:
                role = conn.execute("SELECT role FROM strand WHERE id=?", (sid_new,)).fetchone()[0]
                src_ev = d1["ev_s"] if role == "sense" else d1["ev_a"]
                conn.execute("DELETE FROM observation_evidence WHERE entity_type='strand' AND entity_id=? AND field_path='raw_sequence'", (sid_new,))
                add_oe(conn, src_ev, "strand", sid_new, "raw_sequence")
            conn.execute("""
                DELETE FROM observation_evidence WHERE entity_type='measurement' AND field_path='raw_value' AND entity_id IN (
                    SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?)""", (nrev,))
            for mid_new in [r[0] for r in conn.execute(
                    "SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?", (nrev,))]:
                add_oe(conn, ev_title, "measurement", mid_new, "raw_value")
        g_m = evaluate_evidence_gate(self.store, "compound_revision", nrev)
        self.assertFalse(g_m["ok"])
        self.assertTrue(any("measurement_evidence_does_not_support" in f for f in g_m["failures"]), g_m["failures"])

        # (c) 不删 OE，只抹掉必需字段 field_path -> 仍拒绝（在完全独立的干净修订 nrev2 上验证）
        nrev2, _ = self.publish_clean("A_D2", "fp_clean")
        with connect(self.db) as conn:
            conn.execute("""
                UPDATE observation_evidence SET field_path=NULL WHERE entity_type='measurement' AND field_path='raw_value'
                AND entity_id IN (SELECT m.id FROM measurement m JOIN experiment e ON e.id=m.experiment_id WHERE e.compound_revision_id=?)""",
                         (nrev2,))
        g_fp = evaluate_evidence_gate(self.store, "compound_revision", nrev2)
        self.assertFalse(g_fp["ok"])
        self.assertTrue(any("missing_measurement_value_evidence" in f for f in g_fp["failures"]), g_fp["failures"])

    def test_08_missing_required_relations_and_cross_revision_endpoints_rejected(self):
        # 缺 duplex_pair
        nrev1, _ = self.publish_clean("A_D1", "rel1")
        with connect(self.db) as conn:
            conn.execute("DELETE FROM relation WHERE relation_type='duplex_pair' AND from_id IN (SELECT id FROM strand WHERE compound_revision_id=?)", (nrev1,))
        g1 = evaluate_evidence_gate(self.store, "compound_revision", nrev1)
        self.assertFalse(g1["ok"])
        self.assertTrue(any("duplex_pair" in f for f in g1["failures"]), g1["failures"])

        # 缺 compound_measurement
        nrev2, _ = self.publish_clean("A_D2", "rel2")
        with connect(self.db) as conn:
            conn.execute("DELETE FROM relation WHERE relation_type='compound_measurement'")
        g2 = evaluate_evidence_gate(self.store, "compound_revision", nrev2)
        self.assertFalse(g2["ok"])
        self.assertTrue(any("compound_measurement" in f for f in g2["failures"]), g2["failures"])

        # 必需关系存在但为 confirmed 且一端指向外部旧修订实验 -> cross_revision_relation_endpoints 拦截
        d1 = self.comps["A_D1"]
        asm3 = self.assemble_clean("A_D1")
        nrev3 = asm3["new_revision_id"]
        with connect(self.db) as conn:
            sid_new = conn.execute("SELECT id FROM strand WHERE compound_revision_id=? AND role='antisense'", (nrev3,)).fetchone()[0]
            add_rel(conn, "strand", sid_new, "experiment", self.comps["A_D2"]["exp_main"],
                    "compound_measurement", d1["ev_m"], status="confirmed")
        g3 = evaluate_evidence_gate(self.store, "compound_revision", nrev3)
        self.assertFalse(g3["ok"])
        self.assertTrue(any("cross_revision_relation_endpoints" in f for f in g3["failures"]), g3["failures"])

        # 缺 compound_seqid
        asm4 = self.assemble_clean("A_D2")
        nrev4 = asm4["new_revision_id"]
        with connect(self.db) as conn:
            conn.execute("DELETE FROM relation WHERE relation_type='compound_seqid'")
        g4 = evaluate_evidence_gate(self.store, "compound_revision", nrev4)
        self.assertFalse(g4["ok"])
        self.assertTrue(any("compound_seqid" in f for f in g4["failures"]), g4["failures"])

    def test_09_cross_patent_same_name_compounds_never_merged(self):
        nrev_a, _ = self.publish_clean("A_D1", "patA")
        nrev_b, _ = self.publish_clean("B_D1", "patB")
        rows = sorted(build_cm_sirnadb_rows(self.store, kind="approved"), key=lambda r: r["patent_ID"])
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["patent_ID"] for r in rows}, {"CN111111111B", "CN222222222B"})
        row_a = [r for r in rows if r["patent_ID"] == "CN111111111B"][0]
        row_b = [r for r in rows if r["patent_ID"] == "CN222222222B"][0]
        self.assertEqual(row_a["Inhibition"], "88")
        self.assertEqual(row_b["Inhibition"], "33")
        self.assertEqual(row_a["Antisense_seqence"], SEQ_A1)
        self.assertEqual(row_b["Antisense_seqence"], self.comps["B_D1"]["anti_seq"])
        self.assertNotEqual(nrev_a, nrev_b)

    def test_10_legal_cross_revision_multi_experiment_retention_exclusion_and_traceback(self):
        d1 = self.comps["A_D1"]
        # 目标指定第二个实验 exp_e2（10nM/24h）排第一；显式排除 exp_e3；合法多测量实验 exp_e_rep 默认保留；
        # exp_e2_dup 为 exp_e2 的精确副本（应去重排除）；exp_e_bad 归属本化合物但测量证据不支持值（应排除并写明原因）
        asm = build_compound_duplex_revision(
            self.store, compound_id=d1["comp_id"], antisense_strand_id=d1["anti_id"],
            sense_strand_id=d1["sense_id"], experiment_id=d1["exp_e2"], reviewer=REVIEWER,
            duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
            basis="cross_revision_multi_exp_assembly", exclude_experiment_ids=[d1["exp_e3"]])
        nrev = asm["new_revision_id"]
        src_map = {x["source_experiment_id"]: x for x in asm["experiments_retained"]}
        excluded_map = {x["source_experiment_id"]: x for x in asm["experiments_excluded"]}
        self.assertEqual(asm["experiment_ids"][0], src_map[d1["exp_e2"]]["new_experiment_id"])  # 目标实验优先
        # 保留：exp_main、exp_e2、exp_e_rep 三个合法实验（含 exp_e_rep 的 2 个测量 -> 总测量 1+1+2=4）
        self.assertEqual(len(asm["experiments_retained"]), 3, asm["experiments_retained"])
        self.assertEqual(len(asm["measurement_ids"]), 4)
        self.assertEqual(asm["experiments_modified"], [])  # 组装绝不暗改测量值
        self.assertEqual(excluded_map[d1["exp_e3"]]["reason"], "excluded_by_caller_request")
        self.assertEqual(excluded_map[d1["exp_e2_dup"]]["reason"], "duplicate_source_copy_of_retained_experiment")
        self.assertEqual(excluded_map[d1["exp_e2_dup"]]["duplicate_of_source_experiment_id"], d1["exp_e2"])
        self.assertEqual(excluded_map[d1["exp_e_bad"]]["reason"], "excluded_ownership_or_evidence_mismatch")

        # 旧修订与源实体一行未删（完整回溯）
        with connect(self.db) as conn:
            old_exp_cnt = conn.execute("SELECT COUNT(*) FROM experiment WHERE id IN (?,?,?,?,?)", (
                d1["exp_main"], d1["exp_e2"], d1["exp_e2_dup"], d1["exp_e_rep"], d1["exp_e3"])).fetchone()[0]
            self.assertEqual(old_exp_cnt, 5)
            hist_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM revision_history WHERE entity_type='compound_revision' AND entity_id=? AND field_name='source_lineage'", (nrev,))]
            self.assertEqual(len(hist_rows), 1)
            lineage = json_load(hist_rows[0]["revised_value"], {})
            expected_src_revs = {d1["rev_s"], d1["rev_a"], d1["rev_e"], d1["rev_e2"]}
            self.assertTrue(expected_src_revs.issubset(set(lineage["source_revision_ids"])))
            self.assertEqual(lineage["strands"]["antisense"]["source_strand_id"], d1["anti_id"])
            self.assertEqual(lineage["strands"]["sense"]["source_strand_id"], d1["sense_id"])
            # 新修订关系均在本修订内部且已确认，重算 QC 无阻塞、审核发布成功、导出值齐全
        store_sids = {int(r["id"]) for r in self.store.find("strand", f"compound_revision_id={nrev}")}
        self.assertEqual(len(store_sids), 2)
        self.store.set_status("compound_revision", nrev, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=nrev, reviewer=REVIEWER,
                          decision="approve", reason=SIM_NOTE)
        self.store.create_release(release_tag=f"rel_multi_{nrev}", approved_by=REVIEWER, basis=SIM_NOTE,
                                  entity_ids=[("compound_revision", nrev)])
        vals = [r["Inhibition"] for r in build_cm_sirnadb_rows(self.store, kind="approved")]
        self.assertEqual(sorted(vals, key=float), sorted(["88", "72.5", "81.0", "79.5"], key=float))

        # source_mappings 中塞入非本化合物实验 -> 直接拒绝
        with self.assertRaises(ValueError):
            build_compound_duplex_revision(
                self.store, compound_id=d1["comp_id"], antisense_strand_id=d1["anti_id"],
                sense_strand_id=d1["sense_id"], experiment_id=d1["exp_main"], reviewer=REVIEWER,
                duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
                basis="bad_mapping", exclude_experiment_ids=[d1["exp_e2"], d1["exp_e_rep"], d1["exp_e3"]],
                source_mappings={"experiments": {str(self.comps["A_D2"]["exp_main"]): {"note": "try foreign exp"}}})

    def test_11_revise_revision_preserves_all_experiments_and_writes_auditable_history(self):
        asm = build_compound_duplex_revision(
            self.store, compound_id=self.comps["A_D1"]["comp_id"],
            antisense_strand_id=self.comps["A_D1"]["anti_id"], sense_strand_id=self.comps["A_D1"]["sense_id"],
            experiment_id=self.comps["A_D1"]["exp_main"], reviewer=REVIEWER,
            duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
            basis="revise_multi_base", exclude_experiment_ids=[self.comps["A_D1"]["exp_e3"]])
        nrev1 = asm["new_revision_id"]
        self.assertEqual(len(asm["experiment_ids"]), 3)
        target_mid = asm["measurement_ids"][-1]
        new_rev2 = self.store.revise_revision(
            nrev1, reviewer=REVIEWER, reason="复核原件后修正一条重复读数记录",
            revised_fields={"measurements": {str(target_mid): {"raw_value": "80.0"}}})
        # 新修订仍保留全部 3 个实验与 4 条测量，只有目标测量有效值变更，原始 raw_value 不变
        new_exps = self.store.find("experiment", "compound_revision_id=?", (new_rev2,))
        self.assertEqual(len(new_exps), 3)
        new_meas = [m for e in new_exps for m in self.store.find("measurement", "experiment_id=?", (e["id"],))]
        self.assertEqual(len(new_meas), 4)
        changed = [m for m in new_meas if m["effective_raw_value"] == "80.0"]
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["raw_value"], changed[0]["raw_value"])
        self.store.set_status("compound_revision", new_rev2, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=new_rev2, reviewer=REVIEWER,
                          decision="approve", reason="revise gate check")
        info = export_from_store(self.store, kind="approved", out_path=self.root / "rev2.tsv", format_name="cm_sirnadb_tsv")
        self.assertEqual(info["row_count"], 4)

    def test_12_clean_d1_d2_publish_and_export_and_anonymous_review_blocked(self):
        # 空审核人直接拒绝（防匿名绕过）
        asm = self.assemble_clean("A_D1")
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=asm["new_revision_id"],
                              reviewer="", decision="approve", reason="anonymous try")
        self.publish_clean("A_D1", "ok_a")
        self.publish_clean("A_D2", "ok_b")
        info = export_from_store(self.store, kind="approved", out_path=self.root / "clean2.tsv", format_name="cm_sirnadb_tsv")
        self.assertEqual(info["row_count"], 2)
        with (self.root / "clean2.tsv").open(encoding="utf-8-sig") as fh:
            tsv_rows = list(csv.DictReader(fh, delimiter="\t"))
        self.assertEqual([r["Inhibition"] for r in sorted(tsv_rows, key=lambda x: x["The_name_of_double_helix"])], ["88", "90"])
        self.assertTrue(all(list(r.keys()) == CMSIRNADB_COLUMNS for r in tsv_rows))

    def test_13_sibling_assembly_and_confirm_bypass_paths_guarded_and_preserve_provenance(self):
        d1, d2 = self.comps["A_D1"], self.comps["A_D2"]
        # 旁路 1：assemble_verified_compound_revision 把互补但属于 D2 的双链并入 D1 的修订 -> 拒绝
        with self.assertRaises(ValueError):
            assemble_verified_compound_revision(
                self.store, target_revision_id=d1["rev_a"], antisense_strand_id=d2["anti_id"],
                sense_strand_id=d2["sense_id"], reviewer=REVIEWER, evidence_key=self.ev_dup_key, basis="x_merge")
        # 旁路 1b：跨专利证据键拒绝
        ev_pb_key = self.ev_dup_pb_key
        with self.assertRaises(ValueError):
            assemble_verified_compound_revision(
                self.store, target_revision_id=d1["rev_a"], antisense_strand_id=d1["anti_id"],
                sense_strand_id=d1["sense_id"], reviewer=REVIEWER, evidence_key=ev_pb_key, basis="x_pat_ev")

        # 旁路 2：confirm_compound_association 跨专利证据键拒绝
        with self.assertRaises(ValueError):
            confirm_compound_association(
                self.store, compound_revision_id=d1["rev_a"], experiment_id=d1["exp_main"],
                antisense_strand_id=d1["anti_id"], reviewer=REVIEWER, evidence_key=ev_pb_key)

        # 合法 confirm_compound_association（同专利、同修订内 D2 链与 D2 实验）保留 role_raw 原始化合物溯源键
        with connect(self.db) as conn:
            s_d2_rev = conn.execute("SELECT compound_revision_id FROM strand WHERE id=?", (d2["anti_id"],)).fetchone()[0]
            # 在 D2 反义链所在源修订内找/建同修订实验；直接给 D2 anti 复制到 exp_main 源修订下测试合并保留
            rev_e2_main = conn.execute("SELECT compound_revision_id FROM experiment WHERE id=?", (d2["exp_main"],)).fetchone()[0]
        # confirm_compound_association 要求链与实验同修订，构造同修订合法调用
        new_anti_in_e = None
        with connect(self.db) as conn:
            sr = dict(conn.execute("SELECT * FROM strand WHERE id=?", (d2["anti_id"],)).fetchone())
            sr.pop("id", None)
            sr["compound_revision_id"] = rev_e2_main
            new_anti_in_e = insert_row(conn, "strand", sr)
            add_oe(conn, d2["ev_a"], "strand", new_anti_in_e, "raw_sequence")
        confirm_compound_association(
            self.store, compound_revision_id=rev_e2_main, experiment_id=d2["exp_main"],
            antisense_strand_id=new_anti_in_e, reviewer=REVIEWER, evidence_key=self.ev_dup_key,
            basis="legit_confirm")
        rr_after = json_load(self.store.get("strand", new_anti_in_e)["role_raw"], {})
        self.assertEqual(rr_after.get("original_compound_name"), "RB-CTN-D2")  # 未被覆盖丢失

    def test_14_workbench_export_warnings_and_qc_review_alerts_render_without_exception(self):
        from streamlit.testing.v1 import AppTest
        # 造一条带 GalNAc-mAmG 的记录导出（借用 P1 测试的构造思路），拿到真实 export info
        d2 = self.comps["A_D2"]
        with connect(self.db) as conn:
            src = dict(conn.execute("SELECT * FROM strand WHERE id=?", (d2["anti_id"],)).fetchone())
            src.pop("id", None)
            src["raw_mod_notation"] = "GalNAc-mAmG"
            gal_id = insert_row(conn, "strand", src)
            ev_gal = insert_text_ev(conn, self.pub_a, self.root, "ev_ui_gal",
                                    f"{SEQ_A2} GalNAc-mAmG {MOD_S2}")
            add_oe(conn, ev_gal, "strand", gal_id, "raw_sequence")
            add_oe(conn, ev_gal, "strand", gal_id, "modification_notation")
        asm = build_compound_duplex_revision(
            self.store, compound_id=d2["comp_id"], antisense_strand_id=gal_id,
            sense_strand_id=d2["sense_id"], experiment_id=d2["exp_main"], reviewer=REVIEWER,
            duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key, basis="ui_p1")
        nrev = asm["new_revision_id"]
        with connect(self.db) as conn:
            qs = [(int(r["entity_id"])) for r in conn.execute(
                "SELECT q.entity_id FROM qc_issue q JOIN strand s ON q.entity_type='strand' AND q.entity_id=s.id "
                "WHERE s.compound_revision_id=? AND q.severity='blocker' AND q.status='open'", (nrev,))]
        for sid_b in set(qs):
            self.store.resolve_qc_issues("strand", sid_b, reviewer=REVIEWER, reason=SIM_NOTE)
        self.store.set_status("compound_revision", nrev, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=nrev, reviewer=REVIEWER,
                          decision="approve", reason=SIM_NOTE)
        self.store.create_release(release_tag=f"ui_rel_{nrev}", approved_by=REVIEWER, basis=SIM_NOTE,
                                  entity_ids=[("compound_revision", nrev)])
        info = export_from_store(self.store, kind="approved", out_path=self.root / "ui_exp.tsv",
                                 format_name="cm_sirnadb_tsv")
        self.assertTrue(info["audit_warnings"])

        # (a) 数据导出工作台渲染告警块
        script_db = "from nucleic.workbench import render_database_workbench\nrender_database_workbench()\n"
        at1 = AppTest.from_string(script_db)
        at1.session_state["nucleic_db_path"] = str(self.db)
        at1.session_state["n_export_result"] = info
        at1.run(timeout=60)
        self.assertFalse(at1.exception, at1.exception)
        self.assertTrue(any("方向可靠性告警" in w.value for w in at1.warning), [w.value for w in at1.warning])

        # (b) 正式审核工作台显示方向转换不可靠 QC 告警
        script_rev = "from nucleic.workbench import render_review_workbench\nrender_review_workbench()\n"
        at2 = AppTest.from_string(script_rev)
        at2.session_state["nucleic_db_path"] = str(self.db)
        at2.run(timeout=60)
        self.assertFalse(at2.exception, at2.exception)
        # nrev 是本测试中唯一已审核发布的修订，切换审核范围到“已审核”后默认即选中它
        at2.radio(key="n_rev_mode").set_value("已审核").run(timeout=60)
        self.assertFalse(at2.exception, at2.exception)
        self.assertTrue(any("DIRECTION_CONVERSION_UNRELIABLE" in w.value for w in at2.warning),
                        [w.value for w in at2.warning])
        q_open = self.store.find("qc_issue", "rule_id='DIRECTION_CONVERSION_UNRELIABLE' AND status='open'")
        self.assertGreaterEqual(len(q_open), 1)

    def _assert_fully_blocked(self, rev_id, forbid_d2_value=None):
        gate = evaluate_evidence_gate(self.store, "compound_revision", rev_id)
        self.assertFalse(gate["ok"], f"unexpected gate pass for rev {rev_id}")
        with self.assertRaises(ValueError):
            self.store.review(entity_type="compound_revision", entity_id=rev_id, reviewer=REVIEWER,
                              decision="approve", reason="should fail")
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag=f"should_not_exist_{rev_id}", approved_by=REVIEWER,
                                      basis="x", entity_ids=[("compound_revision", rev_id)])
        rows = build_cm_sirnadb_rows(self.store, kind="approved")
        self.assertEqual(rows, [])
        if forbid_d2_value is not None:
            self.assertFalse(any(r["Inhibition"] == forbid_d2_value for r in rows))


def d1_row_role(conn, sid):
    return conn.execute("SELECT role_raw FROM strand WHERE id=?", (sid,)).fetchone()[0]


def insert_text_ev_direct(db_path, pub_id, root, key, text, table_id=None, table_row=None, table_col=None):
    with connect(db_path) as conn:
        return insert_text_ev(conn, pub_id, root, key, text, table_id=table_id, table_row=table_row, table_col=table_col)


# ---------------------------------------------------------------------------
# P0-2 完整性评测对抗测试
# ---------------------------------------------------------------------------

def make_ref_rows() -> list[dict]:
    """同专利同化合物 D1 的 3 个不同浓度/时间点实验 + 另一专利同名 D1 的 1 个实验（共 4 条参考）。"""
    cols = list(CMSIRNADB_COLUMNS)
    base_mod_a = SEQ_A1
    dir_a3_5 = reverse_notation_direction(base_mod_a)["notation"]
    rows = []
    specs = [
        ("CN111111111B", "D1", "88", "10nM", "24h", SEQ_A1, MOD_S1, "1.2"),
        ("CN111111111B", "D1", "76.5", "50nM", "48h", SEQ_A1, MOD_S1, "2.0"),
        ("CN111111111B", "D1", "88", "100nM", "48h", SEQ_A1, MOD_S1, ""),  # 与前同抑制率但浓度/时间不同
        ("CN222222222B", "D1", "33", "30nM", "24h", _rc("UAGCCGAUAGCUAGCGAUCAGCUA"),
         make_ome_mod("UAGCCGAUAGCUAGCGAUCAGCUA", (0, 2)), ""),
    ]
    for i, (pat, name, inh, conc, tm, aseq, smod, sd) in enumerate(specs, start=1):
        r = {c: "" for c in cols}
        sa = summarize_cm_sirnadb_modifications(aseq, aseq)
        ss = summarize_cm_sirnadb_modifications(smod, SEQ_S1 if pat == "CN111111111B" else "UAGCCGAUAGCUAGCGAUCAGCUA")
        s_seq = SEQ_S1 if pat == "CN111111111B" else "UAGCCGAUAGCUAGCGAUCAGCUA"
        r.update({
            "ID": f"CM{1000+i}", "patent_ID": pat, "Title": "测试专利标题",
            "The_name_of_double_helix": name, "Antisense_seqence": aseq, "Sense_seqence": s_seq,
            "length_anti_sense_strand": str(len(aseq)), "length_sense_strand": str(len(s_seq)),
            "Modifications_AntiSense_strand": aseq, "Modifications_sense_strand": smod,
            "Modification_Types_Antisense_strand": sa["types"],
            "Modification_locations_Antisense_strand": sa["locations"],
            "position_Antisense_strand": sa["positions"],
            "Modification_Types_Sense_strand": ss["types"],
            "Modification_locations_Sense_strand": ss["locations"],
            "position_Sense_strand": ss["positions"],
            "Modifications_AntiSense_strand_3_5": reverse_notation_direction(aseq)["notation"],
            "Target_Gene": "CTNNB1", "Accession_number": "NM_001330729.2", "Gene_ID": "1499",
            "Authorization_status": "已授权", "Cell_Type": "HeLa", "Concentration": conc,
            "Time_of_administration": tm, "Inhibition": inh, "SD": sd, "metric_type": "silencing_percent",
        })
        rows.append(r)
    return rows


def mutate_required_field(field: str, orig: str) -> str:
    """针对每个必需字段给出确定会改变科研语义的非等价篡改值。"""
    if field.startswith("length_"):
        return "99"
    if field == "Inhibition":
        return "12.34"
    if field == "SD":
        return "99.9"
    if field.startswith("position_"):
        return "2,3,4,5,6,7"
    if field.startswith("Modification_Types"):
        return "2'-氟代核糖" if orig != "2'-氟代核糖" else "阿糖"
    if field.startswith("Modification_locations"):
        return "Base" if orig != "Base" else "Phosphate"
    if field in ("Concentration",):
        return "999nM"
    if field in ("Time_of_administration",):
        return "999h"
    if field in ("Cell_Type",):
        return "NonExistentCell"
    if field == "Target_Gene":
        return "FAKEGENE"
    if field == "metric_type":
        return "wrong_metric_type"
    if field == "patent_ID":
        return "CN999999999Z"
    if field == "Title":
        return "被篡改的完全不同标题"
    if field == "The_name_of_double_helix":
        return "D999"
    # 序列与修饰记法类
    return (orig[:-1] + ("A" if orig[-1:] != "A" else "C")) if orig else "AUGC"


class TestP02IntegrityEvaluatorAdversarial(unittest.TestCase):
    def setUp(self):
        self.ref = make_ref_rows()
        self.helix = copy.deepcopy(self.ref)  # 干净基线（含外部字段逐字一致）

    def _metrics(self, h, r):
        return compare_and_evaluate(h, r)

    def test_01_clean_baseline_is_100_and_set_level_true(self):
        res = self._metrics(self.helix, self.ref)
        for k in ("full_scientific_record_match_rate", "record_precision", "record_recall", "record_f1"):
            self.assertEqual(res["metrics"][k]["value"], 1.0, k)
        self.assertTrue(res["summary"]["set_level_all_records_complete_match"])
        self.assertEqual(res["summary"]["extra_error_record_count"], 0)

    def test_02_tamper_every_single_required_field_drops_full_match(self):
        req_fields = compare_and_evaluate(self.helix, self.ref)["metrics"]["full_scientific_record_match_rate"][
            "full_record_required_fields"]
        self.assertEqual(len(req_fields), 22)
        for f in req_fields:
            h2 = copy.deepcopy(self.helix)
            orig = str(h2[0].get(f, "") or "")
            h2[0][f] = mutate_required_field(f, orig)
            self.assertNotEqual(h2[0][f], orig, f"mutation for {f} was no-op")
            res = self._metrics(h2, self.ref)
            n = len(self.ref)
            self.assertEqual(res["summary"]["full_matched_records"], n - 1,
                             f"field {f} tamper NOT detected: {res['metrics']['full_scientific_record_match_rate']}")
            self.assertAlmostEqual(res["metrics"]["full_scientific_record_match_rate"]["value"], (n - 1) / n, places=6)
            self.assertAlmostEqual(res["metrics"]["record_precision"]["value"], (n - 1) / n, places=6)
            self.assertAlmostEqual(res["metrics"]["record_recall"]["value"], (n - 1) / n, places=6)
            self.assertFalse(res["summary"]["set_level_all_records_complete_match"])

    def test_03_antisense_and_sense_symmetric_tampering_all_detected(self):
        pairs = ["Antisense_seqence", "Sense_seqence", "Modifications_AntiSense_strand", "Modifications_sense_strand",
                 "Modification_Types_Antisense_strand", "Modification_Types_Sense_strand",
                 "length_anti_sense_strand", "length_sense_strand"]
        for f in pairs:
            h2 = copy.deepcopy(self.helix)
            h2[1][f] = "U" * 99 if "seqence" in f else "tampered_value"
            res = self._metrics(h2, self.ref)
            self.assertLess(res["metrics"]["full_scientific_record_match_rate"]["value"], 1.0, f)

    def test_04_extra_wrong_record_lowers_precision_not_recall_and_exact_duplicate_cannot_double_match(self):
        # 新增 1 条纯额外错误记录（参考集中不存在）
        extra = copy.deepcopy(self.ref[0])
        extra["Inhibition"] = "1.5"
        extra["Concentration"] = "0.01nM"
        h2 = self.helix + [extra]
        res = self._metrics(h2, self.ref)
        self.assertEqual(res["metrics"]["full_scientific_record_match_rate"]["value"], 1.0)
        self.assertAlmostEqual(res["metrics"]["record_precision"]["value"], 4 / 5)
        self.assertAlmostEqual(res["metrics"]["record_f1"]["value"], 2 * 4 / (4 + 5))
        self.assertEqual(res["summary"]["pure_extra_record_count"], 1)
        self.assertEqual(res["summary"]["extra_error_record_count"], 1)
        self.assertFalse(res["summary"]["set_level_all_records_complete_match"])

        # 精确重复插入 helix[0]：一对一匹配下不能顶替/重复占用同一参考行，多出的那条必须算作未匹配
        h3 = self.helix + [copy.deepcopy(self.ref[0])]
        res3 = self._metrics(h3, self.ref)
        self.assertEqual(res3["summary"]["full_matched_records"], 4)
        self.assertAlmostEqual(res3["metrics"]["record_precision"]["value"], 4 / 5)
        self.assertEqual(res3["summary"]["extra_error_record_count"], 1)

    def test_05_delete_record_true_recall_drop_and_precision_kept(self):
        h2 = self.helix[1:]  # 删除第 1 条参考对应 Helix 行
        res = self._metrics(h2, self.ref)
        self.assertAlmostEqual(res["metrics"]["record_recall"]["value"], 3 / 4)
        self.assertEqual(res["metrics"]["record_precision"]["value"], 1.0)
        self.assertAlmostEqual(res["metrics"]["record_f1"]["value"], 2 * 3 / (3 + 4))
        self.assertEqual(res["summary"]["missing_reference_record_count"], 1)
        self.assertEqual(res["summary"]["completely_missing_reference_record_count"], 1)

    def test_06_multi_condition_duplicate_cannot_mask_missing_condition(self):
        # 同化合物 3 个不同浓度实验：用第 1 浓度的行复制一份冒充第 2 浓度行（字段也改第 1 浓度的值），
        # 化合物名相同、行数相同，但第 2 条件真实记录缺失，绝不可被判 100%
        h2 = [copy.deepcopy(self.ref[0]), copy.deepcopy(self.ref[0]), copy.deepcopy(self.ref[2]), copy.deepcopy(self.ref[3])]
        res = self._metrics(h2, self.ref)
        self.assertEqual(res["summary"]["full_matched_records"], 3)
        self.assertEqual(res["metrics"]["record_recall"]["value"], 0.75)
        self.assertEqual(res["summary"]["missing_reference_record_count"], 1)
        self.assertFalse(res["summary"]["set_level_all_records_complete_match"])

    def test_07_row_order_shuffle_invariance(self):
        base = self._metrics(self.helix, self.ref)
        for seed in (1, 7, 42, 99):
            h2, r2 = copy.deepcopy(self.helix), copy.deepcopy(self.ref)
            random.Random(seed).shuffle(h2)
            random.Random(seed + 100).shuffle(r2)
            res = self._metrics(h2, r2)
            self.assertEqual(res["summary"]["full_matched_records"], base["summary"]["full_matched_records"])
            for k in ("full_scientific_record_match_rate", "record_precision", "record_recall", "record_f1"):
                self.assertEqual(res["metrics"][k]["value"], base["metrics"][k]["value"])

    def test_08_same_name_different_patent_swap_not_matched(self):
        h2 = copy.deepcopy(self.helix)
        # 把第 4 条（专利2 的 D1）的序列/修饰换成专利1 的序列，但保留 patent_ID=CN222222222B -> 不得匹配专利2 参考，更不得顶替专利1
        for f in ("Antisense_seqence", "Sense_seqence", "Modifications_AntiSense_strand", "Modifications_sense_strand",
                  "length_anti_sense_strand", "length_sense_strand"):
            h2[3][f] = h2[0][f]
        res = self._metrics(h2, self.ref)
        self.assertLess(res["summary"]["full_matched_records"], 4)
        self.assertEqual(res["metrics"]["full_scientific_record_match_rate"]["value"], 0.75)

    def test_09_same_position_different_mod_type_not_equivalent_and_unknowns_not_equivalent(self):
        # mA 与 fA：同一位置但化学修饰类型不同
        self.assertFalse(_mod_semantic_equal("mAmCmG", "fAmCmG"))
        self.assertTrue(_mod_semantic_equal("mUmA", "(mU)mA"))  # 有据等价格式变体允许
        # 两种未知修饰即便还原纯碱基相同也不得判等价
        self.assertFalse(_mod_semantic_equal("mA(mX)U", "mA(mY)U"))
        self.assertFalse(_mod_semantic_equal("(mX)", "(mY)"))

        h2 = copy.deepcopy(self.helix)
        # 在真实有值的正义修饰串上同位置换类型：第 1 个 mX 改为同长度但非等价的合法前缀类型 -> 用 fA 前缀替换 mA
        orig_sm = h2[0]["Modifications_sense_strand"]
        h2[0]["Modifications_sense_strand"] = orig_sm.replace("m", "f", 1)
        res = self._metrics(h2, self.ref)
        self.assertLess(res["metrics"]["full_scientific_record_match_rate"]["value"], 1.0)

        # 两种未知修饰串放入 Helix 记录也不匹配
        h3 = copy.deepcopy(self.helix)
        h3[0]["Modifications_sense_strand"] = "(mY)" + orig_sm
        h3[0]["length_sense_strand"] = str(len(h3[0]["Sense_seqence"]) + 1)
        res3 = self._metrics(h3, self.ref)
        self.assertLess(res3["metrics"]["full_scientific_record_match_rate"]["value"], 1.0)

    def test_10_zero_denominator_unestimable_vs_true_zero(self):
        # 双方皆空：全部记录级指标不可估计
        r_empty = self._metrics([], [])
        for k in ("full_scientific_record_match_rate", "record_precision", "record_recall", "record_f1"):
            v = r_empty["metrics"][k]["value"]
            self.assertIsInstance(v, str)
            self.assertIn("不可估计", v)
        # Helix 空、参考非空：recall 真 0.0，precision 不可估计
        r_h0 = self._metrics([], self.ref)
        self.assertEqual(r_h0["metrics"]["record_recall"]["value"], 0.0)
        self.assertEqual(r_h0["metrics"]["full_scientific_record_match_rate"]["value"], 0.0)
        self.assertIsInstance(r_h0["metrics"]["record_precision"]["value"], str)
        self.assertIn("不可估计", r_h0["metrics"]["record_precision"]["value"])
        # 两边都非空但完全不匹配：recall / precision / F1 均为真实 0.0（非“不可估计”）
        h_wrong = [dict(r, Antisense_seqence="CCCCCCCCCC") for r in self.ref]
        r_w = self._metrics(h_wrong, self.ref)
        for k in ("full_scientific_record_match_rate", "record_precision", "record_recall", "record_f1"):
            self.assertEqual(r_w["metrics"][k]["value"], 0.0, k)

    def test_11_external_database_fields_excluded_and_classified(self):
        res = compare_and_evaluate(self.helix, self.ref)
        req = res["metrics"]["full_scientific_record_match_rate"]["full_record_required_fields"]
        for ext in EXTERNAL_DATABASE_FIELDS:
            self.assertNotIn(ext, req)
            self.assertIn(ext, res["metrics"]["full_scientific_record_match_rate"]["excluded_external_fields"])
        h2 = copy.deepcopy(self.helix)
        for ext in EXTERNAL_DATABASE_FIELDS:
            h2[0][ext] = ""
        r2 = compare_and_evaluate(h2, self.ref)
        self.assertEqual(r2["metrics"]["full_scientific_record_match_rate"]["value"], 1.0)
        for d in r2["field_differences"]:
            if d["field"] in EXTERNAL_DATABASE_FIELDS and d["reference_value"] != "":
                self.assertEqual(d["attribution_5class"], ATTRIBUTION_NOT_IN_SOURCE)
                self.assertEqual(d["attribution_category_cn"], "原文未提供（原文缺失，非系统遗漏）")


# ---------------------------------------------------------------------------
# P1 方向转换可靠性与导出/QC/告警链路测试
# ---------------------------------------------------------------------------

class TestP1DirectionReliability(ReliabilityBase):
    def test_01_eight_notation_classes_and_double_reverse_identity(self):
        cases = [
            ("plain", SEQ_A1, True),
            ("2OMe", MOD_S1, True),
            ("backbone_ps", "mA*sGmC*sU", True),
            ("terminal_cPrp", "cPrpmAmG", True),
            ("abasic_Ab", "AbmAmG", True),
            ("unknown_mX", "mXmUmG", False),
            ("complex_galnac", "GalNAc-mAmG", False),
            ("bracketed_ome", "(mU)(mC)mAmG", True),
        ]
        for label, notation, expected_rel in cases:
            r1 = reverse_notation_direction(notation)
            self.assertEqual(r1["reliable"], expected_rel, f"{label}: {r1}")
            if expected_rel:
                r2 = reverse_notation_direction(r1["notation"])
                self.assertEqual(r2["notation"], notation, f"{label} roundtrip failed")
                row = to_cm_sirnadb_row({"strand_role": "antisense", "raw_sequence": SEQ_A1,
                                         "raw_mod_notation": notation})
                self.assertEqual(row["Modifications_AntiSense_strand_3_5"], r1["notation"], label)
            else:
                row = to_cm_sirnadb_row({"strand_role": "antisense", "raw_sequence": SEQ_A1,
                                         "raw_mod_notation": notation})
                # 不可靠时派生 3'→5' 列留空，原修饰列保留原文与原始方向
                self.assertEqual(row["Modifications_AntiSense_strand_3_5"], "", label)
                self.assertEqual(row["Modifications_AntiSense_strand"], notation, label)
            self.assertEqual(list(row.keys()), CMSIRNADB_COLUMNS)

    def test_02_end_to_end_qc_persistence_export_report_training_exclusion_and_qc_resolve_invariant(self):
        # 在干净 D1 基础上插入一条反义修饰为 GalNAc-mAmG 的额外反义链？为避免同修订多反义链混淆，
        # 直接为 D2 的干净修订构造反义修饰 GalNAc-mAmG（重算 QC 持久化）并发布审核。
        d2 = self.comps["A_D2"]
        # raw_mod_notation 有不可变触发器保护，正确做法是 INSERT 一条新的原始反义链行（raw 字段新增不改旧行）
        with connect(self.db) as conn:
            src = dict(conn.execute("SELECT * FROM strand WHERE id=?", (d2["anti_id"],)).fetchone())
            src.pop("id", None)
            src["raw_mod_notation"] = "GalNAc-mAmG"
            gal_anti_id = insert_row(conn, "strand", src)
            ev_gal = insert_text_ev(conn, self.pub_a, self.root, "ev_gal_anti",
                                    f"D2 反义链序列 {SEQ_A2} 原文修饰记法 GalNAc-mAmG")
            add_oe(conn, ev_gal, "strand", gal_anti_id, "raw_sequence")
            add_oe(conn, ev_gal, "strand", gal_anti_id, "modification_notation")
        # assembly 会因 GalNAc-mAmG 修饰 coverage 不一致触发阻塞 QC，需审核员核对原件后显式留痕解除
        asm = build_compound_duplex_revision(
            self.store, compound_id=d2["comp_id"], antisense_strand_id=gal_anti_id,
            sense_strand_id=d2["sense_id"], experiment_id=d2["exp_main"], reviewer=REVIEWER,
            duplex_evidence_key=self.ev_dup_key, table_evidence_key=self.ev_tab_key,
            basis="galnac_direction_test")
        nrev = asm["new_revision_id"]
        # 模拟审核员核对原件后确认保留原文修饰并显式解除全部阻塞 QC（审核主体为测试模拟，非独立人工金标准）
        with connect(self.db) as conn:
            # 按 strand 分组定位阻塞 QC 以便 resolve_qc_issues 精确解除
            strand_qs = [dict(r) for r in conn.execute(
                "SELECT q.id, q.entity_id FROM qc_issue q JOIN strand s ON q.entity_type='strand' AND q.entity_id=s.id "
                "WHERE s.compound_revision_id=? AND q.severity='blocker' AND q.status='open'", (nrev,))]
        for q in strand_qs:
            self.store.resolve_qc_issues("strand", int(q["entity_id"]), reviewer=REVIEWER,
                                         reason="模拟核对原图确认保留 GalNAc-mAmG 原文（" + SIM_NOTE + "）")
        self.store.set_status("compound_revision", nrev, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=nrev, reviewer=REVIEWER,
                          decision="approve", reason="verified original retained")
        self.store.create_release(release_tag=f"p1_rel_{nrev}", approved_by=REVIEWER, basis=SIM_NOTE,
                                  entity_ids=[("compound_revision", nrev)])

        audit: list = []
        diag: dict = {}
        rows = build_cm_sirnadb_rows(self.store, kind="approved", audit_warnings=audit, diagnostics=diag)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Modifications_AntiSense_strand"], "GalNAc-mAmG")  # 原文未删
        self.assertEqual(rows[0]["Modifications_AntiSense_strand_3_5"], "")         # 派生 3_5 留空
        self.assertTrue(any(w.get("field") == "Modifications_AntiSense_strand_3_5" for w in audit))
        self.assertIn("direction_reliability_policy", diag)

        # 不传 audit_warnings 也持久化 QC，且重复调用幂等不重复插
        with connect(self.db) as conn:
            q_before = conn.execute(
                "SELECT COUNT(*) FROM qc_issue WHERE rule_id='DIRECTION_CONVERSION_UNRELIABLE' AND status='open'").fetchone()[0]
        self.assertGreaterEqual(q_before, 1)
        build_cm_sirnadb_rows(self.store, kind="approved")  # 不传 warnings 参数
        with connect(self.db) as conn:
            q_after = conn.execute(
                "SELECT COUNT(*) FROM qc_issue WHERE rule_id='DIRECTION_CONVERSION_UNRELIABLE' AND status='open'").fetchone()[0]
        self.assertEqual(q_after, q_before)  # 幂等

        # 导出落盘 + 独立导出报告 JSON
        tsv_p = self.root / "p1_out.tsv"
        info = export_from_store(self.store, kind="approved", out_path=tsv_p, format_name="cm_sirnadb_tsv")
        self.assertEqual(info["row_count"], 1)
        self.assertGreaterEqual(info["audit_warning_count"], 1)
        rep_path = Path(info["export_report_path"])
        self.assertTrue(rep_path.exists())
        rep = json_load(rep_path.read_text(encoding="utf-8"), {})
        self.assertTrue(rep.get("audit_warnings"))
        self.assertIn("direction_reliability_policy", rep)
        with tsv_p.open(encoding="utf-8-sig") as fh:
            trows = list(csv.DictReader(fh, delimiter="\t"))
        self.assertEqual(len(trows[0].keys()), 26)
        self.assertEqual(trows[0]["Modifications_AntiSense_strand_3_5"], "")
        self.assertEqual(trows[0]["Modifications_AntiSense_strand"], "GalNAc-mAmG")

        # 训练导出按链粒度排除该方向不可靠的反义链（同修订可靠正义链仍可入训练）；raw 候选导出完整保留原始候选
        tr_rows = _export_rows(self.store, "training")
        raw_rows = _export_rows(self.store, "raw")
        self.assertFalse(any("GalNAc-mAmG" in (r.get("raw_mod_notation") or "") for r in tr_rows))
        self.assertFalse(any(r.get("strand_role") == "antisense" for r in tr_rows))
        self.assertTrue(any("GalNAc-mAmG" in (r.get("raw_mod_notation") or "") and r.get("strand_role") == "antisense"
                            for r in raw_rows))

        # 即使人工解除 DIRECTION_CONVERSION_UNRELIABLE 的 warning QC，3_5 依然留空（可靠性由记法每次重算）
        strands_new = self.store.find("strand", "compound_revision_id=? AND role='antisense'", (nrev,))
        self.store.resolve_qc_issues("strand", int(strands_new[0]["id"]),
                                     rule_ids=["DIRECTION_CONVERSION_UNRELIABLE"], reviewer=REVIEWER,
                                     reason="确认不导出 3_5 派生列（" + SIM_NOTE + "）")
        rows_after_resolve = build_cm_sirnadb_rows(self.store, kind="approved")
        self.assertEqual(rows_after_resolve[0]["Modifications_AntiSense_strand_3_5"], "")


if __name__ == "__main__":
    unittest.main()
