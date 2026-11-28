# 结构感知代码导航选型

## 决策

**暂不把结构感知导航定为第三亮点。** 在统一运行时上，Serena + Pyright 能提供符号体、作用域和跨文件引用。26 次真实模型会话中有 13 次暴露了这组工具，模型共调用 **0 次**。直接接入时，文件与符号 Recall@5 持平，定位估算费用高 30.6%。补充选工具提示后，完整修复仍各通过 2/3，Serena 组的单次通过估算费用高 24.4%。证据支持保留为按需可选集成，停止通用默认接入和索引二开。 [复现实验入口](../../my-pi-eval/scripts/run_aci.py) · [请求和工具轨迹](../../my-pi-eval/results/aci.jsonl)

## 仓库探索的实际瓶颈

- 历史 15 次实验只保留每次请求用量、工具总数和独立结果，不能逐轮重建探索。Flask #5063 在三种上下文策略下均失败，曾在单独的扩大公开检查实验中通过。新轨迹显示，两组都在第 3 次请求读到 `routes_command`，随后只添加 Subdomain，公开检查通过，独立回归均为 1 失败、5 通过。两份修改都没有实现 Host 匹配分支。这是已定位后的行为覆盖缺口。 [历史用量](../../my-pi-eval/results/context_economics.jsonl) · [历史扩展检查](../../my-pi-eval/results/round2_harness_results.json) · [本轮轨迹](../../my-pi-eval/results/aci.jsonl)
- pytest #11148 的定位组多次拿到 `import_path` 定义，又继续查看导入辅助函数、测试、变更记录和仅有初始化记录的 Git 历史。首批两组均耗尽 10 个请求且未提交答案。完整修复里，两组在第 8 和第 5 次请求首次调用 Edit，最终均通过。基线还花了多轮调整旧行为测试和反复执行检查。Pylint #7080 也在第 3 至 4 次请求已有 `_is_ignored_file` 的定义证据，四次运行均继续探索至预算耗尽。探索确有重复和阅读扩散，主要观察是候选已出现后仍持续排查。 [本轮轨迹](../../my-pi-eval/results/aci.jsonl)
- Flask #4992 的首次 Bash 搜索就给出 `Config.from_file`，两个定位组都只需 3 请求。Requests #1963 也由一次文本查询给出参考定义。跨文件任务中，UXARRAY 基线找到 1/2 个参考符号，提示组在读到一个定义后耗尽回合。Whisper 的两组都先命中 `WhisperForConditionalGeneration.generate`，都把公开 API `get_prompt_ids` 排得比内部 `_decode` 高。后者反映公开接口到实际修改点的推断差距，公开 API 仍是合理的探索入口。 [本轮轨迹](../../my-pi-eval/results/aci.jsonl)

## 成熟方案

| 机制 | 新增能力和成本 | 与本项目的关系 |
| --- | --- | --- |
| Serena | MCP 工具层把文件内 name path 传给 SolidLSP，按语言后端返回符号体、范围、引用宿主和片段。上游还提供基于符号的编辑、重命名，部分后端支持更多重构和类型层次。Python 默认 Pyright，可换 Jedi 等。Go、TypeScript、Java 等需相应服务器或 IDE，支持范围随语言变化。 | 最小集成路径。现有 MCP 发现 schema 并包装 Tool；实验只注册三个只读工具，保留 Pi 原有编辑及 Bash。现有客户端通过原生 Tool Schema 发送给模型，动态工具没有进入启动时生成的系统工具清单。 |
| LocAgent | `build_graph` 用 Python AST 构建目录、文件、类与函数的 MultiDiGraph。边覆盖包含、导入、继承和调用，调用解析允许同名候选。BM25 提供问题文字到实体的入口，SearchEntity、TraverseGraph、RetrieveEntity 支持查询及正反向多跳。 | 对只懂业务词、缺少已知符号的题更有区别，但需维护图和检索索引。论文表 6 的 7B 微调模型中，去掉 BM25 后文件 Acc@5 从 88.32 降至 75.18，去掉 TraverseGraph 后为 86.13。表 8 同用 Claude-3.5 定位时，Pass@1 从 26.31 到 27.92，Pass@10 从 33.58 到 37.59。摘要约 86% 的降费涉及更便宜的微调模型，不能归因于图。 |
| Aider RepoMap | Tree-sitter 查询提取定义与引用标签，按 mtime 缓存。以文件为节点，把同名引用连到候选定义，以带权 PageRank 和聊天文件、符号先验排序。再按 token 估算选取语法上下文。 | 轻量的全局结构入口，无需让模型选择新工具。标签关联缺少 LSP 的引用消歧；注入地图会改变提示和缓存。适合另设同预算对照，本轮没有部署。 |
| SWE-agent / Agentless | SWE-agent 的 Lite 消融中，摘要式搜索 18.0%，无搜索 15.7%，逐个浏览搜索结果 12.0%。Agentless 把文件、实体和行范围逐级收窄，再进入修复和验收。 | 接口形状和停查策略可以影响成功率。Pi 已有分页、搜索上限和精确编辑，应以这些既有能力为对手。 |

[Serena 符号工具源码](https://github.com/oraios/serena/blob/46f5dca7a0847be965bee988b4efa3ca14cedb3b/src/serena/tools/symbol_tools.py) · [Serena 语言支持](https://oraios.github.io/serena/01-about/020_programming-languages.html) · [LocAgent 图构建](https://github.com/gersteinlab/LocAgent/blob/4935b557326c154bad8e8dcf3747cc8d32d1f387/dependency_graph/build_graph.py) · [LocAgent 论文](https://aclanthology.org/2025.acl-long.426/) · [Aider 源码](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/repomap.py) · [SWE-agent 论文](https://arxiv.org/abs/2405.15793) · [Agentless 论文](https://arxiv.org/abs/2407.01489)

Serena 自身公开归纳的强项是复杂符号查询和跨文件重构。例如 Codex 在 Java 插件上获得了按符号区分的 6 个真实代码引用，避开同名路由字符串。评测由 Agent 选择具体任务、执行两种方案并自评，相关结果使用 JetBrains 后端。本轮评估自然工具选择、Python LSP 和独立答案，因而直接补足了部署相关证据。 [Serena 评测方法](https://oraios.github.io/serena/04-evaluation/010_methodology.html) · [Codex 任务记录](https://oraios.github.io/serena/04-evaluation/030_results/020_codex_on_jbplugin.html)

## 本地机制验证及资源

Flask #5063 在固定 Serena 版本上经 My-Pi-Agent 的 MCP 接口直接调用。一次 `find_symbol` 返回 `routes_command` 的 47 行范围与代码。以 `AppGroup` 做引用查询，文本匹配在源码、测试和文档中有 13 行命中，Serena 返回 3 个文件的 6 个带引用上下文的实体，覆盖导入、构造和继承，排除了定义、文档和注释。显式查询后，从宿主改名该函数，再次查询得到新名且旧名为空。该探针只覆盖 Flask 单文件一次外部改名，动态引用、缺失依赖及其他语言仍受后端约束。 [MCP 探针](../../my-pi-eval/results/aci.jsonl) · [Pyright 初始化源码](https://github.com/oraios/serena/blob/46f5dca7a0847be965bee988b4efa3ca14cedb3b/src/solidlsp/language_servers/pyright_server.py)

- 定位请求中的工具定义 JSON 从 2,870 增至 8,938 字节，三份 schema 合计多 6,068 字节。第一批的首请求平均输入多 1,563 token。每个处理组新启进程的握手和发现平均约 1.6 秒，文件解析与引用查询另计。
- Flask 独立探针中首次符号体、引用、概要分别约 0.45、2.12、0.10 秒。进程级采样峰值约为 Serena 116 MiB、Node/Pyright 212 MiB，两值峰值时间可不同。Serena+Pyright 虚拟环境占约 119 MiB，不含共享 Python 和 Node。每组冷启进程但没有清空系统页缓存。 [请求和工具轨迹](../../my-pi-eval/results/aci.jsonl)

## 配对定位

原版上下文策略，同一 DeepSeek Flash 直连，关闭思考、Code Mode 与完成门禁，配对轮换先后。定位最多 10 个模型请求，Bash 与文件入口只读、离线，Serena 也在独立的离线 Bubblewrap 中。工作区只有 base commit 源码快照，宿主持有答案。SWE-bench Lite 从参考补丁路径与原行所在最内层 Python 定义标注。Loc-Bench 使用发布的 `edit_functions` 及补丁路径。Recall 按题宏平均，文件先按预测顺序去重，符号用路径及限定名称。用 fenced JSON 或直接数组记分，接受与文件相符的模块限定名。没有最终回答按零分，补丁覆盖率只衡量参考位置覆盖。 [SWE-bench Lite](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite) · [Loc-Bench](https://huggingface.co/datasets/czlll/Loc-Bench_V1) · [评分代码](../../my-pi-eval/scripts/run_aci.py)

| 对照 | 文件 R@5 | 符号 R@1 / R@5 | 模型请求 / 工具调用 | 工具观测 | 估算费用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 6 题 · 原工具 | 66.7% | 66.7% / 66.7% | 39 / 52 | 93,493 B | ¥0.06734 |
| 6 题 · 加 Serena | 66.7% | 50.0% / 66.7% | 42 / 56 | 107,888 B | ¥0.08792 |
| 4 题复核 · 原工具 | 37.5% | 20.8% / 20.8% | 33 / 50 | 121,776 B | ¥0.10453 |
| 4 题复核 · 加 Serena 和选工具提示 | 50.0% | 8.3% / 33.3% | 34 / 47 | 108,941 B | ¥0.10365 |

首批两组宏平均文件与符号 P@5 均为 13.3%。复核两组文件 P@5 均为 25.0%，符号 P@5 均为 10.0%。复核包含最耗尽预算的 pytest、Pylint 两道原题及 Loc-Bench 两道跨文件题。提示组仍无 Serena 调用，覆盖变化不能归功于其返回信息。首批两组的参考文件之外的 Read 调用是 4 和 10，复核是 4 和 11，包括合理的测试与相邻代码阅读。完整工具参数无完全相同的重复，重复探索主要呈现为换关键词、改范围后再查同一组候选。 [定位轨迹](../../my-pi-eval/results/aci.jsonl)

## 完整修复

复用既有三个公开回归任务和独立验收。预检证实起始源码都失败、参考修复都通过。运行上限 24 请求与 300 秒，验收只将会话的 `src/` 差异应用到独立工作区，再应用官方测试。通过数分布相同，两组都通过 Flask #4992 和 pytest #11148。 [独立验收入口](../../my-pi-eval/scripts/run_public_regressions.py) · [验收轨迹](../../my-pi-eval/results/aci.jsonl)

| 指标 | 原工具 | Serena + 提示 |
| --- | ---: | ---: |
| 独立通过 | 2/3 | 2/3 |
| 请求 / 工具调用 | 38 / 42 | 31 / 41 |
| 至首次 Edit 或 Write 的请求数，含发起编辑的请求 | 16 | 14 |
| 至首次编辑估算费用 | ¥0.03316 | ¥0.04025 |
| 未命中输入 / 命中输入 / 输出 | 26,921 / 332,672 / 6,545 | 42,235 / 266,368 / 6,692 |
| 总估算费用 | ¥0.05975 | ¥0.07433 |
| 单次通过估算费用 | **¥0.02988** | **¥0.03717** |
| 平均会话用时，含工具启动，验收另计 | 25.17 s | 20.84 s |

请求差异主要来自 pytest，24 对 16 请求，两组走的都是文本工具。三批共 217 次直连 API 请求，全部有服务端用量。按当日周末官方费率，每百万未命中、命中和输出 token 为 ¥1、¥0.02、¥4。失败、取消和耗尽回合的用量都进分子。批次余额快照合计减少 ¥0.25，用量估算合计 ¥0.49752，未能核销差异。小样本、单模型、缓存未清空和公开题可能已被模型见过均限制推广。端到端题的参考补丁均只涉及一个源文件，多文件题只验证了定位。 [官方人民币费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [逐请求用量与余额](../../my-pi-eval/results/aci.jsonl)

## 后续选型与简历

优先保留现有工具。遇到明确的同名符号、跨文件引用或类型查询需求时，可直接复用 Serena MCP。若要重新打开这个候选，需要在实际使用符号关系的任务上看到工具被采用，并用通过率或全任务成本确认增益。LocAgent 和 RepoMap 目前没有触发部署依据。

第三亮点下一候选建议审议 **Code Mode 的程序化工具编排**。本轮观察到的浪费集中在多次查询和中间结果交接，现有 JavaScript 执行层可以用一个有依赖的批次完成搜索、筛选和读代码，再回传摘要。评估应将它与可用 shell 本身批处理的原工具组对照。当前证据只支持它值得优先验证，选型仍待确认。技术关系可以表述为事件驱动运行时负责可靠执行，长程上下文负责管理已有证据，程序化工具交互负责控制取证和行动的次数与观测体积。这也提供了与 Go Feed 服务端并发项目不同的研究问题。 [现有 Code Mode 设计](13-codemode.md)

**可用简历表述**

> 复用 My-Pi-Agent 原生 MCP 接入 Serena/Pyright，用 SWE-bench Lite 与 Loc-Bench 完成 26 次真实模型对照，联动分析符号覆盖、请求级缓存 token 和独立回归结果。验证跨文件符号引用能力，并发现默认加挂在测试条件下无工具采纳、无通过率改善，避免引入额外索引和常驻成本。

## 复现

用 [上一轮文档](07-verified-harness-delivery.md#基线与复现) 安装 Bubblewrap 评测和两套 Python 3.12 测试依赖。确保 `node` 在 PATH 上，本轮使用 Node 22.22.1。数据集均取 test split。SWE-bench Lite 使用行 148、149、150、156、163、168，Loc-Bench V1 使用行 0、3。以 `instance_id` 为键生成 `$PI_CORPUS/cases.json`，值为数据集完整行。从各行的 `repo`、`base_commit` 下载 GitHub codeload 源码归档，在同名任务目录下保留归档顶层目录。用本轮 JSONL 的首行核对提交。只向 Agent 挂载任务快照。Serena 固定运行在独立进程，没有复制上游源码。Serena 应用为 GPL-3.0-or-later，SolidLSP 为 MIT。 [Serena 许可证](https://github.com/oraios/serena/blob/46f5dca7a0847be965bee988b4efa3ca14cedb3b/LICENSE)

```bash
git clone https://github.com/oraios/serena "$PI_CORPUS/serena"
git -C "$PI_CORPUS/serena" checkout 46f5dca7a0847be965bee988b4efa3ca14cedb3b
uv sync --project "$PI_CORPUS/serena" --frozen --python 3.12
uv pip install --python "$PI_CORPUS/serena/.venv/bin/python" pyright==1.1.403
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
runner=my-pi-eval/scripts/run_aci.py
server="$PI_CORPUS/serena/.venv/bin/serena"
.venv/bin/python "$runner" "$PI_CORPUS" "$server"
.venv/bin/python "$runner" "$PI_CORPUS" "$server" --guided \
  --task pytest-dev__pytest-11148 --task pylint-dev__pylint-7080 \
  --task UXARRAY__uxarray-1117 --task huggingface__transformers-22496
.venv/bin/python "$runner" "$PI_CORPUS" "$server" --phase repair --guided
```

通过本地 DeepSeek AuthManager 配置或 `DEEPSEEK_API_KEY` 授权。三条运行命令都会发起真实请求。原始记录包含工具参数、观测字节数、最多 24,000 字符的观测和各请求用量。使用已有 `summarize_context_economics.totals()` 按批与组汇总 `requests`。MCP 三个既有测试文件共 14 项通过。
