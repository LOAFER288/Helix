"""阶段 5 的页面交互回归。只读写临时库，不加载项目密钥。"""

import os
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

if __package__:
    from .test_router_sql_app import ROOT, SqlFixture
else:
    from test_router_sql_app import ROOT, SqlFixture

import database


class WorkspaceTests(SqlFixture):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {
            "SIRNA_DB_PATH": self.db_path, "SIRNA_CHROMA_DIR": str(self.tmp_root / "chroma"),
            "APP_PASSWORD": "test-user", "ADMIN_PASSWORD": "test-admin", "ALLOW_LOCAL_DEMO": "0",
            "DEEPSEEK_API_KEY": "", "DASHSCOPE_API_KEY": "",
        })
        env.start()
        self.addCleanup(env.stop)
        loaded = patch("rag.env._LOADED", True)
        loaded.start()
        self.addCleanup(loaded.stop)

    def login(self, password="test-user"):
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90).run()
        at.text_input(key="login_password").set_value(password)
        next(b for b in at.button if b.label == "进入系统").click().run()
        self.assertFalse(at.exception)
        return at

    def values(self, at, column):
        self.assertFalse(at.exception)
        return [v for table in at.dataframe if column in table.value for v in table.value[column]]

    def test_example_prefills_without_submitting(self):
        at = self.login()
        self.assertFalse(at.text_input(key="qa_input").value)
        at.button(key="example_0").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(at.text_input(key="qa_input").value.strip())
        self.assertFalse(at.session_state["qa_messages"])
        self.assertFalse(self.query("SELECT id FROM chat_logs"))

    def test_filter_empty_and_reset(self):
        at = self.login()
        at.selectbox(key="pipeline_phase_filter").select("Approved")
        at.text_input(key="pipeline_keyword").set_value("alnylam").run()
        self.assertEqual(self.values(at, "药物"), ["Patisiran"])
        at.text_input(key="pipeline_keyword").set_value("no-match").run()
        self.assertEqual(self.values(at, "药物"), [])
        self.assertTrue(any("没有符合条件" in n.value for n in at.info))
        at.button(key="pipeline_reset").click().run()
        self.assertEqual(len(self.values(at, "药物")), 5)

    def test_trial_filter_and_reset(self):
        at = self.login()
        at.selectbox(key="trials_status_filter").select("COMPLETED")
        at.text_input(key="trials_keyword").set_value("Sponsor").run()
        self.assertEqual(self.values(at, "NCT 号"), ["NCT00000002"])
        at.text_input(key="trials_keyword").set_value("Sponsor A").run()
        self.assertEqual(self.values(at, "NCT 号"), [])
        at.text_input(key="trials_keyword").set_value("")
        at.selectbox(key="trials_phase_filter").select("PHASE2").run()
        self.assertEqual(self.values(at, "NCT 号"), [])
        at.button(key="trials_reset").click().run()
        # 终止/撤回的试验会同时出现在单独的原因表和全量表。
        self.assertEqual(len(set(self.values(at, "NCT 号"))), 4)

    def test_logout_removes_admin_data(self):
        database.save_log("仅管理员可见的测试记录", path=self.db_path)
        at = self.login(password="test-admin")
        self.assertIn("仅管理员可见的测试记录", self.values(at, "问题"))
        at.button(key="logout").click().run()
        self.assertEqual(self.values(at, "问题"), [])
        self.assertTrue(self.query("SELECT id FROM chat_logs"))
