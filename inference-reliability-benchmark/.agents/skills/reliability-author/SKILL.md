---
name: reliability-author
description: 根据自然语言分轮编写或修改推理可靠性 Benchmark 用例 YAML，并验证判据。用户要求新增或调整部署时可编写 Harness 部署模板。只写用例时优先复用现有部署。
---

# Reliability Author

在 Benchmark 工作目录中编写用例 YAML。先读本仓库的[用例与观测](../../../doc/cases.md)和[作者工具入口](../../../agents/agent-reliability-author.md)，按配套 Harness 的用例协议和操作契约生成文件。先弄清用户要观测的行为或要启动的服务，查过现成文件和工具后，只问那些答案会改变产物的问题。保留已确认的选择，下一轮在同一份草稿上改。

## 选择工作范围

- 用户只要用例，直接编写用例。已有测试部署可供绑定与验证时复用它；即使暂时没有实机，也可以先编译和做受控验证。
- 生成新用例时，默认交付可直接传给 `reliability-benchmark validate` 和 `reliability-benchmark run` 的 YAML 草稿。外部路径可直接执行和计分。盲测、示范和临时试验的 YAML、结果及测试产物放在产品 Git 仓库外。用户明确要求正式收录时，才将用例加入 Benchmark 包并验证默认套件。
- 用户明确要求新增部署模板，或其**明确指定的测试环境**在模板库里没有匹配项时，才进入新增模板流程。比较实际启动参数、设备范围和目标端点；文件名只用于定位。用户指定修改一份模板时，编辑指定文件。
- 一套部署得分低、操作显示 `unavailable` 或运行故障不是另写模板的理由。保留用户选定的配置及实际判定。同一请求需要两种产物时，独立交付部署和用例。

## 编写部署

先读配套 Harness 的[环境管理规范](../../../../inference-reliability-harness/doc/environment-management.md)，从[正式模板目录](../../../../inference-reliability-harness/deploy/README.md)选择目标。双提交对照在本次运行目录派生两份输入，正式模板保留一份。

从用户给出的可用启动命令、站点模板或已有服务端点开始。核对受管启动还是连接已运行服务，据此填写 `launch.argv`、`launch.endpoint` 和 `ready`。涉及容器时确认当前支持的容器生命周期。设备数量不能单独推出引擎的并行布局。用户要求实例共存时，查清两者实际占用的设备、监听端口及引擎另行指定的通信端口。

直接写出模板并运行 `operations --template`。需要验证启动时，在指定 Linux 环境用该文件走正常的 Harness 入口，核对就绪、目标引擎或模型身份、用户关心的设备/参数以及受管实例释放。报告具体观测。没有实际启动的模板只报告已做的检查。

## 编写用例

先把自然语言落到可观察的对象、故障发生的时机和预期结果。举例说，“恢复”可能指原请求继续，也可能指后续新请求恢复。只有当两种理解仍都成立时才请用户选择。已有用例能表达需求时说明其覆盖范围，新需求才形成新用例。

1. 从当前构建导出的目录查 `operation_id`、`input_schema`、`output_schema`、`completion` 及 `implementation.kind`。优先使用已覆盖该动作的操作，例如关联本次控制请求并等待拓扑就绪。直接调用 HTTP 时先试能表达原需求的公共协议，并用实际响应核对字段。缺少相应契约时说明需要的输入和可观察输出；契约已定义、所选适配器尚未实现时保留测量目标并说明绑定状态。
2. 用 `tasks` 定义调用，用 `flow` 表达何时允许下一步执行，用 `criteria` 定义判定。按场景选择 `engine_policy`。用户用具体编号举例时，从实际观测中选择满足角色要求的成员。确实需要不同测试行为时，在用例内按观测选择分支。部署参数留在模板中。公共接口响应、客户端收到的数据和受管进程状态均可作为观测；遵守项目的外部日志禁用约束。
3. 普通用例省略 `metadata.scoring`，整体通过得一分；需要多个独立评分项时，在同一 YAML 的 `metadata.scoring.criteria` 列出已定义的判据名，保持非空且不重复。评分结构以本仓库的 [scoring.schema.json](../../../doc/scoring.schema.json) 为准，不修改 Python 或登记用例 ID。
4. 执行 `reliability-benchmark validate --template TEMPLATE CASE.yaml` 检查评分声明并调用真实 Harness 编译器。用 `reliability-benchmark run CASE.yaml --template TEMPLATE --output-dir NEW_DIR` 执行和计分。验证新判据时执行新用例，或取新 Plan 的 `criteria` 对已有事实求值。至少构造一个行为正确的样本和一个只改关键事实的反例，例如 HTTP 状态保持 200、响应交给了错误的请求；核对具体判据为 `false`，并检查对应评分项为零。注入或恢复有前置条件时同时核对实际执行顺序。归档后可用 `replay` 检查同一记录的可复算性。

交付文件、运行入口、已验证的事实和剩余限制。受控反例注明改变了什么，真实引擎发生的故障给出相应运行记录。
