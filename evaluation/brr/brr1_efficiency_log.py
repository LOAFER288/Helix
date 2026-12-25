"""BR-R1.6：人工效率对照实验记录工具（只提供空表与统计器，不虚构任何耗时）。

用法（在 my_agent 目录）：
    python evaluation/brr/brr1_efficiency_log.py init
    python evaluation/brr/brr1_efficiency_log.py summarize
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

AGENT = Path(__file__).resolve().parents[2]
ROOT = AGENT.parent
OUT = ROOT / "output/brr_work/人工效率对照记录表_v0.8.1.xlsx"
U = "不可估计"

HEADERS = [
    "记录ID", "标注人", "专利公开号", "表格ID", "难度等级", "实验条件",
    "模式(完全人工/Helix辅助)", "批次/轮次", "原件阅读时间(s)", "序列录入时间(s)",
    "化学修饰整理时间(s)", "实验数据录入时间(s)", "关系匹配时间(s)", "错误修正时间(s)",
    "最终复核时间(s)", "总人工耗时(s)", "最终正确记录数量", "最终漏提取数量",
    "单条正确记录人工成本(s)", "备注",
]


def init_efficiency_log(path: Path = OUT) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "效率对照记录"
    ws.append(HEADERS)
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for row in ws.iter_rows():
        for cell in row:
            cell.number_format = "@"
    ws.freeze_panes = "A2"
    ws2 = wb.create_sheet("实验协议要点")
    ws2.append(["项目", "内容"])
    for k, v in [
        ("对照设计", "同一专利/表格分配给不同标注人员时采用交叉平衡顺序，控制学习效应与人员差异"),
        ("难度分层", "按 native_text / fullpage_scan / 有线表 / 无线表 / 跨页表分层报告，不混合平均"),
        ("模式定义", "完全人工：只提供原件截图与字段字典；Helix 辅助：提供候选与证据坐标，仍由人工核对原件"),
        ("记录规则", "每项耗时按实际计时填写，空值表示未测量；禁止事后估算或编造节省比例"),
        ("统计口径", "单条正确记录人工成本 = 总人工耗时 / 最终正确记录数量；漏提取按独立 A 级金标准核定"),
        ("当前状态", "无实际人工耗时数据，所有节省比例输出「不可估计」"),
    ]:
        ws2.append([k, v])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def summarize_efficiency_log(path: Path = OUT) -> dict:
    if not path.exists():
        return {"status": "no_data", "mode_means": U, "note": "尚未开展真实人工对照实验"}
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb["效率对照记录"]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return {"status": "no_data", "mode_means": U}
    hdr = [str(x or "") for x in rows[0]]
    data = [dict(zip(hdr, r)) for r in rows[1:] if any(str(x or "").strip() for x in r)]
    out = {"status": "ok" if data else "no_data", "rows": len(data), "mode_means": U,
           "note": "不虚构实际人工耗时或节省比例"}
    if not data:
        return out
    by_mode: dict[str, list[float]] = {}
    total_ok = total_missed = 0
    for r in data:
        mode = str(r.get("模式(完全人工/Helix辅助)") or "").strip()
        try:
            t = float(r.get("总人工耗时(s)"))
        except (TypeError, ValueError):
            continue
        by_mode.setdefault(mode, []).append(t)
        try:
            total_ok += float(r.get("最终正确记录数量") or 0)
            total_missed += float(r.get("最终漏提取数量") or 0)
        except (TypeError, ValueError):
            pass
    out["mode_means"] = {k: round(sum(v) / len(v), 3) for k, v in by_mode.items() if v} or U
    out["total_correct_records"] = total_ok
    out["total_missed_records"] = total_missed
    out["time_saving_ratio"] = U  # 仅在两种模式均有真实数据且难度匹配后才可计算
    return out


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "init"
    if cmd == "init":
        print("WROTE", init_efficiency_log())
    elif cmd == "summarize":
        print(json.dumps(summarize_efficiency_log(), ensure_ascii=False, indent=2))
    else:
        raise SystemExit("usage: brr1_efficiency_log.py [init|summarize]")


if __name__ == "__main__":
    main()
