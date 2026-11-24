# 推理引擎可靠性 Harness 工程设计

部署方为整次运行选择一份启动模板。每份 `case.yaml` 定义要执行的操作、流程、判据及 `engine_policy`。Harness 在第一例之前取得待测对象，在需要新实例时重用同一套启动参数。每例交付 `{record, verdict}`，结果与会话由 `record.deployment` 和 `run_id` 关联。[批次接口](modules/api.md) · [操作目录](modules/operations.md) · [安装与运行](../README.md)

## 设计文档

按源码检查实现可从 [实现导读](implementation.md) 开始，其中包含资源限制、持续负载和故障恢复的实际执行路径；[负载组件](modules/load.md) 与 [资源控制和采样](modules/resources.md) 给出完整职责及字段。

| 读者要回答的问题 | 依据 |
|---|---|
| 当前实现有哪些类、模块接口与 operation？一次运行如何走过这些接口？ | [模块、类型与操作接口](class-diagrams.html)列出当前 Python 签名、绑定、完整 Schema 和源码位置。[实际执行路径](sequence-diagrams.html)追踪会话、用例构建、调度、负载、资源、故障操作及归档复算。 |
| 写用例、设计 operation 或评审判据时应遵守哪些原则？ | [Harness 用例与实现准则](GOD.md)说明如何用反例检验判据，以及哪些观测可以用于可靠性测试。 |
| 需要交付哪些可观察行为，怎样判断实现满足需求？ | [软件需求规格](requirements.md)列明 R01–R08 及各自对应的验证项目。 |
| 系统边界在哪里，模块之间怎样传递计划、目标和记录？ | [总体架构](architecture.md)按 arc42 §1–§12 组织。§5、§6 给出静态与运行时视图。§7、§9 说明 Linux 部署和控制流、判据、目标使用权的边界。 |
| Windows 工作站、Linux 宿主机和引擎容器分别运行什么？ | [Linux 部署](deployment.md)给出请求来源、受管进程作用域和结果归档位置，并说明同宿主部署的适用范围。 |
| Benchmark 应如何构造一份可校验的用例？ | [用例协议](case-protocol.md)定义字段、控制流、引用和布尔表达式，[case.schema.json](case.schema.json)给出机器可读结构。 |
| 六个模块各自怎么实现，怎样与相邻模块对接？ | [模块详细设计](modules.md)包含六份模块规格及模块间的数据交接。[接口与数据设计](interface-design.md)规定共享记录的布局，机器可读定义见 [result.schema.json](result.schema.json)。 |
| 如何从已安装的用例追到实际 Python 函数及返回值？ | [Harness 实现导读](implementation.md)沿压力、持续负载和缩容用例追踪入口、绑定、调度和逐项判据，从记录字段定位每次观测。 |
| 什么证据能说明 Harness 正确执行了用例？ | [验证与验收设计](verification.md)列明 V01–V09 的测试输入、独立观察手段、预期和适用的部署条件。 |

[Harness 设计准则](design-rules.md) · [环境管理规范](environment-management.md) · [部署模板目录](../deploy/README.md)

## 部署与证据

Linux 适配器可在宿主机或借用的运行中容器内管理服务进程组。只连接端点可用 `require_ready`，`restart`、`isolated` 和进程级故障操作需要受管服务。[默认模板](../deploy/templates/sglang/local/default.yaml) · [实验机模板及依赖](../deploy/README.md)

归档中的一次缩容测量使用四路 SGLang 部署，保存了定向生成的响应、控制回执、按请求 ID 关联的终态、受管进程组状态和会话释放结果。读取 `schema_version` 可识别用例语法，读取 `record.record_version` 可识别复算格式。核对某次结果时，使用该次归档的构建、输入、独立观测和判据。[缩容观测与复算命令](verification.md) · [测试与实机验收索引](../validation/README.md)

## 文档选型依据

采用生命周期框架组织需求、设计、构建、验证与交付，按项目规模合并能够共同维护的信息项。项目实施和验收依据分别落在上表列出的交付物中。[ISO/IEC/IEEE 12207:2026](https://www.iso.org/standard/90219.html) · [ISO/IEC/IEEE 15289:2019](https://www.iso.org/standard/74909.html) · [IEEE SWEBOK v4](https://ieeecs-media.computer.org/media/education/swebok/swebok-v4.pdf)

需求及其追踪参考 [ISO/IEC/IEEE 29148:2018](https://www.iso.org/standard/72089.html)。架构描述的范围参考 [ISO/IEC/IEEE 42010:2022](https://www.iso.org/standard/74393.html)，以 [arc42](https://arc42.org/overview/) 组织视图。验证规格和执行记录的组织参考 [ISO/IEC/IEEE 29119-3:2021](https://www.iso.org/standard/79429.html)。ISO 文献依据其公开说明引用。
