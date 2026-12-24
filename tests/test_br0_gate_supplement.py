"""BR-0 补充关键对抗验证：实验条件字段级证据不得跨实验组错误继承。

对应任务书 BR-0 §2.2「实验条件证据是否错误继承至其他实验组」及审核/发布旁路检查。
使用 v0.7.3 既有审核发布夹具，不放宽任何生产防线。
"""

from __future__ import annotations

import unittest

from nucleic.condition_evidence import (CONDITION_EVIDENCE_POLICY_VERSION,
                                        build_scope,
                                        verify_condition_field_bindings)
from nucleic.db import connect, insert_row, json_dump, sha256_text, utc_now
from tests.test_v073_version_consistency import VersionConsistencyBase


class TestConditionScopeIsolation(VersionConsistencyBase):
    def _comp_and_exp(self):
        with connect(self.db) as conn:
            exp = dict(conn.execute("SELECT * FROM experiment WHERE id=?", (self.cur_exp_id,)).fetchone())
            comp = dict(conn.execute("SELECT * FROM compound_revision WHERE id=?", (self.rev_id,)).fetchone())
        return comp, exp

    def _set_measurement_scope(self, conn, scope: dict) -> None:
        conn.execute(
            "UPDATE observation_evidence SET scope_json=? WHERE entity_type='measurement' AND entity_id=?",
            (json_dump(scope), self.cur_meas_id))

    def _add_condition_evidence(self, conn, *, key: str, raw_text: str,
                                field_path: str, scope: dict) -> int:
        sv = conn.execute("SELECT id FROM source_version ORDER BY id LIMIT 1").fetchone()
        ev_id = insert_row(conn, "evidence", {
            "evidence_key": key, "source_type": "pdf_text", "source_version_id": int(sv["id"]),
            "physical_page": 10, "raw_text": raw_text,
            "raw_text_sha256": sha256_text(raw_text),
            "extraction_method": "pdf_text", "parser_version": "br0-test",
            "created_at": utc_now(),
        })
        insert_row(conn, "observation_evidence", {
            "evidence_id": ev_id, "entity_type": "experiment", "entity_id": self.cur_exp_id,
            "field_path": field_path, "role": "supports", "scope_json": json_dump(scope),
        })
        return ev_id

    def test_a_same_embodiment_scope_accepted(self):
        comp, exp = self._comp_and_exp()
        self.assertEqual(CONDITION_EVIDENCE_POLICY_VERSION, "cond-evidence-v0.7.3")
        with connect(self.db) as conn:
            scope = build_scope([{"raw_text": "[0082] siRNA 终浓度为 100nM"}],
                                applies_to="embodiment_2", inheritance_basis="same_embodiment_group_paragraph")
            self._set_measurement_scope(conn, scope)
            self._add_condition_evidence(conn, key="same_emb_100nm",
                                         raw_text="[0082] siRNA 终浓度为 100nM",
                                         field_path="concentration_raw", scope=scope)
            errs = verify_condition_field_bindings(conn, exp, comp=comp, strict=True)
        self.assertEqual(errs, [], errs)

    def test_b_other_experiment_scope_with_same_value_is_rejected(self):
        comp, exp = self._comp_and_exp()
        self.assertIn("100nM", str(exp["concentration_raw"]))
        with connect(self.db) as conn:
            own = build_scope([{"raw_text": "[0082] siRNA 终浓度为 100nM"}],
                              applies_to="embodiment_2", inheritance_basis="same_embodiment_group_paragraph")
            self._set_measurement_scope(conn, own)
            # 同篇专利另一实施例含相同数值，但适用范围不同，不得复用
            other = build_scope([{"raw_text": "[0122] 成套 siRNA 终浓度为 100nM，用于对照实验"}],
                                applies_to="other_experiment_group", inheritance_basis="other_embodiment")
            self._add_condition_evidence(conn, key="other_emb_100nm",
                                         raw_text="[0122] 成套 siRNA 终浓度为 100nM，用于对照实验",
                                         field_path="concentration_raw", scope=other)
            errs = verify_condition_field_bindings(conn, exp, comp=comp, strict=True)
        self.assertTrue(any("condition_evidence_from_other_experiment_scope:concentration_raw" in e
                            for e in errs), errs)

    def test_c_sql_status_flip_with_content_mutation_never_exports(self):
        from nucleic.evidence_gate import evaluate_evidence_gate
        from nucleic.io_excel import build_cm_sirnadb_rows
        with connect(self.db) as conn:
            conn.execute("UPDATE measurement SET effective_raw_value='90' WHERE experiment_id=?",
                         (self.cur_exp_id,))
            conn.execute("UPDATE compound_revision SET status='approved' WHERE id=?", (self.rev_id,))
        gate = evaluate_evidence_gate(self.store, "compound_revision", self.rev_id)
        self.assertFalse(gate["ok"])
        self.assertTrue(any("review_content_hash_mismatch" in f for f in gate["failures"]), gate["failures"])
        self.assertEqual(build_cm_sirnadb_rows(self.store, kind="approved"), [])
        self.assertEqual(build_cm_sirnadb_rows(self.store, kind="training"), [])


if __name__ == "__main__":
    unittest.main()
