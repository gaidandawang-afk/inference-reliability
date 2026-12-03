# MindIE Motor 的推理服务可靠性：调度框架视角

MindIE Motor 是连接推理请求、推理实例与集群资源的调度框架。它的“稳定可靠”目录同时收录故障恢复、容量管理、启动加速、运行诊断和数据保护能力。若按目录项逐个列举，容易把同一次故障中的不同处理环节误认为独立问题。例如一个 Decode 节点失效，可能同时造成新请求误入故障实例、在途流式请求中断、Decode 容量减少，以及替换实例缺少可用节点。

本文以**被破坏的服务承诺**和**调度框架实际拥有的控制权**为两条分类轴，分析这些能力如何配合。资料固定在 MindIE Motor 提交 [`869c8117`](https://github.com/Ascend/MindIE-Motor/tree/869c8117ddbf8498ff19a369402bb5cc0ba0113b)，依据该提交的[功能说明][repo]、[特性支持矩阵][matrix]、[容错设计][overview]及相关源码。下文的机制和支持范围属于文档与静态代码核查；“应如何验收”是本文据此提出的分析，尚无昇腾集群故障注入或恢复时延实测。

## 一、分类依据：服务承诺与控制权

从调度层看，可靠性先表现为四个可观察的问题：**新请求是否只进入可服务实例、已经开始的请求能否完成、故障后能否保住或恢复可用推理容量、流量变化时能否维持可用容量**。Controller 和 Coordinator 自身的可用性是执行这些动作的前提。一个根因可以同时破坏多项承诺，因此这里的类别可以交叠，不能把它们理解成互斥的故障码分类。

控制权决定了每项承诺能做到哪一步。Coordinator 可以选择实例、重试请求和限流；Controller 汇总故障、管理实例状态并选择恢复策略；NodeManager 在所在容器内监测和控制引擎。整实例重新分配节点依赖 Kubernetes 与 MindCluster。若要移除故障 DP rank、重建通信组或调整专家分布，还必须由推理引擎执行。MindIE Motor 对接 vLLM-Ascend 与 SGLang，但[特性矩阵][matrix]中的支持范围并不相同。[架构与故障处理][overview]、[DP 域缩容约束][dp]

| 被破坏的服务承诺 | 调度层能够采取的主要动作 | 结果需要看什么 |
| --- | --- | --- |
| 新请求只进入可服务实例 | 探测健康状态，隔离故障实例，更新 Coordinator 的可服务视图 | 故障成员停止接收新请求；恢复后才重新进入调度池 |
| 在途请求尽量完成 | 在可重试故障后换实例；满足条件时从已输出位置续推 | 客户端收到的流没有重复前缀或错位，无法安全续推时明确结束 |
| 故障后保住或恢复推理容量 | 原容器重拉或整实例重建；跨实例调整 P/D 资源；引擎支持时在实例内减小 DP 规模 | 原地或重建后实例接流；P/D 调整后新 Decode 接流；减卡后幸存视图发布且真实请求成功 |
| 负载变化时维持可用容量 | 入口限流、按指标扩缩实例、人工调整实例数 | 过载时有界拒绝；有资源时新增容量投入服务 |

表中的“结果需要看什么”是本文的验收视角，并非 MindIE Motor 发布的统一 SLA。尤其不能把命令下发、策略返回成功、Pod `Running` 或实例状态变化单独当作端到端服务恢复。

## 二、新请求：识别失活实例并停止派流

Controller 侧的 `ResourceMonitor` 观察 NPU、DPU 故障信息和 Kubernetes 节点状态，NodeManager 上报引擎进程与健康状态。`FaultManager` 据此判定故障等级。常规的高等级故障会使实例退出可服务状态，`InstanceManager` 还会阻止后续心跳把已隔离实例过早恢复为 `ACTIVE`；Controller 随后向 Coordinator 发布更新后的服务视图。硬件 DP 缩容候选存在特例：系统可能暂缓实例级隔离，先判断能否保留幸存 rank，因此不能把“先把整个实例置为 `INACTIVE`”写成所有故障路径的固定步骤。[容错设计][overview]、[故障判定源码][fault-manager-code]、[实例状态源码][instance-manager-code]、[服务视图源码][event-pusher-code]

只检查进程存活或普通 `/health`，还可能漏掉引擎无法实际生成的静默故障。[虚拟推理健康探测][virtual]用轻量生成请求补充检查；vLLM 路径由 NodeManager 主动探测，并结合 NPU 利用率及容量等待情况减少把繁忙误判为失活。SGLang 路径使用引擎自身的生成式 `/health`，Motor 不另发虚拟推理请求。目录中的 [RAS monitor][ras] 则是面向大 EP 服务的外围参考脚本：它监测长期不可用并在支持的 Kubernetes 部署中重拉服务，Docker-only 模式仅记录异常后退出。它与实例内的虚拟推理探测作用位置和恢复时效不同。

这一类问题的判据是**新业务请求不再被派给故障实例**；有健康目标时再检查请求能否进入该目标，没有健康目标时应记录服务不可用。检测到异常只是输入证据；实例隔离与服务视图更新才改变请求去向。若健康信号错误，或实例虽已恢复进程却仍不能推理，单看监控告警和进程状态都会高估可靠性。

## 三、在途请求：重试与续推有不同语义

推理实例或传输链路在请求进行中失效时，Coordinator 会为可重试故障重新选择健康实例。故障发生在客户端收到响应体之前，可以用原请求重试；若流式请求已经向客户端输出内容，原请求重跑会产生重复前缀。MindIE Motor 的[请求重调度][request]在后一种情况下缓存输入 Token ID 和已输出 Token ID，构造续推请求，并扣减剩余生成预算。`reschedule_config.enable` 默认关闭，控制的是**已有可见输出后的 Token 续推**，并不等同于关闭首字前的原请求重试。[续推准入源码][request-check-code]、[续推改写源码][request-rewrite-code]

输出后的续推目前限于满足约束的 vLLM 文本流：Token ID 必须完整且连续，`n=1`，Chat Completions 还必须能安全转换成 Completions。工具调用、部分多模态输入、结构化输出和不提供所需 Token ID 的接口不满足这一条件。没有其他合适的健康实例、流已结束、重试次数耗尽或 Token ID 出现缺口时，Coordinator 应结束请求并返回错误，而不是继续拼接可能错位的内容。[请求重调度约束][request]

因此，“实例最终恢复”与“故障时那条请求完成”需要分别核查。前者可以通过重建实例实现；后者还取决于故障时请求所处阶段、协议语义、可用替代实例和续推证据。

## 四、实例容量：恢复、腾挪资源与引擎内减卡

当引擎进程退出或健康检查异常、原容器和 NodeManager 仍可达时，[故障引擎重启][relaunch]（功能目录中的“异常实例重启”）先尝试在原容器内重拉引擎。这条路径默认开启，实例在恢复期间不承接新请求。重启命令完成仍需等待模型加载、实例回到 `ACTIVE`、重新进入调度池，并以真实推理请求确认服务恢复。若原资源无法继续使用，[实例重调度][instance]依赖 Kubernetes 与 MindCluster 回收并重建完整实例；健康节点、NPU 数量及网络拓扑不满足要求时，新 Pod 可能停在 `Pending`，原有在途请求也不会因实例重建自动续完。

“缩P保D”和“DP 域缩容”分别解决**跨实例资源分配**与**实例内部局部故障**：

- [缩P保D][p2d]适用于 PD 分离中的特定 Decode 硬件故障。Motor 向部分 Prefill 实例下发停止命令，争取为 Decode 的重新调度腾出节点，同时至少保留一个 Prefill。它依赖 MindCluster 的资源调度；PR/DT 异构组网中释放 PR 节点无法用于重建 DT 上的 Decode。源码中的策略在停止命令获得成功响应后即可返回，**Pod 回收、节点释放和新 Decode 接流仍需分别确认**。[策略源码][p2d-code]
- [DP 域缩容][dp]让故障 DP rank 退出，幸存 rank 在不整实例重启的条件下以较小 DP 规模继续服务。Motor 收集证据、检查门禁、下发指令和更新服务视图；vLLM 执行 rank 移除、通信组重建及 EPLB 调整。Motor 确认幸存引擎的 FT 状态恢复 `HEALTHY` 后，实例进入 `SCALED_DOWN_RUNNING`，再尝试发布幸存 rank 的视图，并单独记录发布结果。[提交源码][dp-code] 当前说明限定 Atlas 800I A3、大 EP 多 DP、vLLM Decode/Union、外部负载均衡及特定量化和专家冗余配置；[特性矩阵][matrix]没有列出 SGLang 支持。

这说明调度框架可以选择故障处理策略并调整请求去向，但实例内部状态能否安全变化，取决于引擎提供的协议与实现。缩P保D的策略成功仅说明停止命令获得成功响应，后续要分别确认 Pod 回收、节点释放和新 Decode 接流。DP 域缩容则要确认幸存引擎恢复健康、服务视图发布成功，并以真实请求验证减卡后的服务。两条路径的验收对象不同。[缩P保D策略源码][p2d-code]、[DP 缩容提交源码][dp-code]

## 五、容量波动与控制面故障

流量突增时，[服务限流][rate]在 Coordinator 入口拒绝超额推理请求。内置 simple 模式按 Coordinator Worker 分别维护令牌桶，超限直接返回 HTTP 429；它没有提供一个天然的集群全局请求队列。[自动弹性扩缩容][auto]则由 Coordinator 汇总负载指标，交给指标适配器和 Kubernetes HPA，经 Infer Operator 或 RBG 后端调整 Prefill、Decode 等实例数；[手动扩缩容][manual]让运维人员直接调整实例数。扩容需要空闲 NPU 资源，新实例加载模型并建立缓存也有等待时间。限流处理当前过载，扩容改变后续容量，两者不保证每个到达的请求都成功。

上述动作还依赖 Controller 和 Coordinator 自身可用。[主备倒换][standby]分别为这两个组件使用 etcd 租约锁选主，故障后由备用 Pod 接管。倒换期间仍可能出现短暂请求失败，业务侧需要具备重试能力；etcd 可用性及主备跨节点部署也成为该方案的前提。

## 六、恢复成本、异常线索与数据保护

有些目录项提高恢复效率，却不改变故障时请求和实例的基本语义。[KV 池化迁移][kv]在实例重配置或主动缩容前，把 standalone MemCache 中可复用缓存前缀的所有权转给兼容的活跃实例；它不迁移正在生成的请求，超时或失败后仍继续退出流程，后续请求退化为重新 Prefill。[容器快照][snapshot]和 [D2D 权重加载][d2d]分别通过恢复运行状态、从已有同角色实例获取权重来缩短实例启动等待。当前特性矩阵将这三项列为 vLLM-Ascend 能力，具体部署方式及互斥条件还需按各自说明核对。[特性矩阵][matrix]

[精度检测][precision]和[请求耗时追踪][tracing]提供不同的异常线索。前者由 vLLM-Ascend Runtime Guard 检查重复输出、非有限 logits 等特定现象，Motor 汇总 Decode 指标并告警；官方同时提示误检与漏检，自动终止实例默认关闭且不推荐开启。后者通过 Trace 定位请求耗时，完整 Prefill/Decode 链路需要引擎配合；当前特性矩阵将该能力列在 vLLM-Ascend 下。两者都不能单独证明任意请求的结果正确。[数据混淆推理（PMCC）][pmcc]处理权重及输入数据保护，属于同一功能目录中的安全能力。

## 七、用于可靠性研究时如何判定结果

上述分类可以转成四个应分别记录结果的验证问题。它们是本文依据机制提出的研究判据，**不代表已对 MindIE Motor 做过这些实验**。

| 验证问题 | 应保留的结果证据 | 容易误认成成功的中间状态 |
| --- | --- | --- |
| 故障成员是否被排除 | 故障前后服务视图、实际路由目标和健康实例请求结果 | 已收到故障告警，但新请求仍进入故障成员 |
| 受影响请求是否完成 | 客户端完整响应、流式前缀连续性、错误和重试记录 | Coordinator 已发起重试，但无有效最终响应 |
| 有效容量是否保住或恢复 | 实例 `ACTIVE` 后的真实推理；减卡时幸存 rank、引擎 FT 状态及实际服务 | Pod `Running`、重启命令完成，或缩P保D策略返回成功 |
| 过载时服务是否受控 | 已接纳请求的错误与时延、429 拒绝行为、扩容后实际接流能力 | HPA 增加副本数，但新实例尚不能推理 |

对推理引擎可靠性而言，这个案例还明确了一条职责分界：调度层提供故障证据、隔离和请求改派，引擎内部负责并行成员变化后的计算与通信正确性。评估一种新的引擎可靠性能力时，需要同时验证这两侧的结果，不能仅凭某一侧的动作日志推断端到端恢复。

[repo]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/README.md
[matrix]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/supported_features.md
[overview]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/design/fault_tolerance/overview.md
[fault-manager-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/controller/fault_tolerance/fault_manager.py#L910-L921
[instance-manager-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/controller/core/instance_manager.py#L488-L508
[event-pusher-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/controller/core/event_pusher.py#L176-L202
[virtual]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/sim_inference.md
[ras]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/examples/features/fault_tolerance/ras_monitor/readme.md
[request]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/request_rescheduler.md
[request-check-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/coordinator/router/rescheduler/rescheduler.py#L139-L158
[request-rewrite-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/coordinator/router/rescheduler/rescheduler.py#L200-L293
[relaunch]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/engine_relaunch.md
[instance]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/instance_rescheduling.md
[p2d]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/scale_p2d.md
[p2d-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/controller/fault_tolerance/strategy/scale_p2d.py#L730-L782
[dp]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/dp_scale_down.md
[dp-code]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/motor/controller/fault_tolerance/strategy/engine_ft/dp_scaling/strategy.py#L455-L467
[rate]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/rate_limiting.md
[auto]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/scaling_deployment/auto_scaling.md
[manual]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/scaling_deployment/manual_scaling.md
[standby]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/fault_tolerance/standby.md
[kv]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/inference_scheduling/kv_cache_store/kv_migration.md
[snapshot]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/scaling_deployment/container_snapshot.md
[d2d]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/scaling_deployment/startup_acceleration.md
[precision]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/maintenance_testing_security/precision_detection.md
[tracing]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/maintenance_testing_security/tracing.md
[pmcc]: https://github.com/Ascend/MindIE-Motor/blob/869c8117ddbf8498ff19a369402bb5cc0ba0113b/docs/zh/user_guide/features/maintenance_testing_security/data_obfuscation.md
