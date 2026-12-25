# 品牌迁移映射（Nucleo ← Helix）

原则：渐进式迁移，仅改面向用户的位置；不做全仓库字符串替换，保护科研数据、评测与历史冻结材料的确定性。

## 1. 本专项已迁移（面向用户；2026-12-25 确认方案 A + 浅色默认后落地）

| 位置 | 改版前 | 改版后 | 状态 |
| --- | --- | --- | --- |
| 浏览器 Tab 标题 `app.py::set_page_config(page_title=...)` | `Helix · 小核酸研究台` | `Nucleo · 核酸科研智能工作台` | 已落地 |
| 浏览器图标 `page_icon` | `🧬` | `assets/nucleo/favicon-a.svg`（方案 A 原创连续链） | 已落地 |
| 关于菜单 `menu_items["About"]` | 未配置 | Nucleo 中英文产品描述与标语 | 已落地 |
| 顶栏品牌 `ui_style.brand()` | Helix + 小核酸研究台 | 方案 A Logo（浅/深自动切换）+ Nucleo + 核酸科研智能工作台 | 已落地 |
| 可折叠侧边栏与面包屑 `ui_style.sidebar_nav/breadcrumb` | 无 | 仅列出真实页签与全局状态说明，不新增假入口 | 已落地 |
| 登录页品牌与文案 `ui_style.login_art()` | Helix / 小核酸药物研究助手 | Nucleo / 从证据到发现 / From evidence to discovery. | 已落地 |
| 首页引导 `ui_style.intro()` | 探索小核酸药物研究 | 保留科研语义，增加标语与溯源说明 | 已落地 |
| 全局样式与主题色 `workspace.css`、`.streamlit/config.toml` | 旧绿色 `#00796c` 与 `--helix`/`--mark` | `--n-*` Design Tokens、浅/深/跟随系统、Nucleo 配色 | 已落地 |
| 装饰图案 `ui_art.helix()` | 大面积双螺旋投影插画 | `pattern()` 原创连续链几何底纹（兼容旧函数名） | 已落地 |
| 科研工作台用户可见文案 `nucleic/workbench.py`（3 处） | `Helix 提取候选…` / `Helix 提取候选分区` / `Helix 目标字段` | `Nucleo …`（仅显示文案；`helix_candidate` 等底层取值不变） | 已落地 |
| 页脚 `ui_style.render_footer()` | 无品牌前缀 | `Nucleo · 仅供科研信息检索，不构成用药建议` | 已落地 |
| 用户可见的产品描述、新增品牌文档与预览页 | 无 | Nucleo / Nucleic Acid Research Intelligence / 标语 | 已生成 |

## 2. 本专项暂不迁移（保持 Helix）

| 类别 | 实例 | 保留原因 | 未来迁移风险 |
| --- | --- | --- | --- |
| Python 包与模块名 | `nucleic`、`literature`、`rag`、`app.py` | 导入路径、测试与评测脚本全量依赖 | 改名需全量回归与跨分支协调 |
| 数据库与服务文件 | `system_logs.db`、`nucleic_db.sqlite3`、`chroma_db/` | 科研数据主键、来源与历史审核绑定 | 改名可能导致历史溯源断裂 |
| 表/列/数据取值 | `source_type='helix_candidate'`、`helix_generic` 导出格式、`PARSER_VERSION='helix-patent-parser/0.1.0'` | 导出契约、评测器与内容哈希涉及这些字符串；改动即改变科研语义或哈希 | 需版本迁移与重新冻结 |
| 环境变量与启动脚本 | `HELIX_*`、`Start-Helix*.ps1`、`scripts/helix_runtime.ps1` | 部署配置、云端与一键启动依赖 | 需同步调整所有脚本与云端配置 |
| Git 仓库名与 Tag | `LOAFER288/Helix.git`、`v0.4.0`～`v0.8.2` | 历史不可改写 | 不建议改写 |
| 历史文档与冻结证据 | `docs/` 下既有报告、`docs/screenshots/`、`data/` | 验收追溯依据 | 保持原样，只新增专项文档 |
| 独立标注任务包与评测答案 | `output/Helix_Independent_Annotation_Batch01_v0.8.2/`、`Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`、`Helix_Annotation_Schema_v0.8.2.json`、评测器常量 | 盲法隔离与已发出的任务包一致性；本专项不读取其内容 | 须由负责人统一决策，且不得破坏盲法 |

内部仍出现 Helix 不代表改版失败；UI-6 将核查所有面向用户文本中无遗留旧品牌名（除明确标注的历史说明）。

## 3. 公开同名初步检索（非法律商标审查）

2026-12-25 公开检索发现：
- 开源 RNA 三维结构预测模型 **Nucleo**（Stanford / HHMI Janelia / NVIDIA / UCSD，`github.com/RNA-Structure-AI-HHMI/nucleo`，Apache-2.0，bioRxiv 预印本 2026-12）。
- 商用服务 **NucleoPhi**（`nucleophi.com`），涉及寡核苷酸设计。

风险与建议：
1. 本专项按负责人已确认的品牌名执行，不自行更名。
2. 该检索仅基于公开网页结果，**不构成法律意义上的商标、域名或不正当竞争审查**；未购买域名、未注册商标。
3. 对外展示时始终使用完整描述「Nucleo · 核酸科研智能工作台 / Nucleic Acid Research Intelligence」，不得暗示与上述模型或企业存在关联、授权或同源关系；Logo 必须与上述任何第三方标志显著不同（本专项三套原创几何标志均独立设计）。
