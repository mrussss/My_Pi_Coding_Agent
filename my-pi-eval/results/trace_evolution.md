# 失败轨迹驱动的受控 Harness 进化

## 问题与实现

已有模型对照揭示了两种可观测失败。pytest #11148 和 Pylint #7080 的基线都曾在第二个请求将交替表达式送入默认字面匹配的 Grep，并在 10 个请求后仍没有提交排名。返回空结果后继续扩大搜索，未必能解决工具语义误用。两种故障都适合设计评测侧的干预。 [历史轨迹](model_fit.jsonl) · [Grep 实现](../../src/my_coding_agent/tools/grep.py)

复用现有 CodingAgent、Bubblewrap、定位评分和 API 计量。生成模型只看到历史两题的每轮工具名、空结果、错误参数形状、字节数与结束状态。任务 ID、源码、查询参数原文、参考位置及以后用于验收的题面均不进入生成请求。模型输出两个短文本策略，选择启动指导、首次 Grep 无匹配时追加反馈、最后一次请求提醒收尾等位置。只读任务通过现有结果和请求 Hook 应用策略，模型没有生成可执行代码或修改权限配置。最后一轮提醒会重写请求视图中的用户消息，可能打破缓存前缀，其请求开销按实际用量计入。 [脚本](../scripts/run_trace_evolution.py) · [现有 Hook 契约](../../src/my_agent_core/hooks.py)

实验提前固定三组数据。生成组是前述两个历史失败。验证组是 Pylint #5859、pytest #11143、UXARRAY #1117 和 Flask #4992，分别比较原方案、简单人工指令与两个自动生成策略。验证后冻结一条自动策略，再在 Django #12983、xarray #4493 和 Pylint #7114 上和原方案及人工组进行一次测试。验证和保留组均未参与生成。保留结果可否决上线，无法改选策略。任务通过要求前五个结果覆盖全部参考符号，未提交有效排名或出现漏项均不通过。通过闸门要求至少一个 Fail→Pass、没有 Pass→Fail，样本总推理估价不超过基线的 1.25 倍。未过验证的策略只能做影子测试。 [SWE-bench Lite](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite) · [Loc-Bench](https://huggingface.co/datasets/czlll/Loc-Bench_V1)

## 可复用研究

| 实现 | 可复用机制 | 项目取舍 |
| --- | --- | --- |
| AgentDevel | 从症状归因到单主线版本准入，逐任务翻转比总通过率更有解释力。作者报告 SWE-bench Lite 11%→22%，其工作使用 Claude Sonnet 4.5 及多个迭代。 | 复用翻转准入方法和独立测试的原则，候选更改限制在可审计的 Hook 指导。 |
| auto-harness | `run_gate` 冻结可修改文件范围，分阶段统计回归集和验证表现，从修复题补充回归池。 | 复用边界与比较思路，等价的边界由策略字段和沙盒提供。未移植其 Git 写入与训练主循环。 |
| EvoSkill | 提案、生成、验证和分支 frontier 分离，源码 `_pick_shortest_failure` 还考虑失败轨迹的输入规模。 | 沿用小而信息密集的失败证据与候选分离。现有 Hook 负责执行，候选内容无需写成 Skill。 |
| RRSI | 用独立 worktree 冻结保留评测，`calibrate` 估计噪声，`select_round` 比较分数、成本和可准入性。 | 复用冻结评测思想，单次配对不足以校准波动。真实发布应在扩大重复证据后再做噪声校准。 |
| Kode 与 RuoCun | Kode 的 `eval/evolve.ts` 做候选行数预算、候选保留与历史审计。RuoCun 公开逐题用量、判分来源和离线发布验收材料。 | 本轮继续保留失败与费用记录。Kode 仅复跑基线失败集的准入逻辑自身看不到 Pass→Fail，本实验重跑基线已通过样本。 |
| Harness² | Propose–Probe–Compose 支持并行或串行的任务内递归改进，能使用 Codex 或 OpenCode 执行。 | 本实验是跨任务的离线发布流程，只有一轮候选生成和独立保留测试。 |

[AgentDevel 实验及消融](https://arxiv.org/html/2601.04620v1) · [auto-harness 准入源码](https://github.com/neosigmaai/auto-harness/blob/52360dbbeb8cea8886d90778e634a145c51da735/gating.py) · [EvoSkill 运行器](https://github.com/sentient-agi/EvoSkill/blob/36f6f04952293d7054145550c2b9f0b0411bff1c/src/loop/runner.py) · [RRSI 选择循环](https://github.com/google-research/rrsi/blob/be50316e1db05914068a973f322770ef08ed7ba1/rrsi/loop.py) · [Kode 自进化源码](https://github.com/krlyanwelix/Kode/blob/d153a28107f9cb0970ae02da160c1fad53eb6d56/eval/evolve.ts) · [RuoCun 评测记录](https://github.com/hmmgotit/RuoCun/tree/f43dcb1912293881e136218da4a45cb08abaca7b/docs/benchmark) · [Harness² 实验入口](https://github.com/google-research/harness2/tree/6868817518876de8fd170c6a8354daca273b6191)

## 对照结果

| 数据 | 策略 | 完整符号定位 | 平均 Recall@5 | 请求数 | 合计估价 | 每次通过估价 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 验证 | 原方案 | 2/4 | 50.0% | 22 | ¥0.03993 | ¥0.01996 |
| 验证 | 人工启动指导 | 2/4 | 62.5% | 23 | ¥0.03613 | ¥0.01807 |
| 验证 | 生成 A | 3/4 | 87.5% | 26 | ¥0.04593 | ¥0.01531 |
| 验证 | 生成 B | 2/4 | 62.5% | 25 | ¥0.04119 | ¥0.02060 |
| 保留 | 原方案 | 1/3 | 33.3% | 23 | ¥0.03475 | ¥0.03475 |
| 保留 | 人工启动指导 | 1/3 | 33.3% | 23 | ¥0.03483 | ¥0.03483 |
| 保留 | 冻结生成 A | 2/3 | 66.7% | 21 | ¥0.04060 | ¥0.02030 |
| 保留补测 | 人工同触发策略 | 2/3 | 66.7% | 23 | ¥0.05114 | ¥0.02557 |

- **准入筛出了总分掩盖的回归。** 两条自动策略都使 Pylint #5859 从零覆盖变为完整覆盖。基线已找到相关文件，却把真正的打开方法归给了另一个同文件类。B 在 pytest #11143 从通过变失败，从而被拒绝。A 无 Pass→Fail，保留集在 Pylint #7114 再得一个 Pass，合计请求 23→21、总估价增加 16.9%、每次通过估价下降 41.6%。两个改进样本都属于历史生成资料涉及的 Pylint 仓库，因此证据支持同仓库的新任务，对陌生仓库的定位提升尚未观察到。
- **人工匹配检查分离了部分触发差异。** 原人工对照只用启动指导，补测单独加入与自动策略相同的空搜索和末轮槽位。补测的规则在查看最终保留结果前写定，在主实验之后发起，每题一次，不影响冻结候选和选择。人工同样定位到 Pylint #7114，把目标符号排第 2，自动 A 排第 1。两者覆盖一样。行程和费用差异仅是一次后置对照的观察，无法说明自动生成文本比人工触发规则更有效。
- **失败归因变得更精确。** 自动 A 的两道新增通过都触发过空搜索指导，在结束前已形成排名。它的末轮规则在 xarray #4493 触发后仍未促成有效回答。保留组缺少正则标志的交替搜索次数，基线为 2、生成 A 为 3、同触发人工为 0。这次改善是搜索转入阅读和提交的证据，不能归为 Grep 契约误用更少。

共 28 条真实定位会话及 3 次生成请求。首次响应根对象形状错误，第二次响应触及过窄的标点校验。两次拒绝都未进入任务评测，费用均计入。189 次请求全部有服务端用量，未命中、命中、输出分别为 225,306、835,200、21,777 Token，按周六官方低峰费率估计合计 **¥0.329118**，其中生成阶段为 ¥0.0046226。主批余额快照减少 ¥0.11，与请求估价不能逐笔核销，另有共享账户影响。历史生成输入的既有轨迹是沉没成本，当前金额只覆盖本轮调用。 [原始用量、策略与轨迹](trace_evolution.jsonl) · [DeepSeek 官方费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

**选型含义。** 这个方向存在可复现的候选生成、对照、拒绝与独立验证闭环，可继续用作离线评测工具。收益只见于符号定位小样本，且人工同触发策略在保留题取得相同覆盖。单次配对、只读任务、仅一种模型和含同仓库改进都限制了推广。离线闭环可作为第三亮点方向，最可迁移的工程成果是保留版本、逐任务翻转和成本约束的发布纪律。冻结规则的更广采用范围由下述新仓库确认决定。

## 新仓库确认

在冻结候选 A 后，从训练、验证及首批保留均未使用的三个仓库各选 SWE-bench Lite test 的第一条符合条件的 Python 维护任务。按公开行顺序检查常规维护任务和可定位到已有符号的源补丁。选中 Astropy 第 0 行、scikit-learn 第 184 行、SymPy 第 223 行。以同一任务分别运行原工具、同触发点人工规则和冻结 A，不重新生成或调参。

| 对照 | 完整符号定位 | Fail→Pass / Pass→Fail | 请求 | 估价 |
| --- | ---: | ---: | ---: | ---: |
| 原工具 | 1/3 | 0 / 0 | 22 | ¥0.03816 |
| 同触发点人工规则 | 1/3 | 1 / 1 | 26 | ¥0.05967 |
| 冻结生成 A | 1/3 | 0 / 0 | 23 | ¥0.04773 |

人工规则在 SymPy 提交有效排名，Astropy 耗尽预算。自动规则在 Astropy 保持通过，SymPy 和基线一样未提交结果。三组在 scikit-learn 均覆盖三处参考符号中的两处。A 没有跨仓新增通过，费用比基线高 25.1%，因此未过原有准入条件。将首批保留与新确认组描述性相加，自动 3/6、原工具 2/6、同触发点人工 3/6。确认批计 71 次请求，估价 ¥0.14556，余额快照差为 ¥0.00。跨两批合计 260 次请求，估价 ¥0.47468。 [冻结确认方案与请求](trace_evolution_confirmation.jsonl)

## 复现

按 [原定位实验](../../docs/core/09-structure-aware-aci.md#复现) 组织源码快照和两个 Python 环境。使用 SWE-bench Lite 的 test 行 45、148、159、161、164、167，另取 Loc-Bench V1 的 test 第 0 行。按实例 ID 整理到 `cases.json`，使用每行的 `repo` 与 `base_commit` 取得 codeload 快照。提交哈希和每轮生成结果均在原始记录。`--reuse-generation` 可以冻结已记录候选，仍会对所有评测会话发起模型请求。

```bash
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
.venv/bin/python my-pi-eval/scripts/run_trace_evolution.py "$PI_CORPUS"
.venv/bin/python my-pi-eval/scripts/run_trace_evolution.py "$PI_CORPUS" \
  --reuse-generation my-pi-eval/results/trace_evolution.jsonl
.venv/bin/python my-pi-eval/scripts/run_trace_evolution.py "$PI_CORPUS" --matched-human
# Add the three confirmation snapshots listed above to the corpus.
.venv/bin/python my-pi-eval/scripts/run_trace_evolution.py "$PI_CORPUS" \
  --confirm-frozen my-pi-eval/results/trace_evolution.jsonl
```
