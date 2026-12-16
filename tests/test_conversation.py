"""会话与流式回答回归测试。只用临时数据库和本地模拟响应。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import database
from rag.agent import answer_query
from rag.conversation import resolve_followup
from rag.llm import DeepSeekClient


def history(question, answer="前文"):
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


def chunk(text, finish=None):
    choice = SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=finish)
    return SimpleNamespace(choices=[choice], model="test-model")


def client_for(*responses):
    sdk = Mock()
    sdk.chat.completions.create.side_effect = responses
    return DeepSeekClient(api_key="unused", model="test", base_url="https://example.invalid",
                          client=sdk, max_retries=1), sdk.chat.completions.create


class FollowupTests(unittest.TestCase):
    def test_independent_question_and_ambiguous_subject(self):
        question = "Patisiran 的作用机制是什么？"
        self.assertEqual(resolve_followup(question, history("Inclisiran 的适应症？")), question)
        for previous in [[], history("Patisiran 和 Inclisiran 有何不同？"),
                         history("Patisiran" + "字" * 200),
                         history("Patisiran") + history("它的机制？") * 3,
                         history("Patisiran") + history("量子比特是什么？")]:
            self.assertEqual(resolve_followup("它的副作用呢？", previous), "它的副作用呢？")

    def test_chain_of_followups(self):
        turns = history("Patisiran 的适应症？") + history("它的机制？")
        self.assertEqual(resolve_followup("那副作用呢？", turns), "Patisiran 副作用呢？")
        turns = history("已获批的 PCSK9 药物有哪些？", "只有 Inclisiran")
        self.assertIn("Inclisiran", resolve_followup("它的靶点是什么？", turns))

    def test_unresolved_subject_asks_instead_of_guessing(self):
        turns = history("已获批的药物有哪些？", "Patisiran、Inclisiran")
        with patch("rag.qa.retrieve") as retrieve, patch("rag.agent.database.save_log", return_value=12) as save:
            result = answer_query("它的作用机制是什么？", history=turns, llm=object())
        self.assertIn("请补充", result["answer"])
        self.assertFalse(result["used_llm"])
        retrieve.assert_not_called()
        save.assert_called_once()

    def test_followup_preserves_filters_and_logs_user_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "test.db")
            database.init_database(path)
            db = sqlite3.connect(path)
            try:
                db.executemany("INSERT INTO trials(nct_id, title, status, phase) VALUES (?, 'test', ?, ?)",
                               [("a", "COMPLETED", "PHASE3"), ("b", "COMPLETED", "PHASE2"),
                                ("c", "RECRUITING", "PHASE3")])
                db.commit()
                query = "其中三期的有多少项？"
                result = answer_query(query, history=history("已完成的临床试验有哪些？"),
                                      db_path=path, use_vector=False, llm=object(), session_id="one")
                self.assertTrue(result["ok"], result["error"])
                self.assertEqual(result["route"], "sql")
                self.assertEqual(result["rows"], [{"试验数量": 1}])
                self.assertEqual(db.execute("SELECT user_query, session_id FROM chat_logs").fetchall(),
                                 [(query, "one")])
                self.assertEqual(db.execute("SELECT nl_query FROM tool_logs").fetchall(), [(query,)])
            finally:
                db.close()


class StreamTests(unittest.TestCase):
    def test_followup_retrieval_and_stream(self):
        received = []
        llm, create = client_for(iter([chunk(None), chunk("第一段"), chunk(" [S1]", "stop")]))
        query = "它的说明书有哪些警告？"
        with patch("rag.qa.retrieve", return_value=([{"title": "文献"}], {})) as retrieve, \
                patch("rag.qa.database.save_log", return_value=10) as save:
            result = answer_query(query, llm=llm, on_delta=received.append,
                                  history=history("Inclisiran 的适应症？", "旧回答 [S4]"))
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["query"], query)
        self.assertEqual(received, ["第一段", " [S1]"])
        self.assertEqual(result["answer"], "".join(received))
        self.assertEqual(result["citations"], [1])
        self.assertEqual(retrieve.call_args.args[1], result["resolved_query"])
        prompt = create.call_args.kwargs["messages"][-1]["content"]
        self.assertIn("Inclisiran", prompt)
        self.assertNotIn("旧回答", prompt)
        self.assertTrue(create.call_args.kwargs["stream"])
        save.assert_called_once()
        self.assertEqual(save.call_args.args, (query,))
        self.assertEqual(save.call_args.kwargs["bot_response"], result["answer"])

    def test_usage_and_retry_before_first_chunk(self):
        usage = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3))
        llm, create = client_for(TimeoutError(), iter([chunk("内容", "stop"), usage]))
        received = []
        with patch("rag.llm.time.sleep"):
            result = llm.chat(history("示例"), on_delta=received.append)
        self.assertEqual(create.call_count, 2)
        self.assertEqual(received, ["内容"])
        self.assertEqual(result["prompt_tokens"], 5)
        self.assertEqual(result["completion_tokens"], 3)

    def test_no_replay_after_partial_disconnect(self):
        def disconnected():
            yield chunk("未完")
            raise ConnectionError("掉线")

        for stream in [disconnected(), iter([chunk("未完", "length")])]:
            llm, create = client_for(stream)
            received = []
            with patch("rag.qa.retrieve", return_value=([{"title": "文献"}], {})), \
                    patch("rag.qa.database.save_log", return_value=8) as save:
                result = answer_query("说明书中的警告", llm=llm, on_delta=received.append)
            self.assertFalse(result["ok"])
            self.assertTrue(result["stream_error"])
            self.assertIn("未完", result["answer"])
            self.assertIn("中断", result["answer"])
            self.assertEqual(create.call_count, 1)
            self.assertEqual(received, ["未完"])
            self.assertEqual(save.call_args.kwargs["bot_response"], result["answer"])

    def test_hybrid_stream_and_final_table(self):
        llm, create = client_for(iter([chunk("解释 [S1]", "stop")]))
        received = []
        with patch("rag.qa.retrieve", return_value=([{"title": "文献"}], {})), \
                patch("rag.agent.sql_agent.answer_sql_question", return_value={"ok": True, "answer": "测试表"}):
            result = answer_query("哪些临床试验被终止了，可能的原因是什么？", log=False,
                                  llm=llm, on_delta=received.append)
        self.assertEqual(result["route"], "hybrid")
        self.assertEqual(received, ["解释 [S1]"])
        self.assertIn("测试表", result["answer"])
        self.assertEqual(create.call_count, 1)
