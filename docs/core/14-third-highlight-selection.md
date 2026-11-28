# My-Pi-Agent 第三亮点选型

**选择失败轨迹驱动的受控 Harness 进化作为第三亮点的工程方向。** 已交付离线候选生成和准入闭环。当前定位策略通过首批保留评测，跨仓库确认未达到准入条件，因此发布范围限于评测工具与复现资产。编辑接口保留原生方案并修复两个正确性问题。增量验证保留为可选实验，最终验收仍用既有全量命令。 [编辑实验](11-editing-study.md) · [受控进化实验](../../my-pi-eval/results/trace_evolution.md) · [跨仓库确认](../../my-pi-eval/results/trace_evolution_confirmation.jsonl)

## 三个候选的证据

| 候选 | 实际瓶颈 | 机制和独立结果 | 采用决定 |
| --- | --- | --- | --- |
| 模型感知编辑 | 历史 15 条修复会话里 34 次 Edit 均报已应用，6 条仍未通过验收。新轨迹另有 15 次空变更报已应用及重复的补丁格式误用。 | 复用 Git 统一 diff 做 130 次字节级重放。只重复旧片段时，上下文可消除 13/13 的歧义。DeepSeek Flash 的真实对照两组均通过 1/3，统一 diff 估算多花 11.4%。 | 保留原生精确编辑。修复重叠匹配及空变更信号。统一 diff 留作实验对照。 |
| 轨迹驱动进化 | 历史 Grep 误用和持续搜索会让模型耗尽回合，人工提示也可能令已通过任务退化。 | 从两条历史失败生成候选，按成本和逐题翻转准入。验证集从 2/4 到 3/4。首批保留集从 1/3 到 2/3。三个新仓库确认均为 1/3。 | 采用离线策略生成和发布判定机制。冻结当前候选并保存拒绝跨仓发布的证据。 |
| 增量验证 | 历史 15 次修复有 82 次含 pytest 的 Bash 调用，累计约 112 秒，包含故障复现、测试及少量复合命令。 | 复用 pytest-testmon，在两套 Flask 全测试和一组 pytest 历史回放评估。原始选择漏掉 2/10 个失败事件。保守回退检出 10/10，计冷启总耗时 60.51 秒，同口径全量为 52.01 秒。 | 作为多轮、大范围测试中值得保留的可选预览。固定范围明确时，现有检查更省。 |

编辑实现兼顾低接入成本和精确性。Aider 的跨模型实验说明格式选择需看具体模型，SWE-Edit 又同时改变了规划和编辑模型，收益不能转移给一个补丁解析器。保守增量预览最容易测量，但其节省依赖测试拓扑与复用次数。受控进化的学习和工程成本居中，真正新增的是用 Agent 自己的失败数据生成决策策略，并在可回放的发布边界检验它。这个机制可以独立置于运行时之外，最适合第三亮点与后续轻量化。 [Aider 格式对照](https://aider.chat/docs/unified-diffs.html) · [SWE-Edit](https://aclanthology.org/2026.findings-emnlp.485/) · [AgentDevel](https://arxiv.org/abs/2601.04620)

## 增量预览与最终验收

Coverage.py 提供执行行跟踪。pytest-testmon 在每次测试后保存测试与执行过的代码块的依赖及指纹，按变化重选并优先跑不稳定测试，沿用上轮失败。其实现还处理包版本变化和环境分区。静态数据及外部服务超出这类代码覆盖索引的范围。mutmut 适合构造可由现有测试检出的变异，本轮采用可追溯的历史补丁逆转与额外的数据变更对照。Kode 及原有完成门禁分别提供运行检查和诊断反馈的参考，测试选择独立于门禁。 [testmon 依赖模型](https://www.testmon.org/blog/determining-affected-tests/) · [pytest-testmon 源码](https://github.com/tarpas/pytest-testmon/blob/4503b22f8ac27034b2ff35fe10326a4e84d6df79/testmon/pytest_testmon.py) · [Coverage.py](https://github.com/coveragepy/coveragepy) · [mutmut](https://github.com/boxed/mutmut) · [原有验证适配器](../../src/my_coding_agent/verification.py)

预览工具复用原有 Bash、取消及结果边界。基于已有索引和 Git 状态，仅在无改动或改动全部位于既有的 `src/` Python 文件时让插件选择子集。冷启、测试数据、配置、文件新增和删除走 `--testmon-noselect`，执行完整声明范围并更新索引。在两个真实任务上用工具入口验证了失败和修复后的结果，同时独立运行原有全量门禁，回归态报告 `verification_failed`，修复态报告 `verified`。这个策略的 Git 边界适合作为预览提示，动态或被 Git 忽略的输入仍可能漏检，最终全量命令提供独立保障。 [实验入口与可注册预览工具](../../my-pi-eval/scripts/run_incremental_verification.py)

从 SWE-bench Lite 的参考修复及官方测试开始建索引，倒放源补丁触发真实缺陷，再重复验证、恢复修复及运行无变化状态。两个 Flask 版本额外修改现有 TOML 测试数据并恢复。pytest 的基准范围使用 `test_pathlib.py`、`test_collection.py`、`test_mark.py`，共 230 个节点。完整接受测试模块在起始环境有 3 个问题，表中只代表声明范围。固定对照选与任务有关的文件，三组任务划定的固定范围都覆盖了观察到的失败，不能推广到未知影响范围。 [原始进程计时、失败节点和门禁结果](../../my-pi-eval/results/incremental_verification.jsonl)

| 检查组 | 主回放 19 个状态耗时 | 检出的失败事件 |
| --- | ---: | ---: |
| 全量声明范围 | 52.01 s | 10/10 |
| 任务相关固定文件 | 14.11 s | 10/10 |
| 原生 testmon | 54.35 s | 8/10 |
| 保守回退 + testmon | 60.51 s | 10/10 |

保守组在 Flask #5063 的首次回归阶段从 475 个节点降到 93 个，耗时 2.13→1.43 秒，首个失败 1.39→1.09 秒。重复冷启后，同一回归阶段从 2.24→1.48 秒。反向例子是 pytest #11148，节点从 230 降到 160，耗时从 4.20→8.93 秒。Flask #4992 的签名变化影响很多调用者，首次回归仍执行或跳过 416/477 个节点，整体耗时也增加。跳过大量测试与反馈加速不总是同向，必须把索引维护和最终验收一起计入。 [原始计时](../../my-pi-eval/results/incremental_verification.jsonl)

## 进化方向的采用边界

现有 Runtime 保持原事件、Hook、取消与可靠执行语义。Context Engineering 负责保存和压缩已取得的信息。第三方向通过离线实验决定哪些工具交互策略值得发布。直接复用现有 CodingAgent、Hook 和评测沙盒，项目新增的是失败特征提取、类型受限的自动生成、冻结版本、任务翻转账和双阶段准入。工作区、默认提示以及运行中权限配置没有由生成器写入。这个技术问题与 Go Feed 的服务端吞吐和数据一致性互补，面试可以追问为什么总分持平会掩盖退化、如何隔离保留集、何时成本门限否决一次表面改善。 [受控进化入口](../../my-pi-eval/scripts/run_trace_evolution.py)

首批保留组的新增通过出现在生成样本已涉及的 Pylint 仓库。更换为 Astropy、scikit-learn、SymPy 后，原工具、冻结自动规则、同触发点人工规则均通过 1/3。人工组同时出现一次修复和一次退化。自动组无翻转，费用 ¥0.04773，原工具 ¥0.03816，人工组 ¥0.05967。两批独立定位描述性合计为自动 3/6、原工具 2/6、同触发点人工 3/6，后者含较晚执行的补测，单次配对只能说明已观察到的结果。没有加入更多规则来追这批题。现阶段量化成果是用于判定候选的闭环及其真实拒绝记录，任务修复、跨仓普适收益仍需新的独立证据。 [条件匹配实验](../../my-pi-eval/results/trace_evolution.md) · [跨仓库冻结决策](../../my-pi-eval/results/trace_evolution_confirmation.jsonl)

**可用简历表述**

> 在 My-Pi-Agent 的异步工具运行时上实现离线 Harness 策略准入。将真实失败会话提取为工具误用与探索行为记录，自动生成候选规则，通过逐任务 Fail→Pass、Pass→Fail 和请求级成本比较决定发布。用公开代码定位任务验证，识别并拒绝一条总通过数持平但出现退化的候选，并通过冻结策略的跨仓库确认阻止不具备泛化证据的规则进入默认配置。

## 复现与计费

编辑和受控进化的模型对照共 323 次真实请求，模型均为同渠道 DeepSeek Flash。按当日官方低峰费率估算，编辑 ¥0.17410、轨迹进化含生成和跨仓确认 ¥0.47468。失败、预算耗尽及生成格式拒绝均计入请求用量。增量验证使用离线进程，没有模型调用。余额快照与请求估算未核销，两个模型实验的部分时段共享账户。相关编辑、CodingAgent、权限、工具循环测试共 51 项通过。 [编辑请求](../../my-pi-eval/results/editing_live.jsonl) · [生成与保留请求](../../my-pi-eval/results/trace_evolution.jsonl) · [跨仓请求](../../my-pi-eval/results/trace_evolution_confirmation.jsonl) · [官方费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

增量验证复用 [既有语料](09-structure-aware-aci.md#复现)。历史 Werkzeug 在 Python 3.12 会在旧测试的警告记录器里产生额外 AST 告警，实验使用 Python 3.11.18。用已装 Bubblewrap 的 Linux，分别准备 Flask 环境和位于同级的 `pytest-task-env`，再从仓库根目录执行下列命令。

```bash
uv venv "$VERIFY_ENVS/flask-env" --python 3.11.18
uv pip install --python "$VERIFY_ENVS/flask-env/bin/python" \
  pytest==8.2.2 pluggy==1.5.0 Werkzeug==2.2.3 click==8.1.8 Jinja2==3.1.6 \
  itsdangerous==2.2.0 blinker==1.6.2 python-dotenv==1.2.4 setuptools==80.9.0 \
  pytest-testmon==2.4.1 coverage==7.17.5
uv venv "$VERIFY_ENVS/pytest-task-env" --python 3.11.18
uv pip install --python "$VERIFY_ENVS/pytest-task-env/bin/python" \
  pytest==9.1.1 pytest-testmon==2.4.1 coverage==7.17.5 pluggy==1.5.0 hypothesis==6.170.17 \
  packaging==26.4 iniconfig==2.3.1 attrs==26.1.0 pygments==2.20.0 exceptiongroup==1.3.2 tomli==2.5.0
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
runner=my-pi-eval/scripts/run_incremental_verification.py
.venv/bin/python "$runner" "$PI_CORPUS" "$VERIFY_ENVS/flask-env"
.venv/bin/python "$runner" "$PI_CORPUS" "$VERIFY_ENVS/flask-env" --task pytest-dev__pytest-11148
```
