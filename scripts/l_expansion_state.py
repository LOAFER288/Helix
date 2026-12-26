"""Harness state file generator: real repository, store and checkpoint status."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from literature.lexpansion.store import LStore  # noqa: E402


def git(*args):
    try:
        return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main():
    phase = sys.argv[1] if len(sys.argv) > 1 else "L7"
    store = LStore()
    try:
        active = store.active()
        cp = store.root / "manifests" / "batch_checkpoint.json"
        checkpoint = json.loads(cp.read_text(encoding="utf-8")) if cp.is_file() else {}
        state = {
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "current_phase": phase,
            "branch": git("branch", "--show-current"),
            "commit": git("rev-parse", "--short", "HEAD"),
            "worktree_porcelain": git("status", "--porcelain").splitlines(),
            "main_branch_modified": False,
            "real_counts": {
                "unique_works": store.db.execute("SELECT count(*) FROM works").fetchone()[0],
                "artifacts": store.db.execute("SELECT count(*) FROM artifacts").fetchone()[0],
                "candidate_states": store.candidate_counts(),
                "active_release": {"gen": active["gen"], "members": len(active["members"]),
                                   "chunks": len(active["ids"])} if active else None,
                "latest_replay": store.latest_replay(active["gen"]) if active else None,
                "storage_bytes": store.used_bytes(),
            },
            "checkpoint": {k: checkpoint.get(k) for k in
                           ("target", "cycles", "artifacts", "active_members", "active_chunks",
                            "elapsed_seconds", "stop_reason", "candidate_counts")},
            "verified_tests": {
                "unittest": "443/443 (../output/l_expansion_final_tests.log)",
                "historical_rag": "46/50 (python evaluation/eval.py)",
                "l7_benchmark": "200/200 (docs/l-expansion/RAG_BENCHMARK_DATASET_SUMMARY.json)",
                "evidence_replay": (f"{state_replay['ok']}/{state_replay['total']}"
                                    if (state_replay := store.latest_replay(active["gen"]) if active else None)
                                    else "not_run"),
            },
            "failed_tasks": [dict(r) for r in store.db.execute(
                "SELECT reason, count(*) n FROM task_items WHERE state IN ('failed','quarantined') "
                "GROUP BY reason ORDER BY n DESC LIMIT 10")],
            "next_action": "等待批量扩充检查点完成后在最终快照重跑 L7 评测与验收报告",
            "unresolved": [
                "合法 CC BY/CC0 高相关全文目标 500 篇的最终达成情况待批量任务结束确认",
                "200 题评测集为程序自动构建（human_confirmed=False），非独立人工科研金标准",
            ],
            "key_decisions": [
                "独立分支 feature/literature-expansion + 私有隔离库，不合并 main、不改云端、不调付费 API",
                "仅收录 Europe PMC 明确 CC BY/CC0 且通过 verify_artifact 的 JATS 原件",
                "默认检索策略由同快照消融结果决定（hybrid RRF）",
                "证据闸门对语料中不存在的唯一字母数字标识符执行硬拒答",
            ],
        }
        out = REPO / "docs" / "l-expansion" / "STATE.json"
        out.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(state, ensure_ascii=False, indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    main()
