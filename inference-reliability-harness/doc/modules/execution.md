# execution 模块详细设计

异步函数 `execution.execute(plan, bindings, target, *, handles=None, run_id=None)` 执行已校验的计划并返回 `record`。会话通过关键字参数传入本例的 `HandleTable` 和 `run_id`。流程条件调用 `evaluation.test`，最终判据由 `api` 在取得记录后求值。[执行器源码](../../src/reliability_harness/execution.py)

![任务实例、实参解析、调用、重试与派发后继的时序图](../runtime-task.svg)

## 状态由谁持有

| 构件 | 输入和私有状态 | 写入边界 |
|---|---|---|
| `_Executor` | `plan`、`bindings`、`target`、`handles`、`run_id`，以及 `flow.round_sites` 返回的循环列位置。 | `walk` 选择流程节点，`task` 解析实参、调度重试和发布任务记录。`attempt` 执行一次有期限的调用并校验返回值。 |
| `_Scope` | 分支可见的任务记录 `facts`、最近调度 `current`、被覆盖的标识 `retired` 和轮次槽位 `slots`。 | `fork`、`merge` 和 `publish` 更新可见范围。实参解析与条件求值可读取 `current`、`rounds`、`runs`。 |
| `RunContext` | `target` 和本次尝试使用的 `_AttemptHandles`。 | handler 用 `ctx.target` 访问实际目标，通过 `ctx.handles` 登记、读取和移除本例的活动句柄。 |
| `HandleTable` | 已登记的活动对象、关闭回调及正在取消的尝试。 | `close_all` 检查待取消任务并逆登记顺序关闭活动对象，返回仍待收束的错误。 |

循环体第二次选中同一任务时，`_Executor.task` 用新一轮可见的值解析参数，生成独立的 `execution_id`。同一次调度内重试时，`_Executor.attempt` 向 handler 传入原已解析实参的深拷贝。

## 调度一次任务

| 次序 | 动作 | 可观察结果 |
|---|---|---|
| 1 | 检查新任务是否仍可派发。取 `plan["tasks"][task_id]` 和对应绑定，分配 `execution_id`，保存本次的 `flow_path`。 | 这一次调度有独立身份。在条件未选中或循环次数为零时，这一步不会发生。 |
| 2 | 递归遍历 `Task.arguments`。遇到 `{ref: …}` 就从本位置的可见值读取，随后按操作的 `input_schema` 校验完整结果。 | 缺失引用或动态类型错误直接生成含 `error` 和空 `attempts` 的 `TaskRun`。handler 调用次数为零。 |
| 3 | `_Executor.attempt` 检查是否具备实现。有 handler 时建立 `RunContext` 并调用，成功后校验 `output_schema`。 | 每次尝试都有记录。已声明但无实现的操作将 `implementation.kind` 保存为 `unavailable`，该次尝试记录 `operation_error`。真实调用的异常、超时或输出结构错误也写入相应的 attempt。 |
| 4 | 在同一调度中执行允许的额外尝试，直至成功或用完 `retries`。 | 成功的最后一次取值成为 `TaskRun.output`。用尽尝试后，`TaskRun.error` 保存最后失败，先前错误仍可在 `attempts` 找到。 |
| 5 | `_Scope.publish` 保存完整的 `TaskRun`，随后向依赖满足的流程位置开放相应记录。 | `on_error: continue` 允许后继读取失败实例的 `error`。`on_error: stop` 关闭新任务派发并记录停止原因。 |

`TaskRun.arguments` 在完整实参已解析时保留，包括解析完成后未通过 `input_schema` 的情形。解析本身失败时省略该字段。合法返回 `null` 或 `false` 都记录为存在的 `output`。

## 流程推进与作用域

| 流程节点 | `_Executor` 如何推进 | 结果如何对后继可见 |
|---|---|---|
| 顺序列表 | 按列表位置逐项进入，等待前项退出。 | `current` 指向该任务在当前作用域内最近一次已结束的调度，包括按 `continue` 处理的失败。 |
| `parallel` | 为每个分支创建异步任务。分支从块入口复制作用域，等待并合并其 `needs` 声明的前驱，再进入自己的流程。整块等待所有分支结束后合并。 | 每个分支继承块入口及其传递前驱的结果。共同祖先的同一 `execution_id` 只保留一次。无依赖的同级分支可以按任意先后执行。 |
| `if` | 用当前位置的值调用 `evaluation.test`，只进入选中的子流程。条件为假且没有 `else` 时直接退出。 | 后继继承选中路径产生的实例。 |
| `repeat` | `count` 按轮数调度。`until` 在本轮完成后使用本轮可见值求值。达到指定 `max` 且仍为假时记录流程错误。 | 每轮的 `current` 从循环外层入口起步，轮内同名任务可覆盖该值。前面轮次的事实保留在 `runs`。进入每一轮即为该轮各任务位置保留空值，已验证的输出回填到 `rounds` 固定轮次的位置。即使整轮跳过采样也要保留位置。退出循环后按 `rounds` 取轮次输出，按 `runs` 查实例。 |
| `for_each` | 按入口处 `in` 引用的数组顺序调度，轮内的 `item` 取自对应下标。 | 与 `repeat` 共用轮次槽位及 `current` 隔离语义。循环体内的并发分支继承当轮元素；内层 `for_each` 退出后恢复外层元素。若入口引用无效，记录 `iteration_unresolved` 及该节点的 `flow_path`。 |

并发汇合时按依赖关系选取同名任务的最近一次写入。若一个分支读取后又覆盖了其前驱的值，就以覆盖后的值为准。两个互不依赖的分支均调度同一任务时，`current` 对该名字存在歧义，使用它的步骤报告实参或条件错误。用例可用 `runs` 明确选取。只在真的读取歧义名字时发生错误，并发汇合本身可以完成。

`record.runs[task_id]` 按流程树位置排序。顺序子项与循环轮次按数值排序，并行兄弟按分支 ID 字典序排序，条件只包含实际执行的一侧。进入嵌套节点时逐层比较位置。运行中的 `runs` 先按依赖过滤，再对该子集使用相同顺序，因此分支内索引属于它当时看见的数组，最终索引属于全例数组。同一次调度跨视图以 `execution_id` 关联。

## 停止派发、超时和返回

任务在 `on_error: stop` 下失败时，`_Executor.task` 先调用 `scope.publish`，再调用 `stop`。后续 `walk` 看到本例已记录错误便停止派发。已经开始的调度继续按各自的 `timeout` 和 `retries` 收束。例如分支 A 触发 `stop` 时，分支 B 的第一次尝试正在进行，B 声明了 `retries: 1`。若该尝试随后失败，B 仍按原有实参重试一次，两次尝试归入同一 `execution_id`。B 的后继不会获派。

`record.error` 保存第一个实际关闭派发的原因，其余已开始的调度各自交付 `TaskRun`。若由任务失败触发，错误带该次 `execution_id`。若 `if`、`repeat.until` 条件未决、`repeat.max` 耗尽或 `for_each.in` 未能取得数组，则在 `record.error.flow_path` 写入对应控制节点在流程中的位置。路径沿用 [`flow_path` 的编码](../interface-design.md)，止于该节点，包含进入它所经过的外层分支和轮次。例如顺序列表的第二项是条件未决的 `if`，位置为 `[["sequence", 1]]`。根节点出错时位置为 `[]`。流程错误没有对应的 `execution_id`。

每次尝试按事件循环的单调时钟计算期限。`_Executor.attempt` 到期后使 `_AttemptHandles` 失效，向 handler 协程请求取消并返回 `timeout`。此后通过该次 `ctx.handles` 登记、读取或移除句柄均会报错。取消依赖协程让出事件循环，无法抢占阻塞事件循环的同步代码。具体操作负责关闭已创建但未登记的本地活动。已发送的引擎命令仍可能生效，重试可能再次发出同一命令。

流程结束后，`_Executor.run` 调用 `HandleTable.close_all`。该方法检查仍在取消的协程，并逐项执行本例已登记的关闭回调。仍在运行的协程或报错的回调各产生一个 `{handle_id, code, message}`，归入 `record.handle_errors`。没有关闭错误时省略该字段。已有 `record.error` 保留原值，否则关闭失败使其取 `stage: execution`、`code: handle_close_failed`，并写明原因。

发生关闭错误时，会话保留该例的 `HandleTable`。下一例进入 `ensure` 或会话释放目标前，会话再次调用 `close_all`。若仍有待收束活动，下一例以 `environment` 阶段错误结束，任务派发次数为零。详见[会话生命周期](api.md)。

归档按已声明的 `task_id` 建立数组，未调度的任务对应空数组。并发放行、循环寻址、失败传播与句柄收束的外部观测见 [V04–V06、V08](../verification.md) 和[执行记录布局](../interface-design.md)。
