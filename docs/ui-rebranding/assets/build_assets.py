#!/usr/bin/env python3
"""生成 Nucleo 三套原创抽象 SVG Logo 的全部变体。零外部依赖、零外链、可复现。"""
from __future__ import annotations

from pathlib import Path

OUT = Path(__file__).resolve().parent

LIGHT = {"primary": "#174C47", "accent": "#328B78", "text": "#202B29", "sub": "#66756F"}
DARK = {"primary": "#86CCB6", "accent": "#4BA58E", "text": "#E6EEEA", "sub": "#9AAEA5"}
MONO = {"primary": "currentColor", "accent": "currentColor", "text": "currentColor", "sub": "currentColor"}


def mark_a(c: dict[str, str]) -> str:
    """A · 连续链：单笔连续链形成 N 的骨架，中央菱形核苷酸节点标记方向。"""
    return f'''<path d="M9.5 31.5V12.6a3.2 3.2 0 0 1 5.8-1.9l4.9 8.2c1.1 1.8 2.4 3 4.3 3 2.4 0 4-2 4-4.4V8.5"
      fill="none" stroke="{c['primary']}" stroke-width="4.2" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M20 16.7 23.3 20 20 23.3 16.7 20Z" fill="{c['accent']}"/>
<path d="M7 31.5h5M28 8.5h5" fill="none" stroke="{c['accent']}" stroke-width="2.2" stroke-linecap="round"/>'''


def mark_b(c: dict[str, str]) -> str:
    """B · 知识核心：四角索引模块围合中心证据核，体现结构化数据与可信定位。"""
    return f'''<g fill="{c['primary']}">
<rect x="7.5" y="7.5" width="7.5" height="7.5" rx="1.6"/>
<rect x="25" y="7.5" width="7.5" height="7.5" rx="1.6" opacity=".48"/>
<rect x="7.5" y="25" width="7.5" height="7.5" rx="1.6" opacity=".48"/>
<rect x="25" y="25" width="7.5" height="7.5" rx="1.6"/>
</g>
<path d="M15 11.25h10M20 15v10M15 28.75h10" fill="none" stroke="{c['primary']}" stroke-width="1.5" opacity=".55" stroke-linecap="round"/>
<path d="M20 16.4 23.6 20 20 23.6 16.4 20Z" fill="{c['accent']}"/>'''


def mark_c(c: dict[str, str]) -> str:
    """C · 聚合核心：三路证据流汇聚于六边形核心，外环留口体现开放溯源。"""
    return f'''<g fill="none" stroke="{c['primary']}" stroke-width="3" stroke-linecap="round">
<path d="M7 10.5c6.5 0 8.6 6.2 11.6 8.2"/>
<path d="M7 29.5c6.5 0 8.6-6.2 11.6-8.2"/>
<path d="M33 20c-4.8 0-6.4 0-8.4 0"/>
</g>
<path d="M22.5 12.6 28.8 16.3v7.4l-6.3 3.7-6.3-3.7v-7.4Z"
      fill="{c['primary']}" fill-opacity=".12" stroke="{c['primary']}" stroke-width="2.2" stroke-linejoin="round"/>
<circle cx="22.5" cy="20" r="3" fill="{c['accent']}"/>'''


MARKS = {"a": ("连续链", mark_a), "b": ("知识核心", mark_b), "c": ("聚合核心", mark_c)}


def svg_mark(key: str, c: dict[str, str], size: int = 40, title: str = "Nucleo") -> str:
    body = MARKS[key][1](c)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40" width="{size}" height="{size}" '
            f'role="img" aria-label="{title}">\n<title>{title}</title>\n{body}\n</svg>\n')


def svg_wordmark(key: str, c: dict[str, str]) -> str:
    body = MARKS[key][1](c)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 268 48" width="268" height="48" '
            f'role="img" aria-label="Nucleo 核酸科研智能工作台">\n<title>Nucleo 核酸科研智能工作台</title>\n'
            f'<g transform="translate(4 4)">{body}</g>\n'
            f'<text x="56" y="30" font-family="Inter,Segoe UI,Microsoft YaHei,sans-serif" font-size="26" '
            f'font-weight="700" letter-spacing="-0.8" fill="{c["text"]}">Nucleo</text>\n'
            f'<line x1="158" y1="13" x2="158" y2="35" stroke="{c["sub"]}" stroke-opacity=".5" stroke-width="1"/>\n'
            f'<text x="170" y="29" font-family="Segoe UI,Microsoft YaHei,PingFang SC,sans-serif" font-size="14" '
            f'font-weight="500" fill="{c["sub"]}">核酸科研智能工作台</text>\n</svg>\n')


def main() -> None:
    files: list[str] = []
    for key in MARKS:
        for variant, palette in (("light", LIGHT), ("dark", DARK), ("mono", MONO)):
            name = f"logo-{key}-{variant}.svg"
            (OUT / name).write_text(svg_mark(key, palette, title=f"Nucleo · {MARKS[key][0]} · {variant}"), encoding="utf8")
            files.append(name)
        for variant, palette in (("light", LIGHT), ("dark", DARK)):
            name = f"wordmark-{key}-{variant}.svg"
            (OUT / name).write_text(svg_wordmark(key, palette), encoding="utf8")
            files.append(name)
        # favicon 使用 32px 独立标志（无文字，缩小时保持清晰）
        name = f"favicon-{key}.svg"
        (OUT / name).write_text(svg_mark(key, LIGHT, size=32, title=f"Nucleo favicon · {MARKS[key][0]}"), encoding="utf8")
        files.append(name)
    print(f"generated {len(files)} SVG assets in {OUT}")
    print("\n".join(files))


if __name__ == "__main__":
    main()
