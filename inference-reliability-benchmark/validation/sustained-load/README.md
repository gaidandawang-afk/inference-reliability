# 持续负载用例的验证

[run_gpu.py](../declared-scoring/run_gpu.py) 从安装包派生现场输入，执行 `c3-01-short-exits-during-decode`、`c3-04-close-one-connection` 两条跨引擎普通流式用例与一场改名的外部持续负载用例，共二十个评分项，核对声明归档、评分、CLI 重放及统计表达式复算。[run_cases.py](run_cases.py) 单独执行持续负载用例。[verify_observations.py](verify_observations.py) 仅用 Python 标准库，从原始计数、逐 PID 读时和请求区间重建窗口、相对判据，并按归档声明重新计分。[安装包实机验收](2026-11-23-calibrated/README.md)保存对应安装包、部署、校准、冻结配置与独立运行结果。[2026-11-23 归档](2026-11-23/README.md)和[2026-11-22 归档](2026-11-22/README.md)保存各自当时的用例、字段、输入及规则。

## 受控证据

`verify_controlled.py` 从源码仓库导入 `tests/test_sustained_load.py` 的 `controlled`、`counterexample` 与 `recalculate`，执行安装包中的 `sustained-load-stability` Plan。操作使用明确标记的模拟绑定，统计使用用例原有的 `kernel.transform` 表达式，判据和离线重放使用 Harness 原有实现。逐项计分调用 `reliability_benchmark.scoring.score`，读取每份结果自身的 `record.metadata.scoring.criteria`。导出程序不维护另一套统计公式、反例生成器或评分算法。

在安装 Harness 和 Benchmark 的 Python 环境中，从 Benchmark 源码根目录执行：

```sh
python validation/sustained-load/verify_controlled.py \
  --output-dir validation/sustained-load/2026-11-23-calibrated/controlled
```

输出目录须不存在；每次复验另选目录，已有归档不会覆盖。该程序依赖与安装包配套的源码测试夹具，不能仅凭 wheel 运行。

`records.zip` 包含二十二份完整结果：未经修改的正常执行、十八个分别针对单项的异常观测、请求超时、进程重启和字段缺失。每份结果包含 `record.runs`、`record.rounds`、统计实参、操作返回值、评分声明及判据结果。`verification.json` 保存每份记录的变化说明、十八项判定，以及正式评分函数返回的 `score`（含分母、逐项得分、未决数和总分）：

| 场景 | 预期结果 |
|---|---|
| `positive` | 十八项均为 `true`，18/18。 |
| 十八个 criterion 同名场景 | 只改变与该项相关的原始请求或资源事实，该项为 `false` 且得零分，其他项通过，17/18。累计资源的反例保持计数单调，增长条件在正式计分区间持续满足。 |
| `timeout` | 一条请求三十秒无首输出，`ttft`、`latency`、`delivery` 均为 `false`，其余结果完整保留。 |
| `restart` | 一次采样中的基线进程启动身份变化，全部十八项为 `false`，0/18。 |
| `missing` | 一次采样缺少逐 GPU 显存观测，`device_memory=null`，该项零分且分母仍为十八，17/18。 |

同一负载依次覆盖三十秒预热、六十秒基线和一百二十秒正式计分，结束后保留三十秒收束期。正常记录包含完整的 `sample`、`status`、`checkpoint`、`spacing` 循环，以及 `idle_before`、`sample_end`、`idle_after` 和 `status_after`。基线使用六个十秒窗口的中位数；计数器按实际字段读取时间将相邻增量分配到固定窗口。`checkpoint` 的每次输入只有当前两条 TaskRun、基线进程清单和计划结束时刻，不包含累计的 `runs` 或 `rounds`。

`tests/test_stability_contract.py` 另用原始事实反例检查不等间隔速率、跨窗口边界、后续采样耗时、逐进程和逐 GPU 增减抵消，以及已选项缺失时保留分母。正常抖动、一次扩容后稳定、仅趋势、仅幅度与二者同时满足分别验证；还覆盖扩容后的微小顺向抖动、已回收尖峰与后续增长、慢增长累计、基线不可用、零速率缺少幅度尺度和请求区间的半开边界。固定绝对容量预算与固定秒数 SLO 不参与本用例。这些测试读取相同的已发布 Plan，并调用实际表达式和评分入口。

合成观测同步写入该结果的调用、轮次与统计输入副本，再通过相同表达式重新计算 `checkpoint` 和统计结果。异常记录是对同一完整记录改变事实后的判分反例，不重新执行控制流。导出前逐份校验结果 Schema、检查预期分数，并验证 `replay` 的逐项结果一致。这些记录用于审阅执行和判分逻辑；模拟时钟推进的持续时间不属于 GPU 实机运行证据。
