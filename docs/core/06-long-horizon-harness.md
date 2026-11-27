# 面向长程任务的 Coding Agent Harness

运行时取得环境结果，长日志以短观测进入会话，完成检查再把实际失败送回模型。三项改动共享原有的 Bash、会话消息和 ReAct 循环。

## 启动与使用

构建终端界面后，在有测试的工作区执行以下命令。检查命令由调用方提供，在工作区中运行，单次默认限时 60 秒。

```bash
npm run build --prefix my-pi-tui
uv run my-pi-agent --verify 'python -m pytest -q' '修复解析器对空输入的处理'
```

Python 调用方可以给 `CodingAgent` 传入 `verify_command`，通过 `run_stream()` 的 `AgentEnd.stop_reason` 读取结果。通过时返回 `verified`。检查正常退出但发现失败时返回 `verification_failed`。检查未能执行、超时或命令不可用时返回 `verification_unavailable`。用户取消时返回 `cancelled`。未配置检查时沿用常规结束语义。启动参数覆盖当次终端启动中的任务，适用于可重复执行的测试、构建或静态检查。

## 实现与取舍

| 技术亮点 | 基线已有能力 | 本次交付 |
| --- | --- | --- |
| 事件驱动运行时与工具治理 | 异步 ReAct、Hooks、Steering、Follow-up、协作取消、只读批次并发、混合批次串行和工具历史配对 | Bash 超时同时覆盖流读取和进程退出。POSIX 创建独立进程组并按组 ID 回收，Shell 先退出时也能终止残留子进程。命令完成即释放取消回调 |
| 缓存友好的上下文与分级观测 | 会话树、追加式前缀、阈值压缩、压缩切点配对保护、Bash 大输出临时文件和上下文层落盘 | CodingAgent 的 Bash 在首次写入会话前生成固定尾部观测，限制为 80 行、4 KiB，附带全文路径。长日志持久化至会话目录下的 `tool-results/`，超时返回已经收集到的诊断。模型按需用现有的 `read` 分页、用 `grep` 查询 |
| 环境验证与失败反馈 | 循环根据模型下一步动作决定是否继续执行 | 在正常结束边界运行宿主提供的检查。失败时将诊断追加进会话并重新进入 ReAct，默认至多修复一轮，每轮至多 12 个 ReAct 回合。通过后可处理排队的 Follow-up。取消优先于检查结果 |

原版 Bash 的 2,000 行和 50 KiB 阈值允许中等日志完整进入每次请求。上下文层只有在请求越过预算水位时才执行落盘和摘要。把长日志处理前移到首次观测，可让随后轮次复用同一段短前缀。较小的尾部会隐藏更靠前的诊断，需要按日志路径回查。当前沿用原版的压缩预算和摘要流程，实验单独测量观测大小与整次任务的输入量。

Kode 在无工具调用的结束分支执行宿主定义的检查，失败则将诊断追加为用户消息。二开采用同样的接入位置，并复用已有 Bash、取消令牌、会话写入和终态事件。SWE-agent 的 `ReviewLoop` 还支持模型审查和跨尝试预算控制，本项目选择可由命令退出状态复现的验证。 [Kode 循环源码](https://github.com/krlyanwelix/Kode/blob/d153a28107f9cb0970ae02da160c1fad53eb6d56/src/agent.ts#L195-L231) · [Kode 检查执行](https://github.com/krlyanwelix/Kode/blob/d153a28107f9cb0970ae02da160c1fad53eb6d56/src/harness/verify.ts) · [SWE-agent 审查流程](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/reviewer.py)

RuoCun 通过归档 ID、偏移量和页大小读取授权范围内的历史文本。本项目已支持绝对路径和分页，直接复用 `read` 和 `grep` 即可回查普通构建日志，也保留了原有工具集合和模型工具选择。 [RuoCun 归档读取源码](https://github.com/hmmgotit/RuoCun/blob/641fb99cf24b70218bb3e39ec1c9454f9b1c92f7/src/ruocun/tools/archive_read.py)

## 对照实验

基线固定在上游提交 `f7644f6c30504c533b856dc7abdee053556a00ef`。离线实验在同一 Linux 环境下，用两版 CodingAgent 注册的 Bash 执行相同输入。 [原版源码](https://github.com/zxj-2023/my-pi-agent/tree/f7644f6c30504c533b856dc7abdee053556a00ef)

| 同一输入 | 原版 | 二开 |
| --- | --- | --- |
| 进程关闭两个输出流后继续睡眠，超时设为 1 秒 | 3.012 秒返回成功 | 1.011 秒返回超时并保留已读诊断 |
| Shell 先退出，子进程仍持有输出管道 | 1.006 秒报超时，子进程随后留下副作用 | 1.004 秒报超时，未产生该副作用 |
| 同一条命令产生 1,600 行构建诊断 | 模型可见 36,827 字节，首条诊断随日志直接进入上下文 | 模型可见 2,006 字节，缩小 94.6%，首条诊断可从归档取回 |

真实模型使用 DeepSeek Flash、温度 0、每题最多 12 个模型回合，环境各自重建。两道受控应用修复题覆盖递归配置覆盖与复合游标分页，最终判定使用独立断言。真实 Bash 缺陷题从上游提交提取工具源码。公开检查覆盖关闭管道后的超时，完整独立验收还检查 Shell 退出后子进程是否继续产生副作用。长日志题使用可复现的构建输出，最终按诊断标识判定。

- **长日志。** 原版与二开各跑一次，均报告了正确诊断。真实输入（非缓存加缓存）从 13,642 降至 9,145 token，少 33.0%。二开有 5 次工具调用，原版有 4 次。两次模型自行选择缩小日志范围，单样本结果受检索路径与服务端缓存影响。固定命令的字节对照提供了机制层归因。
- **完成验证。** 在 1,024 输出 token 上限下，三组的小型应用题均为 2/2；开门禁两次都首次验证通过。Bash 缺陷在三组均未通过独立子进程用例；门禁组收到失败证据后仍未修复成功，结束状态为 `verification_failed`。脚本化端到端测试独立复现了提前说完成、测试失败、修复代码与重新验证通过，并验证了取消优先及修复回合上限。
- **Bash 缺陷复测。** 输出上限提高到 3,072 token 后，早期复测中原版和门禁组通过独立子进程用例，关闭门禁的二开组失败。早期门禁组首次检查通过。之后的完整验收覆盖两种缺陷，原版和门禁组再次通过，关闭门禁的二开组失败。两组通过的会话均耗尽 12 回合预算，门禁未执行。现有样本未显示失败反馈带来的通过率提升。

输入 token 按客户端上报口径记录，`prompt_tokens` 是非缓存输入，`cache_read_tokens` 单独计数。数据包含 17 次真实模型试验与 6 项离线测量，代码验收和运行终态分别记录，响应中的本机路径已替换。 [原始计量结果](../../my-pi-eval/results/long_horizon_harness.json)

### 复现

```bash
export PATH="$PWD/.venv/bin:$PATH"
baseline_dir=$(mktemp -d)
git archive f7644f6c30504c533b856dc7abdee053556a00ef src | tar -x -C "$baseline_dir"
export PYTHONPATH="$baseline_dir/src:$PWD/my-pi-eval/src"
python my-pi-eval/scripts/run_harness_comparison.py upstream nested_config compound_cursor bash_timeout build_log
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
python my-pi-eval/scripts/run_harness_comparison.py no_feedback nested_config compound_cursor bash_timeout build_log
python my-pi-eval/scripts/run_harness_comparison.py feedback nested_config compound_cursor bash_timeout
python my-pi-eval/scripts/run_harness_comparison.py feedback bash_timeout --max-tokens 3072
```

基线与消融的高输出上限运行使用同一 `--max-tokens 3072` 参数。评测入口复用 `my-pi-eval` 的 `TaskMetric`，需要本机 DeepSeek 登录或环境变量提供凭据。离线回归可运行 `python -m pytest tests/coding/test_bash_tool.py tests/coding/test_coding_agent_e2e.py tests/core/test_agent_loop_pure.py`。

## 源码阅读顺序

1. 从 `CodingAgent.run_stream()` 进入 `Agent.prompt_stream()`，跟踪 `MessageEnd` 的会话写入，再读 `run_agent_loop()` 的工具批次、Steering、完成检查和 Follow-up。 [CodingAgent](../../src/my_coding_agent/agent.py) · [Agent](../../src/my_agent_core/agent.py) · [ReAct 循环](../../src/my_agent_core/loop.py)
2. 从 `ToolRegistry.execute_batch()` 进入 Bash，观察进程组、超时、退出码和初次日志观测。再看 `ContextManager.prepare()` 如何在请求粒度维持前缀与触发压缩。 [工具注册表](../../src/my_agent_core/registry.py) · [Bash](../../src/my_coding_agent/tools/bash.py) · [上下文](../../src/my_agent_core/context.py)
3. 跟踪 `--verify` 从 TUI 进入 RPC，再由 `command_verifier()` 调用同一个 Bash 工具。检查失败使模型收到带证据的消息，最后由 `AgentEnd` 报告判定。 [RPC](../../src/my_coding_agent/rpc_server.py) · [检查适配器](../../src/my_coding_agent/verification.py) · [端到端用例](../../tests/coding/test_coding_agent_e2e.py)

## 已知局限

- 检查可信度由命令和测试覆盖决定。命令在共享工作区运行，模型可修改有写权限的测试文件。独立评测将公开验证与额外验收分开，并核对公开检查内容。
- 工具日志仍在内存中汇总后生成归档，磁盘归档当前依赖宿主清理。取消时返回中断状态，已读取的日志仅在超时路径回传。关闭会话持久化仍可能产生工具日志。
- 运行时故障注入在 Linux 完成。应用层缓存、缓存失效策略与可脱离进程组的子进程由具体命令环境决定。Python 的时间戳字节码缓存可能在极短时间内复用同尺寸源码的旧编译结果，复测脚本应确保执行当前构建产物。
- 真实模型试验样本较小，尚无跨模型、跨语言或长程 Benchmark 的增益结论。低输出上限时模型会反复撞到输出边界，环境反馈也可能无法在修复预算内转成代码修改。

## 简历表述

**My-Pi-Agent 二次开发 · 面向长程编程任务的 Coding Agent Harness**

- **事件驱动 Runtime。** 沿用异步 ReAct、Hooks、Steering 和工具并发调度，修复 Bash 超时与进程组回收缺陷。在 Linux 故障注入中将 1 秒限时下的管道提前关闭用例从 3.012 秒成功误报改为 1.011 秒超时，并回收 Shell 退出后仍存活的子进程。
- **长程上下文工程。** 在工具写入会话时固定短尾观测与原文路径，复用 Read/Grep 按需回查。在同一 1,600 行构建日志中将模型可见字节从 36,827 降至 2,006，保留可检索的首条诊断。
- **确定性完成验证。** 在 ReAct 结束边界接入宿主检查、诊断回流和有界修复，以独立断言评估真实完成状态。验证了失败回流、取消和预算闭合，在真实模型实验中保留并分析未修复案例。
