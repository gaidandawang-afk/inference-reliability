# evaluation 模块详细设计

同一条比较表达式可以控制用例 `flow` 的分支，也可以放在 `criteria` 中判定用例。两种位置共用一套运算和引用语义。流程需要当场取得布尔值才能推进，归档判据可保留未决结果及原因。[求值源码](../../src/reliability_harness/evaluation.py)

## 接口与允许读取的数据

| 接口 | 输入 | 返回或写入 |
|---|---|---|
| `test(expression, values) → bool` | `_Executor.condition` 提供协议表达式与当前 `_Scope` 的 `current`、`rounds`、`runs` 及 `for_each` 轮内的 `item`。 | 返回布尔值。结果未决时抛出 `EvaluationError`，由调用方记录流程位置和停止原因。 |
| `evaluate(criteria, record) → verdict` | `api` 传入本例的判据和收束后的记录。进入执行后的表达式根暴露 `rounds` 和 `runs`。 | 计算新的 `record.criterion_results`，整体替换该字段，返回 `true`、`false` 或 `null`。 |
| `lookup(pointer, values) → value` | 实参解析和表达式求值都传入当时可读的根对象。 | 返回指向位置的 JSON 值，或抛出含路径的 `EvaluationError`。调用方决定该错误影响本次调度还是本条判据。 |

`lookup` 返回取到的 JSON 值，路径缺失时抛出 `EvaluationError`。因此 `eq: [{ref: /runs/t/0/output}, null]` 在 `output` 存在且为 `null` 时为真，在 `output` 字段缺失时为未决。路径按 JSON Pointer 解码，数组元素采用从零开始的十进制索引，越界报告对应子路径。参见 [RFC 6901 §4](https://www.rfc-editor.org/rfc/rfc6901.html#section-4)。

## 从叶子到布尔结果

| 表达式 | 执行规则 |
|---|---|
| `{jq: FILTER}` | 构建阶段检查过滤器语法，执行阶段在当前可见的观测上运行过滤器。它必须只产生一个布尔值；结果为 `null`、无输出、多输出或执行错误时为未决。归档复算的输入只有 `runs` 和 `rounds`。 |
| 字面值、`ref`、`count` | 保留 JSON 类型。`count` 读取引用的数组并返回长度，空数组产生 0。不存在的路径或值的类型不适用就保留失败原因。 |
| `eq`、`ne` | 比较两个已取得的 JSON 值。整数和小数按数值相等比较。两侧类型不同则不相等，故 `true` 与 `1` 不相等。对引用返回的数组按元素顺序递归，对对象按键及对应值递归。 |
| `lt`、`le`、`gt`、`ge` | 两侧都须是 JSON 数字，按数值排序。字符串、布尔值、`null` 或缺失路径在此位置产生未决原因。 |
| `and` | 任一子式确定为假即可返回假。没有假值且存在未决项时返回未决，剩余情况为真。 |
| `or` | 任一子式确定为真即可返回真。没有真值且存在未决项时返回未决，剩余情况为假。 |
| `not` | 对布尔值取反，保留未决原因。 |
| 布尔位置上的裸引用 | 指向 `true` 或 `false` 即采用其值。其他 JSON 类型记为未决。 |

求值按表达式数组顺序从左至右递归。遇到 `EvaluationError` 时先保存首个错误，继续寻找能够决定整个 `and` 或 `or` 的值。若最终为未决，`evaluate` 将该错误的文本写入对应判据的 `reason`。每个命名判据都会产出自己的结果，即使较早的另一项已经使整体为假。

## 从执行事实得到 verdict

| `record.error` | 逐项求值 | `verdict` |
|---|---|---|
| `stage = planning` 或 `environment` | `criterion_results = {}` | `null` |
| `stage = execution` | 已调度的任务收束后，按判据从 `rounds` 或 `runs` 读取数据。已进入轮次的空位可与 JSON `null` 比较；访问不存在的路径时保存原因。 | 与正常完成共用三值合取。若唯一判据读取的路径不存在，则整体为 `null`。样本统计属于 Benchmark。 |
| `null` | 对 `criteria` 的每一项产生 `{value, reason?}`。按布尔合取合并这些项。 | 有假值为 `false`，全部为真为 `true`，其余为 `null`。 |

句柄关闭失败时也适用执行阶段的规则。例如，唯一判据读取的值已经达标，随后关闭客户端活动报错，则 `verdict = true`，关闭原因保存在 `record.handle_errors`。若此前已有中止任务，仍可在 `record.error.execution_id` 找到该调度。此前因条件未决而中止时，`record.error.flow_path` 指向该控制节点。这些诊断随记录归档，判据仍按声明读取 `rounds` 和 `runs`。

下列判据只读取 `runs`。尝试的 `ok` 表明调用确实返回了这个数，阈值由 Benchmark 指定。

```yaml
runs:
  read_value:
    - {attempts: [{status: ok}], output: 3}
criteria:
  within_limit: {le: [{ref: /runs/read_value/0/output}, 2]}
```

正常收束时该片段得到 `criterion_results.within_limit.value = false` 和 `verdict = false`。若同一任务失败后按 `continue` 收束且没有 `output`，则得到 `value = null`、含缺失路径的 `reason`，以及 `verdict = null`。若用例明确检查 `TaskRun.error`，失败实例也能提供判据所需的输入。

## 归档后复算

`reliability-harness replay RESULT.json` 校验结果结构，调用 `evaluation.replay(result)`。该函数在深拷贝上用保存的 `criteria`、`rounds`、`runs` 和 `error` 重新求得 `criterion_results` 与 `verdict`。CLI 默认将复算后的完整结果写到标准输出，也可用 `--output NEW.json` 写入新文件。当前支持整数 `record_version = 1`，遇到其他版本会报告错误。

该模块可独立用三份已知输入核验边界值、违规值和缺失值，再交换并发的实际完成顺序检查保存后的结果是否稳定。完整的输入、独立观察方法与预期结果见 [V05、V07](../verification.md)。
