# DeepSeek Flash 与 My-Pi-Agent 的工具交互适配

## 工程结论

Serena 在当前 Harness 中可被 DeepSeek Flash 自主调用。需求明确要求追踪已知符号时，原始 Schema 就能触发调用。将工具清单和选用规则纳入系统提示，在一次同 Schema 对照中让模型进一步调用了引用工具。精简接口可以收回大部分输入开销，实际修复仍未观察到语义工具参与。**Serena 值得作为按需能力保留，第三亮点继续开放。** 本轮修复了独立发现的 DeepSeek 思考历史序列化问题，其作用是保证启用时的协议完整性。 [实验入口](../../my-pi-eval/scripts/run_model_fit.py) · [数据](../../my-pi-eval/results/model_fit.jsonl)

## 请求与接口诊断

- **请求审计。** 在 SDK 的 HTTP 请求钩子核对序列化后的 JSON，只记录模型、控制参数、工具名和系统工具清单、项目指导文件名、Schema 大小，不保存请求头或思考正文。原始 Serena 三个 Schema 全部发出，可用工具比系统工具清单多三项。CodingAgent 先生成提示再加载动态 MCP，当前 MCP 握手也未使用服务端的 `instructions`。实验组以相同规则重新生成原生工具提示，保留工作区 README，排除宿主指导文件。系统适配组加入与实际工具相符的短说明和选择边界，原始 Schema 按字节保持一致。
- **精简接口。** 三个工具分别从 10、5、3 参数缩到 3、2、1，保留 LSP 的原生结果。去掉低频的符号种类、树深、模糊匹配、hover 信息和结果上限选项。定位组总 Schema 从原生 2,870 B 增至原始 MCP 8,938 B，精简后为 4,046 B。外部工具的增量从 6,068 B 降至 1,176 B，缩减 80.6%。三题的首次输入，精简组比系统说明相同的原始 Schema 组每题约少 1,264 token。
- **模型配置。** 直连 Chat Completions 实际发出 `deepseek-flash`、`temperature=0`、`max_tokens=6144`，主实验显式 `thinking.disabled`，由模型自主决定工具调用。官方 Flash 模型的窗口为 1M。本轮使用 10 次定位请求与 24 次修复请求的独立预算。项目 RPC 当前的 Thinking 等级更新会话状态，本轮主对照、思考探针均用显式 API 参数控制。 [CodingAgent](../../src/my_coding_agent/agent.py) · [工具清单](../../src/my_agent_core/tools/prompt.py) · [MCP 客户端](../../src/my_coding_agent/mcp.py) · [RPC](../../src/my_coding_agent/rpc/model_handlers.py) · [DeepSeek 模型规格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

## 自主使用与证据回放

在 Flask 源码上增加实际引用查询探针，要求报告 `AppGroup` 的生产子类、跨文件构造位置和测试用法。这个探针与 Flask #5063 原始修复任务分开，不发送补丁或测试答案。另选真实跨文件定位 UXARRAY #1117 和常规 Flask #4992。四组轮换先后顺序，全部保留原工具。

| 组 | 3 题中调用 Serena 的会话数 / 调用数 | AppGroup 三项正确数 / 模型请求 | UXARRAY 符号 R@5 | Flask #4992 符号 R@5 |
| --- | ---: | ---: | ---: | ---: |
| 原工具 | 0/3 / 0 | 3/3 / 4 | 50% | 100% |
| 原始接入 | 1/3 / 1 | 3/3 / 4 | 50% | 100% |
| 原始接入加系统说明 | 2/3 / 3 | 3/3 / 3 | 50% | 100% |
| 精简接口加相同系统说明 | 1/3 / 1 | 3/3 / 3 | 50% | 100% |

五次 Serena 调用均执行成功。AppGroup 用原始接入时，模型选用 `find_symbol` 后依靠文本查询和读取完成。加入系统规则后，用 `find_referencing_symbols` 获得了三处证据。精简组再次选了定义查询与 Grep。UXARRAY 只有完整 Schema 加系统说明组调用过文件概要，四组都只找到两个参考符号中的一个。常规题四组均靠文本工具完成。直接接入的历史零调用与明确引用任务中的自主调用并存，说明任务目的和接口说明都可能影响采用。单次配对不足以分离随机性和提示作用的大小。

受控回放通过真实 Grep 或 Serena 执行同一 AppGroup 证据请求，两组都只给模型原生工具和各自的查询结果。两组均 3/3、2 次模型请求、2 次后续工具调用。Grep 词法结果 1,351 B，约 10 ms。语义结果 1,544 B，查询约 2.50 秒，另有 MCP 启动 1.63 秒。估算推理费用分别为 ¥0.00319 和 ¥0.00312。语义结果明确分组及作用域，模型能用来答对，但这道题的文本证据也足够，结果未支持供给语义证据后取得额外正确率或会话效率。 [实验轨迹](../../my-pi-eval/results/model_fit.jsonl)

## 开源实践的适用边界

| 实践 | 当前项目可借鉴的做法 |
| --- | --- |
| Pi 与 OpenCode | Pi 系统提示根据选中工具渲染短说明和规则。OpenCode 对 MCP 名称做命名空间隔离，关联可用权限插入服务端说明，也提供按服务器组织 Programmatic Tool Calling。My-Pi 的现有工具注册和提示构造可以在会话边界同步，无需把整份 MCP 指令无条件加入固定前缀。 |
| Serena 与 OpenHands | Serena context、mode 支持裁剪工具和调整描述，也提供 Python REPL。OpenHands 用类型化 Action/Observation 将模型输入、工具执行与输出验证解耦。精简层可以单独演进且复用现有后端，是否需要 REPL 取决于多步查询的真实频率。 |
| SWE-agent 与 mini-SWE-agent | SWE-agent 消融中摘要式搜索 18.0%，无搜索 15.7%，逐条浏览 12.0%，界面形状可显著改变探索行为。mini-SWE-agent 用较小动作空间执行 Bash，在观测中显式提供退出码和受限输出，并在任务指令里要求复现、修复、验证。它提供强 Shell 基线。 |
| Agentless、LocAgent 与 Aider | Agentless 从文件到符号再到局部行逐步缩小候选。LocAgent 的检索与图消融有真实证据，但包含模型与微调条件。Aider 会按模型选择编辑格式、提醒位置、温度和 RepoMap。它们支持对接口或阶段做针对性对照，适合在确认对应瓶颈后复用。 |

[Pi 提示源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/system-prompt.ts) · [OpenCode MCP](https://opencode.ai/docs/mcp-servers/#server-instructions) · [Serena 配置](https://oraios.github.io/serena/02-usage/050_configuration.html) · [OpenHands Tool 源码](https://github.com/OpenHands/software-agent-sdk/blob/main/openhands-sdk/openhands/sdk/tool/tool.py) · [SWE-agent 消融](https://arxiv.org/abs/2405.15793) · [mini-SWE-agent 观测模板](https://github.com/SWE-agent/mini-SWE-agent/blob/main/src/minisweagent/config/default.yaml) · [Agentless](https://arxiv.org/abs/2407.01489) · [LocAgent](https://aclanthology.org/2025.acl-long.426/) · [Aider 模型源码](https://github.com/Aider-AI/aider/blob/main/aider/models.py)

## 完整修复与探索决策

对 Flask #5063、pytest #11148、Flask #4992 复用三项独立验收。第三组沿用原生工具，只加一条系统执行规则，要求继续查找前明确仍缺什么证据，优先区分候选行为，并在结束前按公开需求检查修改。所有组保持原版上下文、关闭完成门禁和 Code Mode。

| 指标 | 原工具 | 精简 Serena + 系统说明 | 原工具 + 执行指导 |
| --- | ---: | ---: | ---: |
| 独立验收 | 2/3 | 2/3 | 1/3 |
| 模型请求 / 工具调用 | 33 / 44 | 42 / 50 | 53 / 61 |
| 首次 Edit 或 Write 前含发起该编辑的模型请求 | 18 | 15 | 18 |
| 上述请求估算费用 | ¥0.03506 | ¥0.03130 | ¥0.03302 |
| 未命中输入 / 命中输入 / 输出 Token | 23,332 / 213,888 / 6,827 | 25,460 / 304,384 / 9,564 | 28,324 / 387,712 / 10,372 |
| 全部估算费用 | ¥0.05492 | ¥0.06980 | ¥0.07757 |
| 单次通过估算费用 | ¥0.02746 | ¥0.03490 | ¥0.07757 |
| 平均会话耗时，含工具启动 | 21.72 s | 28.45 s | 42.70 s |

修复组的 Serena 调用为 0。精简组在首次编辑前少花 3 个请求，完整任务却多 9 个，总估算费用高约 27.1%。执行指导组发起首次编辑的合计请求持平，整个组多 20 请求。Flask #4992 的执行指导组用 `mode="rb"` 跑通真实 TOML 二进制加载，但独立验收固定使用公开问题未指定的 `text=False`。公开问题给出的例子是 `mode="b"`，该组也没有原样支持这个调用。独立验收分数照计，同时应把具体参数契约与二进制加载能力区分开。该组随后还重复运行了全量测试来排除 Python 版本告警。现有数据不支持把整段指导设为默认策略。 [独立验收实现](../../my-pi-eval/scripts/run_public_regressions.py) · [本轮轨迹](../../my-pi-eval/results/model_fit.jsonl)

- **Flask #5063。** 数据集给模型的是原始用户请求，明确提到 `SERVER_NAME`、蓝图子域和期望 Domain 列。它未要求 `host_matching=True`，后者是合并 PR 扩展到的独立模式。框架源码有 `url_map.host_matching` 和独立的子域开关，因此从现有实现可推断相关分支，强度低于题面对蓝图子域的明确要求。公开脚本只检查出现 `Subdomain` 和示例值，甚至无法判定是否显示了完整域名。三个新臂在正确文件里编辑，均通过子域公开检查但漏掉独立 Host 断言。判定为定位后的行为覆盖缺口，同时存在题面和评测要求差距。没有把官方测试或对应实现发给模型。 [Flask 上游 PR](https://github.com/pallets/flask/pull/5063) · [本轮轨迹](../../my-pi-eval/results/model_fit.jsonl)
- **pytest #11148。** 看到 `import_path` 以后，继续核实模块名冲突、命名空间包、缓存是否指向同一文件，以及哪些上游调用会重复导入，有实际区分价值。查一个空历史、多次同义搜索和跨全仓库碰运气的变更日志，产生的有效证据有限。两种任务模式的区别会影响收敛，定位模式要求提交排名，完整修复给了公开复现并允许验证假设，三组都完成修复。
- **Pylint #7080。** 仅看到 `_is_ignored_file` 尚不足以说明 Windows 路径分隔符或递归调用与过滤配置的关系。读取 `PyLinter._discover_files` 及路径规范化是合理的。旧轨迹有多个不同范围的 `a|b` 字面查询，均返回无匹配。只给原参数补上 `regex=true` 的宿主重放，pytest 首条搜索从 65 B 的无匹配变成 3,154 B 的真实匹配，Pylint 从 90 B 变成 692 B，后者一并给出配置项、过滤函数及递归调用点。Grep 返回的无匹配在执行层是成功结果，模型容易把形状正确的无效操作当成代码不存在。 [历史调用轨迹](../../my-pi-eval/results/aci.jsonl) · [pytest 上游 PR](https://github.com/pytest-dev/pytest/pull/11148) · [Pylint 上游 PR](https://github.com/pylint-dev/pylint/pull/7080)

对 Grep 另做了窄消融，只在工具描述中补充「默认字面匹配，交替表达式需要 `regex=true`」。两题基线都在第 2 请求使用了未声明正则模式的交替表达式。说明组的 pytest 改走 Bash，Pylint 仍犯同样错误。四个会话均耗尽 10 请求且无最终排名。工具调用 33 对 31，估算费用 ¥0.04324 对 ¥0.04670。这个结果支持继续采用按实际工具错误来诊断的方法，单句描述尚不足以矫正错误和结束探索。 [Grep 实现](../../src/my_coding_agent/tools/grep.py) · [窄消融及宿主重放](../../my-pi-eval/results/model_fit.jsonl)

## DeepSeek 思考历史协议

在 DeepSeek Provider 中，流式和非流式响应均会提取 `reasoning_content`，原先发送时却沿用普通 OpenAI 消息序列化，丢掉该字段。已修复为使用工具且未显式关闭思考时，保留 assistant 历史中已收到的字段，包含无工具调用的 assistant 回合。本改动处理 Provider 发送契约。关闭思考的主实验走原来的消息形状。 [Provider 改动](../../src/my_agent_llm/providers/deepseek.py) · [回归测试](../../tests/llm/test_deepseek_provider.py) · [DeepSeek 工具回合要求](https://api-docs.deepseek.com/guides/thinking_mode/) · [官方 Oh My Pi 适配说明](https://api-docs.deepseek.com/quick_start/agent_integrations/oh_my_pi/)

用同一 AppGroup 探针、原工具和显式 `thinking.enabled`、`reasoning_effort=high` 对照旧序列化与修复版。旧组四个请求携带的历史思考消息数为 0、0、0、0，服务端报告 482 个思考 Token，均获响应。修复组的三个请求携带 0、1、2 条，服务端报告 513 个思考 Token，也均获响应。两组均完成三项查询。实验证明历史完整回传和服务端可接收，每臂一个会话的轮次差不构成任务提效结论。旧组本次没有触发文档描述的 400，缺字段仍是实测问题。 [请求审计记录](../../my-pi-eval/results/model_fit.jsonl)

## 后续验证标准

优先从可具体重放的工具契约与任务覆盖入手，按真实错误选定一个因素做对照。分别记录模型是否收到接口、是否选择和正确调用、是否得到新增证据、是否据此改变行动，最后检查独立行为通过率和包含失败的总成本。隐含需求应标注可推断所需的公开信息，遇到 API 形状分歧，在既有独立口径之外记录是否满足行为契约。可先以证据和公开复现为输入，验证低成本的区分性检查及明确的下一步行动。通用系统提醒已在小样本显示开销，缺少理由扩大成状态机或固定停查规则。

运行时继续承担可靠执行，Context Engineering 负责组织已获取的证据。第三亮点仍待实际证明获取证据和行动决策的收益。Code Mode 保持为可调查的候选，现有轨迹优先指向参数契约、证据利用与行为覆盖。

## 复现与计费

复用 [上一轮语料与 Serena 安装说明](09-structure-aware-aci.md#复现)。需要 Flask #5063、#4992、pytest #11148、Pylint #7080 和 UXARRAY #1117。Serena 固定为 `46f5dca7a0847be965bee988b4efa3ca14cedb3b`，Pyright 为 `1.1.403`。准备好 DeepSeek 本地 AuthManager 配置或 `DEEPSEEK_API_KEY` 后，在仓库根目录执行下列命令。各组离线读写任务工作区，参考补丁和独立验收放在宿主侧。主要限制为单模型、每个任务和组合一次、API 缓存未清空、只有跨文件定位没有跨文件独立修复。

```bash
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
runner=my-pi-eval/scripts/run_model_fit.py
server="$PI_CORPUS/serena/.venv/bin/serena"
for suite in adoption evidence repair thinking grep; do
  .venv/bin/python "$runner" "$PI_CORPUS" "$server" "$suite"
done
```

五套可复现实验共 29 个会话、237 次 API 请求，全都有服务端用量。按北京周六官方费率 ¥1、¥0.02、¥4 每百万 token 计入未命中、命中和输出，包含失败与耗尽预算的会话。思考 Token 已计在输出内。请求级估算合计 ¥0.42539，批次余额快照合计减少 ¥0.28，差额未能核销。LLM 与 MCP 相关测试共 120 项通过。 [官方费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [逐请求用量](../../my-pi-eval/results/model_fit.jsonl)
