# 从失败轨迹生成工具契约候选

**准入决定：拒绝将本轮生成的 Grep 候选发布为默认工具。** 同一历史调用的原版结果为空，冻结候选在三个留出调用里补回 25 行搜索证据。四个新仓库里，平均符号 Recall@5 从 62.50% 升至 68.75%，估算费用下降 3.2%，完整定位均为 5/8，Astropy 的两次平均召回从 100% 降到 75%。匹配初始动作的续跑进一步表明，增加证据后仍可能耗尽预算。现阶段可以交付工具级改进实验和准入证据，第三亮点的跨仓任务能力提升仍未得到验证。 [逐请求轨迹与准入记录](../../my-pi-eval/results/mechanism_evolution.jsonl)

## 旧进化的能力上限

上一轮入口仅允许在启动、空搜索、最后一次请求三个钩子注入文本。冻结规则建议优先排列相关符号、空搜索后读取已知文件、最后一轮提交部分定位结果。生成器收到的是经过筛选的事件摘要，缺少原工具源码、模式参数优先级及在同一快照改用显式正则的反事实结果。首批两个新增通过均出现在训练阶段已涉及的 Pylint 仓库。三道新仓库题中，自动和同触发点人工规则均与原版同为 1/3。每题单次配对也限制了对请求级波动的判断。 [旧入口](../../my-pi-eval/scripts/run_trace_evolution.py) · [旧生成与留出结果](../../my-pi-eval/results/trace_evolution.md) · [旧跨仓原始轨迹](../../my-pi-eval/results/trace_evolution_confirmation.jsonl)

这次选择可局部归因的失败。pytest #11148、Pylint #7080 都在第 2 次模型请求把含 `|` 的查询交给默认字面匹配的 Grep。重放保持路径、glob 和其余参数，只加 `regex=true`，分别从 0 行变成 49、5 行。原逻辑符合工具契约，失配发生在模型的查询表达与工具缺省模式之间。这个实验能验证缺失观测，整题最终失败可能还有其他原因。 [原工具](../../src/my_coding_agent/tools/grep.py) · [历史请求与观测](../../my-pi-eval/results/model_fit.jsonl)

## 借鉴的实现与本地边界

- RRSI 的 `Run.build_traces` 同时抽样成功和失败，实验循环单独校准波动并保留候选工作树。本轮用真实成功调用做契约回归，并以两次配对重复复核新题。 [RRSI 固定版本源码](https://github.com/google-research/rrsi/blob/be50316e1db05914068a973f322770ef08ed7ba1/rrsi/loop.py)
- AutoSaddler 的离线归因要求找最早的可干预分歧，并将引导策略和工具能力变更作为不同类别。论文 GAIA2 消融中完整方案为 62.0%，移除深入诊断为 57.8%，移除结构化干预为 56.9%。本轮只借鉴把失败动作、实际工具实现和可回放差异放在同一候选输入里的做法。 [AutoSaddler 归因说明](https://github.com/microsoft/AutoSaddler/blob/bb0217ae9743e5e1bc3428458fd2d75be3f67894/src/autosaddler/v2/prompting/methodology/prompts/diagnose-method.md) · [论文](https://arxiv.org/html/2608.23041v1)
- auto-harness 的评分与门禁把缺失运行纳入统计，并限制候选的修改范围。本轮直接限制候选为三字段声明，保持同一模型和任务预算，并把异常、耗尽及失败请求纳入总用量。没有复制上游源码。 [auto-harness 准入源码](https://github.com/neosigmaai/auto-harness/blob/52360dbbeb8cea8886d90778e634a145c51da735/gating.py)

生成器看到两个训练动作、各自的对照命中数及原生 Grep 工厂源码。第一次返回四项，因约定恰为三项被拒绝。第二次生成 `diagnose/names/4`、`recover/names/8` 和 `recover/grouped/12`。同一个适配器将声明编译为工具行为。它先运行原 Grep，只有隐式字面查询为空且符合短表达式语法时才提示切换模式，或补充一次对转义后词组进行 OR 匹配的结果。补充证据带路径和行号，并明确说明是替代匹配。原字面命中、显式模式、路径及 glob 限定沿用原契约。冻结候选最多返回 12 行和 3,200 个字符的补充内容，使用原 Schema。候选机制空间由工程师限定，模型自动生成的是这个空间内的可执行参数组合。 [进化入口](../../my-pi-eval/scripts/run_mechanism_evolution.py) · [工具适配器](../../src/my_coding_agent/tools/grep_recovery.py)

## 真实回放与新题对照

在 xarray #4493 和 Pylint #7114 的验证轨迹上，只有第三项命中一个参考文件。在此冻结声明及 SHA-256 后，才运行历史留出和新任务。留出回放包含 Astropy #12907 和 Whisper #22496 的三个调用，共补回 25 行，均在同参数的显式正则对照结果内。两个 Whisper 调用找到参考文件，Astropy 受范围与上限约束，未找到参考文件。对另外四次历史成功查询的输出逐字节比较一致。 [验证、冻结与回放记录](../../my-pi-eval/results/mechanism_evolution.jsonl)

新题为 Astropy #14365、Django #12908、scikit-learn #13142、SymPy #11897。每题每组两次，轮换运行顺序，缓存自然沿用。三组都有相同的任务说明和“初次搜索使用原生 Grep”的指导，也都可继续用 Bash、Grep 和 Read。提示组另加 `regex=true` 说明，条件与工具适配器不同，适合比较这个人工提示的效果。工具组仅在实验入口注入冻结适配器。三组工具定义均为 2,870 字节。DeepSeek Flash 直连，温度 0、关闭思考、每次最多 6,144 输出 Token、请求预算 10，原版上下文，关闭完成门禁与 Code Mode。只读快照不含补丁，参考符号由评测端根据公开补丁标注。完整定位指 Top 5 盖住所标注的全部符号，部分命中仍计入宏平均，预算耗尽且无答案记零。 [定位评分](../../my-pi-eval/scripts/run_aci.py) · [新题对照](../../my-pi-eval/results/mechanism_evolution.jsonl)

| 组别 | 完整定位 | 符号 Recall@5 | 模型请求 | 工具调用 | 未命中输入 | 缓存命中输入 | 输出 | 估算 CNY |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 原版 | 5/8 | 62.50% | 65 | 89 | 54,209 | 272,640 | 7,680 | 0.0903818 |
| 人工模式提示 | 4/8 | 50.00% | 71 | 103 | 65,338 | 350,336 | 7,946 | 0.10412872 |
| 冻结工具机制 | 5/8 | 68.75% | 60 | 83 | 56,325 | 264,960 | 6,465 | 0.0874842 |

冻结组 8 次中有 7 次触发补充搜索，共显示 15 份替代观测，覆盖四个仓库。表中工具调用数是模型发出的调用，追加的原生 Grep 扫描在其中 15 次之外。会话耗时合计从 83.10 秒降至 63.03 秒，受请求和外部服务延迟影响，无法据此量化二次扫描开销。冻结组在 scikit-learn 两次都拿到额外类方法证据并完整命中，原版也都通过。Django 新增一轮完整定位，但第一轮冻结版提早结束发生在没有触发适配器的会话。Astropy 退化轮已找到正确文件并读到实现，回答只覆盖两个参考符号中的一个。SymPy 两轮均多次取得替代证据，仍与原版一样耗尽预算，没有提交可记分的列表。总分上升同时包含参考位置覆盖改善、单题退化及自然采样波动。 [逐工具轨迹](../../my-pi-eval/results/mechanism_evolution.jsonl)

## 同一失败动作续跑

将 Astropy #12907 和 Whisper #22496 各自的第一条历史失败 Grep 调用预置在会话中。每题每组两次。初始调用参数相同，8 次均在实际请求中核对了工具观测。原版续跑完整定位 2/4、宏平均 Recall@5 为 66.67%、28 次请求、估算 ¥0.10615404。冻结续跑为 1/4、41.67%、24 次、¥0.10101540。Whisper 两个复次的符号召回均维持 1/3，请求由 6、9 次变为各 4 次，首轮参考符号的排序由第 3 名升至第 1 名。Astropy 的替代结果在读到参考文件前触及上限，其中一轮原版答对而冻结组用尽预算。这个干预用于检验给定一次真实的失败动作后，返回观测和后续工具策略对任务结果的影响。它无法衡量自然选择 Grep 的比例，也不能把后续变化只归因于预置观测。 [续跑轨迹与请求校验](../../my-pi-eval/results/mechanism_evolution.jsonl)

## 发布决定

准入至少要求真实成功查询兼容、独立失败回放命中参考文件、在至少两个新仓库自然触发、两次配对平均后无逐题召回退化、估算成本不超过原版 1.15 倍，并记录完整用量。当前候选被 Astropy 的逐题退化否决。归档中的兼容回放独立于主批次执行，合并后的准入行据实生成。没有修改 Runtime、默认 Grep 或上下文配置。实验是受控定位和工具正确性对照，完整代码修复及其他模型均未验证，也没有对照人工编写的等价工具机制。

工程上值得保留的是可重放的工具契约改进及受控发布边界。下一次候选应从**拿到有用观测后具体误判了什么**入手，先用独立轨迹证明问题，例如是否遗漏应证据支持的行为分支。单纯继续扩大搜索或生成空间缺少本轮支持。当前结果可支持如下项目表述：

> 在 My-Pi-Agent 中实现失败轨迹驱动的工具契约实验。对两条真实 Grep 误用轨迹建立可重放反事实，自动生成并冻结受限候选，在三次历史留出调用中补回 25 行搜索证据。使用四仓库、24 次配对模型会话评估召回、成本和逐题退化，阻止一条总体召回上升但出现回归的候选进入默认工具。

## 复现与成本

按 [原定位评测的快照准备方式](09-structure-aware-aci.md#复现) 建立 `$PI_CORPUS`。SWE-bench Lite test 行为 0、2、43、159、163、164、168、190、225，Loc-Bench V1 test 取行 3。每个任务的 `base_commit` 以归档的 `design` 行为准。各快照目录中保留一个归档顶层目录，宿主的 `cases.json` 按 `instance_id` 键保存原始数据。需要 Bubblewrap、Python 3.12 和现有 DeepSeek AuthManager 或 `DEEPSEEK_API_KEY`。两条运行命令均调用真实模型。 [SWE-bench Lite](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite) · [Loc-Bench V1](https://huggingface.co/datasets/czlll/Loc-Bench_V1)

```bash
uv venv "$PI_CORPUS/task-env" --python 3.12
uv venv "$PI_CORPUS/pytest-task-env" --python 3.12
export PYTHONPATH="$PWD/src:$PWD/my-pi-eval/src"
runner=my-pi-eval/scripts/run_mechanism_evolution.py
.venv/bin/python "$runner" "$PI_CORPUS" > mechanism-main.jsonl
.venv/bin/python "$runner" "$PI_CORPUS" --continue-frozen mechanism-main.jsonl > mechanism-continuation.jsonl
```

生成、主对照和续跑共 250 次请求，全部有服务端 Token 用量。按 2026-11-28 低峰 CNY 费率估算 ¥0.49372816，其中两次候选生成共 ¥0.004564，含格式拒绝的请求。两段 API 余额快照分别减少 ¥0.05 和 ¥0.09，余额差额与费率估算尚未核销。 [官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) · [请求原始数据](../../my-pi-eval/results/mechanism_evolution.jsonl)
