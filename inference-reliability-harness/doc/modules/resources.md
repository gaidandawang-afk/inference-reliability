# resources 操作与资源口径

`harness.resource.read`、`harness.resource.limit`、`harness.resource.restore` 读取、暂时限制和恢复当前目标拥有的资源。`harness.resources.sample` 提供跨资源观测。操作返回控制和采样事实，限制强度、持续时长、生效条件与服务判据由调用者声明，Harness 不识别 Benchmark 分类或评分项。

## 资源控制契约

[操作与句柄实现](../../src/reliability_harness/resource_control.py) · [Linux 后端](../../src/reliability_harness/_resource_backend.py) · [生命周期测试](../../tests/test_resource_control.py) · [后端测试](../../tests/test_resource_backend.py)

三个操作由 `api.default_registry` 注册，SGLang 与 vLLM 共用同一实现。作者从实际构建运行 `reliability-harness operations --template TEMPLATE` 取得完整 Schema。`read` 和 `limit` 的公共选择参数如下：

| 参数 | 契约 |
|---|---|
| `resource` | 必填，当前枚举为 `cpu`、`memory_high`、`gpu_clock`、`network_rate`。 |
| `exclusive` | 必填且必须为 `true`。调用方声明所选 cgroup、设备或网络作用域由本次测试独占控制；该声明不会创建隔离，也不代替部署方的归属核对。 |
| `gpu_ids` | 仅用于 `gpu_clock`，元素为设备索引或 UUID。`read` 可省略或传空数组以自动发现；`limit` 必须传入非空、无重复的设备列表。 |
| `restore_clock` | 仅用于 `gpu_clock`；`limit` 必填，为 `default` 或正整数 MHz，明确指定恢复策略。 |
| `interface` | 仅用于 `network_rate`，默认 `eth0`。 |
| `value` | 仅 `limit` 必填，为有限正数；单位及写入规则见下表。 |

| `resource` | `value` 与控制接口 | 读取与恢复 |
|---|---|---|
| `cpu` | 以核数表示 quota；保留原 `cpu.max` 的 period，写入 `round(value × period)`，quota 不得低于 1000 微秒。 | `settings.value` 是 quota/period；`max` 对应 `null`。`settings.raw` 保存完整 `cpu.max`，恢复后逐字回读核对。 |
| `memory_high` | 字节数，按宿主机页大小向下对齐，至少一页；写入 `memory.high`。 | `settings.value` 是实际字节数，`max` 对应 `null`；恢复完整原值并回读核对。请求字节数与实际页对齐值可以不同。 |
| `gpu_clock` | 整数 MHz，必须属于全部选中物理 GPU 的 `supported_clock_mhz`；逐卡执行 `nvidia-smi -lgc value,value`。 | 普通读取的 `settings.value` 为 `null`，锁频策略不可由当前工作频率反推。限制返回的 `after.settings.value` 是命令已接受的值，实际频率仍在 `devices[].clock_mhz`。恢复按显式策略执行 `-rgc` 或 `-lgc`。 |
| `network_rate` | bit/s，取整数后为目标接口添加根 TBF，固定 `burst: 4096` 字节、`limit: 262144` 字节。 | `settings.raw` 保留根 qdisc 的 JSON；`tc` JSON 中的 rate 由 byte/s 乘八转成 `settings.value`。恢复只删除本句柄创建的 TBF，并核对回到 `noqueue`。 |

`read` 不创建句柄。成功返回一个快照：

```text
{resource, scope, settings, metrics, devices, processes, monotonic_seconds}
```

`scope` 总是包含 `container`、`pgid`，按资源再包含实际 `cgroup` 路径、规范化 GPU UUID 列表 `gpu_ids`，或 `interface` 与 `netns`。`settings` 包含 `value` 与 `raw`，GPU 另有 `declared_restore`。`processes` 来自目标的 `members` 查询，保留 `pid`、`pgid`、`start_time`、`title` 等身份事实。`monotonic_seconds` 在本次资源读取完成后、进程清单读取前记录；它不是所有字段同时读取的原子快照，不含持续采样接口的逐指标 `metric_times`。

| 返回分项 | 字段与单位 |
|---|---|
| CPU `metrics` | `cpu_seconds`、`throttled_periods`、`throttled_seconds`；可用时附 `cpu_pressure_some_seconds`、`cpu_pressure_full_seconds`。时间均为累计秒，periods 为累计次数。 |
| 内存 `metrics` | `memory_current_bytes`、`memory_anon_bytes`；累计计数 `memory_high_events`、`memory_oom_kill_events`、`memory_pgscan`、`memory_pgsteal`；可用时附 `memory_pressure_some_seconds`、`memory_pressure_full_seconds`。事件优先读取 `memory.events.local`，不存在时读取 `memory.events`。 |
| GPU `devices[]` | `id` 为物理 GPU UUID；`clock_mhz`、`max_clock_mhz`、`supported_clock_mhz` 的单位为 MHz；另有 `utilization_percent`、`power_watts`、`power_limit_watts`。 |
| 网络 `metrics` | 累计接口 `tx_bytes`，根 qdisc 累计 `overlimits`、`drops`，当前 `backlog_bytes`。新建 qdisc 有自己的计数起点，不能直接沿用安装前的 qdisc 计数作差。 |

`limit` 先读取原状态并登记恢复句柄，然后修改资源，成功返回 `{handle_id, resource, before, after, requested}`。`before`、`after` 都是上述快照；`requested` 保留选择参数和原始请求值。`restore` 只接受 `{handle_id}`，成功返回 `{resource, restored: true, before, after}`，其中 `before` 是撤压前观测，`after` 是恢复后观测。`restore` 的原始恢复依据来自句柄保存的注入前快照，不由调用者重新提交。

下列任务片段说明 CPU 限制和显式恢复的绑定；其间的负载与等待由用例流程安排：

```yaml
limit:
  operation_id: harness.resource.limit
  arguments: {resource: cpu, exclusive: true, value: 0.5}
restore:
  operation_id: harness.resource.restore
  arguments:
    handle_id: {ref: /current/limit/output/handle_id}
```

### 作用域、权限与后端条件

控制操作要求 `Environment` 持有受管 `Target.pgid`，仅连接 HTTP 端点不能执行。容器目标通过 `docker inspect` 锁定容器 ID、宿主机 init PID 和 `StartedAt`，同一句柄内发现身份变化即报错。cgroup 取容器 init 所在组；本机目标取受管 PGID 对应进程所在组。路径必须位于 `/sys/fs/cgroup` 下且不是根组，控制组改变即报错。聚合计数和限制覆盖该 cgroup 的完整范围，可能包含容器辅助进程；`processes` 仍只列受管服务成员。

CPU 和内存要求对应 cgroup v2 接口已启用并可读。宿主进程可写时直接写入；容器目标的控制文件不可直接写时，通过 Docker daemon 使用目标镜像创建一次性 Python helper：只挂载已解析的目标 cgroup 到 `/control`，使用 `runc`、`--network none` 和 `NVIDIA_VISIBLE_DEVICES=void`，helper 自身位于另一 cgroup。仅允许写 `cpu.max` 和 `memory.high`，写后仍由宿主回读。部署因此需要 Docker 权限、可用目标镜像和 Python；本机目标没有此回退，文件不可写即失败。

写控制文件使用 `O_NONBLOCK`。支持该语义的内核可让 `memory.high` 写入避开同步回收，后续分配再触发回收或节流；操作返回不表示内存已降到阈值内，也不表示 high 事件已经发生。资源事件应由后续观测核对。[内核 memory.high 契约](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#memory-interface-files)

GPU 要求物理 NVIDIA GPU、支持的 `nvidia-smi` 控制命令及权限。容器内通过 `docker exec --privileged` 调用。自动发现只读取目标 leader 的 `CUDA_VISIBLE_DEVICES`，该键不存在时才使用 `NVIDIA_VISIBLE_DEVICES`；空值、`all`、`none`、`void`、`-1` 不作为可控制的设备集合。每个选择项必须解析为一个 `GPU-` UUID，别名指向同卡也判重复。

GPU 调用者须事先建立已知恢复策略。`restore_clock: default` 表示撤压时重置为驱动默认频率策略；整数表示恢复到明确的锁定频率，必须也被各卡支持。快照的 `locked_clock_policy_readable: false` 明示不能恢复任意未知历史策略。`restore_command_accepted: true` 只报告恢复命令成功；实际工作频率受设备状态影响，需从后续 `devices` 读取。锁频与重置命令的权限和设备支持见 [NVIDIA nvidia-smi 文档](https://docs.nvidia.com/deploy/nvidia-smi/index.html).

网络控制只支持具有私有网络命名空间的容器，拒绝本机目标、host 网络及 `container:<name>` 共享网络。接口须存在，容器需有 Python 和支持 JSON 的 `tc`，控制命令通过 `docker exec --privileged` 执行。施压前根 qdisc 必须为 `noqueue`；使用 `add`，不覆盖既有调度规则。撤压只删除本句柄的 handle 与 `tbf`，若检测到外部替换的规则则保留该规则并报错。此接口约束目标接口的发送方向，不等于接收限速或全路径带宽控制。[TBF 行为与参数](https://man7.org/linux/man-pages/man8/tc-tbf.8.html)

### 恢复句柄生命周期

`resource_control._Lease` 通过现有 `HandleTable` 管理，不增加另一种执行器或会话。原始快照在修改前深拷贝保存，恢复函数在修改前登记。应用与恢复由同一把锁串行；取消或 Task 超时先等待正在进行的修改结束，再尝试恢复，避免恢复先完成、迟到的写操作又施加限制。

前置校验失败且尚未开始修改时，清理只读取状态，不调用设置命令。部分设备已修改、后续设备失败，或者修改后的读取失败时，`limit` 都先尝试恢复，再传播错误。显式 `restore` 即使撤压前读取失败也会执行恢复尝试，但不返回缺少观测的成功结果。只有恢复和返回所需观测都成功，才把句柄标记关闭并移除；失败句柄留给用例及会话清理重试。`_Lease.close` 对已关闭对象返回保存结果，不重复写资源；已经移除的 `handle_id` 不能再次调用公开 `restore`。

本机目标退出后，恢复可继续使用句柄已锁定的原 cgroup，不重新寻找替代进程；新限制仍要求原目标存活。清理错误作为 `handle_close_failed` 保存，不等同于恢复成功。操作不保证能从被撤销的权限、已停止的容器或不可用设备中恢复，运行记录保留实际失败事实。[执行器活动对象](../../src/reliability_harness/execution.py)

## 持续资源采样

`harness.resources.sample` 在受管服务所在的 Linux PID 命名空间读取一次资源快照。它只采样，不选择基线、计算趋势、设置阈值或评分。调用者用 `kernel.transform` 处理快照，再用检查规则判定结果。进程接口、cgroup、声明目录和 GPU 驱动是数据来源，不读取引擎内部日志。

[操作注册与调用](../../src/reliability_harness/observability.py) · [Linux 采样实现](../../src/reliability_harness/_linux_scope.py) · [验证代码](../../tests/test_resource_samples.py)

## 调用与部署边界

操作需要 `Environment` 启动并持有的 `Target.pgid` 与 `Target.token`。只连接既有 HTTP 端点的部署不能调用该操作。`Target.scope("resource_details", ...)` 在宿主机执行采样脚本；设置 `launch.container` 时，通过 `docker exec` 在该容器内执行同一脚本。

```yaml
operation_id: harness.resources.sample
arguments:
  paths: ["/srv/service-data"]
  gpu_ids: ["0", "1"]
  exclusive_cgroup: true
  exclusive_netns: true
```

所有参数均可省略。`paths` 是运行方声明专属于服务的绝对路径，目录中的所有文件都计入；不得把多人共用目录当作服务目录。`gpu_ids` 是运行方独占分配的 GPU 索引或 UUID，使用容器内 `nvidia-smi` 识别的标识。没有 `gpu_ids` 时，只能按驱动返回的 compute PID 尝试归属显存，不能采集整卡互连计数。容器 PID 与驱动 PID 不一致会使显存归属失败。

`exclusive_cgroup: true` 声明服务所在的整个 cgroup 专供本次运行；`exclusive_netns: true` 声明整个网络命名空间专供本次运行。部署方须先提供专用容器或等效隔离边界。容器内的 init、sshd 和采样辅助进程也包含在相应聚合计数中，`sources` 明示这一口径。声明不会创建容器、修改 cgroup、改变网络或设置驱动计数器。共享容器、host 网络、共享 GPU 不得声明独占。

不声明独占时，采样器检查 cgroup 全部直接和子组进程是否属于目标组；网络命名空间必须与采样脚本相同、与 PID 1 不同且不含其他进程组。不能确认边界时，相应字段为 `null`。`exclusive_cgroup` 仍要求目标成员属于同一 cgroup；`exclusive_netns` 仍要求目标成员与采样脚本属于同一网络命名空间。

部署须允许读取目标 `/proc`、cgroup v2 的 `memory.current`、`memory.stat`、`cpu.stat`、`cpu.max`、`cpuset.cpus.effective`、`io.stat`，以及对应的网络接口。GPU 采样需要容器内可执行 `nvidia-smi`。每条驱动命令有 5 秒超时。互连采样固定使用 `nvidia-smi nvlink -gt d -i <id>`，要求每条返回的 Link 同时提供 Data Tx、Data Rx 的 KiB 累积计数，不依赖 Python NVML 包。

## 返回对象

`started_at`、`monotonic_seconds` 分别是 Harness 进程发起采样、收到结果的单调时钟时间。`metric_times` 是指标名到单调时钟秒数的映射，记录对应计数读取完成的时刻；同一次接口读取产生的字段共用时间。计算计数差分速率时，使用该指标前后两次 `metric_times` 的差，不使用整个操作的结束时间。这样 GPU 驱动命令耗时不会改变之前读取的 IO、CPU 或网络计数的采样时刻。缺失指标不提供对应时间。

采样脚本与 Harness 位于同一 Linux 宿主机；受支持的容器部署须共享宿主机的 monotonic 时钟，不使用改变该时钟偏移的 time namespace。因此 `metric_times`、设备行的 `monotonic_seconds` 和负载的 `started_at` 可以直接比较。快照不是原子快照：进程 CPU 求和记录最后一个进程的 `stat` 读取时刻，其他进程组求和记录最后一个进程的读取完成时刻，互连求和记录最后一条驱动命令完成的时刻。

`processes` 保留每个活进程的 `pid`、`pgid`、`title`、`start_time`，以及 `rss_bytes`、`fds`、`threads`、`cpu_seconds`、`cpu_sampled_at`、`cpu_tick_seconds`、`shared_memory_bytes`、`kernel_memory_bytes`、`mapping_count`、`io_read_bytes`、`io_write_bytes`。`cpu_sampled_at` 紧随该 PID 的 `stat` 读取，`cpu_tick_seconds` 是 `1 / SC_CLK_TCK`，表示 CPU 计数的刻度。逐进程速率使用该 PID 的前后 `cpu_sampled_at`，按 `pid` 与 `start_time` 匹配身份。逐进程 `shared_memory_bytes` 是 `RssShmem`，`kernel_memory_bytes` 是 `VmPTE`，用于诊断，不能替代同名聚合内存指标。读取前后核对 PID、启动时间和进程组；成员消失或字段不可读时记录 `errors["process:<pid>"]`，不输出不完整组的部分求和。

`metrics` 的每个值为非负数或 `null`。`sources` 记录实际读取口径；`errors` 记录缺失原因。合法的内核零计数保留为 `0`，没有接口、权限或作用域证据时不会填零。

| `metrics` 字段 | 口径 |
|---|---|
| `host_memory_bytes` | 专属 cgroup v2 `memory.current`。无 cgroup 时为 `null`，不使用 RSS 替代。 |
| `anonymous_memory_bytes` | 专属 cgroup v2 `memory.stat` 的 `anon`，与包含文件缓存等资源的 `host_memory_bytes` 分开记录。 |
| `shared_memory_bytes` | 专属 cgroup v2 `memory.stat` 的 `shmem`。 |
| `kernel_memory_bytes` | 专属 cgroup v2 `memory.stat` 的 `pagetables + slab_unreclaimable`。 |
| `cpu_seconds` | 优先专属 cgroup `cpu.stat.usage_usec / 1e6`；否则目标进程 `utime + stime` 转秒求和，`sources` 标明。 |
| `process_cpu_seconds` | 始终为目标进程组 `utime + stime` 转秒求和。容器 init、采样 Python 与其 `nvidia-smi` 子进程不属于目标组，因此不计入。每次只包含本次存活成员；进程退出会使其累计值从总和中消失，不能把跨成员变化的总和差直接解释为 CPU 使用量。 |
| `cpu_capacity_cores` | 目标进程 `sched_getaffinity` 集合的并集与 cgroup `cpuset.cpus.effective` 交集的 CPU 数，再与当前 cgroup 及可见祖先 `cpu.max` 的 `quota / period` 取最小值。可为小数；`max` 不加限制，不以整机 CPU 数作为回退。必要接口读取失败则为 `null`。部署须暴露实际约束所在的 cgroup 层级；挂载根之外的隐藏祖先限制不可由该接口推断。 |
| `fd_count`、`task_count` | 目标组 `/proc/<pid>/fd` 条目数量、`status.Threads` 求和。 |
| `mapping_count` | 目标组 `/proc/<pid>/maps` 行数求和。 |
| `disk_bytes`、`disk_inodes` | 声明路径中的已分配块 `st_blocks * 512` 与 inode 数。包含目录及符号链接自身，不跟随符号链接；包含目标仍持有、原路径位于声明目录中的已删除文件。按设备号与 inode 去重。未声明路径则为 `null`。 |
| `io_read_bytes`、`io_write_bytes` | 优先专属 cgroup `io.stat` 全部设备的 `rbytes`、`wbytes`；否则目标进程 `/proc/<pid>/io` 的 `read_bytes`、`write_bytes` 求和，`sources` 标明。 |
| `io_read_operations`、`io_write_operations` | 专属 cgroup `io.stat` 全部设备的 `rios`、`wios`。不以进程 syscall 次数替代块设备操作次数。 |
| `network_rx_bytes`、`network_tx_bytes` | 专属网络命名空间 `/proc/net/dev` 的全部接口累计接收、发送字节。 |
| `network_loopback_rx_bytes`、`network_loopback_tx_bytes` | `/sys/class/net/<name>/flags` 含 `IFF_LOOPBACK` 的接口计数之和。 |
| `network_other_rx_bytes`、`network_other_tx_bytes` | 不含 `IFF_LOOPBACK` 的接口计数之和。 |
| `tcp_queue_bytes`、`socket_bytes` | 目标持有的 TCP socket inode 在 `/proc/net/tcp*` 的发送与接收数据队列字节之和；两字段同值。排除 `LISTEN`（状态 `0A`），该状态的接收队列表示等待接受的连接数。 |
| `udp_memory_bytes` | 目标持有的 UDP socket inode 在 `/proc/net/udp*` 的发送与接收内核记账内存之和；它不是 UDP payload 字节，不与 TCP 数据队列混加。 |
| `conntrack_count` | 专属网络命名空间 `/proc/sys/net/netfilter/nf_conntrack_count`。接口不存在则为 `null`。 |
| `device_memory_bytes` | 声明 GPU 的驱动 `memory.used` 总和；没有声明时，使用驱动 compute PID 与目标组 PID 的交集显存总和。MiB 转换为字节。 |
| `device_tx_bytes`、`device_rx_bytes` | 声明 GPU 所有返回 NVLink 的 Data Tx、Data Rx 累积 KiB 转为字节后求和。缺少任一配对、驱动不支持或输出不可解析时为 `null`。 |

原始分项保存在同一返回对象中：

| 字段 | 每行内容 |
|---|---|
| `io_devices` | `device` 为内核的 `major:minor`；保留 `rbytes`、`wbytes`、`rios`、`wios` 及接口提供的其他整数字段；`raw` 是完整的 `io.stat` 原始行；`monotonic_seconds` 是读取时间。 |
| `network_interfaces` | `name`、`is_loopback`、`rx_bytes`、`tx_bytes`、`monotonic_seconds`。 |
| `sockets` | `protocol` 为 `tcp`、`tcp6`、`udp` 或 `udp6`；`state` 是内核的十六进制状态；`inode` 标识归属；`tx`、`rx` 保留队列值。`units` 为 `connections`（TCP LISTEN）、`data_bytes`（其他 TCP）或 `memory_bytes`（UDP）。 |
| `devices` | `id` 为驱动 GPU UUID，`used_bytes` 为该卡采集到的显存占用，`total_bytes` 为该卡容量，`monotonic_seconds` 为占用计数读取时间。声明 `gpu_ids` 时采整卡占用，否则采目标 compute PID 的逐卡占用。两者均保留整卡容量。 |

逐 GPU 预算应按 `devices[].id` 匹配前后采样，并对每卡检查 `used_bytes` 和 `total_bytes`；聚合 `device_memory_bytes` 不能识别一张卡增长、另一张卡下降的情况。`io_devices` 保留块设备层级原始行，调用者可以据此选择需要比较的设备，聚合指标仍为接口全部行之和。

CPU 时间、IO 字节和操作数、网络和 GPU 互连值是累计计数。调用者对相邻快照作差并除以该指标采样间隔才能得到速率；窗口平均速率使用窗口内累计量除以累计时间，还应按自己的规则处理计数重置。目录遍历、驱动命令和容器辅助进程会产生采样开销。采样结果先作为普通 operation 返回值保存在内存，是否输出文件由现有 Harness 结果导出控制。

`harness.process.sample` 保持既有返回格式和失败规则，仍只提供进程组 RSS、FD 与线程数，不通过新字段改变其行为。
