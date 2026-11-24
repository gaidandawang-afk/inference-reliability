# 回归场景与验收条件

| 输入或故障 | 应观察到的行为 | 复核入口 |
|---|---|---|
| 第二条用例要求关闭 FT，显式模板启用了 FT；或后续用例引用未注册的操作 | 批次在启动第一台服务前报告具体用例和字段。会话记录中 `runs` 和 `environment` 都为空。 | [配置预检](../tests/test_profiles.py) |
| 同一端口先提交允许复用的用例，再提交独占故障用例，随后回到原配置 | 可复用样本取得同一服务 PID。独占样本无论判为 `false` 或 `null` 都不会将受损实例交给下一例；释放失败会阻止后续服务启动。 | [真实 Linux 进程序列](../tests/test_profiles.py) |
| noFT 状态端点因其他原因返回 503；或原流声称交付 400 个 token 却只有 399 个输出 ID | 前者在故障注入前被拦下，后者由原请求的终态判据识别。 | [noFT 反例](../../inference-reliability-benchmark/tests/test_noft_case.py) |
| 连续缩容模板标签正确但仅有 128 个冗余专家；或第二轮 DP0 的最后一个 token 被改写 | 容量前提不满足时没有 rank 收到信号；第二轮精度错误时 DP3 不会被杀。 | [三轮缩容反例](../../inference-reliability-benchmark/tests/test_continuous_scale_down.py) |
| SGLang 设置 scheduler 进程名，容器中有相同 rank 的其他服务 | 部署参数 `SPT_NOENV=1` 保留进程组归属标识。SGLang 从本组成员中选择 routed DP；Linux 在投递前复核成员身份。 | [部署模板](../deploy/templates/sglang/airr20/ft-pause-r128.yaml) · [Linux 进程测试](../tests/test_linux_environment.py) |
| 服务重启，端口上留有 TIME_WAIT 连接 | 启动前的 socket 检查允许复用已关闭的端口，有活动监听器时拒绝启动。 | [Linux 进程实现](../src/reliability_harness/_linux_scope.py) |
| 原服务就绪后，其端口由另一个进程组监听 | 受管目标的 HTTP 请求在实际 TCP 连接上核对服务端归属。外组服务收不到缩容、取消或流式生成请求。 | [网络实现](../src/reliability_harness/net.py) · [Linux 连接测试](../tests/test_linux_environment.py) |
| 释放过程中，最后一个成员在进程枚举与归属核验之间退出 | 查到进程组内已无活进程后记录 `remaining=0`。若组内仍有进程且无法确认归属，Harness 不投递信号，等待期满后报告释放错误。 | [释放实现](../src/reliability_harness/environment.py) · [真实进程组测试](../tests/test_linux_environment.py) |
| HTTP 503 的正文是文本，或含无法表示为有限 JSON 数字的值 | `harness.net.http_request` 保留状态码和原文；要求成功响应的拓扑操作报告读取失败。超时取消传递到异步 HTTP 连接。 | [网络操作测试](../tests/test_net.py) · [执行测试](../tests/test_execution.py) |
| 参数中含运行时引用，或输入的整数写作 `1.0` | 规划时检查已知部分，调用前校验完整参数；整数类型的任务参数和路由参数按其契约解释。 | [规划测试](../tests/test_planning_api.py) · [SGLang 操作测试](../tests/test_sglang.py) |
| 导出注册表后，调用方修改导出对象的 Schema 或实现标记 | 其他任务获得的绑定保留原契约与实现来源。 | [注册表回归](../tests/test_planning_api.py) |
| SSE 活动仍在运行时关闭会话，或资源首次释放失败 | 会话等已接收的用例和客户端活动收束，关闭异步生成器和线程池；保存释放失败以供再次关闭。 | [会话测试](../tests/test_planning_api.py) · [流式测试](../../inference-reliability-benchmark/tests/test_stream_case.py) |
| 命令在启动或关闭阶段失败，或输入的回放文件损坏 | 输出目录中的 `session.json` 保存会话错误和已取得的结果；回放命令指明版本或 Schema 问题。 | [CLI 回归](../tests/test_planning_api.py) |
| 信号发给错误的 rank，但 scheduler 总数仍符合预期 | 缩容用例检查信号回执、存活 rank 列表和公开拓扑，相关判据为假。 | [Benchmark 定向故障测试](../../inference-reliability-benchmark/tests/test_cases.py) |
| 基线推理返回 HTTP 200 和正确的路由 ID，却交付空 `output_ids` | `baseline_routed=false`，流程止于故障注入前。健康集群拒绝缩容用例在控制前后也检查实际交付的十个 token。 | [Benchmark 路由测试](../../inference-reliability-benchmark/tests/test_cases.py) |
| 19 个输入 token 加 1024 个请求输出 token 超过部署上限 1024 | SSE 错误正文令 `normal_terminal=false`，流程止于正常对照；HTTP 200 和 `[DONE]` 均可出现在此样本中。 | [真实失败样本](lab-s/initial/stream-explicit-cancel/result.json) |
