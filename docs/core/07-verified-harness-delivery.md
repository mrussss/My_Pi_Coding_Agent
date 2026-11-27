# My-Pi-Agent 第二轮工程交付

项目定位为面向长程编程任务的 Coding Agent Harness。异步运行时负责取得真实执行结果，短观测和归档保存执行证据，完成验证用当前环境的结果决定是否继续修复。

## 三个技术亮点

| 亮点 | 原版及第一轮基础 | 本轮变化 |
| --- | --- | --- |
| 事件驱动运行时 | 原版保留异步 ReAct、Events/Hooks、Steering、Follow-up、协作取消和工具历史修复。第一轮修复 Bash 超时和 POSIX 进程组回收 | 工具或 Hook 显式终止时，当前批次写全工具结果后立即结束，取消优先。结束路径跳过验证与消息队列。普通工具错误仍可由模型修复 |
| 长程上下文 | 原版按 Epoch 维护稳定前缀并摘要。第一轮把 Bash 观测限到 80 行、4 KiB，原文落盘 | 在同一预算中保存头尾和最早两条带行号的诊断。原文仍用现有 Read/Grep。摘要模板保留未解决故障相关的归档路径和定位词 |
| 环境验证 | 第一轮已有宿主检查、失败回流和有界修复 | 检查适配器从长归档提取至多 8 条带行号的诊断，保留最早的故障与近期汇总。事件记录检查状态、用时和是否准备继续修复。正在运行的受管作业使检查返回不可验证 |

检查由调用者显式启用。模型准备结束时运行指定命令，并等待真实退出状态。检查失败后，模型收到命令、退出码及可定位的诊断。只有验证成功才继续处理排队的后续任务。默认允许一轮修复，每轮最多 12 个 ReAct 回合。TUI 会提示正在根据诊断继续修复。

```bash
npm run build --prefix my-pi-tui
uv run my-pi-agent --verify 'python -m pytest -q' '修复解析器对空输入的处理'
```

源码实现借鉴了 Kode 在结束边界执行外部检查的做法。SWE-agent 的 ReviewLoop 可以增加独立模型评审；本项目的测试和编译诊断已能直接定位许多错误，额外评审会引入模型调用、预算和判分口径。 [Kode 验证源码](https://github.com/krlyanwelix/Kode/blob/d153a28107f9cb0970ae02da160c1fad53eb6d56/src/harness/verify.ts) · [SWE-agent ReviewLoop](https://github.com/SWE-agent/SWE-agent/blob/3ea751c087f32b16e039a2233dd6eefecef325d5/sweagent/agent/reviewer.py)

OpenHands 在输出截断时保留头尾并提供原文位置。RuoCun 使用归档 ID 分页读取授权范围内的证据。项目已能管理文本文件并分页检索，复用现有工具即可接入模型，同时保持原有工具协议。 [OpenHands 截断实现](https://github.com/OpenHands/software-agent-sdk/blob/334d75224855b08f203d9f0e7c6a953ad33d26c9/openhands-sdk/openhands/sdk/utils/truncate.py) · [RuoCun ArchiveRead](https://github.com/hmmgotit/RuoCun/blob/641fb99cf24b70218bb3e39ec1c9454f9b1c92f7/src/ruocun/tools/archive_read.py)

## 公开任务与独立验收

本轮从 SWE-bench Lite 选取三道公开缺陷，使用官方起始提交、问题描述和回归补丁。起始版本在独立回归上失败，应用上游参考修复后全部通过。独立验收在全新工作区导入 Agent 提交的 `src/` 差异，再加载官方回归测试和相关现有测试。模型可以看到公开检查，但验收工作区中的官方测试补丁不进入提示。 [SWE-bench Lite 数据集](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite)

| 任务 | 固定源版本 | 检查覆盖 |
| --- | --- | --- |
| Flask #4992 | `4c288bc97ea371817199908d0d9b12de9dae327e` | 公开运行现有配置测试；独立增加 TOML 二进制加载 |
| Flask #5063 | `182ce3dd15dfa3537391c3efaf9c3ff407d134d4` | 公开验证子域表格；独立增加 Host 与空路由等相邻行为 |
| pytest #11148 | `2f7415cfbc4b6ca62f9013f1abd27136f46b9653` | 公开检查同一模块的对象身份；独立增加命名空间包与 doctest 子进程行为 |

使用 Bubblewrap 隔离模型工具和独立验收，工作区与会话日志分别挂载，Shell 无外网。一次早期试运行发现模型直接访问宿主评测文件和上游发布源码，该批数据退出效果对照。隔离试验还暴露了旧 pytest 的子进程可能落到环境中已安装的新版 pytest。本轮最终验收为 pytest 使用不含预装 pytest 的依赖环境，并给子进程传入候选源码的绝对路径。Harbor 和 Terminal-Bench 已有适配器可复用；当前 WSL 环境无法调用 Docker 守护进程，因此本轮使用单机公开子集，结果按上述验收范围解释。 [Harbor 适配器](../../my-pi-eval/src/my_pi_eval/agent.py) · [评测入口](../../my-pi-eval/scripts/run_public_regressions.py)

公开检查通过仍可能遗漏独立验收覆盖的约束。例如 Flask 子域通过时可能仍未支持 Host，pytest 重复调用内部函数通过时仍可能出现 doctest 跨路径的重复导入。公开检查承担生成反馈的职责，独立验收承担评分职责。

### 真实模型结果

充值后的第一批隔离对照统一使用 DeepSeek Flash、关闭扩展思考、24 回合和 300 秒壁钟上限。原版、第二轮关闭门禁、第二轮开启门禁均通过 2/3，第一轮开启门禁通过了两个较难任务中的 1 个。Flask #4992 和 pytest #11148 能完成，Flask #5063 更常耗尽回合或留下未通过的补丁。第二轮关闭门禁的一个 Flask #5063 运行在第 11 回合报告公开检查通过，独立验收仍失败。之后发现部分起始目录带有生成的字节码，最终复测使用清洁目录和独立字节码路径。

在 Flask #5063 的定向对照中，两个分组获得同样的工作区和公开烟测。开启门禁时，宿主额外执行可见的 Host 场景检查。两个分组各跑两次，独立验收均通过 1/2。开启门禁的一次运行两个公开场景均通过，最终却有两项独立回归失败。这说明 `verified` 表示配置的命令已通过，覆盖范围由检查契约决定。

最终实现禁用了试验环境的旧字节码读取后另跑四次。开启门禁的三个任务均通过独立验收，并且都在首次检查即通过。关闭门禁的 Flask #5063 运行耗尽回合，独立验收失败。这个单次差异未经过修复反馈，不能归因于门禁。当前实验仍未观察到真实模型收到门禁失败反馈后把候选补丁修到独立验收通过。脚本化回归确认了这条链路可执行，也覆盖了不可验证、取消和修复回合上限。

门禁的当前确定性价值是将配置好的外部证据带入结束判定。样本表明约束覆盖和模型在首次结束前的执行行为更值得关注。继续堆叠修复轮数会增加推理与工具成本，现有对照不足以支持这种改动。原始记录保留各组的检查耗时、输入/输出与缓存 token、工具次数、首次和最终独立验收，以及提前结束的模型回复。早期服务余额不足和评测污染批次分开记载。 [第二轮计量结果](../../my-pi-eval/results/round2_harness_results.json)

## 真实日志与 Epoch 对照

在 Flask #5063 的起始版本加载公开项目的回归测试，从 CLI、配置、基础和辅助模块取得八次真实 `pytest -vv` 输出。用同一个 10,000-token 上下文预算重放，0.8 水位和摘要流程沿用原版。摘要由固定替身提供，计量只覆盖发生摘要的步骤、稳定前缀和观测字节。

| 引擎 | 8 个观测的总字节 | 首次 Epoch 压缩 | 首个长日志的进度诊断 |
| --- | ---: | ---: | --- |
| 原版 | 54,328 | 第 5 步 | 随完整观测直接进入上下文 |
| 第一轮短尾 | 32,962 | 第 7 步 | 可用 Grep 从归档找回 |
| 第二轮头尾与诊断 | 33,094 | 第 7 步 | 直接出现在短观测，也可回查 |

最终版比原版减少 39.1% 的观测字节。稳定前缀在压缩前保持追加，压缩发生后才重建。相对第一轮，收益体现在诊断可见性，体积接近。此实验验证了压缩触发被推迟，真实供应商的缓存命中率和账单仍受任务、模型和服务端影响。

另把同一份真实 Flask CI 日志通过 Bash 注入会话，移除临时导出文件，并要求 DeepSeek Flash 给出首个失败用例的节点 ID 和进度。原版直接答对。仅有头尾和归档指针时，模型识别了用例，但没有发起回查且漏掉百分比。保留结构化诊断后，模型在 4,279 字节的观测中答出 `tests/test_cli.py::TestRoutes::test_subdomain` 和 `[ 60%]`；原版观测为 8,217 字节。完整日志的 Grep 路径另由可重复重放验证。该模型对照每组一次，用于定位和验证信息质量问题。

## 源码学习路径

1. 从 `CodingAgent.run_stream()` 到 `Agent.prompt_stream()`，理解模型与工具事件、消息持久化和会话恢复边界。 [CodingAgent](../../src/my_coding_agent/agent.py) · [Agent](../../src/my_agent_core/agent.py)
2. 阅读 `run_agent_loop()` 中的并发工具批次、取消和硬终止，再跟踪 `VerificationFinished` 与 `AgentEnd`。 [ReAct 循环](../../src/my_agent_core/loop.py) · [事件](../../src/my_agent_core/events.py)
3. 跟踪 Bash 从工作区进程、退出码和日志归档进入 `command_verifier()`，再到 `ContextManager.prepare()` 如何维持稳定前缀与触发 Epoch 压缩。 [Bash](../../src/my_coding_agent/tools/bash.py) · [验证适配器](../../src/my_coding_agent/verification.py) · [上下文](../../src/my_agent_core/context.py)

## 边界

共享工作区中的检查证明命令运行当时的结果。受管后台任务的运行可被检查层感知，外部程序或用户后续写入仍能改变状态。检查文件本身的信任取决于调用方使用的命令。评测使用独立工作区进行额外验收，正常使用时可以指定宿主管理的检查脚本。模型端的缓存读入量单独记录，供应商实际计费与跨日期缓存影响由服务侧决定。

部分硬预算取消后的模型连接在退出时产生了 SDK 异步流清理警告，记录中仍保留了对应的取消状态与独立代码验收。此处涉及供应商传输流，独立于本轮验证控制流和 Bash 进程回收。

## 基线与复现

原版基线为 `f7644f6c30504c533b856dc7abdee053556a00ef`，第一轮交付为 `017b7cf2434577ce97ed7c22856807b04b62c334`。在最终版本执行 `git diff 017b7cf HEAD` 可查看第二轮差异。 [第一轮提交](https://github.com/mrussss/My_Pi_Coding_Agent/commit/017b7cf2434577ce97ed7c22856807b04b62c334) · [第一轮实验](06-long-horizon-harness.md)

Linux 环境需要 Bubblewrap、Python 3.12 和已安装本项目依赖的虚拟环境。用数据集 test split 的第 148、149、168 行准备 `cases.json`，以 `instance_id` 为键、完整 row 为值。将各行 `repo` 在 `base_commit` 的源码归档解压到同名任务目录下，保留归档的顶层目录。两套测试解释器都使用 Python 3.12。

```bash
uv venv "$PI_CORPUS/task-env" --python 3.12
uv pip install --python "$PI_CORPUS/task-env/bin/python" \
  pytest==8.2.2 pluggy==1.5.0 Werkzeug==2.3.8 click==8.1.8 Jinja2==3.1.6 \
  itsdangerous==2.2.0 blinker==1.9.0 python-dotenv==1.2.4
uv venv "$PI_CORPUS/pytest-task-env" --python 3.12
uv pip install --python "$PI_CORPUS/pytest-task-env/bin/python" \
  pluggy==1.5.0 exceptiongroup==1.3.2 tomli==2.5.0 hypothesis==6.170.17 \
  packaging==26.4 iniconfig==2.3.1 attrs==26.1.0
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
script=my-pi-eval/scripts/run_public_regressions.py
.venv/bin/python "$script" "$PI_CORPUS" preflight \
  pallets__flask-4992 pallets__flask-5063 pytest-dev__pytest-11148
.venv/bin/python "$script" "$PI_CORPUS" observations pallets__flask-5063
.venv/bin/python "$script" "$PI_CORPUS" final_gate \
  pallets__flask-5063 pytest-dev__pytest-11148 pallets__flask-4992 --no-thinking
```

基线比较时分别用 `git archive <commit> src` 解出原版和第一轮引擎，并将该引擎的 `src` 放到 `PYTHONPATH` 首位。运行组分别为 `upstream`、`round1_gate`、`final` 与 `final_gate`。只有实际进行模型调用的模式需要 DeepSeek 凭据。系列试验遇到余额不足时结束。

## 简历表述

**My-Pi-Agent 二次开发 · 面向长程编程任务的 Coding Agent Harness**

- **事件驱动运行时。** 沿用异步 ReAct、Events/Hooks 和协作取消，修复 Bash 超时与进程组回收，并保证工具显式终止后验证与修复阶段无法重新打开循环。Linux 故障注入中，1 秒超时正确回收了此前会残留的子进程。
- **长程上下文。** 在会话写入前进行 4 KiB 头尾观测、关键诊断定位和全文归档，复用 Read/Grep 取回证据。在八个真实 pytest 输出的重放中，累计观测从 54,328 降至 33,094 字节，首次 Epoch 压缩由第 5 步推迟到第 7 步。
- **环境验证与有界修复。** 将真实检查退出码和带行号的日志证据接入 ReAct 结束边界，区分通过、失败、不可验证和取消。用 SWE-bench Lite 公开子集及独立回归验收检验完成状态，记录公开检查与最终通过率之间的差异。
