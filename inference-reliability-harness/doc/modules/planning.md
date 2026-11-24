# planning 模块设计

`planning.build(case_yaml, registry) → (plan, bindings)` 将一份用例文件构造成可调度的计划。调用者是 `api`。它依赖的外部数据只有文件内容、版本对应的协议 Schema 和已装配的注册表。对外的用例字段遵循[用例协议](../case-protocol.md)。

## 输入与产物

| 数据 | 准确含义 |
|---|---|
| `case_yaml` | Python 入口接受指向一份 UTF-8 用例文件的路径。解析产生的行、列均指向这份实际提交的文件。 |
| `registry` | 提供 `resolve(operation_id) → Operation`。构建可以读取定义和当前后端的绑定状态。已知但本后端未实现的契约仍能构建，实际调用由 `execution` 记录错误。 |
| `plan` | 规范化的字典保留 `schema_version`、`id`、`engine_policy`、`tasks`、`flow` 和 `criteria`。`tasks` 中每项保存调用配置，`flow` 的叶子是 `task_id`。 |
| `bindings` | 以 `operation_id` 为键，每个不同的 ID 对应一次解析所得的定义和实现。多个任务可共用一个绑定，参数、超时和重试仍保存在各自的 `Task` 上。 |

## 构建过程

1. 读取一份 UTF-8 文件，用配置了 YAML 1.2 Core 隐式标量规则的加载器解析单份 YAML 文档。在变成普通 Python 字典前检查映射键重复，保留源节点的行列。最终值需为 JSON 兼容结构，映射键为字符串，数值必须有限。PyYAML 的 `CoreLoader` 配置了标量解析器，使未加引号的 `on` 为字符串、`true` 为布尔值。模板的输入及展开位置由作者工具掌握。[YAML 1.2.2 §10.3](https://yaml.org/spec/1.2.2/#103-core-schema)
2. 对解析结果应用 v1 用例 Schema，检查 `schema_version: 1`、字段、节点互斥性与基本值约束。通过后取得任务表。省略 `timeout` 表示此次调用没有额外的尝试期限。
3. 遍历 `flow`，对每个任务引用查询任务表。每遇到一个 `parallel`，建立该节点独有的分支表，对 `needs` 检查未知分支及有向环，再递归构建每个分支。实现用 `TopologicalSorter.static_order()` 检查环。内部嵌套的并发块使用自己的分支表。所得依赖保存在对应流程节点，`if` 保留两条分支，循环保留原体。
4. 遍历任务表，为每个不同的 `operation_id` 解析一次绑定，按任务填入 `arguments = {}`、`retries = 0`、`on_error = "stop"` 缺省值。逐项核对实参与 `bindings[operation_id].input_schema`，包括未被 `flow` 引用的任务。收集任务参数、流程条件和 `criteria` 中的引用。`arguments` 的直接子键均为参数名，包括名为 `ref` 的参数。由各参数的值开始递归识别引用对象。静态检查指针语法、用途允许的视图，以及路径中明确给出的任务名。构建时编译 `jq` 判据，校验 `for_each.in` 的引用，并检查使用 `/item` 的任务在每个调用位置都处于循环体内。流程内 `current` 是否存在某次观测、`runs` 的索引能否取到，都要由本次调度决定。最终判据可从归档的 `rounds` 和 `runs` 读取。构建阶段按循环体中的静态任务位置确定 `rounds` 列名，运行时填入各轮输出。
5. 全部引用的视图和任务名通过检查后返回 `(plan, bindings)`。任何一步失败都返回定位到文件的构建错误。此时零次调用 `environment.ensure`、零次调用 `handler`。

## 含运行时引用的参数

纯字面量参数可以直接按完整 `input_schema` 验证。当某个值为 `{ref: …}` 时，它表示一个尚未取得的 JSON 值。构建器按以下界限检查混合参数。

| 构建时能证明的事实 | 检查时机 |
|---|---|
| 固定对象类型及必填键、明确禁止的额外键、无引用子项的已知属性类型 | 遍历参数树时立即校验。例如必需键缺失，即使同级有运行时引用也可报告。 |
| `oneOf` 或条件 Schema 中的分支取决于引用的实际值 | 若文档中的字面部分不足以判定，保留到值解析后。完整分支校验使用当次取得的实际值。 |
| 解析后的完整参数是否符合定义 | 执行期由执行器解析引用，完整实参按绑定的 `input_schema` 校验，成功后才交给操作函数。 |

## 失败边界及验证

构建错误用 `DocumentError` 报告。`Harness.run` 将其写入 `record.error`，阶段为 `planning`，错误码为 `planning_error`。可定位的诊断在消息中给出 YAML 路径，例如 `/flow/parallel/report/needs/0`，源节点可得时同时给出行列。诊断定位到出错的依赖或实参，可以在只拿到返回记录的机器上回到用例源文件。

构建器可用以下输入独立核对 v1 行为，外部夹具记录 `resolve`、`environment.ensure` 和 `handler` 的调用。[验证设计 V01、V03、V04](../verification.md)

| 输入 | 预期 |
|---|---|
| 并发分支的 `needs` 形成环，或未被 `flow` 引用的任务含未知 `operation_id` | 返回可定位的构建错误，目标准备和函数调用次数均为零。 |
| 同一任务在顺序列表出现两次 | 生成两个流程叶子、一份任务定义和一个操作绑定。 |
| 操作定义要求字符串参数 `ref`、数值参数 `value`，给出 `arguments: {ref: on, value: {ref: /current/read/output}}`，`read` 已声明 | 构建通过。`ref` 参数的值为字符串 `on`，`value` 的引用保留到调度时解析。将 `on` 改为未加引号的 `true` 后，构建因字符串参数的类型错误而失败。 |
