# Benchmark 用例协议

`Harness.run(case_yaml)` 接受一份 YAML 文件。以下规则适用于 `schema_version: 1`。机器可读结构见 [case.schema.json](case.schema.json)，执行和归档接口见[详细设计](interface-design.md)。

## 文件与构建

每份 UTF-8 文件包含一个 YAML 文档。隐式标量按 YAML 1.2 Core 解析，解析结果须可表示为 JSON。未加引号的 `on` 是字符串，`true` 是布尔值，`"true"` 是字符串。对象键必须为字符串，重复键和非有限数值在构建时报错。使用模板生成用例时，传给 `Harness.run` 的是渲染好的 YAML。

| 字段 | 语义 |
|---|---|
| `schema_version`、`id` | 分别标识文件语法和用例定义。多次执行同一用例可以共用 `id`。 |
| `metadata` | 可选 JSON 对象，由调用方定义其内容与语义。Harness 原样保留到 `record.metadata`，不解释其中的字段，不将其加入操作实参或表达式的引用作用域。 |
| `engine_policy` | `require_ready` 复核同配置可复用的目标。`restart` 要求受管的新实例，可供下一个用例使用。`isolated` 要求本例独占一个新的受管实例，后例也须取得其他实例。一个刚启动且从未交给用例的服务已经满足新实例要求。 |
| `tasks` | 以 `task_id` 为键。每项用 `operation_id` 选择一个公开函数。`arguments` 默认 `{}`。`timeout` 是每次尝试的秒数，省略即沿用函数自身的等待行为。`retries` 是额外尝试次数，默认 0。`on_error` 可取 `stop`（默认）或 `continue`。 |
| `flow` | 由任务引用与下列流程节点组成。可重复引用同一个 `task_id`。 |
| `criteria` | 以判据名为键的非空表达式表。每项从本次执行记录独立求值。 |

CLI 按提交顺序编译和绑定全部用例，随后按部署方选定的模板初始化待测对象。`flow` 可根据操作的实际输出决定何时注入故障。例如，只有目标 rank 正在运行且基线请求已正确路由时才发信号。行为检查及其失败原因随本例归档。部署选择的入口和启动参数见[会话接口](modules/api.md)。

`planning.build` 校验单份用例，包括 `flow` 从未引用的任务、局部并发依赖、静态参数以及引用路径。运行时引用在实际调用前解析并再次校验。[case.schema.json](case.schema.json)

用例构建成功后，即使环境准备或任务执行失败，结果仍保留提交的 `metadata`。未声明时结果也省略该字段。`replay` 保留归档中的 `metadata`，仅重新求值判据；附加声明由相应调用方解释。

## 流程语法

| YAML 形状 | 调度规则 |
|---|---|
| `task_id` | 调度该任务定义一次，分配新的 `execution_id`。 |
| `[flow, flow, …]` | 从左到右执行，每一项结束后再进入下一项。 |
| `{parallel: {a: {run: flow}, b: {needs: [a], run: flow}}}` | 每个分支的 `needs` 默认为空。局部前驱全部完成即可进入分支。整个块在各分支收束后返回。分支名只在本块有效。 |
| `{if: expression, then: flow, else: flow}` | 仅执行选中的分支。`else` 可省略。条件必须得到布尔值。 |
| `{repeat: {count: n, do: flow}}` | 执行 `n` 次，`n = 0` 时跳过循环体。 |
| `{for_each: {in: {ref: /current/discover/output/members}, do: flow}}` | 在循环入口读取一次数组，按原顺序逐项执行。空数组执行零轮。引用无法解析或取值不是数组时，记录 `iteration_unresolved` 并结束流程。 |
| `{repeat: {until: expression, max: n, do: flow}}` | 先运行一轮，再判断 `until`。第一次为真时退出。`max` 可省略。达到指定上限且条件仍为假时记录流程错误。 |

`on_error: continue` 将本次失败作为已结束的调度，后继可以读取该实例的错误。后继引用缺失输出时，依其自身的 `on_error` 处理。`stop` 关闭新任务派发，已开始的调用按其调用期限收束。

## 引用与布尔表达式

`{jq: FILTER}` 可用于按成员集合检查多次调用。过滤器以 JSON 对象为输入，最终判据可以读取 `.runs` 和 `.rounds`。流程内还可以读取当前可见的 `.current`，以及 `for_each` 循环体中的 `.item`。构建时编译过滤器；执行和离线重放都要求它只产生一个布尔值。过滤器返回 `null`、没有输出、输出多项或求值出错时，该判据未决。

过滤器应只对输入记录做确定性计算。遍历结果数组时，先检查预期的任务数和每次调用是否有 `output`，再判断实际值。比如需要四份结果时，三份成功加一份缺失应返回 `null`；四份观测齐全且其中一份出错可以返回 `false`。[单故障缩容的集合判据](../../inference-reliability-benchmark/src/reliability_benchmark/cases/fault-kill-pause-scale-down.yaml) · [jq 表达式语法](https://jqlang.org/manual/)

`arguments` 顶层的每个键都是函数参数名。解析从各参数的值开始，递归保留数组和对象的结构。在值的位置，含 `ref` 的对象只能有这一项，其字符串值是 [JSON Pointer](https://www.rfc-editor.org/rfc/rfc6901.html)。例如 `arguments: {ref: label, value: {ref: /current/read/output}}` 把字符串 `label` 传给名为 `ref` 的参数，把任务 `read` 的可见输出传给 `value`。该函数的 `input_schema` 须允许这两个参数。

- `current` 用于实参和流程条件。在顺序流程中读取该任务最近完成的可见实例。循环每轮从进入本轮时的外层值起步，轮内的值优先。离开循环后可从 `rounds` 按轮取值，或从 `runs` 检查实际调度。分支继承块入口及其 `needs` 前驱的结果。汇合后同一任务有多个无依赖关系的候选时，使用 `runs` 明确选择。
- `item` 指向所在 `for_each.do` 的当轮元素。标量可直接用 `{ref: /item}`，对象成员可通过 `{ref: /item/dp_rank}` 等路径读取。嵌套的 `for_each.in` 可以引用外层元素，内层循环体取内层元素，退出后恢复外层元素。使用 `/item` 的任务只可在此作用域内调度。最终判据通过 `runs` 的已解析实参或 `rounds` 的轮次输出定位被测成员。
- `runs[task_id]` 只收录实际调度，含失败实例。排序逐层按流程位置确定，顺序列表取列表位置，循环取轮次，并行兄弟分支取分支 ID 的字典序。实际调用日志是各实例的 `attempts`：每调用一次 handler 记一项。解析实参失败时有调度记录但 `attempts` 为空。重试保存在同一实例中。运行中的读取只收录当前可见的实例，最终 `criteria` 可读取全例的 `runs`。未执行的分支或轮次不占数组位置，已声明但从未调度的任务对应空数组。
- `eq/ne/lt/le/gt/ge` 比较两个操作数，`and/or/not` 组合布尔条件，`count` 返回所引用数组的长度。相等比较使用 JSON 类型，数值排序接受数字。合法输出 `false` 与 `null` 均按原类型记录。访问缺失字段会产生带路径的求值错误。

**按轮次取输出。** `record.rounds` 保存循环内任务的输出列，可在实参、流程条件和最终 `criteria` 中用 JSON Pointer 读取。第 N 轮对应下标 N−1。进入一轮时，为循环体内每个任务位置追加一个 `null`，包括条件两支中的位置。获得通过输出校验的结果后只回填本轮的位置。跳过、实参解析失败、尝试耗尽或中止造成的空位都保留；重试共用本轮的位置。中止前已进入的轮次有位置，尚未进入的轮次不占位。运行中按既有依赖可见性读取当前已发布的轮次数据，汇合后才能读无依赖兄弟分支的最终输出。

例如三轮中第一轮跳过 `sample`，第二、三轮分别得到 6 和 8，则 `rounds.sample = [null, 6, 8]`。`/rounds/sample/1` 是 6。查询“第一轮是否空缺”可写 `{eq: [{ref: /rounds/sample/0}, null]}`。需要区分函数成功返回 JSON 空值、跳过和报错时，查对应流程位置的 `TaskRun` 和 `attempts`。占位本身不产生调度或调用日志。

通常列名就是 `task_id`。若循环任务在用例的各个循环体中有多个静态调用位置，每个位置独立成列；对于重复的同一 `task_id`，列名使用该任务叶子在用例中的绝对 JSON Pointer（例如 `/flow/repeat/do/then`），作为引用路径的一段时按 JSON Pointer 转义。不同 `task_id` 可以共用同一 `operation_id`。每嵌套一层循环增加一层按轮次索引的数组，例如 `/rounds/sample/1/2` 读取外层第 2 轮、内层第 3 轮。外层已进入而内层被跳过时，外层槽位为 `null`；进入内层循环但执行零轮时为 `[]`。无循环任务或未进入用例执行时，`rounds` 为 `{}`。

流程中无法取得条件值时记录执行错误并停止派发。最终判定中无法得到布尔值的项记为 `null` 并保存原因。`and` 中确定的假值决定结果为假，`or` 中确定的真值决定结果为真。其余含未决值的表达式为 `null`，`not(null)` 仍为 `null`。各命名判据按 `and` 合并。`on_error: stop` 只改变流程派发。已开始执行时，即使中止也应在已有记录上计算所有判据。样本分类和统计属于 Benchmark。各条结束路径见[架构 §6 与 §8](architecture.md)。
