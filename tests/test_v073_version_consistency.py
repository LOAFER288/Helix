"""Helix v0.7.3 科研数据审核、发布与版本一致性专项对抗测试（全离线、独立临时库）。

覆盖任务书第六节 A–E：
A 审核内容变化（11 类科研字段/关系/证据注入，未重新审核不得进入 approved/published/training）；
B 冻结快照一致性（合法发布后实时数据污染，原 release_tag 仍导出冻结真值且异常可检测）；
C 合法科研修订（新修订未审不进正式，审核后新发布，两个版本独立回溯导出）；
D 哈希稳定性与边界（键序/行序/日志/导出次数/重复测量/历史无绑定哈希/冻结损坏/授权撤回/事务一致性/迁移回滚）；
E v0.7.2 全部 27 项历史对抗测试随全量 discover 一并回归，不放宽任何旧规则。
"""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nucleic.content_hash import (CONTENT_MANIFEST_VERSION, bundle_content_hash,
                                  canonical_json, compute_revision_content_hash,
                                  revision_bundle_from_conn)
from nucleic.db import connect, insert_row, integrity_check, json_dump, sha256_text
from nucleic.evidence_gate import evaluate_evidence_gate, gate_revisions_for_export
from nucleic.frozen_view import open_frozen_connection, verify_release_for_export
from nucleic.io_excel import CMSIRNADB_COLUMNS, _export_rows, build_cm_sirnadb_rows, export_from_store
from nucleic.store import Store
from tests.test_v072_reliability_remediation import (REVIEWER, SIM_NOTE,
                                                     ReliabilityBase)


def _approved_rows(store, *args, **kwargs) -> list[dict[str, str]]:
    return build_cm_sirnadb_rows(store, kind="approved", *args, **kwargs)


def _training_rows(store, *args, **kwargs) -> list[dict[str, str]]:
    return build_cm_sirnadb_rows(store, kind="training", *args, **kwargs)


class VersionConsistencyBase(ReliabilityBase):
    def setUp(self):
        super().setUp()
        self.rev_id, _ = self.publish_clean("A_D1", "v073_base")
        self.release_tag = f"v073_base_{self.rev_id}"
        self.base_hash = compute_revision_content_hash(self.store, self.rev_id)
        self.base_tsv = build_cm_sirnadb_rows(self.store, kind="published", release_tag=self.release_tag)
        self.assertEqual(len(self.base_tsv), 1)
        self.cur_exp_id = self.store.find("experiment", f"compound_revision_id={self.rev_id}")[0]["id"]
        self.cur_meas_id = self.store.find("measurement", f"experiment_id={self.cur_exp_id}")[0]["id"]
        self.cur_strands = self.store.find("strand", f"compound_revision_id={self.rev_id}")
        self.assertEqual(self.base_tsv[0]["Inhibition"], "88")
        self.assertEqual(self.base_tsv[0]["Concentration"], "100nM")
        self.assertEqual(self.base_tsv[0]["Cell_Type"], "HeLa")
        self.assertEqual(self.base_tsv[0]["Time_of_administration"], "48h")

    def _assert_no_live_leak(self, *, require_hash_mismatch: bool = True):
        g = evaluate_evidence_gate(self.store, "compound_revision", self.rev_id)
        self.assertFalse(g["ok"])
        if require_hash_mismatch:
            self.assertTrue(any("review_content_hash_mismatch" in f for f in g["failures"]), g["failures"])
        self.assertEqual(_approved_rows(self.store), [])
        self.assertEqual(_training_rows(self.store), [])
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="should_not_pass", approved_by=REVIEWER,
                                      basis="tampered", entity_ids=[("compound_revision", self.rev_id)])
        published = build_cm_sirnadb_rows(self.store, kind="published", release_tag=self.release_tag)
        self.assertEqual(len(published), 1)
        for field, val in zip(("Inhibition", "Concentration", "Cell_Type", "Time_of_administration"),
                              ("88", "100nM", "HeLa", "48h")):
            self.assertEqual(published[0][field], val)


class TestAReviewContentMutation(VersionConsistencyBase):
    def _mutate(self, sql: str, params: tuple):
        with connect(self.db) as conn:
            conn.execute(sql, params)

    def test_a01_effective_inhibition_rate(self):
        self._mutate("UPDATE measurement SET effective_raw_value='90' WHERE experiment_id=?",
                     (self.cur_exp_id,))
        self._assert_no_live_leak()

    def test_a02_measurement_unit(self):
        self._mutate("UPDATE measurement SET effective_raw_unit='nM', unit='nM' WHERE experiment_id=?",
                     (self.cur_exp_id,))
        self._assert_no_live_leak()

    def test_a03_experiment_concentration(self):
        self._mutate("UPDATE experiment SET concentration_raw='999nM' WHERE id=?",
                     (self.cur_exp_id,))
        self._assert_no_live_leak()

    def test_a04_experiment_time(self):
        self._mutate("UPDATE experiment SET time_raw='99h' WHERE id=?",
                     (self.cur_exp_id,))
        self._assert_no_live_leak()

    def test_a05_cell_line(self):
        self._mutate("UPDATE experiment SET cell_line_raw='WRONG_CELL' WHERE id=?",
                     (self.cur_exp_id,))
        self._assert_no_live_leak()

    def test_a06_target_gene(self):
        with connect(self.db) as conn:
            conn.execute("UPDATE experiment SET gene_id=NULL WHERE id=?", (self.cur_exp_id,))
            conn.execute("INSERT OR IGNORE INTO gene(symbol,taxonomy_id,organism) VALUES('WRONG_GENE',9606,'human')")
            gid = conn.execute("SELECT id FROM gene WHERE symbol='WRONG_GENE'").fetchone()["id"]
            conn.execute("UPDATE experiment SET gene_id=? WHERE id=?", (gid, self.cur_exp_id))
        self._assert_no_live_leak()

    def test_a07_sense_and_antisense_effective_modification(self):
        with connect(self.db) as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM strand WHERE compound_revision_id=?", (self.rev_id,))]
            for sid in ids:
                conn.execute("UPDATE strand SET effective_mod_notation='fCfCfC' WHERE id=?", (sid,))
        self._assert_no_live_leak()

    def test_a08_normalized_sequence(self):
        self._mutate("UPDATE strand SET normalized_sequence='AAAAAAAAAAAAAAAAAAAAAAAAA' WHERE compound_revision_id=?",
                     (self.rev_id,))
        self._assert_no_live_leak()

    def test_a09_strand_role(self):
        self._mutate("UPDATE strand SET role='unknown' WHERE compound_revision_id=? AND role='sense'",
                     (self.rev_id,))
        self._assert_no_live_leak()

    def test_a10_evidence_binding(self):
        with connect(self.db) as conn:
            oid = conn.execute(
                "SELECT id FROM observation_evidence WHERE entity_type='measurement' "
                "AND entity_id=(SELECT id FROM measurement WHERE experiment_id=? LIMIT 1)",
                (self.cur_exp_id,)).fetchone()["id"]
            conn.execute("DELETE FROM observation_evidence WHERE id=?", (oid,))
        self._assert_no_live_leak()

    def test_a11_entity_relation(self):
        self._mutate("UPDATE relation SET status='candidate' WHERE relation_type='duplex_pair'", ())
        self._assert_no_live_leak(require_hash_mismatch=False)
        self.assertTrue(any("duplex_pair" in f for f in evaluate_evidence_gate(
            self.store, "compound_revision", self.rev_id)["failures"]))


class TestBFrozenSnapshotConsistency(VersionConsistencyBase):
    def test_b01_live_pollution_never_changes_frozen_export_or_training_version(self):
        tr_path = self.root / "train_v1.tsv"
        tr1 = export_from_store(self.store, kind="training", out_path=tr_path,
                                format_name="cm_sirnadb_tsv", release_tag=self.release_tag)
        self.assertEqual(tr1["row_count"], 1)
        self.assertEqual(tr1["training_dataset"]["content_hash"], tr1["release_content_hash"])
        self.assertIn("training_dataset", tr1)
        with connect(self.db) as conn:
            conn.execute("UPDATE measurement SET effective_raw_value='90' WHERE experiment_id=?",
                         (self.cur_exp_id,))
            conn.execute("UPDATE experiment SET concentration_raw='999nM' WHERE id=?",
                         (self.cur_exp_id,))
            conn.execute("UPDATE qc_issue SET status='resolved' WHERE 0")  # 无关日志/状态变化
        pub_path = self.root / "pub_after_pollution.tsv"
        pub = export_from_store(self.store, kind="published", out_path=pub_path,
                                format_name="cm_sirnadb_tsv", release_tag=self.release_tag)
        self.assertEqual(pub["row_count"], 1)
        self.assertEqual(pub["sha256"], export_from_store(
            self.store, kind="published", out_path=self.root / "pub_repeat.tsv",
            format_name="cm_sirnadb_tsv", release_tag=self.release_tag)["sha256"])
        self.assertTrue(pub["anomalies"])
        self.assertTrue(any(a["type"] == "live_scientific_content_diverged_from_frozen_release"
                            for a in pub["anomalies"]))
        self.assertIn("88", pub_path.read_text(encoding="utf-8-sig"))
        self.assertNotIn("999nM", pub_path.read_text(encoding="utf-8-sig"))
        # 旧训练集不随实时数据变化被静默替换
        tr2 = export_from_store(self.store, kind="training", out_path=self.root / "train_v1_repeat.tsv",
                                format_name="cm_sirnadb_tsv", release_tag=self.release_tag)
        self.assertEqual(tr2["training_dataset"]["content_hash"], tr1["training_dataset"]["content_hash"])
        self.assertEqual(tr2["sha256"], tr1["sha256"])

    def test_b02_published_requires_explicit_release_tag(self):
        with self.assertRaisesRegex(ValueError, "explicit release_tag"):
            export_from_store(self.store, kind="published", out_path=self.root / "x.tsv")
        with self.assertRaisesRegex(ValueError, "explicit release_tag"):
            build_cm_sirnadb_rows(self.store, kind="published")

    def test_b03_corrupted_frozen_snapshot_is_detected(self):
        with connect(self.db) as conn:
            conn.execute("UPDATE release_member SET frozen_json=? WHERE release_id=?",
                         ('{"tampered":true}', int(self.store.replay_release(self.release_tag)["release"]["id"])))
        rep = self.store.replay_release(self.release_tag)
        self.assertFalse(rep["all_checksums_ok"])
        with self.assertRaises(ValueError):
            verify_release_for_export(self.store, self.release_tag)

    def test_b04_authorization_revocation_after_release_blocks_publish_export(self):
        # 发布后通过不可变原件登记的撤回审计事件撤销授权，必须阻断基于历史快照的正式导出
        from nucleic.evidence_gate import revoke_source_authorization
        with connect(self.db) as conn:
            sids = [r["id"] for r in conn.execute("SELECT id FROM source_version")]
        for sid in sids:
            revoke_source_authorization(self.store, source_version_id=sid,
                                        reason="权利人撤回使用授权", revoked_by="owner")
        with self.assertRaisesRegex(ValueError, "authorization revoked"):
            export_from_store(self.store, kind="published", out_path=self.root / "revoked.tsv",
                              format_name="cm_sirnadb_tsv", release_tag=self.release_tag)


class TestCLegalRevision(VersionConsistencyBase):
    def test_c01_legal_revision_requires_rereview_and_both_releases_independent(self):
        exp_id = self.cur_exp_id
        mid = self.store.find("measurement", f"experiment_id={exp_id}")[0]["id"]
        new_rev = self.store.revise_revision(
            self.rev_id, reviewer=REVIEWER, reason="人工依据表4更正抑制率",
            revised_fields={"measurements": {str(mid): {"raw_value": "89"}}})
        self.assertNotEqual(new_rev, self.rev_id)
        # 未经审核的新修订不得进入正式数据；旧发布仍可导出 88
        self.assertEqual(_approved_rows(self.store), [])
        self.assertEqual(_training_rows(self.store), [])
        self.assertEqual(build_cm_sirnadb_rows(
            self.store, kind="published", release_tag=self.release_tag)[0]["Inhibition"], "88")
        # 重新审核通过并创建新发布版本
        self.store.set_status("compound_revision", new_rev, "pending_review")
        self.store.review(entity_type="compound_revision", entity_id=new_rev, reviewer=REVIEWER,
                          decision="approve", reason="复核修订证据")
        new_tag = self.release_tag + "_v2"
        self.store.create_release(release_tag=new_tag, approved_by=REVIEWER, basis="re Reviewed",
                                  entity_ids=[("compound_revision", new_rev)])
        old_rows = build_cm_sirnadb_rows(self.store, kind="published", release_tag=self.release_tag)
        new_rows = build_cm_sirnadb_rows(self.store, kind="published", release_tag=new_tag)
        self.assertEqual(old_rows[0]["Inhibition"], "88")
        self.assertEqual(new_rows[0]["Inhibition"], "89")
        self.assertNotEqual(compute_revision_content_hash(self.store, self.rev_id),
                            compute_revision_content_hash(self.store, new_rev))


class TestDHashStabilityAndBoundaries(VersionConsistencyBase):
    def test_d01_manifest_invariant_to_key_order_row_order_logs_and_exports(self):
        with connect(self.db) as conn:
            bundle = revision_bundle_from_conn(conn, self.rev_id)
        m1 = bundle_content_hash(bundle)
        shuffled = copy.deepcopy(bundle)
        for k in ("strands", "experiments", "measurements", "relations", "observation_evidence", "evidence"):
            if isinstance(shuffled.get(k), list):
                shuffled[k] = list(reversed(shuffled[k]))
        for row in shuffled["evidence"]:
            row["created_at"] = "2099-01-01T00:00:00Z"
        shuffled["compound_revision"]["status"] = "published"
        shuffled["compound_revision"]["qc_grade"] = "A_clean"
        self.assertEqual(m1, bundle_content_hash(shuffled))
        # 无关日志/导出次数不影响审核内容哈希
        for i in range(3):
            export_from_store(self.store, kind="published", out_path=self.root / f"rep_{i}.tsv",
                              format_name="cm_sirnadb_tsv", release_tag=self.release_tag)
        self.assertEqual(m1, compute_revision_content_hash(self.store, self.rev_id))
        with connect(self.db) as conn:
            insert_row(conn, "qc_issue", {"entity_type": "compound_revision", "entity_id": self.rev_id,
                                          "rule_id": "UNRELATED_LOG_EVENT", "severity": "info",
                                          "message": "unrelated log", "created_at": "2026-12-24T00:00:00Z"})
        self.assertEqual(m1, compute_revision_content_hash(self.store, self.rev_id))

    def test_d02_duplicate_measurements_preserved_and_deterministic(self):
        from nucleic.content_hash import bundle_content_manifest
        with connect(self.db) as conn:
            old = dict(conn.execute("SELECT * FROM measurement WHERE id=?", (self.cur_meas_id,)).fetchone())
            old.pop("id")
            insert_row(conn, "measurement", old)
        self.assertEqual(len(self.store.find("measurement", f"experiment_id={self.cur_exp_id}")), 2)
        with connect(self.db) as conn:
            bundle = revision_bundle_from_conn(conn, self.rev_id)
        manifest = bundle_content_manifest(bundle)
        self.assertEqual(len(manifest["measurement"]), 2)
        reversed_bundle = copy.deepcopy(bundle)
        reversed_bundle["measurements"] = list(reversed(reversed_bundle["measurements"]))
        self.assertEqual(bundle_content_hash(bundle), bundle_content_hash(reversed_bundle))
        # 重复测量作为科研内容改变哈希，未重新审核不得进入正式导出
        self.assertEqual(_approved_rows(self.store), [])

    def test_d03_legacy_approval_without_hash_conservatively_requires_rereview(self):
        # 追加一条无内容哈希绑定的旧式审核事件（历史 review_event 不可修改，模拟旧库迁移后的最新审核）
        with connect(self.db) as conn:
            insert_row(conn, "review_event", {
                "entity_type": "compound_revision", "entity_id": self.rev_id,
                "reviewer": REVIEWER, "reviewed_at": "2026-12-20T00:00:00Z",
                "decision": "approve", "reason": "legacy unbound approval",
                "content_hash": None, "content_manifest_version": None,
            })
        g = evaluate_evidence_gate(self.store, "compound_revision", self.rev_id)
        self.assertFalse(g["ok"])
        self.assertTrue(any("review_content_binding_missing" in f for f in g["failures"]))
        self.assertEqual(_approved_rows(self.store), [])

    def test_d04_release_check_then_freeze_transaction_consistency(self):
        # 模拟审核后、发布冻结前实时科研数据被外部修改：发布入口必须重算哈希并拒绝
        with connect(self.db) as conn:
            conn.execute("UPDATE experiment SET cell_line_raw='RACED_CELL' WHERE id=?",
                         (self.cur_exp_id,))
        with self.assertRaises(ValueError):
            self.store.create_release(release_tag="race_rel", approved_by=REVIEWER, basis="race",
                                      entity_ids=[("compound_revision", self.rev_id)])
        self.assertEqual(build_cm_sirnadb_rows(self.store, kind="published",
                                               release_tag=self.release_tag)[0]["Cell_Type"], "HeLa")

    def test_d05_migration_from_v4_preserves_history_and_integrity(self):
        # 从 v0.7.2 真实库副本迁移：历史审核/发布保留，但无内容哈希绑定时保守要求重新审核
        src = Path(__file__).resolve().parents[2] / "output" / "v072" / \
            "CN107365771B_D1-D7_审核发布库_v0.7.2_开发模拟非独立人工金标准.sqlite3"
        if not src.exists():
            self.skipTest("v0.7.2 真实库副本不存在，跳过迁移实测")
        dst = self.root / "migrated.sqlite3"
        shutil.copy2(src, dst)
        from nucleic.db import init_db
        before = integrity_check(dst)
        info = init_db(dst)
        after = integrity_check(dst)
        self.assertEqual(info["version"], 5)
        self.assertEqual(after["integrity"], "ok")
        self.assertEqual(after["foreign_key_violations"], [])
        self.assertEqual(after["counts"]["review_event"], before["counts"]["review_event"])
        self.assertEqual(after["counts"]["release_member"], before["counts"]["release_member"])
        st = Store(dst)
        with connect(dst) as conn:
            rev = conn.execute("SELECT id FROM compound_revision WHERE status='published' ORDER BY id LIMIT 1").fetchone()["id"]
        g = evaluate_evidence_gate(st, "compound_revision", rev)
        self.assertFalse(g["ok"])

    def test_d06_export_run_and_training_dataset_registry(self):
        info = export_from_store(self.store, kind="training", out_path=self.root / "td.tsv",
                                 format_name="cm_sirnadb_tsv", release_tag=self.release_tag)
        ds = info["training_dataset"]
        self.assertEqual(ds["content_hash"], info["release_content_hash"])
        self.assertEqual(ds["export_rule_version"], "export-rules-v0.7.3")
        self.assertEqual(ds["row_count"], 1)
        with connect(self.db) as conn:
            row = conn.execute("SELECT * FROM training_dataset WHERE dataset_tag=?",
                               (ds["dataset_tag"],)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(json.loads(row["manifest_json"])["content_hash"], info["release_content_hash"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM export_run").fetchone()[0], 1)
        # raw 候选导出与正式数据明确区分且不删除候选
        raw = export_from_store(self.store, kind="raw", out_path=self.root / "raw.tsv")
        self.assertEqual(raw["data_grade"], "raw_candidates_not_reviewed")
        self.assertGreater(raw["row_count"], 0)


# E：v0.7.2 全部 27 项历史对抗测试由 unittest discover 直接全量回归（tests/test_v072_reliability_remediation.py），
# 本模块不重复装载，避免同一测试按不同模块前缀执行两次；任何旧规则放宽都会导致历史测试失败。

if __name__ == "__main__":
    unittest.main()
