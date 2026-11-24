# 推理引擎可靠性 Harness

从自然语言生成用例时，在配套 Benchmark 仓库中打开 Codex，使用该项目的 [reliability-author](../inference-reliability-benchmark/.agents/skills/reliability-author/SKILL.md)。Harness 的[部署模板与字段说明](deploy/README.md)供部署方和用例作者使用。

Benchmark 提交 YAML，用 `tasks` 选择操作、`flow` 安排调用、`criteria` 检查结果。Harness 保存每次实际执行的输入、输出和判据值。用例作者在本机安装 Python 3.10 或更新版本后，可从源码目录导出操作目录并校验随仓示例。

```sh
python -m pip install .
reliability-harness operations > operations.json
reliability-harness validate doc/rank-status.case.yaml
```

示例校验输出为 `FT-status-after-rank-signal: 4 tasks, 4 operations`。用例先用 `rank.schedulers` 枚举进程。至少有两个可识别的逻辑 rank 时，它选择编号最大的一个，确认 `ft.status` 为 `healthy` 后，用 `rank.kill_group` 向该 rank 的全部受管 worker 投递信号。用例保留其余 rank，随后从 FT 接口读取被选 rank 的状态。若 `ft.wait_status` 在期限内仍读到 `healthy`，则 `target_became_dead` 为假。只有一个逻辑 rank 时，`has_surviving_peer` 为假，流程跳过故障注入。[完整 YAML](doc/rank-status.case.yaml) · [操作参数、输出与完成条件](doc/modules/operations.md) · [判据编写准则](doc/GOD.md)

要直接检查 HTTP 状态码和响应正文，用例可以调用 `harness.net.http_request`。例如，状态端点返回 HTTP 200 时，还可以检查 `body.engines` 的条目数是否等于 `body.total_engines`。[可执行的 HTTP 用例与操作库](doc/modules/operations.md) · [从 YAML 到执行记录](doc/implementation.md)

以下命令在 Linux 宿主机运行示例。这里选用的 `deploy/templates/sglang/airr20/ft-pause-r128.yaml` 在指定容器和四张 GPU 上启动 SGLang。换用其他部署时，传入对应的模板；用例按当次 `rank.schedulers` 返回的成员选择目标。该例需要新的服务实例；作为首例时直接取得刚启动的实例。

```sh
reliability-harness run --template deploy/templates/sglang/airr20/ft-pause-r128.yaml --case doc/rank-status.case.yaml --output-dir runs/rank-status-01
reliability-harness replay runs/rank-status-01/01-rank-status.case.json
```

结果中的 `record.runs.after[0].output.status` 是最后一次观察到的状态，`record.criterion_results.target_became_dead.value` 是对应判据值。Benchmark 读取三值 `verdict` 并结合 `record.error` 决定如何统计。[用例与结果协议](doc/README.md)

一次运行按提交顺序执行所有 `--case`。部署方选定 `--template`，省略时使用随包的 SGLang 本机默认模板。Harness 在第一例开始前校验全部计划并初始化目标。`require_ready` 可复用就绪实例，`restart` 和 `isolated` 从同一部署配置取得新实例。每例保存独立结果，`session.json` 记录模板路径、内容摘要和各例实际使用的进程组；某例的 `false` 或 `null` 随结果交给 Benchmark，后例继续执行。[模板与多例运行命令](deploy/README.md) · [测试与实机证据](validation/README.md)
