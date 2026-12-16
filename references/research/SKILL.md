---
name: research
description: 面向人工智能、管理科学和大数据的研究设计、文献综述、论文写作与实验复现。记录分析计划、逐次引用证据和结果来源，按交付类型执行自动检查，论文与综述另需独立审稿。软件开发需求使用 dev。
metadata:
  argument-hint: <研究主题，或已有任务目录>
---

# 严谨科研流程

任务输入：$ARGUMENTS

目标：交付的每条引用都真实存在，并且确实支持论文里的说法；每个数字都能追到产出它的脚本和数据；
论文结论与实验结果一致；局限和偏离都如实披露。

## 硬规则

任何阶段都不能违反。检查分工和脚本能力边界见 [integrity.md](references/integrity.md)，文件格式按需读 [引用证据](references/evidence/citations.md) 或 [结果与数字](references/evidence/results.md)。

1. **不编造。** 文献、作者、年份、页码、引语、数据、样本量、实验结果、统计量、访谈内容，都不能凭记忆或推测写出。
2. **引用先核验。** bib 条目从 Crossref、arXiv、DataCite 或出版商页面导出，不手敲。每个被引文献都在
   `sources/` 留存实际阅读的版本，用 `source` 绑定引用键。`evidence/cite-claims.jsonl` 逐次记录主张、摘录与位置。查过正式版本后才能保留预印本。读不到原文，就不能用它支撑具体论断。
3. **数字可追溯。** 论文中的结果数字只能写成占位符 `{{r:文件.键|格式}}`，由 `render` 从 `results/*.json` 生成。
   结果、图和中间数据都用 `run` 执行 `code/` 下的脚本生成，脚本只登记本次运行实际生成的文件。只能在外部机器运行的结果用 `stamp` 登记为外部运行并单独披露。
   其他数字（文献中的数字、预设参数、常数）登记到 `evidence/numbers-allow.jsonl`，写明来源并限定到具体位置。
4. **做不到就停下说明。** 拿不到数据、跑不了实验、查不到文献时，报告用户并写“未执行 / 待补”，
   不能拿合成数据、估计值或“示意结果”顶替。确实使用模拟或合成数据的，论文中必须明示。
5. **结果照实报告。** 不显著、负结果、与假设相反的结果都要写。不挑选结果，不为了显著反复改分析。
   偏离事前计划或正式预注册的地方记入 `log.md`，并在论文中披露。
6. **按范围验收。** 执行 `python3 <本 skill 目录>/scripts/research.py gate <任务目录>`，并完成对应阶段的实质核对。
   自动通过仅说明被检查的材料符合结构和版本要求。不能据此宣称用户已确认、审稿独立、实验已复现或引文支持论点。

## 工具

从本技能目录运行 `python3 scripts/research.py`。保留同目录的 `source_text.py` 和模板。文本与网页使用标准库。处理 PDF 前先运行 `python3 scripts/research.py doctor`。缺少 `pypdf` 和 `pdftotext` 时，优先检查 Codex 自带 Python 或项目虚拟环境，用通过检测的同一解释器执行 `cite` 和 `gate`。也可在虚拟环境中用 `python -m pip install pypdf`，或使用同版权威 HTML 全文。依赖缺失不能登记成人工摘录例外。

| 子命令 | 作用 |
|---|---|
| `init <任务目录> --domain ai,ms,bigdata [--scope paper\|review\|design] [--method quantitative\|qualitative\|theory] [--format md\|tex] [--outline 提纲]` | 建任务目录和对应章节，默认完整定量论文 |
| `source <任务目录> <引用键> sources/<文件> --version <实际阅读版本>` | 绑定原文哈希、阅读版本与 bib 条目。预印本和版本更新见 [引用证据](references/evidence/citations.md#原文和版本) |
| `search <任务目录> <引用键或 sources/文件> <关键词…> [--chars N] [--limit N]` | 在已登记原文中定位含全部关键词的段落，代替通读长 PDF 找摘录 |
| `excerpt <任务目录> <引用键> [--use N] [--chars N]` | 显示每条摘录在原文中的前后文，供写作复查和审稿核对 |
| `seal <任务目录>` | 用户明确确认后锁定当前计划摘要，不能代替确认或正式预注册 |
| `run <任务目录> --script <脚本> [--inputs <输入…>] [--outputs <必需输出…>] [--seed <种子>] -- <命令>` | 执行命令，保存日志和运行记录到 `runs/`，只登记本次生成或内容有变化的结果、图和中间数据。`--outputs` 列出的文件运行前会移开，必须由命令重新写出。失败的运行保留记录，不登记输出 |
| `stamp <任务目录> <文件> --script <脚本> --command <命令> --note <运行位置与作业号> --log <日志>` | 只用于无法在本机运行的外部结果，gate 单列，审稿须逐个核对日志 |
| `prov <任务目录>` | 检查运行记录、脚本和输入有没有变，并沿中间数据追到原始数据；计划重新锁定后，旧结果须重跑，或在 log.md 加一行“沿用旧结果”类型的记录写明理由 |
| `render <任务目录>` | 用结果值替换占位符，生成 `paper/paper.md` 或 `paper.tex` |
| `audit <任务目录>` | 拦截未登记的结果和定量表达，另列需结合上下文判断的数量词 |
| `cite <任务目录> [--literature] [-v] [--refresh]` | 加 `--literature` 查文献矩阵，默认查正文每次引用。核对每条摘录、来源版本和元数据，人工例外单列 |
| `status <任务目录>` / `next <任务目录>` | 各阶段是否满足推进条件、计划实验的产出进度、最近日志和下一步；`next` 只显示下一步。只做导航，不代替 gate |
| `fingerprint <任务目录>` | 当前论文和证据的指纹，写进审稿报告 |
| `checklist <任务目录>` | 按计划中的领域输出审稿报告第 4、5 节表格，标出与主干重复的项 |
| `gate <任务目录> [--offline] [--draft]` | 按计划中的交付类型检查。离线只用已有匹配记录和人工凭证，缺记录会失败。`--draft` 用于写作阶段，跳过审稿报告 |

领域代码：`ai` 人工智能，`ms` 管理科学，`bigdata` 大数据。可以多选，例如在大数据上做机器学习，就选 `bigdata,ai`。

## 流程

主干七个阶段，三个领域共用。领域包在设计、分析、审稿三处加入各自的要求。

| 阶段 | 执行文件 | 领域包参与 | 产出 | 推进条件 |
|---|---|---|---|---|
| 1 问题 | [question.md](references/stages/question.md) | | plan.md 第 1–3 节 | 问题可回答，假设可证伪 |
| 2 文献 | [literature.md](references/stages/literature.md) | 检索来源 | lit/、refs.bib、cite-claims.jsonl | `cite --literature` 通过 |
| 3 设计 | [design.md](references/stages/design.md) | 按方法选择设计项 | plan.md 第 4–9 节 | **用户确认**后填写记录并运行 `seal` |
| 4 执行 | [execute.md](references/stages/execute.md) | | data/、code/、results/、figures/ | `prov` 通过，计划实验都有产出或未执行记录 |
| 5 分析 | [analysis.md](references/stages/analysis.md) | 分析阶段必须产出 | results/、figures/、findings.md、log.md | `prov` 通过，偏离已记录 |
| 6 写作 | [writing.md](references/stages/writing.md) | 报告规范 | paper/paper.src.* | `gate --draft` 通过 |
| 7 审稿 | [review.md](references/stages/review.md) | 审稿检查表 | review/report.md | `gate` 全部通过 |

领域包：[ai.md](references/domains/ai.md)、[management-science.md](references/domains/management-science.md)、
[big-data.md](references/domains/big-data.md)。

## 准备任务

0. **导师定题：** 题目、创新点或方向由导师给出时，把计划顶部的 `任务来源` 改为“导师定题”，在第 0 节逐字记录原题、原话位置和每条要求，并把每条要求对应到第 3 节可证伪的假设。导师的创新点是待验证的目标，不是已成立的结论。结果不支持时如实报告、分析原因并给出后续建议；发现已有人做过、资源不足或方向需要调整时，列出证据请导师决定。
1. **任务目录：** 用户指定的位置优先。其次，在 Git 仓库内放 `research/<slug>/`；不在仓库内则放 `~/research/<slug>/`。
   目录已存在时，先运行 `status`，按它指出的阶段读对应执行文件，再读 `plan.md`、`log.md`、`findings.md` 接着做，不重建。上下文压缩或换会话后同样先运行 `status`。
2. **领域：** 按研究内容选择领域包。拿不准时问用户，给出推荐。
3. 按用户目标选择 `--scope` 和 `--method` 后运行 `init`。论文格式默认 Markdown，LaTeX 使用 `--format tex`。保留计划模板的字段名与表格标题。旧任务先按 [迁移说明](references/migration.md) 核对。
   `--outline` 仅影响新稿章节。纯综述固定为 `review`。其他任务默认按质性 `qualitative`、理论 `theory` 或定量领域选提纲。定量单领域默认 `ai-method`、`management` 或 `bigdata`，跨领域默认 `empirical`。AI 应用选 `ai-application`，运筹优化选 `optimization`。已有稿件不覆盖，可据 [提纲清单](templates/outlines.json) 调整。写作时按 [写作阶段](references/stages/writing.md) 分节读取指导。
4. 交付范围写入计划第 9 节。`gate` 读取计划顶部的交付类型，不用命令行切换验收标准。
   - `design` 研究设计走 1–3，核对矩阵、摘录和确认版计划，人工复核凭证后交付。无需论文、实验或审稿报告。
   - `review` 纯文献综述走 1、2、6、7，核对矩阵及正文、生成稿、数字和审稿报告。无需实验计划确认或自有实验结果。涉及定量合并或新分析时走完整论文流程。
   - `paper` 完整论文走 1–7。定量或混合研究用 `quantitative`，需登记结果、正文占位符和发现清单。纯质性研究用 `qualitative`，纯理论用 `theory`，分别复核编码材料或证明。含自有定量结果时不可用后两者免检。

## 推进规则

- 每个阶段先读执行文件再动手。不确定做到哪一步时运行 `next`。领域包只读当前阶段对应的小节（见流程表“领域包参与”列），审稿用 `checklist` 生成检查表。产物写进任务目录，不能只留在对话里。
- 下游发现上游问题时，退回上游阶段，受影响的下游重做。未受影响的决定照常沿用。
- 走第 3 阶段的任务，由用户确认计划后才能运行 `seal`。计划发生变化，保留旧版并按设计阶段重新确认。
- 计划确认之前不做正式分析。可以先探查数据能否获取、有哪些字段、规模多大，
  但不看核心变量之间的关系，以免“先看结果再定假设”。
- 用户的话只能由用户自己说。`plan.md` 的“状态：已确认”只能在用户明确确认之后写入，并把用户原话记进确认记录。
- **以下情况停下来问用户：**
  - 需要付费数据库或数据权限
  - 涉及人类被试或个人数据，需要伦理审批
  - 需要大量算力
  - 需要改动已确认的设计
  - 遇到会改变研究方向的选择
- 论文和综述交给未参与写作的独立审稿人或子代理，做法见 [review.md](references/stages/review.md)。所有 `manual_quote` 必须由审稿人打开原页逐条复核。无独立审稿条件时标记待审，不得自签。

## 交付

向用户报告以下内容：

- gate 的完整输出
- 确认版设计或渲染后论文的路径
- 适用时附审稿报告路径，以及其中仍然存在的“重要”和“建议”项
- 事前计划、正式预注册状态与实际偏离
- 导师定题时，`gate` 输出的每条“导师要求 R… →”状态：支持、不支持、不确定或未执行
- 计划中未执行或部分完成的实验与假设及原因、外部运行结果及其日志位置
- 只读过摘要的引用
- 人工凭证核验的引用、自动无法匹配的摘录及其人工复核依据、保留预印本的原因
- 局限与未完成项

脚本检查不了的部分（见 integrity.md 的“脚本能力边界”）也要说明：由谁检查了，结论是什么。
