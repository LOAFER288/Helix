"""Nucleo 品牌矢量资源与原创连续链背景图案（纯本地 SVG，无外部依赖）。"""

from base64 import b64encode
from functools import lru_cache
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets" / "nucleo"


def data_url(svg: str) -> str:
    return "data:image/svg+xml;base64," + b64encode(svg.encode()).decode()


def svg_url(svg: str) -> str:
    return "url(" + data_url(svg) + ")"


def asset_svg(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf8").strip()


LOGO = asset_svg("logo-a-light.svg")
LOGO_LIGHT = LOGO
LOGO_DARK = asset_svg("logo-a-dark.svg")
LOGO_MONO = asset_svg("logo-a-mono.svg")
FAVICON = asset_svg("favicon-a.svg")
WORDMARK_LIGHT = asset_svg("wordmark-a-light.svg")
WORDMARK_DARK = asset_svg("wordmark-a-dark.svg")


@lru_cache(maxsize=1)
def pattern() -> str:
    """Nucleo 连续链几何底纹：与方案 A 同源的链、节点与证据锚点，非双螺旋。"""
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 420" fill="none">']
    # 三道连续链曲线与核苷酸锚点，颜色克制。
    chains = [
        ("M-40 330 C150 330 170 120 350 120 S540 330 760 300", "#328B78", ".15"),
        ("M-40 260 C130 260 180 60 370 70 S560 250 760 225", "#174C47", ".10"),
        ("M-40 395 C170 390 210 210 400 205 S590 385 760 360", "#328B78", ".11"),
    ]
    for d, stroke, opacity in chains:
        parts.append(f'<path d="{d}" stroke="{stroke}" stroke-opacity="{opacity}" stroke-width="2"/>')
    points = [(110, 266), (218, 168), (350, 120), (448, 186), (562, 272), (642, 244),
              (180, 342), (400, 205), (520, 336), (300, 88)]
    for x, y in points:
        parts.append(f'<circle cx="{x}" cy="{y}" r="3.2" fill="#328B78" fill-opacity=".24"/>')
    for x, y in [(350, 120), (400, 205), (562, 272)]:
        parts.append(f'<path d="M{x} {y-6} L{x+6} {y} L{x} {y+6} L{x-6} {y} Z" '
                     f'fill="#174C47" fill-opacity=".16"/>')
    parts.append("</svg>")
    return svg_url("".join(parts))


def helix() -> str:
    """兼容旧调用名；现返回 Nucleo 连续链图案。"""
    return pattern()
