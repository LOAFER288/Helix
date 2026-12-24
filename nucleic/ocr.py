"""本地 OCR 适配器：独立环境子进程 + 结果缓存 + 失败恢复 + 核苷酸逐字符风险提示。

引擎选择：本机 Python 3.13、CPU 环境，评估 PaddleOCR 完整框架依赖过重且兼容性风险高，
选用 RapidOCR（PaddleOCR 检测/识别模型的 ONNX Runtime 实现，CPU 可运行，模型体积小），
安装在独立虚拟环境（默认 output/ocr-venv），不污染 Helix 主环境。
OCR 输出仅作为低置信度候选证据，绝不直接作为可信科研数据，也不自动纠正碱基。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from nucleic.db import sha256_bytes, sha256_text, utc_now

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OCR_PYTHON = ROOT.parent / "output" / "ocr-venv" / "Scripts" / "python.exe"
DEFAULT_OCR_CACHE = ROOT.parent / "output" / "milestone-b-runtime" / "ocr_cache"
WORKER = Path(__file__).resolve().parent / "ocr_worker.py"
OCR_ENGINE_TAG = "rapidocr_onnxruntime_v1"

# 严格碱基/已知标记集合，用于风险提示而非自动改写
_STRICT_NUC = set("AUGCTIRYSWKMBDHVN")
_CONFUSABLE = set("O0l1I5S8B2Z?")
_NUC_RUN_RE = re.compile(r"[AUGCTINYRSWKMBDHVmfsd+*()\[\]0-9\-/\s]{8,}")


def ocr_char_risks(lines: list[dict[str, Any]], *, min_seq_chars: int = 6,
                   low_score: float = 0.85) -> list[dict[str, Any]]:
    """对 OCR 文本中的疑似核苷酸片段给出逐字符风险提示，不执行任何自动纠正。"""
    hints: list[dict[str, Any]] = []
    for line in lines:
        if isinstance(line, str):
            line = {"text": line, "score": 1.0}
        text = str(line.get("text") or "")
        score = float(line.get("score") or 0)
        for m in _NUC_RUN_RE.finditer(text):
            run = m.group(0)
            core = re.sub(r"\s+", "", run)
            nuc = sum(1 for ch in core.upper() if ch in "AUGCT")
            if nuc < min_seq_chars:
                continue
            char_risks = []
            for idx, ch in enumerate(run):
                up = ch.upper()
                if ch.isspace() or up in _STRICT_NUC or ch in "mfsd+*()[]-/":
                    risk = None
                elif ch in _CONFUSABLE:
                    risk = "confusable_character"
                elif up in _STRICT_NUC:
                    risk = "case_or_font_uncertain"
                else:
                    risk = "unknown_character"
                if risk:
                    char_risks.append({"char_index": idx, "char": ch, "risk": risk,
                                       "note": "OCR 疑似字符，请对照原件图像人工核对，禁止自动改写"})
            if char_risks or score < low_score:
                hints.append({
                    "raw_text": run, "line_bbox": line.get("bbox"), "line_score": score,
                    "low_confidence_line": score < low_score,
                    "char_risks": char_risks,
                    "note": "均为低置信度 OCR 风险提示；不自动纠正 T/U、不删除未知字符或修饰",
                })
    return hints


class OCRClient:
    def __init__(self, *, python_path: str | Path | None = None,
                 cache_dir: str | Path | None = None, dpi: int = 150,
                 max_attempts: int = 3, timeout_seconds: int = 180,
                 env: dict[str, str] | None = None):
        self.python_path = Path(python_path or os.environ.get("HELIX_OCR_PYTHON") or DEFAULT_OCR_PYTHON)
        self.cache_dir = Path(cache_dir or os.environ.get("HELIX_OCR_CACHE") or DEFAULT_OCR_CACHE)
        self.dpi = int(dpi)
        self.max_attempts = int(max_attempts)
        self.timeout_seconds = int(timeout_seconds)
        self.env = env

    def available(self) -> dict[str, Any]:
        if not self.python_path.exists():
            return {"available": False, "reason": f"OCR python not found: {self.python_path}"}
        try:
            proc = subprocess.run(
                [str(self.python_path), "-c", "import rapidocr_onnxruntime, importlib.metadata as m; print(m.version('rapidocr-onnxruntime'))"],
                capture_output=True, text=True, timeout=60, env=self.env)
            if proc.returncode != 0:
                return {"available": False, "reason": (proc.stderr or proc.stdout or "").strip()[:300]}
            return {"available": True, "engine": "rapidocr_onnxruntime",
                    "engine_version": proc.stdout.strip(), "python": str(self.python_path)}
        except Exception as exc:
            return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    def _cache_path(self, key: str) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        return self.cache_dir / f"{key}.json"

    def cache_key(self, pdf_sha: str, page_no: int, dpi: int) -> str:
        return sha256_text(f"{OCR_ENGINE_TAG}|{pdf_sha}|{page_no}|{dpi}")[:32]

    def recognize_pdf_page(self, pdf_path: str | Path, page_no: int, *,
                           retry_failed: bool = True, force: bool = False) -> dict[str, Any]:
        """按需渲染单页并 OCR；成功/失败均落缓存，失败尝试受 max_attempts 限制。"""
        pdf = Path(pdf_path)
        raw = pdf.read_bytes()
        pdf_sha = sha256_bytes(raw)
        dpi = self.dpi
        key = self.cache_key(pdf_sha, page_no, dpi)
        cache_file = self._cache_path(key)
        if cache_file.exists() and not force:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("status") == "ok":
                cached["from_cache"] = True
                return cached
            if not retry_failed or int(cached.get("attempts", 0)) >= self.max_attempts:
                cached["from_cache"] = True
                return cached
        previous_attempts = 0
        if cache_file.exists():
            try:
                previous_attempts = int(json.loads(cache_file.read_text(encoding="utf-8")).get("attempts", 0))
            except Exception:
                previous_attempts = 0
        attempt = previous_attempts + 1
        record: dict[str, Any] = {
            "cache_key": key, "engine": "rapidocr_onnxruntime", "engine_tag": OCR_ENGINE_TAG,
            "pdf_sha256": pdf_sha, "physical_page": page_no, "dpi": dpi,
            "attempts": attempt, "status": "failed", "created_at": utc_now(),
            "lines": [], "text": "", "elapsed_ms": 0, "error": None,
        }
        started = time.time()
        tmp_img = None
        try:
            if attempt > self.max_attempts:
                record["error"] = "max_attempts_exceeded"
                cache_file.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
                return record
            if not self.python_path.exists():
                raise FileNotFoundError(f"OCR python missing: {self.python_path}")
            import pymupdf
            doc = pymupdf.open(str(pdf))
            if page_no < 1 or page_no > len(doc):
                doc.close()
                raise ValueError(f"page out of range: {page_no}/{len(doc)}")
            page = doc[page_no - 1]
            zoom = dpi / 72.0
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
            fd, tmp_name = tempfile.mkstemp(prefix=f"helix_ocr_p{page_no}_", suffix=".png")
            os.close(fd)
            tmp_img = Path(tmp_name)
            pix.save(str(tmp_img))
            doc.close()
            proc = subprocess.run(
                [str(self.python_path), str(WORKER), str(tmp_img)],
                capture_output=True, text=True, timeout=self.timeout_seconds, env=self.env)
            if proc.returncode != 0 and not proc.stdout.strip():
                raise RuntimeError((proc.stderr or "ocr worker failed").strip()[:500])
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            if payload.get("error"):
                raise RuntimeError(payload["error"])
            lines = payload.get("lines") or []
            # 像素坐标换算为 PDF 点坐标（左上原点）
            for line in lines:
                if line.get("bbox"):
                    line["pdf_bbox"] = [round(v / zoom, 2) for v in line["bbox"]]
                if line.get("box"):
                    line["pdf_box"] = [[round(px / zoom, 2), round(py / zoom, 2)] for px, py in line["box"]]
            lines.sort(key=lambda l: (round(l["bbox"][1], 1) if l.get("bbox") else 0,
                                      l["bbox"][0] if l.get("bbox") else 0))
            text = "\n".join(str(l.get("text") or "") for l in lines)
            record.update({
                "status": "ok", "engine_version": payload.get("engine_version"),
                "lines": lines, "text": text, "elapsed_ms": int((time.time() - started) * 1000),
                "nucleotide_hints": ocr_char_risks(lines),
            })
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            record["elapsed_ms"] = int((time.time() - started) * 1000)
        finally:
            if tmp_img is not None:
                try:
                    tmp_img.unlink()
                except OSError:
                    pass
        cache_file.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        record["from_cache"] = False
        return record

    def page_adapter(self, pdf_path: str | Path):
        """返回适配 extract_pdf_pages 的回调：仅在页面缺文本时按需 OCR。"""
        def _adapter(page: Any, page_no: int, pdf: str | Path = pdf_path) -> dict[str, Any]:
            res = self.recognize_pdf_page(pdf, int(page_no))
            return {
                "text": res.get("text") or "",
                "status": res.get("status"),
                "cache_key": res.get("cache_key"),
                "engine": res.get("engine"),
                "engine_version": res.get("engine_version"),
                "elapsed_ms": res.get("elapsed_ms"),
                "lines": res.get("lines") or [],
                "nucleotide_hints": res.get("nucleotide_hints") or [],
                "error": res.get("error"),
            }
        return _adapter

    def region_cache_key(self, pdf_sha: str, page_no: int, dpi: int, clip_rect: list[float]) -> str:
        clip_str = ",".join(f"{float(v):.2f}" for v in clip_rect)
        return sha256_text(f"{OCR_ENGINE_TAG}|region|{pdf_sha}|{page_no}|{dpi}|{clip_str}")[:32]

    def recognize_region(self, pdf_path: str | Path, page_no: int,
                         clip_rect: list[float] | tuple[float, ...], *,
                         dpi: int | None = None, force: bool = False) -> dict[str, Any]:
        """对指定 PDF 矩形区域做局部 OCR（不整页上传/扫描），带独立持久化缓存。

        返回 lines 中每项包含 pdf_bbox（整页 PDF 点坐标）与 crop_pixel_bbox（裁剪图像素坐标）。
        """
        pdf = Path(pdf_path)
        pdf_sha = sha256_bytes(pdf.read_bytes())
        dpi_use = int(dpi or self.dpi or 300)
        clip = [round(float(v), 2) for v in clip_rect]
        key = self.region_cache_key(pdf_sha, page_no, dpi_use, clip)
        cache_file = self._cache_path(key)
        if cache_file.exists() and not force:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            cached["from_cache"] = True
            return cached
        started = time.time()
        record: dict[str, Any] = {
            "cache_key": key, "engine": "rapidocr_onnxruntime", "engine_tag": OCR_ENGINE_TAG,
            "pdf_sha256": pdf_sha, "physical_page": page_no, "dpi": dpi_use, "clip_pdf_rect": clip,
            "region_mode": "embedded_image_bbox", "status": "failed", "created_at": utc_now(),
            "lines": [], "text": "", "elapsed_ms": 0, "error": None,
        }
        tmp_img = None
        try:
            if not self.python_path.exists():
                raise FileNotFoundError(f"OCR python missing: {self.python_path}")
            import pymupdf
            doc = pymupdf.open(str(pdf))
            page = doc[int(page_no) - 1]
            zoom = dpi_use / 72.0
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                  clip=pymupdf.Rect(*clip), colorspace=pymupdf.csGRAY)
            fd, tmp_name = tempfile.mkstemp(prefix=f"helix_ocr_region_p{page_no}_", suffix=".png")
            os.close(fd)
            tmp_img = Path(tmp_name)
            pix.save(str(tmp_img))
            doc.close()
            proc = subprocess.run(
                [str(self.python_path), str(WORKER), str(tmp_img)],
                capture_output=True, text=True, timeout=self.timeout_seconds, env=self.env)
            if proc.returncode != 0 and not proc.stdout.strip():
                raise RuntimeError((proc.stderr or "ocr worker failed").strip()[:500])
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            if payload.get("error"):
                raise RuntimeError(payload["error"])
            lines = []
            for line in payload.get("lines") or []:
                item = dict(line)
                b = item.get("bbox")
                if b and len(b) == 4:
                    item["crop_pixel_bbox"] = b
                    item["pdf_bbox"] = [round(clip[0] + b[0] / zoom, 2), round(clip[1] + b[1] / zoom, 2),
                                        round(clip[0] + b[2] / zoom, 2), round(clip[1] + b[3] / zoom, 2)]
                    item["bbox"] = item["pdf_bbox"]  # 统一供网格行列坐标匹配使用
                lines.append(item)
            lines.sort(key=lambda l: (round(l["pdf_bbox"][1], 1) if l.get("pdf_bbox") else 0,
                                      l["pdf_bbox"][0] if l.get("pdf_bbox") else 0))
            record.update({
                "status": "ok", "engine_version": payload.get("engine_version"),
                "lines": lines, "text": "\n".join(str(l.get("text") or "") for l in lines),
                "elapsed_ms": int((time.time() - started) * 1000),
            })
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            record["elapsed_ms"] = int((time.time() - started) * 1000)
        finally:
            if tmp_img is not None:
                try:
                    tmp_img.unlink()
                except OSError:
                    pass
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        record["from_cache"] = False
        return record
