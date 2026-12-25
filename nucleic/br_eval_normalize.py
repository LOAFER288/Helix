"""BR-R0.6：有依据的单位归一化与数值比较规则（保留原始值与规范化值）。

规则版本：norm-v0.8.1
- 浓度：nM / μM(==uM) / mM 之间按十进制倍数换算到 nM；质量浓度（μg/mL 等）需分子量，不可换算；
- 时间：min / h(hr,hour,hours) / d(day,days) 换算到 h；周以上不自动换算；
- 百分数：inhibition_pct 与 remaining_expression_pct 是不同指标，禁止直接等价或互推；
- 数值容差：默认严格相等（0）；仅当显式设置 tolerance 且在报告中登记时才允许容差，
  不得静默放宽容差；区间、均值±误差按显式字段解析，不模糊匹配。
"""

from __future__ import annotations

import math
import re
from typing import Any

NORMALIZATION_VERSION = "norm-v0.8.1"
_CONC_TO_NM = {"nm": 1.0, "um": 1000.0, "μm": 1000.0, "mm": 1_000_000.0}
_TIME_TO_H = {"min": 1 / 60, "m": 1 / 60, "h": 1.0, "hr": 1.0, "hour": 1.0,
              "hours": 1.0, "d": 24.0, "day": 24.0, "days": 24.0}
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_CONC_RE = re.compile(r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(nm|μm|um|mm|μg/ml|ug/ml|mg/ml|µm)\b", re.I)
_TIME_RE = re.compile(r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(min|mins|minutes?|h|hr|hrs|hours?|d|days?|weeks?)\b", re.I)


def normalize_concentration(raw: Any) -> dict[str, Any]:
    s = str(raw or "").strip()
    if not s:
        return {"raw": "", "status": "not_reported", "value": None, "unit": "", "canonical_nM": None}
    m = _CONC_RE.search(s)
    if not m:
        return {"raw": s, "status": "not_convertible", "value": None, "unit": "", "canonical_nM": None}
    val = float(m.group(1))
    unit = m.group(2).lower().replace("µ", "μ")
    factor = _CONC_TO_NM.get(unit)
    if factor is None:
        return {"raw": s, "status": "not_convertible", "value": val, "unit": unit, "canonical_nM": None}
    return {"raw": s, "status": "converted", "value": val, "unit": unit,
            "canonical_nM": round(val * factor, 9)}


def normalize_time(raw: Any) -> dict[str, Any]:
    s = str(raw or "").strip()
    if not s:
        return {"raw": "", "status": "not_reported", "value": None, "unit": "", "canonical_h": None}
    m = _TIME_RE.search(s)
    if not m:
        return {"raw": s, "status": "not_convertible", "value": None, "unit": "", "canonical_h": None}
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("week"):
        return {"raw": s, "status": "not_convertible", "value": val, "unit": unit, "canonical_h": None}
    if unit.startswith("min"):
        unit = "min"
    elif unit.startswith("hour") or unit.startswith("hr"):
        unit = "h"
    elif unit.startswith("day"):
        unit = "d"
    factor = _TIME_TO_H.get(unit)
    if factor is None:
        return {"raw": s, "status": "not_convertible", "value": val, "unit": unit, "canonical_h": None}
    return {"raw": s, "status": "converted", "value": val, "unit": unit,
            "canonical_h": round(val * factor, 9)}


def normalize_measurement(raw_value: Any, raw_unit: Any = "", *, metric_type: str = "") -> dict[str, Any]:
    """仅解析纯数值或带单位数值；区间/均值±误差单独标记，不合并为单点值。"""
    val_s = str(raw_value if raw_value is not None else "").strip()
    if not val_s:
        return {"raw": val_s, "unit": str(raw_unit or ""), "status": "not_reported",
                "numeric": None, "interval": None, "mean_sd": None}
    sd = re.search(r"([-+]?\d+(?:\.\d+)?)\s*(?:±|\+/-)\s*([-+]?\d+(?:\.\d+)?)", val_s)
    if sd:
        return {"raw": val_s, "unit": str(raw_unit or ""), "status": "mean_with_error",
                "numeric": None, "interval": None,
                "mean_sd": {"mean": float(sd.group(1)), "error": float(sd.group(2))}}
    rng = re.search(r"([-+]?\d+(?:\.\d+)?)\s*(?:-|~|to)\s*([-+]?\d+(?:\.\d+)?)", val_s)
    if rng:
        return {"raw": val_s, "unit": str(raw_unit or ""), "status": "interval",
                "numeric": None, "interval": [float(rng.group(1)), float(rng.group(2))], "mean_sd": None}
    m = _NUM_RE.fullmatch(val_s)
    if not m:
        return {"raw": val_s, "unit": str(raw_unit or ""), "status": "unparseable",
                "numeric": None, "interval": None, "mean_sd": None}
    return {"raw": val_s, "unit": str(raw_unit or ""), "status": "numeric",
            "numeric": float(m.group(0)), "interval": None, "mean_sd": None}


def numeric_equal(pred: dict[str, Any], ref: dict[str, Any], *, tolerance: float = 0.0) -> dict[str, Any]:
    """严格数值比较；tolerance 仅允许显式传入，且在调用方报告登记。"""
    if tolerance < 0:
        raise ValueError("tolerance must be >= 0")
    pn, rn = pred.get("numeric"), ref.get("numeric")
    if pn is None or rn is None:
        return {"equal": False, "reason": "non_numeric_or_unparseable",
                "tolerance": tolerance, "pred_status": pred.get("status"), "ref_status": ref.get("status")}
    ok = (math.isclose(pn, rn, rel_tol=0.0, abs_tol=tolerance) if tolerance
          else pn == rn)
    return {"equal": ok, "reason": "numeric_equal" if ok else "numeric_mismatch",
            "tolerance": tolerance, "pred_numeric": pn, "ref_numeric": rn}


def equivalent_concentration(pred_raw: Any, ref_raw: Any) -> dict[str, Any]:
    p, r = normalize_concentration(pred_raw), normalize_concentration(ref_raw)
    if p["canonical_nM"] is None or r["canonical_nM"] is None:
        return {"equivalent": False, "reason": "concentration_not_convertible", "pred": p, "ref": r}
    ok = math.isclose(p["canonical_nM"], r["canonical_nM"], rel_tol=0.0, abs_tol=1e-9)
    return {"equivalent": ok, "reason": "canonical_nM_equal" if ok else "canonical_nM_mismatch",
            "pred": p, "ref": r}


def equivalent_time(pred_raw: Any, ref_raw: Any) -> dict[str, Any]:
    p, r = normalize_time(pred_raw), normalize_time(ref_raw)
    if p["canonical_h"] is None or r["canonical_h"] is None:
        return {"equivalent": False, "reason": "time_not_convertible", "pred": p, "ref": r}
    ok = math.isclose(p["canonical_h"], r["canonical_h"], rel_tol=0.0, abs_tol=1e-9)
    return {"equivalent": ok, "reason": "canonical_h_equal" if ok else "canonical_h_mismatch",
            "pred": p, "ref": r}
