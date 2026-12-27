#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自助注册账号与用户名密码登录的单元测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import database  # noqa: E402
from rag.accounts import AccountError, AccountStore  # noqa: E402


class AccountStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "accounts.sqlite3"

    def tearDown(self):
        self.tmp.cleanup()

    def test_register_and_authenticate(self):
        store = AccountStore(self.db)
        row = store.register("  Alice_01 ", "StrongPass123")
        self.assertEqual(row["username"], "alice_01")
        with store._connect() as conn:
            raw = conn.execute("SELECT password_hash FROM accounts").fetchone()[0]
        self.assertNotIn("StrongPass123", raw)
        self.assertTrue(raw.startswith("scrypt$"))
        account = store.authenticate("ALICE_01", "StrongPass123")
        self.assertEqual(account["username"], "alice_01")
        self.assertEqual(account["role"], "user")
        self.assertEqual(store.count(), 1)
        self.assertEqual(store.list_accounts()[0]["failed_attempts"], 0)
        self.assertTrue(store.list_accounts()[0]["last_login_at"])

    def test_validation_and_duplicates(self):
        store = AccountStore(self.db)
        for name, pwd in [("ab", "StrongPass123"), ("bad name", "StrongPass123"),
                          ("valid_user", "short"), ("valid_user", "valid_user"),
                          ("valid_user", "   ")]:
            with self.assertRaises(AccountError):
                store.register(name, pwd)
        store.register("valid_user", "StrongPass123")
        with self.assertRaises(AccountError):
            store.register("VALID_USER", "AnotherPass123")
        with self.assertRaises(AccountError):
            store.authenticate("valid_user", "WrongPass123")

    def test_lockout_and_admin_disable(self):
        store = AccountStore(self.db)
        store.register("bob", "StrongPass123")
        for _ in range(4):
            with self.assertRaises(AccountError):
                store.authenticate("bob", "WrongPass123")
        self.assertEqual(store.list_accounts()[0]["failed_attempts"], 4)
        with self.assertRaises(AccountError) as ctx:
            store.authenticate("bob", "WrongPass123")
        self.assertIn("锁定", str(ctx.exception))
        self.assertTrue(store.list_accounts()[0]["locked_until"])
        # Wrong password while locked still reports lockout.
        with self.assertRaises(AccountError) as ctx:
            store.authenticate("bob", "StrongPass123")
        self.assertIn("锁定", str(ctx.exception))
        self.assertTrue(store.set_enabled("bob", False))
        self.assertFalse(store.list_accounts()[0]["enabled"])
        with self.assertRaises(AccountError) as ctx:
            store.authenticate("bob", "StrongPass123")
        self.assertIn("停用", str(ctx.exception))
        store.set_enabled("bob", True)
        self.assertEqual(store.authenticate("bob", "StrongPass123")["username"], "bob")

    def test_symlink_rejected(self):
        link = Path(self.tmp.name) / "link.sqlite3"
        target = Path(self.tmp.name) / "real.sqlite3"
        target.touch()
        if os.name != "nt":
            link.symlink_to(target)
            with self.assertRaises(AccountError):
                AccountStore(link)


class AccountUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "system_logs.db")
        self.accounts = str(Path(self.tmp.name) / "accounts.sqlite3")
        database.init_database(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _app(self, **extra):
        from streamlit.testing.v1 import AppTest
        env = {
            "SIRNA_DB_PATH": self.db,
            "HELIX_ACCOUNTS_DB": self.accounts,
            "APP_PASSWORD": "访问密码",
            "ADMIN_PASSWORD": "",
            "ALLOW_LOCAL_DEMO": "0",
            "HELIX_REGISTRATION": "1",
            **extra,
        }
        patcher = mock.patch.dict(os.environ, env, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
        at.run()
        return at

    def test_register_then_login_with_own_credentials(self):
        at = self._app()
        self.assertFalse(at.exception)
        self.assertEqual([t.label for t in at.tabs], [])
        at.segmented_control[0].set_value("注册新账号")
        at.run()
        at.text_input(key="reg_username").set_value("Researcher01")
        at.text_input(key="reg_password").set_value("MySecretPass99")
        at.text_input(key="reg_confirm").set_value("MySecretPass99")
        next(b for b in at.button if b.label == "创建账号").click()
        at.run()
        self.assertFalse(at.exception)
        self.assertTrue(any("已创建" in s.value for s in at.success))
        self.assertEqual(at.segmented_control[0].value, "账号登录")
        at.text_input(key="login_username").set_value("researcher01")
        at.text_input(key="login_account_password").set_value("MySecretPass99")
        next(b for b in at.button if b.label == "登录").click()
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual([t.label for t in at.tabs], ["智能问答", "管线速查", "试验复盘"])
        self.assertEqual(at.session_state["access_username"], "researcher01")
        self.assertEqual(at.session_state["access_role"], "user")

    def test_registration_can_be_disabled(self):
        at = self._app(HELIX_REGISTRATION="0")
        self.assertFalse(at.exception)
        self.assertEqual(at.segmented_control[0].options, ["访问密码", "账号登录"])
        at.session_state["auth_mode"] = "注册新账号"
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.segmented_control[0].value, "访问密码")
        self.assertEqual([i.key for i in at.text_input], ["login_password"])


if __name__ == "__main__":
    unittest.main()
