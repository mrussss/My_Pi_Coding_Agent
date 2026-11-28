# 模型感知的编辑接口验证

现有 Edit 的主要价值是保持小块替换准确、按原始文件预检同一批次、拒绝歧义和重叠，并保留 BOM 与 CRLF。本轮补齐了重叠匹配拒绝和空变更反馈。编辑格式切换暂不适合作为第三亮点。已有 15 次公开修复会话共 34 个 Edit 调用，全部报告已应用，独立验收仍失败 6 次。这里的工具结果来自输出正文，事件的错误位不足以区分原生工具返回的字符串错误。 [历史 Harness 对照](../../my-pi-eval/results/model_fit.jsonl) · [历史 ACI 对照](../../my-pi-eval/results/aci.jsonl)

## 技术选项与复用

| 方案 | 机制与取舍 |
| --- | --- |
| My-Pi-Agent 原生 Edit | 定位对象是唯一旧文本。对只改一行或无关前缀漂移的任务，同一个模型可以把旧文本写得很短且不必计算行号。多个编辑块都在原始文件上验证。 |
| Aider | 模型级选择整文件、Search/Replace 或统一 diff。源码在精确整行匹配之后尝试统一缩进补偿、去掉异常首空行、处理成对省略标志。通用编辑距离回退当前在提前返回之后。当前项目更重视自动拒绝有歧义的旧文本，因此没有直接引入 Aider 第一个匹配即返回的逻辑。Aider 的旧 GPT-4 Turbo 重构实验从 20% 到 61%，随后另一个模型版本上的结果反向变化，支持按模型检验格式。 |
| SWE-Edit | 规划与编辑上下文分离，额外训练的编辑模型选择局部替换或整文件改写。作者在 SWE-bench Verified 报告应用成功率从 93.4% 到 96.9%、解决率从 69.9% 到 72.0%、成本下降 17.9%。这些数字包含编辑子代理和模型变更。 |
| OpenCode | 提供搜索替换与带文件操作标记的补丁接口，复用解析和验证阶段但语法不同。适合对文件创建、删除与多文件修改做独立实验。 |
| 本轮 Guarded Diff | 复用 Git 2.34.1 的统一补丁解析及应用，在单文件临时副本上做 `--recount --check` 和应用。上下文旧侧必须唯一精确命中，结果仅发布到指定工作区文件，期间源内容变更则拒绝。`--recount` 可以处理行数标记误差。在没有多文件原子性、共享队列和混合换行验证的范围内使用该实验接口。 |

[Aider 编辑源码](https://github.com/Aider-AI/aider/blob/main/aider/coders/editblock_coder.py) · [Aider 重构对照](https://aider.chat/docs/unified-diffs.html) · [Aider 模型版本复核](https://aider.chat/docs/benchmarks-0125.html) · [SWE-Edit 原论文与评测](https://aclanthology.org/2026.findings-emnlp.485/) · [OpenCode 补丁工具源码](https://github.com/anomalyco/opencode/blob/dev/packages/opencode/src/tool/apply_patch.ts) · [Git apply 官方文档](https://git-scm.com/docs/git-apply)

## 确定性编辑重放

从 15 条历史会话各取首次目标源文件 Edit，其中 13 个旧块可以在公开原始快照上重现。把模型实际旧/新块转换成保留三行上下文的统一 diff，在五种文件状态上与原始参数配对回放。130 次工具执行直接比较结果字节；拒绝时检查原文件完整保留。重复和漂移由基准构造，频率不能从这里外推到用户会话。

| 初始状态 | 原生 Edit 应用正确 | Guarded Diff 应用正确 |
| --- | ---: | ---: |
| 原始快照 | 13/13 | 13/13 |
| 文件顶部增加无关行 | 13/13 | 13/13 |
| 附加相同全文 | 0/13，全部拒绝 | 0/13，全部拒绝 |
| 只附加编辑旧片段 | 0/13，全部拒绝 | 13/13，利用 hunk 上下文区分 |
| 旧片段已被另行改变 | 0/13，全部拒绝 | 0/13，全部拒绝 |

两个实现均未出现误位置修改。13 个模型原始候选的参数总计 18,559 UTF-8 B，重新编码后的统一 diff 参数为 14,629 B，下降 21.2%。这是格式转换的机械结果，不能代替模型实际输出费用。如果原生 Edit 接收到同等唯一的上下文，也能区分只重复了旧片段的情形。 [确定性结果](../../my-pi-eval/results/editing_replay.jsonl)

独立回归发现原生实现曾用不重叠计数判断唯一性。原文件 `value = "aaaa"` 中，旧块 `aaa` 在两个位置重叠出现。修复前实际修改为 `value = "ba"`，修复后返回带块序号的歧义错误并保留原文件。原有多块原子预检保留。聚焦执行的 18 个 Edit 测试均通过。 [歧义判断](../../src/my_coding_agent/tools/edit.py) · [回归测试](../../tests/coding/test_edit_tool.py)

## 实际模型编辑

固定 DeepSeek Flash、temperature 0、关闭思考、只暴露 Read 和 Edit，并在任务中提供源文件定位。用已有离线任务工作区和外部干净 checkout 的验收测试，每题每种格式一次，轮换顺序。报价采用北京时间周六的官方空闲 CNY 费率，计入无效重试及预算耗尽，无单次账单归因。该实验集中测有定位条件下的编辑与验收。

| 指标 | 原生 Edit | Guarded Diff |
| --- | ---: | ---: |
| 首个 Edit 调用实际生成变更 | 2/3 | 2/3 |
| 独立验收通过 | 1/3 | 1/3 |
| 模型请求 | 31 | 32 |
| 未命中输入 Token | 27,909 | 22,807 |
| 命中输入 Token | 377,856 | 290,176 |
| 输出 Token | 11,727 | 15,779 |
| 全部会话估算费用 | ¥0.08237 | ¥0.09173 |

Flask #4992 两组都通过，pytest #11148 两组都应用补丁却未通过。Flask #5063 两组均耗尽 24 回合。原生有 15 次空 diff 成功返回、2 次旧块不匹配和 3 次实际变更。Guarded Diff 报错 22 次。工具参数把 OpenCode/Codex 的结束标记混进 Git hunk。对两个实际不同的补丁做反事实重放，去掉标记后 Git 仍拒绝定位。保留 hunk 的准确旧/新文本并用原生 Edit 可落盘，两份修改仍各失败 4 个验收测试。这表明格式错误解释了工具失败，单纯消除格式错误无法修好该任务。 [真实模型轨迹](../../my-pi-eval/results/editing_live.jsonl) · [反事实复核](../../my-pi-eval/results/editing_diagnose.jsonl) · [DeepSeek 官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

## 复现

使用 [结构化 ACI 实验](09-structure-aware-aci.md) 的 `cases.json`、三个基础版本和任务测试环境。离线重放与反事实复核不调用 API。

```bash
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
runner=my-pi-eval/scripts/run_editing_study.py
.venv/bin/python "$runner" "$PI_CORPUS" replay
.venv/bin/python "$runner" "$PI_CORPUS" live
.venv/bin/python "$runner" "$PI_CORPUS" diagnose
.venv/bin/pytest -q tests/coding/test_edit_tool.py
```

按原顺序回放 Flask #5063 轨迹中的 20 次 Edit 调用。15 次无效替换现在明确返回无变更、避免文件写入，3 次真实修改和 2 次拒绝保持各自结果。带有混合换行符的文件也能保持原字节。该重放证明反馈准确性，未用于估计模型重试是否会减少。 [回放记录](../../my-pi-eval/results/editing_diagnose.jsonl)

保留原生 Edit 与两项局部修复。Git 格式适合作为离线分析对照，现有证据支持它传递更多定位上下文，未展示足以承担工程扩展的修复收益。
