# L-Expansion 文献分类体系与检索词库

第一阶段聚焦 siRNA，不无边界扩展至全部生物医药领域。支持多标签，统计唯一文献时按作品身份去重，不重复计数。

## 1. 研究方向（参考结构，按真实可获取分布调整并留痕）

| 代码 | 方向 | 参考目标 | 核心检索主题 |
|---|---|---:|---|
| D1 | siRNA 效率预测与设计 | 125 | siRNA efficacy prediction, siRNA potency prediction, siRNA sequence design, siRNA thermodynamic stability, siRNA transfer learning, siRNA active learning |
| D2 | 化学修饰与构效关系 | 100 | chemically modified siRNA, siRNA chemical modification, siRNA structure-activity relationship, 2'-O-methyl, phosphorothioate, GalNAc conjugation |
| D3 | 脱靶与安全性 | 75 | siRNA off-target effects, seed-mediated off-target, immune stimulation, hepatotoxicity, renal toxicity |
| D4 | RNAi 基础机制 | 75 | RNA interference, RNA-induced silencing complex, Argonaute, RISC loading, passenger strand, target mRNA cleavage |
| D5 | 递送与 GalNAc | 50 | GalNAc conjugated siRNA, lipid nanoparticle, siRNA delivery, endosomal escape, ASGPR |
| D6 | 数据集与 Benchmark | 50 | siRNA dataset, siRNA benchmark, Huesken dataset, CMsiRNAdb, siRNAOD³, siRBench |
| D7 | 相关 AI 方法 | 25 | RNA language model, foundation model, transfer learning, active learning, uncertainty quantification |

## 2. 分层筛选规则

1. **L1 元数据规则**：题名/摘要命中 siRNA/RNAi/小核酸核心词且排除明显无关病原体/病毒载体主题；保留命中理由。
2. **L2 语义/词项相关性评分**：基于方向主题词典与题名/摘要加权覆盖度计算 0–1 分数，记录评分器版本；支持缩写与同义词扩展（siRNA = small interfering RNA，RISC = RNA-induced silencing complex，GalNAc = N-acetylgalactosamine）。
3. **L3 LLM 辅助分类**：仅对边界样本（分数接近阈值）启用，且默认离线关闭；不得冒充人工审核。
4. **L4 人工审核队列**：核心论文、跨方向争议与高价值疑难文献进入队列；当前人工审核结果为空，不伪造。

每条候选记录：相关性评分、方向标签、文献类型、筛选理由、筛选规则版本、是否需人工审核。

## 3. 核心论文种子库（须逐篇核实真实题名、作者、DOI、发表状态与全文来源）

| 名称 | 核实状态 | 说明 |
|---|---|---|
| Huesken 经典 siRNA 数据研究 | 待通过 P0 接口核实 | 指 Huesken et al. 2005 Nat Biotechnol 大规模 siRNA 效率数据集 |
| OligoFormer | 待核实 | 已有 A 类书目卡片 `10.1093/bioinformatics/btae577`，全文开放状态待核 |
| ENsiRNA | 待核实 | 不得假定存在可获取全文 |
| FENNEC | 待核实 | 历史专利分支曾核实其官方源码不含专利提取流程 |
| SiaRNA | 待核实 | 须核实真实题名与 DOI |
| siRBench | 待核实 | 须核实真实题名与 DOI |
| CMsiRNAdb | 待核实 | 本项目已有官方 TSV 26 列 43,153 行；论文全文状态待核 |
| siRNAOD³ | 待核实 | 公开科研成果，须核实是否有同行评审论文 |
| SilOracle | 待核实 | 须核实是否正式发表 |
| 经典设计规则与化学修饰研究 | 待核实 | 从核心论文参考文献与被引文献扩展 |

> 种子库核实结果在真实采集后回填至 `LITERATURE_DATA_MANIFEST.json`；未核实或无可获取全文者明确标注，不假定存在。
