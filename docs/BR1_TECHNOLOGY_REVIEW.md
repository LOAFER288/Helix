# BR-1 技术路线与开源实现调研

- 调研日期：2026-12-24
- 范围：FENNEC 论文与官方仓库、CMsiRNAdb、SilOracle、PDF/表格/OCR 解析候选技术。
- 证据分层：本文严格区分「原论文明确描述」「官方源码实际公开」「官方文档核实」「Helix 自主实现」「尚未验证的技术设想」。

## 1. FENNEC：论文方法与开源实现的边界

### 1.1 原论文明确描述（bioRxiv 10.64898/2026.06.13.732049 v1/v2）

论文方法 §2.1 写明：从 Google Patents 检索 Alnylam 的 siRNA 专利（153 篇候选），用 **PaddleOCR PP-StructureV3** 从 PDF 图像提取表格：

| 模块 | 论文指定模型 | 参数 |
| --- | --- | --- |
| 表格单元格检测 | `RT-DETR-L_wired` | 检测边长下限 3000 px、`det_thresh=0.15`、`box_thresh=0.4`、`unclip ratio 1.5–2.0` |
| 表格结构识别 | `SLANeXt_wired` | 同上管线 |
| 文本识别 | `en_PP-OCRv4_mobile_rec` | 英文识别 |

随后把序列表与敲低读数表合并（按细胞系、浓度关联），并用内部工具 **PatentMiner** 对 OCR 恢复不完整的专利（如 APP 数据集）作补充或替代；靶 mRNA 从 NCBI Entrez 下载。最终经 §2.2 质控（列类型纯度 ≥95%、双链 ≥16 nt、修饰核苷酸 >20%、edlib 编辑距离 ≤6、突出端 0/2 bp、引物与 mRNA 编辑距离 ≤6、未知修饰或 <10 处修饰剔除）得到 **42 篇专利、36,394 条数据点**。

### 1.2 官方源码实际公开（github.com/marsico-lab/fennec，GPL-3.0）

仓库仅提供 siRNA 效力预测推理、生成式设计、特征工程、HELM⇄Fennec 记法转换与论文图表分析代码；**不含专利 PDF 解析、表格检测、OCR 或 PatentMiner 代码**。模型权重与 42 篇专利整理数据集托管于 Zenodo DOI `10.5281/zenodo.21824464`（论文与仓库明确声明非商业使用）。因此：**不能声称 Helix 已复现 FENNEC 的专利提取流程**；Helix 仅可借鉴其质控思想（列纯度、双链互补编辑距离、未知修饰保留）。

### 1.3 关键反例核实：wired 模型不等于无线表可用

PaddleOCR 官方文档明确：`SLANeXt_wired` 与 `SLANeXt_wireless` 是**分别针对有线/无线表格训练的专用权重**；单元格检测同样分为 `RT-DETR-L_wired_table_cell_det` 与 `RT-DETR-L_wireless_table_cell_det`；`SLANet_plus` 对无线表与复杂表有增强。因此 FENNEC 论文的 wired-only 配置**不能推断为适用于无线表或混合表**。若未来引入 PaddleOCR，需要表格类型分类器与双权重路由，而不是单模型通吃。

## 2. CMsiRNAdb 与 SilOracle

- **CMsiRNAdb**（He et al., BMC Bioinformatics 2026;27:33）：官网 TSV 实测 26 列、43,153 行；ModMapper 方法为 Trie 最长前缀 + 正则处理括号与特殊符号。Helix 已按其思路在 `nucleic/modifications.py` 实现分版本词典与 Trie 解析，官方全量还原率 83.33%（B 阶段）→ 严格口径 91.43% / 归一化 97.82%（B+ 阶段）。**官方 TSV 只作评测/交叉核验，不输入自动提取流程**。
- **SilOracle**（github.com/BEAM-Labs/SilOracle）：基于语言模型的 siRNA 沉默效率预测与主动学习，训练需单卡 A100-40G 约 2 小时；**不包含专利表格提取流程**。

## 3. 候选文档解析技术对比

| 方案 | 版本/来源依据 | 许可证 | 本地资源 | 单元/表格能力 | 对专利序列的适用性 | Helix 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| PyMuPDF（fitz） | 本机已装；官方 `get_text("dict")` / `find_tables()` | AGPL-3.0 或商业（Artifex） | CPU，极快 | 原生文本块与坐标、矢量线表格 | 原生文本层专利最佳；扫描页无效 | 继续作为原生层主解析器；注意分发许可义务 |
| pdfplumber | 官方文档；未安装 | MIT | CPU，纯 Python | 基于字符/线条的表格与单元格坐标 | 有线原生表补充 | 可作为可选轻量依赖在隔离环境评估，非必需 |
| RapidOCR（onnxruntime） | `output/ocr-venv` 已装 | Apache-2.0 | CPU，模型小 | 文本检测+识别，无原生表格结构 | 序列字符易把 `I/l/1` 误作 `A/T`，需多尺度与序列表交叉核验 | 现役局部 OCR 引擎；保留原文与候选修正 |
| PaddleOCR PP-StructureV3 | 官方文档 v3.0.1/v3.3.1 | Apache-2.0 | CPU 可跑但 SLANeXt 351 MB、RT-DETR 124 MB，需下载模型 | 有线/无线分权重、单元格检测、结构 HTML | FENNEC 论文采用；wired 权重不覆盖无线表 | 留作对照候选；本阶段不盲目下载大模型 |
| Docling | 技术报告与官方对比页（v2.148.0） | MIT；TableFormer CDLA-Permissive-2.0/Apache-2.0 | CPU 1.8–6.6 s/页，默认 RapidOCR | TableFormer 结构识别、版面与阅读顺序 | 许可最宽松，适合通用版面 | 备选升级路径；需先小样本对比再决定是否引入 |
| MinerU | 官方 README（3.x/4.x） | Apache-2.0 附加条件（月活/营收阈值与署名） | CPU pipeline 16 GB+ 内存、20 GB 磁盘、模型较大 | 版面+表格 HTML、跨页合并、VLM 后端 | 中文扫描件强，但部署成本高 | 不默认引入；仅记录为高成本备选 |
| Table Transformer / RT-DETR 系列 | FENNEC/PP-StructureV3 文档 | 见各模型卡 | 需模型权重与推理环境 | 表格检测与结构 | 需与 OCR 联合调校 | 暂不单独引入 |

**选型原则**：不因模型出现在 FENNEC 论文中就默认适用。优先用 PyMuPDF 原生层 + 已有 RapidOCR 局部 OCR + Helix 确定性网格/坐标算法构成分层流水线；只有在不牺牲证据可重放性的前提下，才按小样本对比结果引入新模型。

## 4. Helix 现有能力与待升级项

- 已实现：`nucleic/documents.py`（PDF 逐页分类、跨页 ST.25、ST.26 XML、Google Patents 辅助 HTML 解析、OCR 行转表格）、`nucleic/image_tables.py`（300 DPI 区域局部 OCR、暗像素网格、合并单元格识别）、`nucleic/ocr.py`（RapidOCR 适配器）、`nucleic/modifications.py`（词典+Trie）、`nucleic/extraction.py`（候选生成与持久化）、`nucleic/content_hash.py` 与 `nucleic/frozen_view.py`（v0.7.3 审核与冻结一致性）。
- 待升级：整页扫描图像的表格区域检测与低分辨率页面预筛；无线表格结构恢复；单元格折行序列的 OCR 交叉核验；ST.25/ST.26 与正文双链角色核对；专利内修饰定义优先于全局字典；跨页实体关联与专用适配器隔离。

## 5. 优先级建议

1. **P0 覆盖率瓶颈**：先解决整页扫描图像（如 CN112020556A 后段、WO 扫描件）的页面预筛与表格区域定位，避免 1300+ 页全页 OCR。
2. **P0 序列可靠性**：局部多尺度 OCR + 独立序列表/互补性交叉核验，疑似字符错误进入审核队列而非自动修正。
3. **P1 结构恢复**：无线表与跨页表格的行列切分、合并单元格与多层表头。
4. **P1 专业解析**：专利内修饰定义优先、化合物编号/别名与实验条件范围继承。
5. **P2 语义辅助**：在确定性解析器之上挂接可离线 mock 的结构化模型接口，不调用付费 API。

## 6. 尚未验证

- PaddleOCR / Docling / MinerU 在 Helix 本地 6 篇真实专利上的精度、速度与内存对比（本轮未下载大型模型，未运行）。
- 非 CN107365771B 专利的条件字段级证据自动定位覆盖率。
- 独立人工金标准（仍为 0 条）。
