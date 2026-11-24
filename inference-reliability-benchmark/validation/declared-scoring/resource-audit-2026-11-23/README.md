# 资源计分口径诊断

诊断对象为 Harness 0.4.7、Benchmark 1.9.0 在 airr20 的[原始 Linux/GPU 记录](../2026-11-22/README.md)。本页依据当时的归档输入与原始结果：前两窗基线、十秒窗口、增长 20%、连续三窗的参数保持不变。诊断重算不覆盖归档分数，也不使用后续用例的新判据。

| 项目 | 结论 |
|---|---|
| SGLang `device_transfer` | 窗口速率聚合存在实现错误，导致这份数据误判。NVLink 计数读取和单位换算正确；把不等长区间速率等权平均，放大了短首区间对基线的影响。 |
| vLLM `storage_io` | 本次 cgroup 写入速率确实触发判据。它也使用有问题的速率聚合，但按时长重新计算后仍有连续三窗超限，失败结论不变。 |
| vLLM `network` | 触发的是 `socket_bytes`，不是接口收发速率。采样器混合了连接数、TCP 队列字节和 UDP 内存字节；原始归档缺少分项，不能确认该缺陷是否导致这次误判。 |

原验收中的“复算一致”证明了现有表达式可重复执行，未证明字段语义与窗口速率口径正确。

## SGLang：不等长区间被等权平均

[`_device_links`](../../../../inference-reliability-harness/src/reliability_harness/_linux_scope.py) 对声明 GPU 的每条 NVLink 分别累加 Tx/Rx KiB，再乘 1024。归档累计数严格递增，无缺值、重置或浮点整数精度溢出。命令的数据单位与 [NVIDIA NVLink 文档](https://docs.nvidia.com/deploy/nvidia-smi/index.html#nvlink) 一致。

问题发生在[归档 YAML 的 `resource_values`](../2026-11-22/sglang/inputs/authored-sustained-stability.yaml)：每段先求 `Δbytes / Δt`，再对端点落入窗口的速率执行 `mean`。采样耗时不固定，且每次完成后再 sleep，一段速率并不代表相同的时间长度。窗口速率需要按时间累计：`ΣΔbytes / ΣΔt`。

一个最小反例：同一窗口内两段分别持续 1 秒和 9 秒，分别传输 0 字节和 900 字节。现实现得到 `(0 + 100) / 2 = 50 B/s`，覆盖时间内的实际平均为 `900 / 10 = 90 B/s`。

本次首段只有 **0.754240 秒**，Tx 增加 **7,014,400 字节**，速率为 9.30 MB/s；随后五段分别为 1.700361、1.608627、1.652796、1.667191、1.665538 秒。首段仅占首窗覆盖时间的 **8.335%**，现实现却赋予 **16.667%** 权重。首窗 Tx 共增加 **523,681,792 字节**，覆盖 **9.04875282 秒**，得到 57,873,366.91 B/s；现实现给出 53,565,294.14 B/s。

保持原结束时刻与原分桶，仅按区间时长加权：

| 量 | 现实现 | 按时长重算 |
|---|---:|---:|
| Tx 前两窗基线 B/s | 67,643,600.16 | 69,745,757.14 |
| Tx 基线 × 1.2 B/s | 81,172,320.19 | 83,694,908.57 |
| Tx 最长连续超限窗数 | 8 | **0** |
| Rx 前两窗基线 B/s | 83,845,726.08 | 86,461,705.82 |
| Rx 基线 × 1.2 B/s | 100,614,871.29 | 103,754,046.98 |
| Rx 最长连续超限窗数 | 8 | **0** |

重新按固定十秒边界分配跨窗计数区间后，Tx/Rx 也均为零个连续超限窗。起步时在途请求从 1、3、5 增至约 6，首窗输出 478 token、次窗 640 token，确有启动爬升；错误在于等权算法进一步放大了短低速区间的权重。不能把这次原公式失败解释为实际窗口平均传输速率持续增长超过 20%。

## vLLM：写入超限仍成立

`io_write_bytes` 来自专属 cgroup 的 `io.stat.wbytes`，符合 [Linux cgroup v2 接口](https://docs.kernel.org/admin-guide/cgroup-v2.html)。实现用 cgroup 值覆盖进程求和，没有再将两者相加。归档整场 cgroup 写入增加 **851,968 字节**，目标 PID 的 `/proc/<pid>/io` 增量之和也为 **851,968 字节**。其中 `gcs_server` 增加 290,816 字节，`raylet` 增加 299,008 字节，其余进程合计 262,144 字节；这些进程属于此次声明的服务范围。没有读取或解析引擎日志。

| 统计方式 | 基线 B/s | 120% 阈值 B/s | 最长连续超限 |
|---|---:|---:|---:|
| 现实现等权速率均值 | 3,811.00 | 4,573.20 | 5 窗 |
| 原分桶按时长加权 | 4,096.19 | 4,915.42 | **3 窗** |
| 按固定窗口分配计数区间 | 4,096.00 | 4,915.20 | **3 窗** |

按时长加权后，30–60 秒的三个窗口依次为 **21,337.56、5,240.28、5,062.86 B/s**，均超过 4,915.42 B/s，因此仍失败。该项有真实计数增长，结论不是由等权聚合错误单独造成。

## vLLM：socket 总量存在混合口径

原判据的 `network` 同时检查接口 Tx、Rx 与 `network_buffer`。本次接口 Tx/Rx 最长连续超限均为零；失败来自 `network_buffer` 对 `socket_bytes` 的检查。

基线为 **1895.833333**，阈值为 **2275**；40–90 秒五窗分别为 **2702.833333、2321.333333、2316、2502.166667、2680.166667**，现公式因此返回 `false`。最大采样值为 3130，未触碰 64 MiB 绝对预算。

[Harness 0.4.7 归档 wheel](../2026-11-22/wheels/inference_reliability_harness-0.4.7-py3-none-any.whl) 中 `_linux_scope.py` 的 `_socket_queues` 无条件相加 `/proc/net/tcp*`、`udp*` 的 tx/rx：

- TCP LISTEN 的 `rx_queue` 是待接受连接数量 `sk_ack_backlog`，不能按字节求和。[Linux v7.0 TCP 源码](https://github.com/torvalds/linux/blob/v7.0/net/ipv4/tcp_ipv4.c#L2693-L2711)
- UDP 字段使用 socket 内存记账，不能与 TCP payload 队列字节当作同一测量对象合计。[Linux v7.0 UDP 源码](https://github.com/torvalds/linux/blob/v7.0/net/ipv4/udp.c#L3224-L3241)

通过 `lab-s` 在同一台 airr20、Linux `7.0.0-38-generic`、已安装 Harness 0.4.7 上执行隔离 socket 最小反例：

| 实际输入 | `/proc` 原始值 | 当前 `socket_bytes` |
|---|---|---:|
| 3 条已连接、尚未 accept 的 TCP 连接，无 payload | 状态 `0A`，rx=`00000003` | **3** |
| 一个 7 字节 UDP payload | rx=`000003C0` | **960** |

[现场原始记录](socket-source-probe.json)证明口径错误真实存在。旧 GPU 归档只有合计数，未保存 protocol、state、inode 及各 socket 的 tx/rx，不能从合计 3130 中反推出上述分项；因此不能把本次 `network` 定性为已证实的实际字节超限，也不能直接改判通过。应修正采样对象、保留分项后再测，仍使用相同增长和连续窗口判据。

## 时间戳与复现

`observability.resources_sample` 将所有字段统一标为整个调用完成时刻，未保存各字段实际读取时刻；本次一次采样约需 0.6–1.3 秒。开始/中点/结束时刻的交叉重算只用于检查敏感性，不将未知的实际读取时间替换为推测值。NVLink 在采样后段读取，不能简单用整个调用中点作为“正确时刻”。

[statistical-audit.json](statistical-audit.json)保存全部原始窗口复现、时长加权、固定窗口分摊、时间戳敏感性和逐进程写入增量。运行 [statistical_audit.py](statistical_audit.py) 可从未修改的历史记录重算；[socket_source_probe.py](socket_source_probe.py) 可在 Linux 上用安装包重现 socket 口径反例。两者均不修改生产用例或判据。
