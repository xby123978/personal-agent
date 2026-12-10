---
name: dev
description: 通用五阶段开发编排（grill → spec → ticket → implement → review），用于功能开发、缺陷修复和工程维护；当前仓库自带 .agents/skills/dev 时改用仓库版本。只在用户输入 /dev 时使用。
argument-hint: <任务描述>
disable-model-invocation: true
---

# 通用任务开发（全局版）

任务输入：$ARGUMENTS

把上面的文本视为任务描述。本 Skill 负责选取任务重点和编排阶段；阶段定义、执行器及推进条件以
[统一五阶段](references/workflow.md#stage-gates)为准，任务目录、交接和恢复使用[任务进度与交接](references/task-workflow.md)。
本 Skill 改编自 fe-tripo-studio 的仓库 dev，去掉了该仓库专属的岛合同、CI 审查适配和 `context/` 路径。

## 优先使用仓库版本

先在当前 Git 仓库根查找 `.agents/skills/dev/SKILL.md`（或 `.claude/skills/dev/SKILL.md`）。存在时停止使用本 Skill，
完整读取并执行仓库版本，任务输入原样传入，阶段 Skill 也使用该仓库的版本；不混用本 Skill 的阶段文件。
不存在时继续执行下文。

<a id="仓库规则入口"></a>
## 仓库规则入口

本 Skill 及各阶段文件所说的「仓库规则」按以下顺序取得，阶段文件中的「执行仓库规则入口」都指这里：

1. 读取仓库根及任务涉及目录的 `AGENTS.md` / `CLAUDE.md`，按其要求读取指向的规则、架构和流程文档。
2. 从 `package.json`、锁文件、构建 / lint / 测试配置和 CI 工作流确认实际技术栈、命令和验证入口。
3. 仓库规则与本 Skill 冲突时，授权、安全和写入边界按仓库规则；其余以仓库规则优先并在进度中注明差异。
   仓库要求先确认才能修改的文件（如全局配置）按其流程确认，不因本工作流跳过。

同一会话已读且版本未变的规则可复用；发现新证据或变更再定向补读。

## 本阶段的 Ponytail 检查

先读取并应用 [Ponytail](references/ponytail.md)，独立调用某阶段时也执行；同版已读可复用。

- 先沿真实入口核对用户目标、现有行为与消费者，再判断复用或新增；不把旧协议直接当目标架构。
- 每次交给阶段执行器时提供原始需求 / 有效决定和当前产物版本，不能只提供上一步的改写稿。
- 进入下一阶段前检查关键行为的承接与必要复杂度；产物互相一致但没有消费者证据，不算完成。
  涉及职责、公开合同、行为或交付范围的变化按现有门禁返回上游，不自行缩票或改验收。

## 准备任务

汇总目标、需求 / 设计稿、接口资料、验收条件和当前源码基线，识别已有实现与复用点。
新能力说明要增加的行为；修复任务固定触发条件和预期行为；维护任务说明保持的行为与允许的差异。
仓库定义了模块 / 分层等架构约定且本任务涉及时，读取对应定义，区分目标合同与源码现状，
按[架构契约](references/workflow.md#architecture-contract)贯穿各阶段。

创建或续用同一份任务进度，确认当前阶段和有效输入。准备动作不单列开发阶段。
用户仅要求方案时完成相应设计工作，不把工作流入口本身当作实施授权。

## 编排与交付

阶段执行器是本 Skill 自带的文件，按需读取：

| 阶段 | 执行器 | 辅助 |
|---|---|---|
| grill | [stages/grill.md](references/stages/grill.md)，模板 [technical-design.md](references/technical-design.md) | [grilling](references/grilling.md)、[domain-modeling](references/domain-modeling.md) |
| spec | [stages/spec.md](references/stages/spec.md) | |
| ticket | [stages/tickets.md](references/stages/tickets.md) | |
| implement | [stages/implement.md](references/stages/implement.md) | |
| review | [stages/review.md](references/stages/review.md) | |

不要用同名的内置或其他 Skill（例如内置 `/code-review`）替代上述文件。

1. 按统一五阶段实际读取并执行当前阶段文件，提供目标、范围、适用规范、产物版本、有效确认和输出位置。
   各阶段内容按任务规模展开，已有有效产物可以核验后复用；不能用路由表或空模板代替阶段工作。
   委派子代理执行某阶段时，把对应阶段文件路径和上述输入一并交给它。
2. 核验阶段交付与未决项，按统一推进条件更新进度并继续。前置迁移作为本任务的方案和工单组成部分，
   不另起迁移流程或审批记录。
3. review 明确选择 Standards 与 Spec，提供确认的方案、规格、工单及固定的实际变更范围。
   范围内实现缺陷返回 implement 修复并复查；需求或设计冲突返回受影响的上游，沿用未受影响的决定。
4. 按[完成条件](references/workflow.md#target)核验需求覆盖、最终 diff、验证和审查结果。
   交付实际结果及限制；稳定知识变化按仓库维护规则处理。
