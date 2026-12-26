"""Nucleo 品牌重塑 UI 专项回归：品牌迁移、主题系统与隔离边界。

只检查公开样式与组件输出，不读取任何独立标注答案，也不修改科研数据。
"""

import unittest
from pathlib import Path
from unittest.mock import patch

import ui_art
import ui_style

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "ui-rebranding"


class NucleoBrandTests(unittest.TestCase):
    def test_concept_a_logo_assets_exist_and_safe(self):
        for name in ("logo-a-light.svg", "logo-a-dark.svg", "logo-a-mono.svg",
                     "wordmark-a-light.svg", "wordmark-a-dark.svg", "favicon-a.svg"):
            p = ROOT / "assets" / "nucleo" / name
            self.assertTrue(p.is_file(), f"missing {name}")
            text = p.read_text(encoding="utf8")
            self.assertIn("<svg", text)
            self.assertNotIn("<script", text.lower())
            stripped = text.replace('xmlns="http://www.w3.org/2000/svg"', "")
            self.assertNotIn("http://", stripped)
            self.assertNotIn("https://", stripped)
        self.assertEqual(ui_art.LOGO.strip(), (ROOT / "assets" / "nucleo" / "logo-a-light.svg").read_text(encoding="utf8").strip())
        # 方案 A 的连续链路径与中央菱形锚点
        self.assertIn("M9.5 31.5V12.6", ui_art.LOGO)
        self.assertIn('fill="#328B78"', ui_art.LOGO)
        # 旧双螺旋装饰图已被替换为连续链底纹
        self.assertNotIn("rotate(30 20 20)", ui_art.LOGO)
        self.assertNotIn("b4f5db", ui_art.helix())

    def test_tokens_match_confirmed_palette(self):
        css = (ROOT / "workspace.css").read_text(encoding="utf8")
        for token, value in (
            ("--n-brand-primary", "#174C47"),
            ("--n-brand-accent", "#328B78"),
            ("--n-bg", "#F7F8F6"),
            ("--n-surface", "#FFFFFF"),
            ("--n-text-primary", "#202B29"),
            ("--n-text-secondary", "#66756F"),
            ("--n-border", "#DFE5E1"),
            ("--n-selected", "#E5F0EB"),
        ):
            self.assertIn(f"{token}: {value}", css)
        self.assertIn('html[data-nucleo-theme="dark"]', css)
        for semantic in ("success", "warning", "error", "info", "pending", "unknown", "unverified", "disabled"):
            self.assertIn(f"--n-sem-{semantic}-fg", css)
            self.assertIn(f"--n-sem-{semantic}-bg", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn(":focus-visible", css)

    def test_bootstrap_supports_light_dark_system_with_persistence(self):
        js = ui_style._bootstrap_js()
        for needed in ("localStorage", "nucleo-theme", "prefers-color-scheme",
                       "data-nucleo-theme", "__nucleoSyncTheme", "data-nucleo-nav"):
            self.assertIn(needed, js)
        self.assertNotIn("eval(", js)
        self.assertNotIn("fetch(", js)

    def test_brand_html_has_no_legacy_user_facing_name(self):
        captured = []
        with patch.object(ui_style.st, "html", side_effect=lambda body, **kw: captured.append(str(body))):
            ui_style.brand()
            ui_style.login_art()
            ui_style.intro()
            ui_style.section_title("管线速查", "说明")
            ui_style.overview({"literature": 1, "labels": 2, "pipeline": 3, "trials": 4})
            ui_style.render_footer()
            ui_style.render_badges([("文献问答", "route")])
            ui_style.theme_switch()
            rendered = "\n".join(captured)
        self.assertIn("Nucleo", rendered)
        self.assertIn("核酸科研智能工作台", rendered)
        self.assertIn("From evidence to discovery.", rendered)
        self.assertNotIn("Helix", rendered)
        self.assertNotIn("小核酸研究台", rendered)
        self.assertIn('data-nucleo-theme-choice="light"', rendered)
        self.assertIn('data-nucleo-theme-choice="dark"', rendered)
        self.assertIn('data-nucleo-theme-choice="system"', rendered)
        self.assertIn('aria-label="界面主题选择"', rendered)

    def test_sidebar_discloses_canvas_limitation_and_no_fabricated_nav(self):
        captured = []
        fake_sidebar = type("Sidebar", (), {"html": lambda self, body, **kw: captured.append(str(body))})()
        with patch.object(ui_style.st, "sidebar", fake_sidebar):
            ui_style.sidebar_nav(["智能问答", "管线速查"])
            nav = "\n".join(captured)
        self.assertIn('data-nucleo-nav="智能问答"', nav)
        self.assertIn('data-nucleo-nav="管线速查"', nav)
        self.assertNotIn('data-nucleo-nav="小核酸数据库"', nav)
        self.assertIn("n-dark-note", nav)
        self.assertIn("模型输出不代表人工审核结论", nav)

    def test_nav_registry_contains_only_real_tabs(self):
        all_nav = [item for _, items in ui_style.NAV_GROUPS for item in items]
        self.assertEqual(len(all_nav), len(set(all_nav)))
        for label in all_nav:
            self.assertIn(label, {
                "智能问答", "管线速查", "试验复盘", "文献中心", "小核酸数据库",
                "专利提取工作台", "人工审核工作台", "BR批量提取", "系统日志",
            })
        app_py = (ROOT / "app.py").read_text(encoding="utf8")
        self.assertIn('page_title="Nucleo · 核酸科研智能工作台"', app_py)
        self.assertIn('favicon-a.svg', app_py)
        self.assertNotIn('page_icon="🧬"', app_py)
        self.assertIn("ui_style.sidebar_nav(all_labels)", app_py)

    def test_no_external_cdn_in_runtime_styles(self):
        css = (ROOT / "workspace.css").read_text(encoding="utf8")
        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("cdn.jsdelivr.net", css)
        self.assertNotIn("unpkg.com", css)
        self.assertNotRegex(css, r"url\(https?://")

    def test_confirmed_docs_and_assets_present(self):
        for name in ("UI_AUDIT.md", "UI_BASELINE.md", "PAGE_INVENTORY.md", "REBRANDING_PLAN.md",
                     "BRAND_GUIDELINES.md", "DESIGN_TOKENS.md", "ICON_SYSTEM.md", "LOGO_CONCEPTS.md",
                     "BRAND_MIGRATION_MAP.md", "UI_CHECKPOINT_1_REPORT.md"):
            self.assertTrue((DOCS / name).is_file(), f"missing {name}")
        self.assertTrue((DOCS / "baseline" / "integrity_baseline.json").is_file())

    def test_wcag_contrast_of_confirmed_tokens(self):
        def lum(hex_color):
            rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            lin = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
            return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

        def cr(a, b):
            hi, lo = sorted([lum(a), lum(b)], reverse=True)
            return (hi + 0.05) / (lo + 0.05)

        for label, fg, bg in (
            ("light text/surface", "#202B29", "#FFFFFF"),
            ("light text/bg", "#202B29", "#F7F8F6"),
            ("light secondary/surface", "#66756F", "#FFFFFF"),
            ("light accent-text/surface", "#277565", "#FFFFFF"),
            ("light primary/on-primary", "#174C47", "#FFFFFF"),
            ("dark text/surface", "#E6EEEA", "#18211E"),
            ("dark secondary/surface", "#9AAEA5", "#18211E"),
            ("dark primary/surface", "#86CCB6", "#18211E"),
            ("dark on-primary/primary", "#101715", "#86CCB6"),
        ):
            self.assertGreaterEqual(cr(fg, bg), 4.5, label)


if __name__ == "__main__":
    unittest.main()
