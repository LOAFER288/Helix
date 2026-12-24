"""独立 OCR worker：在独立虚拟环境中运行 RapidOCR（PaddleOCR ONNX 模型）。

只接收图片路径，输出包含逐行文本、置信度与像素坐标的 JSON；不写入数据库、不修改原件。
"""

from __future__ import annotations

import json
import sys
import time


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: ocr_worker.py <image_path>"}))
        return 2
    image_path = sys.argv[1]
    started = time.time()
    try:
        import importlib.metadata as md
        from rapidocr_onnxruntime import RapidOCR
        try:
            ver = md.version("rapidocr-onnxruntime")
        except Exception:
            ver = "unknown"
        engine = RapidOCR()
        result, _elapse = engine(image_path)
        lines = []
        for item in result or []:
            box, text, score = item[0], item[1], item[2]
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            lines.append({
                "text": str(text),
                "score": round(float(score), 4),
                "box": [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in box],
                "bbox": [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)],
            })
        print(json.dumps({
            "engine": "rapidocr_onnxruntime", "engine_version": ver,
            "lines": lines, "elapsed_ms": int((time.time() - started) * 1000),
        }, ensure_ascii=False))
        return 0
    except Exception as exc:  # 输出结构化失败，绝不伪造文本
        print(json.dumps({"engine": "rapidocr_onnxruntime", "error": f"{type(exc).__name__}: {exc}",
                          "lines": []}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
