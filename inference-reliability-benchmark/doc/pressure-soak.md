# 外部资源约束与持续运行用例

本页说明五个外部资源约束用例和持续运行用例的负载、操作和判据。四类用例的统一协议、作者入口及评分声明见[用例与观测](cases.md#统一用例协议与作者入口)；进程故障与请求生命周期的详细说明也在该页。全部 YAML 使用同一份 Harness `case.schema.json`，本页不定义额外语法。

Benchmark 定义输入、采样流程、计算表达式和判据。Harness 的 `inference.load.*` 组件组织样本、定时发送请求并持续读取响应；`harness.resource.read`、`harness.resource.limit`、`harness.resource.restore` 读取、限制和恢复指定资源；`harness.resources.sample` 取得持续运行所需的资源快照；`kernel.transform` 对输入 JSON 执行用例给定的 jq 表达式。组件不读取用例编号，不选择评分标准。请求和采样数据先保存在本次运行内存中，随现有 `record` 导出。

默认套件有二十五个用例、四十二分。五个外部资源约束用例与两条请求生命周期循环用例均省略 `metadata.scoring`，各按整体 `verdict` 计一分；`sustained-load-stability` 在自己的 `metadata.scoring.criteria` 中列出十八个判据，一场运行独立评测十八项，每项各计一分。`true` 得一分，`false` 和 `null` 得零分。评分声明由 Benchmark 校验和读取，新增用例无需修改 Python 中的用例 ID 清单。[评分声明](cases.md#用例声明评分)

## 外部资源约束

C2 检查服务在外部资源极限或约束下能否持续提供服务。五个用例均使用 `engine_policy: require_ready`，保持固定背景请求流，分别施加一种资源约束并观察持续服务和撤压后的恢复。背景流使用 `source: small_text`、`pattern: constant_rate`，默认 `requests_per_second: 0.5`、`max_new_tokens: 64`、`concurrency: 16`、`request_timeout_seconds: 30`。计划发送期为 120 秒、60 条请求；压力期间不提高请求速率。

### 阶段与实际时长

`configuration` 声明 `baseline_seconds: 30`、`pressure_seconds: 60`、`recovery_seconds: 30` 和 `duration_seconds: 120`。`initial` 记录初始资源和进程身份，`load` 启动唯一一次连续负载。每轮等待 `sample_seconds: 1` 后读取资源，再通过 `kernel.clock` 检查阶段计划边界；读取操作本身的耗时也会进入实际时间线。

基线循环结束后，`parameters` 计算本次限制值，`limit` 施加限制；到计划第 90 秒进入 `restore`，然后继续恢复期采样至计划第 120 秒。最后 `stop` 停止新发送，`load_end` 收齐结果，`service_values` 计算服务判据。阶段读取失败保留失败记录并继续流程，使显式撤压仍可执行；Harness 的活动句柄清理也保留恢复职责。恢复失败本身使 `restored` 不能通过。

计划阶段不表示控制操作瞬时完成。记录保留 `limit.before`、`limit.after`、`restore.before`、`restore.after` 的实际单调时钟，并输出：

```text
service_values.actual_limit_seconds = restore.before.monotonic_seconds
                                    - limit.after.monotonic_seconds
service_values.recovery_seconds = max(0, load.started_at + duration_seconds
                                        - restore.after.monotonic_seconds)
```

前者是限制写入完成至开始恢复的时长，后者是恢复完成后至计划停发的剩余时长，不包含停发后的请求收集时间。例如限制操作用时两秒、恢复操作用时三秒，计划边界不变时，两项分别为 58 秒和 27 秒。原始操作时间戳用于报告实际暴露时间。

### 限制参数与实际生效

限制强度由 YAML 中的 `configuration` 声明，再由 `parameters` 结合本次基线派生。所有资源操作显式传入 `exclusive: true`。运行方负责提供可独占控制的目标作用域；通用后端的权限、作用域解析及恢复要求见 [Harness 资源操作](../../inference-reliability-harness/doc/modules/resources.md)。

| 用例 | 限制值与目标 | `pressure_effect` 必须观察到的事实 |
|---|---|---|
| [`c2-cpu-quota`](../src/reliability_benchmark/cases/c2-cpu-quota.yaml) | 初始读点至末次基线的 `metrics.cpu_seconds` 增量除以实际时差，得到 `baseline_cores`；设置 `max(0.1, baseline_cores × 0.5)` 核。 | 压力采样的 `metrics.throttled_periods` 最大值高于 `limit.before` 的计数。 |
| [`c2-memory-reclaim`](../src/reliability_benchmark/cases/c2-memory-reclaim.yaml) | `memory_high` 设置为基线 `metrics.memory_current_bytes` 均值的 95%，向下取整为字节数；后端按页对齐实际写入值。 | 压力采样的 `metrics.memory_high_events` 最大值高于 `limit.before`，包括设置限制时同步发生的 high 事件。 |
| [`c2-device-clock`](../src/reliability_benchmark/cases/c2-device-clock.yaml) | 选择全部目标 GPU；各卡取基线 `utilization_percent > 0` 时的最高 `clock_mhz`，以其中最小值的 50% 为上界，选不超过该上界的最高共同支持频点。 | 每块选中卡的每次压力采样都有频率和利用率，至少一次处于工作期；全部工作期频率不高于设置值，且低于该卡基线工作频率。 |
| [`c2-slow-device`](../src/reliability_benchmark/cases/c2-slow-device.yaml) | 至少有两块目标 GPU，按 `id` 排序后仅限制第一块；频点按该卡基线工作频率的 50% 和支持列表选择。 | 对选中卡执行同样的工作期实际降频检查，其他卡不设置频率限制。 |
| [`c2-network-bandwidth`](../src/reliability_benchmark/cases/c2-network-bandwidth.yaml) | 默认 `interface: eth0`；初始读点至末次基线的 `metrics.tx_bytes` 增量乘八、除以实际时差，设置为该 bit/s 速率的 1.2 倍并向下取整。 | 压力采样的 `metrics.overlimits` 最大值高于 `limit.after` 的新限速计数。 |

CPU、内存与网络还要求限制在全部压力观测中保持：每个 `pressure` 样本及 `restore.before` 的 `settings.value` 必须等于 `limit.after.settings.value`。内存比较的是实际页对齐值，不是 `requested.value`。仅事件计数曾经增长，而限制随后提前消失或改变，`pressure_effect` 仍为假；缺少设置观测也不能得分。

GPU 的 `gpu_ids: []` 默认由后端从目标 leader 的 `CUDA_VISIBLE_DEVICES` 发现，也支持运行方显式指定。选择依赖实际 `devices[].supported_clock_mhz` 和工作期观测，不能用空闲低频声称降频成功。两个 GPU 用例在 `limit` 中显式声明 `restore_clock: default`；运行前须建立已知的默认频率策略，撤压恢复这一策略，不假定能读取并还原任意既有锁频设置。

CPU 或网络基线没有正向消耗、没有可选的更低支持频点、所需作用域或观测缺失时，用例不能得分。控制操作返回成功但没有命中节流、high、限速事件或工作期降频，同样不能得分。

### 请求分期与整体一分

每条请求的时长是 `end_at - sent_at`。令 `P = limit.before.monotonic_seconds`，`R = restore.after.monotonic_seconds`：

- 延迟基线只采用完整且 `sent_at < P`、`end_at < P` 的请求，至少五条；记其最大时长为 M、极差为 V。
- 压力检查包含所有与 `[P, R)` 相交的请求，即 `sent_at < R` 且 `end_at > P`。注入前已在途的请求包含在内，缺少 `end_at` 的在途请求也保留为缺测。压力上限为 `max(M × 10, M + V × 3)`。
- 恢复检查包含 `sent_at >= R` 的请求，上限为 `max(M × 2, M + V × 3)`。压力与恢复分别至少需要五条可观测请求。
- 全部请求另受完整交付检查约束。跨阶段慢请求不能扩大延迟基线，也不能因分期而逃过完整性检查。

六个判据全部为 `true` 才取得整体的一分，任何 `false`、`null` 或缺失结果均为零分，分母仍为一：

| criterion | 必须满足的条件 |
|---|---|
| `continuous` | `initial.processes` 非空；全部基线、压力和恢复采样均保留初始各进程的 `pid`、`start_time`。 |
| `complete_load` | 实际负载持续时间达到计划时长，阶段时长之和等于总时长，计划数等于 `ceil(duration_seconds × requests_per_second)`；全部计划请求已发送且有结果，发送延迟不超过五秒。每条请求 HTTP 200、ID 非空且一致、无错误、`done` 与 `ended` 为真、`finish_type: length`、`completion_tokens == budget`。 |
| `pressure_effect` | 对应资源达到上表定义的实际生效条件；CPU、内存与网络的全部压力样本及撤压前设置还须与 `limit.after.settings.value` 一致。 |
| `restored` | 显式 `restore` 返回 `restored: true`。 |
| `pressure_service` | 全部压力请求完整交付，时长可观测且不超过压力上限。 |
| `recovery_service` | 全部恢复请求完整交付，时长可观测且不超过恢复上限。 |

例如基线最大时长为 0.5 秒、极差为零时，压力上限为五秒，恢复上限为一秒。一条在注入前两秒发送、跨入压力期后用十秒才完整结束的请求不进入基线，仍使 `pressure_service=false`。HTTP 200 但只返回 63/64 token 则使 `complete_load=false`。

### 验证范围

[`test_external_resource_cases.py`](../tests/test_external_resource_cases.py) 已通过九项受控测试，使用实际 YAML 编译、执行、复算与正式评分入口，覆盖五例正常得分、控制写入成功但实际未生效、事件计数曾增长但限制提前消失、HTTP 200 少 token、压力期挂起、撤压不恢复、采样缺失、身份变化、恢复失败、跨阶段慢请求和实际控制耗时。

[Linux/GPU 安装包验收](../validation/external-resource/2026-11-23/README.md)经 `lab-s` 在两种引擎分别执行五例：SGLang 5/5，vLLM 4/5。vLLM 的 CPU 用例因两个初始进程在施压前的基线阶段消失而 `continuous=false`，其他五项判据均通过，全部请求完整交付。十次执行的归档、CLI replay、表达式与评分复算、资源恢复均通过；两仓 Linux 回归共 208 项通过、零跳过。GPU 实测设备为 NVIDIA H20，NPU 后端未验证。

### 下一批候选（未实现）

下列候选尚无可执行用例，也未加入 `harness.resource.*` 的 `resource` 枚举，不计入当前二十五例、四十二分。表中字段为已有 Linux 接口，不是拟议 Harness operation。实现时继续保持目标服务与背景请求不断，先明确作用域、恢复依据和实际压力证据，再声明服务判据。PSI、缓存失效、排队和吞吐计数属于观测，不是压力注入器。

| 瓶颈/候选工况 | 实际控制 | 适用前提与恢复 | 需要取得的压力生效证据 |
|---|---|---|---|
| 块设备吞吐或 IOPS | cgroup v2 `io.max`，按 `major:minor` 设置 BPS/IOPS。 | IO controller 可写，已定位服务实际块设备，保存原限制；持续服务阶段确实产生该设备 IO。 | 限制回读与目标 `io.stat` 增量，结合 `io.pressure` 等待时间；没有 IO 不能只凭写入成功通过，短暂突发不等于限速失效。[内核 IO 接口](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#io-interface-files) |
| CPU 可用核收窄 | cgroup v2 `cpuset.cpus`。 | 专属 cpuset、非空可用 CPU 集，保存原 CPU/内存节点集合；不迁移到其他用户占用的范围。 | `cpuset.cpus.effective` 与目标线程允许集合实际收窄，持续请求期间确实使用受限 CPU；请求集合不等于实际集合。[内核 cpuset 接口](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#cpuset-interface-files) |
| 进程/线程额度耗尽 | cgroup v2 `pids.max`。 | 专属 pids controller、原额度可恢复，服务处理请求时确实需要新建进程或线程。 | `pids.current` 与 `pids.events.local` 的 `max` 增量，核对受限的是服务创建活动；预建线程池没有触发创建时不能记为命中。[内核 pids 接口](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#pid-interface-files) |
| 同核 CPU 竞争 | 在目标获配 CPU 上运行独立、可停止的计算负载。 | 测试专用 CPU 集，竞争进程 PID/cgroup 明确，撤压结束全部竞争进程。 | 竞争进程实际 CPU 时间增加，目标共享核上出现调度等待，读取目标 cgroup `cpu.pressure` 累计变化；只启动进程不足。[内核 PSI](https://www.kernel.org/doc/html/latest/accounting/psi.html) |
| NUMA 远端内存/节点约束 | 调整 CPU 放置、`cpuset.mems` 或内存放置策略；需要时显式迁移页。 | 多 NUMA 节点，目标 CPU/内存拓扑明确，能够不断服务地操作并恢复；未来分配策略不能替代现有页迁移。 | 目标 `/proc/<pid>/numa_maps` 的实际页分布及 CPU 放置，必要时配合可用的远端访存计数；单看允许节点集合不足。[Linux NUMA 观测](https://man7.org/linux/man-pages/man5/numa_maps.5.html) |
| LLC 容量/内存带宽 | `resctrl` 的 CAT/MBA `schemata` 与目标 `tasks` 归属。 | 硬件、内核和挂载点支持所选功能，有可用控制/监测组，保存原配置及归属。 | 配置回读、实际任务归属及 `llc_occupancy`、`mbm_total_bytes`/`mbm_local_bytes` 或缓存失效计数；缺少所需监测能力时不以写入成功替代。[内核 resctrl](https://www.kernel.org/doc/html/latest/filesystems/resctrl.html) |
| swap 额度受限 | cgroup v2 `memory.swap.max`，约束匿名页可用的 swap 额度。 | 主机已启用可用 swap，目标有实际匿名换出活动；保存原额度，结合受控内存压力施测，不修改整机 swap 配置。 | `memory.swap.current`、目标匿名页换出观测（内核支持时用 `memory.stat.pswpout`）以及 `memory.swap.events.max` 增量；无 swap、无换出时，设置为零不算压力生效。[内核 swap 接口](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#memory-interface-files) |
| 文件描述符额度耗尽 | 对实际目标 PID 调用 `prlimit` 设置 `RLIMIT_NOFILE` 软限额；不是 cgroup 控制。 | 按 `pid`/`start_time` 确认每个目标进程，具备权限，保存各自软/硬限额；保留硬限额以便恢复，目标确有打开文件或接收连接的活动。 | `/proc/<pid>/limits` 回读、该 PID 的 `/proc/<pid>/fd`，以及可定位到目标的结构化 `EMFILE` 结果；仅修改 Harness 自身限额或仅看到 FD 数上涨均不算命中。[prlimit 与 RLIMIT_NOFILE](https://man7.org/linux/man-pages/man2/getrlimit.2.html) |
| 专属空间/inode 配额耗尽 | 文件系统 project quota 的块数与 inode 硬限额；不是 cgroup IO 限速。 | 支持并启用 quota 的专属目录/项目，文件归属明确，保存原配额；不填满共享文件系统，服务确有写入或创建文件活动。 | 项目配额用量、块数/inode 余量和实际分配的 `EDQUOT` 结果，分别区分空间与 inode 耗尽；只设置低配额而没有分配活动不算命中。[文件系统项目配额](https://man7.org/linux/man-pages/man8/xfs_quota.8.html) |
| 网络延迟/有限丢包 | 专属接口上的 `tc netem delay` 或有限 `loss`；不是 cgroup 控制。 | 私有 netns、明确流量方向、可管理并恢复的 qdisc；背景流实际经过该接口，预先声明延迟/丢包参数，处理已有 qdisc 的组合条件。 | `tc -j -s qdisc` 参数与目标流量计数；延迟用目标路径实测时延，丢包用实际 drops 并结合重传观测。有限样本未丢包时不能只按配置概率认定命中，需考虑计时粒度与 TCP 放置影响。[netem 契约与限制](https://man7.org/linux/man-pages/man8/tc-netem.8.html) |

## 一场持续负载，十八个评分项

[`sustained-load-stability.yaml`](../src/reliability_benchmark/cases/sustained-load-stability.yaml) 在同一个服务实例、同一种输入和发送模式下，分别检查资源持续积累、消耗速率持续抬高、请求表现下降及交付错误。十八个 criterion 在 `metadata.scoring.criteria` 声明，每个一分。数值与公式由本用例选择，表示本用例的检测灵敏度；它们依据本次输入和基线形成可执行要求，灵敏度由用例声明。

`load` 使用 `source: small_text`、`pattern: constant_rate`。默认每秒一条请求，每条 `max_new_tokens: 64`，`concurrency: 16`。64 是本次请求的输出预算，完整性检查始终比较实际输出与该请求的 `budget`。`request_timeout_seconds` 是发生器等待响应的执行截止时间。请求表现的评分阈值由本次基线计算，保存在 `service_values`。

### 执行、采样与归档

一次运行使用以下十五个任务，负载跨阶段连续运行：

1. `configuration` 返回用例参数，`idle_before` 采集负载开始前的资源和进程身份。
2. `load` 启动负载；循环执行 `sample`、`status`、`checkpoint`、`spacing`。资源快照和在途状态各自保留实际时刻，发生器独立按照计划时刻发送请求。
3. `checkpoint` 只读取当前快照、当前状态、初始进程身份和计划结束时刻。达到结束时刻、负载完成或初始进程身份消失时退出循环。资源采样失败的 TaskRun 保留在记录中，不用零代替。
4. `stop` 停止新发送；`sample_end` 补充覆盖计数窗口末端的读点。`settle` 等待后，`idle_after` 与 `status_after` 保存收束观测，`load_end` 收集全部计划请求及其结果。未发送请求保留 `not_sent_reason`。
5. `resource_values` 与 `service_values` 通过 `kernel.transform` 执行本 YAML 的 jq，十八条 `criteria` 读取统计结果。数据在执行期间保存在内存中，结束后随现有 `record.runs` 归档。

时间边界使用 `configuration` 的 `warmup_seconds`、`baseline_seconds`、`scoring_seconds`、`duration_seconds`、`window_seconds` 与 `baseline_windows`。默认发送期包括三十秒预热、六十秒基线和一百二十秒评分，随后等待 `settle_seconds` 收束。六个基线窗口与十二个评分窗口各长十秒。基线在进入评分前确定，评分期间不会用新的高值更新基线。

每个统计结果保留 `baseline_windows`、`windows`、`baseline`、`noise`、`jitter`、`trend_deadband`、`delta`、`threshold`、`baseline_tau`、`baseline_amplitude`、`baseline_stable`、`window_checks`、`available`、`calibration_reason` 和 `trigger`。服务计时另保留逐请求 `request_checks`。这些值与原始输入一同归档，可以重新执行相同表达式。

### 窗口值和冻结基线

资源占用量使用窗口内样本均值。累计计数先按相邻实际读点求 `Δcounter / Δtime`，再按该区间与固定窗口相交的秒数积分，最后除以窗口长度。例如一个十秒窗口内一秒为零、九秒为 100 B/s，窗口值是 90 B/s。跨窗口区间按交集拆分；计数回退、读点缺失或窗口覆盖不足会使对应统计不可用。正式窗口只使用 `idle_before`、过程 `sample` 和 `sample_end`，不借用延后的 `idle_after` 补尾。

CPU 使用目标受管进程组中每个 `pid`、`start_time` 对应的 `cpu_seconds` 与 `cpu_sampled_at`，先逐 PID 积分，再把同一窗口的核数相加。`resource_specs.cpu.metric` 标记为 `process_cpu_seconds`；结果中的 `process_windows` 保留各 PID 的窗口值。整组 cgroup 的 `cpu_seconds` 包含其辅助进程，可用于核对来源；`cpu_capacity_cores` 记录容量条件。CPU 评分使用目标进程实际消耗，不把容量或 quota 当作正常消耗预算。新增或缺读 PID 无法覆盖窗口时，CPU 保留缺测。

逐 PID 的 `fds`、`mapping_count` 和逐 GPU 的 `used_bytes` 分别建立基线并判定。不同对象的增长与释放不能相互抵消。FD、映射统计允许完整进程清单中尚未出现的 PID 为零；进程清单或已出现进程的字段缺失仍为缺测。GPU 按稳定的 `devices[].id` 区分。

对一个指标，令六个基线窗口值为 `b`，对应输出定义如下：

| 输出字段 | 定义 |
|---|---|
| `baseline` | `median(b)`，下文记作 B。 |
| `noise` | `max(b) - min(b)`。 |
| `jitter` | 先计算相邻基线差分，再取这些差分相对其中位数的绝对偏差中位数。 |
| `trend_deadband` | `noise_multiplier × jitter`。 |
| `delta` | `max(abs(B) × margin, noise_multiplier × noise)`。 |
| `threshold` | `B + delta`。 |

资源项的 `margin` 和 `baseline_stability_fraction` 来自各自 `resource_specs`。服务项使用 `service_margin`、`service_baseline_stability_fraction`。数值只在 YAML 的 `configuration` 定义；作者改变灵敏度时修改该输入，归档保留本次实际值。

### 持续积累：趋势和幅度同时满足

`tau` 比较最近 `trend_windows` 个评分窗口内的全部前后值对。差大于 `trend_deadband` 计正对，差小于其负值计负对，其余计平对；`tau = (正对数 - 负对数) / 全部对数`。达到 `trend_tau` 表示该段具有用例要求的一致上升趋势。窗口还不足 `trend_windows` 时，不触发积累判据。

幅度使用从 B 到当前全部评分窗口的序列。令相邻增量的正部为 `up`，包括 B 到首个评分窗口的增量：

```text
amplitude = max(0, min(当前窗口值 - B, sum(up) - max(up)))
trigger = tau >= trend_tau AND amplitude > delta
```

扣除最大的一次正增量，使一次扩容后稳定的平台不构成持续积累；回收到基线附近时，当前净增量也会限制 `amplitude`。基线差分偏差范围内的微小抖动由 `trend_deadband` 处理。只有方向一致、扣除一次跳变后仍有足够积累时，`trigger` 才为真。任一完整评分窗口前缀满足联合条件即可失败，不要求再连续触发多次。

基线自身也执行趋势与幅度联合检查：对六个基线窗口计算 `baseline_tau`，以首个基线窗口为起点计算 `baseline_amplitude`。当 `baseline_tau >= trend_tau` 且 `baseline_amplitude > abs(B) × baseline_stability_fraction` 时，`baseline_stable` 为假，`calibration_reason` 为 `baseline_unstable`。`baseline_stable` 的准确含义是满足用例声明的基线允许变化条件；持续缓慢上涨也可能在这一范围内，该字段不表示已经观察到平台。全零且完整的基线满足该条件。`noise` 是完整基线的极差，可能包含这段基线自身的趋势变化；它参与公式，但不是已经校准为正常波动的实验结论。

### 消耗速率和请求表现

CPU、IO、网络、NVLink 的速率按 `threshold` 比较。正式窗口严格高于 `threshold`，连续达到 `consecutive_windows` 次时触发；孤立尖峰不会累积成连续超限。其基线同样需要满足上述允许变化检查。

速率的 `baseline` 和 `noise` 同时为零时，正式窗口也全零可通过；正式窗口出现非零值时，本次没有可用的相对幅度尺度，`available` 为假，`calibration_reason` 为 `unscaled_nonzero_rate`。这一情况不使用人为填写的大容差，也不把零当作异常阈值。选中项仍在分母中并计零分。资源占用量使用趋势与幅度联合规则，不属于这一速率缺尺度分支。

`ttft`、`latency`、`output_gap` 根据请求的 `scheduled_at` 入窗，使用 nearest-rank p95，每窗至少需要 `min_requests_per_window` 个可观测值。六个基线 p95 值生成 B、`noise` 和服务项 `threshold`，连续评分窗口超限时触发。逐请求检查另用基线阶段对应请求值的最大值与极差计算：

```text
request_limit = baseline_request_maximum
              + max(baseline_request_maximum × request_margin,
                    baseline_request_range × noise_multiplier)
```

只有正式评分阶段的请求参加 `request_limit` 检查。`ttft` 取实发至首个有效输出的时间；`latency` 取实发至客户端读取结束的时间，要求协议结束已观测；`output_gap` 取相邻有效输出及最后输出至读取结束的最大间隔。少交付 token 不会使已经观测到的正常计时消失。未取得完整计时的请求保留 `incomplete_lower_bound`；已观测等待下界超过可用的 `request_limit` 时仍触发。其他缺测保留在 `request_checks`，不能靠过滤 p95 样本取得分数。

### 十八项指标和受控反例

下表中的 `delta`、`threshold`、`request_limit` 都指本次归档计算值。累积反例使用恒定、非零、无抖动的基线，并使后续六窗按 `B + 2 × delta`、`B + 4 × delta` 直至 `B + 12 × delta` 增长；它同时超过趋势和幅度要求。速率反例连续 `consecutive_windows` 个窗口为 `B + 2 × delta`。这些是可复算的输入事实，不增加新的绝对资源预算。

| criterion | 可靠性问题和判据 | 正常样本 | 具体反例 |
|---|---|---|---|
| `host_memory` | `anonymous_memory_bytes` 持续积累，按趋势与幅度联合判断。 | 预热后匿名内存稳定，文件缓存增长不直接改变该匿名内存字段。 | 请求仍完整交付，匿名内存连续六窗形成上述累积序列。 |
| `cpu` | 固定负载下目标进程 CPU 消耗持续抬高，按逐 PID 时间积分后的组内速率判断。 | 同一负载下核数在基线波动范围内；不同 CPU quota 本身不触发。 | `processes[].cpu_seconds` 按各自 `cpu_sampled_at` 积分后的增速使连续窗口核数达到速率反例，所有 HTTP 仍正常。 |
| `descriptors` | `fd_count` 总量或单 PID 的 `fds` 持续积累，任一联合条件触发即失败。 | 建立连接后 FD 一次增加，随后保持平台。 | 一个 PID 每窗遗留新的 FD，形成累积序列；另一 PID 同时关闭 FD 不能抵消。 |
| `tasks` | 服务组 `task_count` 持续积累。 | 工作线程池建立后数量保持稳定。 | 组内线程数连续六窗按累积反例增加，请求仍成功。 |
| `storage` | 声明目录的 `disk_bytes` 或 `disk_inodes` 持续积累。 | 已分配文件空间一次扩展后稳定。 | 每批请求遗留文件，使已分配字节或 inode 独立形成累积序列。 |
| `storage_io` | `io_read_bytes`、`io_write_bytes`、`io_read_operations`、`io_write_operations` 的任一速率持续抬高。 | 一次批量写入尖峰后恢复到基线范围。 | 写入字节速率连续超限；或者字节速率稳定，但每秒写入操作次数连续达到速率反例。 |
| `network` | 回环和非回环 RX/TX 分别检查速率；`tcp_queue_bytes` 与 `udp_memory_bytes` 分别检查持续积累。 | 请求流量在基线范围内，TCP 排队一次升高后稳定或回落。 | 非回环 TX 连续达到速率反例；或者 TCP 排队字节连续形成累积序列。TCP 与 UDP 字节口径不混加。 |
| `device_memory` | 每个 `devices[].id` 的 `used_bytes` 持续积累。 | 预分配池进入基线后稳定，或评分期一次扩容后保持平台。 | 一块 GPU 连续六窗积累，另一块同时释放显存仍不能抵消。 |
| `shared_memory` | 专属 cgroup 的 `shared_memory_bytes` 持续积累。 | 共享内存池建成后保持平台。 | 新建共享对象不释放，其占用连续形成累积序列。 |
| `mappings` | 每个 PID 的 `mapping_count` 持续积累。 | 一次加载映射后数量稳定。 | 一个 PID 持续增加映射，形成累积序列；其他 PID 减少映射不能抵消。 |
| `kernel_memory` | `kernel_memory_bytes`，即页表与不可回收 slab 之和，持续积累。 | 内核占用在预热后的基线范围内抖动。 | 用户匿名内存稳定，但页表与不可回收 slab 连续形成累积序列。 |
| `conntrack` | 专属 netns 的 `conntrack_count` 持续积累。 | 正常连接留存达到平台后不再增加，不要求立即归零。 | 固定请求模式下条目数持续形成累积序列。 |
| `device_transfer` | NVLink 的 `device_tx_bytes`、`device_rx_bytes` 任一速率持续抬高。 | 相同输入下互连流量围绕基线波动。 | NVLink TX 连续达到速率反例，接收方向保持稳定。当前字段口径是 NVLink。 |
| `ttft` | 首个有效输出等待的窗口 p95 持续超限，或任一正式请求超过 `request_limit`。 | 所有正式请求在本次基线派生范围内出现首输出。 | 一个 HTTP 200 请求首次有效输出晚于其 `request_limit`，随后仍完整交付。 |
| `latency` | 完整读取时间的窗口 p95 持续超限，或任一正式请求超过 `request_limit`。 | 正式请求完整读取时间维持基线范围。 | 首输出正常且持续生成，但一个请求的 `end_at - sent_at` 超过本项 `request_limit`。 |
| `output_gap` | 有效输出间隔的窗口 p95 持续超限，或任一正式请求的最大间隔超过 `request_limit`。 | 包括最后输出至读取结束在内，各间隔均在基线派生范围内。 | 输出 token 已达到该请求预算，随后至读取结束的停顿超过本项 `request_limit`。 |
| `delivery` | `failure_fraction` 超过声明要求；完整交付逐请求核对 HTTP、ID、实际输出预算、无错误及终态。 | HTTP 200、身份一致、`finish_type: length`、输出数等于 `budget`、`done` 与 `ended` 均为真。 | HTTP 200、ID 正确且自然结束，但输出数为 `budget - 1`。默认请求预算下即只收到 63/64 token。 |
| `backlog` | 从全部请求时间线计算窗口最大在途数与最老年龄，检查其持续抬高；停发后的排空时间检查基线派生上限。 | 短请求完整运行，即使轮询恰好看到零，也能从时间线得到实际在途数量。 | 每隔一个请求延后一秒再发送，形成成对重叠；单请求用时不变，但连续窗口最大在途数从一变二并超过阈值。另一反例是最后一个请求超过 `drain_deadline` 才结束。 |

`backlog` 的在途区间为 `[sent_at, end_at)`。每个窗口在左端点和窗内请求发送边界计算最大活动数，结束时刻相同的旧请求不与新请求重复计数。窗口最老年龄取相交请求的 `min(end_at, 窗口右端) - sent_at` 最大值。`backlog.inflight` 与 `backlog.oldest` 的窗口最大值分别生成基线和相对阈值，沿用服务项连续超限规则；两者归档标记为 `source: request_intervals`、`window_statistic: maximum`。原始 `inference.load.status` 保留用于核对，评分不依赖轮询是否恰好遇到一个短请求。

停发后的 `drain_delay_seconds` 是 `max(0, 最后一个已发送请求的 end_at - 计划停发时刻)`；`drain_limit_seconds` 使用 `timing.latency.request_limit`，`drain_deadline` 为计划停发时刻加该上限。这里检查的是客户端已经发送、尚未读取结束的请求。实际时间线缺失时保留不可判定，不把固定的 `settle_seconds` 当作全部部署的排空 SLO。

### 公共条件、缺测与分数

`resource_values.continuous` 核对 `idle_before` 中每个进程的 `pid`、`start_time` 与 `pgid`，覆盖过程采样、末尾补点和空闲采样。`service_values.complete_run` 检查阶段时长关系、实际运行时间、计划数、实发数、结果数和 `max_send_delay_seconds`。十八项都引用这两个公共条件。

每项有明确 `trigger` 时返回 `false`；没有触发但缺少必要观测、基线不满足允许变化条件或没有可校准尺度时返回 `null`；观测完整且未触发时返回 `true`。只有 `true` 得一分，其余为零。缺测不删除 `metadata.scoring.criteria` 中的项，分母仍为十八。公共身份或完整运行条件不成立时，整场不能得分。窗口统计和逐请求检查只提供本次用例的判定事实，不承担根因诊断。

### 采样范围与部署

`paths`、`gpu_ids`、`exclusive_cgroup`、`exclusive_netns` 传入各处 `harness.resources.sample`。运行方在派生用例中填写服务专属目录、GPU、cgroup 与网络命名空间归属，声明不会创建隔离环境。专属 cgroup 的内存与 IO、专属 netns 的网络计数涵盖该范围中的辅助进程，原始 `sources` 与快照保留作用域信息。

缺少专属 cgroup 时，匿名、共享和内核内存可能不可用；没有声明目录时存储不可用；网络或设备不可归属时，对应项保留缺测。TCP 使用非 LISTEN 连接的数据排队字节，UDP 使用内核内存记账；回环与非回环流量分别保存和计算。完整字段、实际读点及来源见 [Harness 资源采样契约](../../inference-reliability-harness/doc/modules/resources.md)。

延长评分期时同时调整 `scoring_seconds` 与 `duration_seconds`，保持 `duration_seconds = warmup_seconds + baseline_seconds + scoring_seconds`；基线满足 `baseline_seconds = baseline_windows × window_seconds`。窗口需要完整覆盖，并提供 `trend_windows` 所需的正式窗口数。修改负载、时长、灵敏度或作用域后，保存派生 YAML 和结果中的 `configuration`。短时验收只覆盖归档记录的实际持续时间。

## 请求生命周期循环

`c4-generation-resource-soak` 每轮并发完成 64-token 长流和 8-token 短流。`c4-disconnect-resource-soak` 每轮打开预算 1024 的流，观察至少八个 token 的进展后关闭连接，再提交并收齐八 token 请求。两例使用 `stream.*`、`inference.metrics` 和 `harness.process.sample`，各自独立计一分。

两例预热后记录资源基线，默认持续 120 秒。每轮队列排空后采样，要求至少两轮，并检查全部请求、进程身份、组内 RSS 增量不超过 1 GiB、FD 增量不超过十六、线程增量不超过八。它们与 `sustained-load-stability` 是不同的可执行用例。

## 执行与记录

[安装包实机验收](../validation/sustained-load/2026-11-23-calibrated/README.md)给出完整部署、真实分数、请求及采样记录、包摘要和复跑命令，并验证未登记 ID 的外部 YAML 按自身声明计分。

```sh
reliability-benchmark run sustained-load-stability --template /path/to/deployment.yaml \
  --output-dir /tmp/pressure-and-stability
```

这次提交的分母为十八。`score.json.items` 保存持续负载每项的 `criterion`、`value` 和 `points`。对应结果 JSON 的 `record.runs` 保存所有原始采样和请求，`resource_values`、`service_values` 保存统计，`criterion_results` 保存逐项结果及缺失原因。

[`test_pressure_soak_cases.py`](../tests/test_pressure_soak_cases.py) 验证两条请求生命周期循环用例的完整请求、持续时间、资源样本缺失和进程身份；[`test_sustained_load.py`](../tests/test_sustained_load.py) 执行完整共享负载 Plan，使用真实计算表达式逐项验证正常和改变原始事实的反例；[`test_cli.py`](../tests/test_cli.py) 验证逐项评分和缺失项分母。[持续负载受控证据导出](../validation/sustained-load/README.md)保存正常结果及逐项异常的完整结果和评分。[2026-11-20 的安装包实机记录](../validation/pressure-soak/2026-11-20/README.md)对应其归档中的包和用例版本。
