# 推理引擎可靠性 Harness · 验证与验收设计

## 1 验证对象和判定依据

本设计检验 Harness 能否按[软件需求规格](requirements.md)执行和报告用例。Benchmark 的 `verdict` 是被检查的输出之一。例如，在给定违反阈值的观测后，Harness 正确返回 `false`，这项 Harness 验证应通过。

内核验证使用可控制的目标和固定行为的测试函数。测试夹具在 Harness 外独立记下调用、实参和完成顺序，并能按预设放行一个并发分支、返回指定值或抛出错误。这些函数只服务于验证。预期结果由测试输入和调用轨迹确定。真实后端通过公开接口的请求与响应、部署侧可查询的资源状态核对操作效果。Harness 禁止读取或解析目标服务日志。

## 2 需求追踪与验证方法

| 项目 | 需求 | 布置与执行 | 预期结果及核对依据 |
|---|---|---|---|
| V01 用例构建 | R01 | 向 `run` 提交一份结构合法的单任务用例。分别构造重复键、未知操作、未知任务、依赖环、错误静态类型。失败用例均声明 `restart`。 | 合法用例进入执行。每个无效输入均定位到构建阶段及错误字段或引用。环境侧观测到的本例重启次数、handler 调用次数均为零。 |
| V02 目标生命周期 | R02 | 在同一个受管模板上顺序提交两个 `require_ready`、一个 `isolated` 和一个 `require_ready`。让第三例取到违反判据的观测；另在运行中修改磁盘上的模板。 | 前两例共享 PGID 且 `run_id` 不同。第三例独占新组，第四例在新组开始。所有启动使用首次加载的参数，归档具有相同的部署摘要。第三例结果独立保留，第四例照常执行。 |
| V03 调用与绑定 | R03 | 将同一操作定义分别绑定到两个可辨识的实现，其中一个为 mock。另一任务调用公开的内核函数。用例中改变两个任务的顺序。另让一个实现返回不符合声明的类型。 | 每次按绑定执行固定函数，调用顺序随 `flow` 改变。调用实参和可追溯的来源与夹具相符。类型错误留下失败尝试。 |
| V04 调度与依赖 | R04 | 在并发块中阻塞分支 B，让 A 先完成，C 只依赖 A。C 完成后放行 B。另给条件分支和 `repeat.until` 提供已知的布尔序列。 | C 可在 B 完成前执行，公共后继在整个块结束后执行。条件只执行选中分支。循环在首次求得真值的那一轮退出，指定 `max` 且始终为假时报告流程错误。依据调用先后关系验证。 |
| V05 实例与引用 | R05 | 两轮调度同一任务，第二轮首次报错、第二次成功。让后续任务读取本轮的输出。另交换两个无依赖分支的完成次序。 | 两个 `TaskRun` 分属不同 `execution_id`，`attempts` 长度依次为 1 和 2。同一次重试使用相同实参，后续任务获得对应轮次的值。并发的完成次序变化后，按流程位置引用的实例仍一致。 |
| V06 失败传播 | R06 | 分别安排函数正常返回 `false`、抛错、超过 `timeout`。在错误用例中切换 `on_error`，从夹具记录的调用顺序观察后继。 | 正常 `false` 成为有效 `output`。超时与操作错误的原因可区分。尝试耗尽后，`continue` 调度后继，`stop` 停止派发新任务并记录已经开始的调用。 |
| V07 输出与复算 | R07 | 固定一个成功执行的数值读取与一条“值小于等于 2”的判据。分别给出值 2、3 和缺失输出。最后一种让读取失败后按 `continue` 收束。保存每次的用例与记录，关闭目标后重新求值。 | 三次 `verdict` 分别为 `true`、`false` 和 `null`，缺失项可定位。另将末项设为抛错并 `stop`，分别检查只依赖末项、已有违反阈值且另有缺失项、判据只依赖此前已满足的观测。三者均保留 execution 错误，整体依次为 `null`、`false`、`true`。复算值与对应的原判定相同，外部调用计数无新增。 |
| V08 跨用例作用域 | R08 | 第一例创建活动句柄并显式恢复其改变的资源设置。第二例对同一就绪的目标执行。另布置一个借用容器和一个由 Harness 启动的服务，触发环境释放。 | 两例共享所选目标，第二例无法取得第一例的活动句柄。外部读数确认本例已恢复原设置。释放后自有服务已退出，借用的容器仍可使用。 |
| V09 Linux 部署端到端确认 | R02、R03、R08 | Windows 经 SSH 发起作业，确认 Harness 进程在目标 Linux 宿主机且在目标容器与受限 cgroup 之外，用真实 `engine_template` 初始化引擎，执行含实际注册操作的用例，按 `engine_policy` 切换实例。保留宿主机或容器以及引擎侧的独立观测。 | 比对准备前后的实例和作用范围、就绪后的实际调用、各操作承诺的效果、最终释放的资源。Harness 的 `record` 可逐项对应独立观测，复算结果与该用例的手工预期一致。 |

下表给出边界输入和预期结果，调用次数和资源状态取自独立夹具。

| 项目 | 区分实现行为的输入 | 可观察的预期 |
|---|---|---|
| V01 | 未被引用的 Task 声明未知操作；合法参数名 `ref`；嵌套参数值含 `ref` 和第二个键；未加引号的 `on` 与 `true`。 | 依次为构建错误、按操作输入定义接收、结构错误、字符串与布尔值。 |
| V03 | 用 `harness.net.http_request` 读取同一测试端点，分别返回 HTTP 503 的 JSON 正文、纯文本、含 `NaN` 或 `1e9999` 的正文以及空正文。再令状态端点返回 HTTP 200、`total_engines: 4` 和三个 rank 条目。 | 网络操作保留每次状态码，非有限数字使整个正文按文本返回，空正文为 `null`。条目数不符时，[HTTP 示例](modules/operations.md)的 `complete_list` 为假；`ft.status` 报操作错误。受管目标核验 TCP 监听方归属失败时，服务收到的 HTTP 请求数为零。 |
| V02 | 在借用容器中停止 P1，替代 P2 启动但就绪超时。随后依次提交 `require_ready` 与 `restart`。 | P2 不对用例发布，替换保持待完成。下一例先完成释放并在同模板下启动 P3，探测通过方可执行。随后的 `restart` 再取得新的受管实例。借用容器仍存在。 |
| V04、V05 | 两支复用同一 Task，跳过排序靠前的分支。在嵌套分支中另制造无法取值的流程条件。 | `record.runs[task_id][0]` 是第二支的实际调度。控制节点错误带精确的 `record.error.flow_path`，没有虚构的 `execution_id`。 |
| V05、V07 | 使用[三轮采样用例](fixtures/rounds.case.yaml)。夹具让 `fixture.gate` 三次依次返回 `false, true, true`；`fixture.sample_gb` 两次依次返回 6 和 8。独立记录每次函数调用。 | [预期记录](fixtures/rounds.result.json)中 `record.rounds.sample` 必须为 `[null, 6, 8]`。第 1 轮无采样调度；第 2、3 轮各有一条采样调用，与夹具的调用记录逐条对应。五项判据均为真。将预期记录的采样列改为 `[6, 8]` 后，重新求值必须得到 `verdict: false`；仅做 JSON Schema 结构校验无法发现前移。 |
| V06 | 任务因缺失实参失败。另使已超时的后端迟到返回并尝试登记句柄。 | 第一个任务为 `reference_missing` 且尝试数为零。后一项仍是 `timeout`，迟到结果不能覆盖归档或改变本例句柄表。 |
| V07 | 执行 [stop.case.yaml](fixtures/stop.case.yaml)。测试专用函数 `fixture.read` 接受空参数并返回整数 2，`fixture.raise` 接受空参数并抛出调用错误。 | 结构化预期见 [stop.result.json](fixtures/stop.result.json)。`prior_ok = true`，`last_ok = null`，整体为 `null`，根错误指回第二次调度。样例标识是占位符，实际验收校对身份关联和诊断路径。若判据改为匹配末项 `error.code == "operation_error"`，该项为真。 |
| V08 | 在服务退出过程中让组内活成员先失去可读取的归属标识，再退出。另让一个归属无法验证的组持续存活。 | 只有具备本会话归属标识的组才收到信号。前一组最终无活成员，释放成功；后一组仍存活，释放报错并保留所有权记录。 |
| V08 | 一次用例中某个 Task 失败且关闭活动负载也失败。下一例要求重启。另让施加限制的用例在显式恢复步骤前 `stop`。 | 原任务错误与 `handle_errors` 同时保留。从夹具外检查负载是否仍在运行；不能确认停止时新例不得重启、任务调用次数为零。另一条路径的恢复任务调用次数为零，记录中可见中止；独立读取真实资源设置，再由提交方安排恢复。普通就绪探测通过不能充当恢复证据。 |

使用 `for_each` 遍历运行时返回的数组时，按输入顺序核对每次 `TaskRun.arguments` 的成员 ID、`flow_path` 和对应的 `rounds` 槽位。再令内层集合为空，验证内层输出列为 `[]`、返回外层后仍能读取外层 `item`。数组缺失时应取得 `iteration_unresolved` 且该循环体没有任何调度记录。归档含 `jq` 判据的用例应在 `replay` 中得到相同的三值结果。[流程协议](case-protocol.md)

### 连续用例与同一部署

准备一个受管测试服务，让它在启动时向独立夹具报告 `argv` 和所选环境变量。按 `require_ready, require_ready, isolated, require_ready` 的顺序提交四例，让第三例的观测明确违反判据。在第一例完成后改写磁盘上的模板。四例均应留下独立的 `run_id`。检查前两例的 PGID 相同，后两例分别使用新的 PGID，且三次实际启动的参数均等于第一次读入的值。每个新组启动前，前一个组须已释放。核对四份 `record.deployment` 均等于 `session.json.deployment`。用新的作业和新目录才能测量改过的模板。[预期生命周期](runtime-suite.svg)

再把同一份行为用例提交给两个独立的作业。在一个部署上让已知操作返回符合预期的值，在另一个部署上让该操作缺少实现。后一个作业应保留任务错误、依赖该任务的缺值判据与随后的用例结果。将最后一例改为引用拼写错误的未知操作时，整批静态构建应失败，启动次数为零。分别检查 `session.json.error`、每个结果的 `record.error` 与 `verdict`。

### V09 的 SGLang 缩容用例

验收时，把同一份 `fault-kill-pause-scale-down` 交给不同目标。夹具分别提供四个、八个逻辑路由，使用不连续编号，并让部分逻辑路由拥有多个 worker。输入由实际观察到的 `rank.schedulers.rows` 决定。部署方在作业入口选择设备和引擎启动参数。[单次缩容用例](../../inference-reliability-benchmark/src/reliability_benchmark/cases/fault-kill-pause-scale-down.yaml)

| 检查位置 | 应核对的事实 |
|---|---|
| 注入前 | `count_before` 与独立进程清单一致。`layout` 按 `dp_rank` 分组。`initial` 确认全部路由健康。`baseline` 对每个路由发送同一输入，`baseline_routed` 检查实际路由列表、成功响应及十个 token。删除一个路由的基线后，不应进入故障注入。 |
| 注入 | `kill1.output.rows` 含被选逻辑路由的全部 worker。`signalled_pids` 是实际投递成功的非空子集。对多 worker 路由，从独立进程记录核对选中及退出的 PID，确认其他路由及其他服务组仍存活。所有 worker 均在投递前退出时，操作须报错。 |
| 暂停 | `fault1` 报告被选路由为 `dead`、其余各路由为 `unhealthy`。`count_fault1` 中的幸存成员与预期一致。`paused` 应收到 503 和 `error_kind=paused`。 |
| 缩容 | `submit` 的受理状态为 202、回显 ID 等于本次提交 ID。`final` 需观测到属于该 ID 的完整终态和空 `ft_error`。若状态端点先返回上次请求的终态，继续等待。`count_final` 核对实际进程成员。 |
| 复原后推理 | `rejected` 向移除路由发请求，`removed_routes` 核对 503、`inactive_rank` 和路由 ID。`survivor` 向全部幸存路由发请求，`survivor_tokens` 将每路完整输出与故障前同一路由的基线逐项比较。 |
| 结束 | 从宿主机或容器进程表确认独占进程组已退出、借用容器仍在运行。用保存的 `record.criteria`、`runs` 和 `rounds` 离线复算。 |

在八路夹具中只更改最后一个幸存路由的单个 token，保留 HTTP 200、实际路由和长度，预期 `survivor_tokens=false`。把已移除路由的拒绝原因改为常规的服务不可用，则 `removed_routes=false`。观测不足时核对 `criterion_results` 中的未决值及其原因，避免只检查用例是否调用过相关操作。

## 3 执行记录与验收结论

每次验证需能找回所测 Harness 及后端版本、用例与模板、实际绑定、预期和实际结果、相关 `record`、独立观测及差异。内核验证可以使用 mock。宣告某个部署通过 V09 时，还应注明引擎与镜像或可执行文件的版本、使用的进程或容器范围，以及本次真正执行的 SDK 操作。对于控制作用只承诺“请求已提交”的接口，核对该承诺即可。检验引擎实际发生了某种状态变化，还需独立读取对应状态。

| 可出示的证据 | 可据此核对的范围 |
|---|---|
| [case.schema.json](case.schema.json) 及可解析的用例数据 | 规格和文件结构能够核对。 |
| 实现构建及 V01 至 V08 的执行记录、夹具轨迹 | 该构建在给定测试配置下满足记录所覆盖的 Harness 行为。 |
| 指定真实部署的 V09 执行记录与独立观测 | 该构建和后端在所声明部署上完成相应的端到端确认。 |

按 `run_id` 从 `session.json.runs[]` 定位逐例结果文件。对照 `record.runs.count_before[0].output.rows`、`record.runs.kill1[0].output.rows`、`record.runs.kill1[0].output.signalled_pids` 与 `record.runs.count_fault1[0].output.rows`，按 `pid`、`pgid`、`dp_rank` 核对选择、投递及消失的成员。以 `reliability-harness replay RESULT.json` 对归档执行离线复算。构建、运行命令、目标环境与实测证据见[验收记录](../validation/README.md)。



测试文档裁剪参考 [ISO/IEC/IEEE 29119-3:2021 公开摘要](https://www.iso.org/standard/79429.html)。规格验证与预期使用环境下的确认采用不同证据，需求与结果的对应方法参考 [NASA Systems Engineering Handbook，第 5 章](https://www.nasa.gov/reference/5-0-product-realization/)。
