# 请求生命周期循环验证

`c4-generation-resource-soak` 与 `c4-disconnect-resource-soak` 两条正式用例的负载、公开观测、资源预算和持续时间配置见[用例说明](../../doc/pressure-soak.md)。默认时长为 120 秒，验证范围为短跑执行链与声明的资源增量预算。C2 定义为外部资源极限或约束下的持续服务，固定背景请求流只承担施测负载，候选用例待实现。

[2026-11-20 实机验收记录](2026-11-20/README.md)保留当时提交的四条用例、每轮观测、实际时长、部署输入、安装包和释放检查；其中 SGLang 四例通过，vLLM 两条生命周期用例通过。vLLM 首次 ready 前退出也单独保留，原因未确认。

## 受控观测

[verify_controlled.py](verify_controlled.py) 执行两条生命周期用例，各导出正常执行及一个最小反例。执行器运行真实 Plan；流、指标、资源和时钟操作使用明确标记的 `mock` 绑定，模拟时钟每次推进 60 秒。这些记录不构成真实时间或 GPU 压力证据。每次导出使用新的 `--output-dir`；已有 [verification.json](controlled/verification.json) 与 [records.zip](controlled/records.zip) 保留当时四条用例的原始受控记录。

| 用例 | 反例的唯一行为变化 | 识别判据 |
|---|---|---|
| 两条生命周期用例 | 中间资源样本比基线多 17 个 FD，末尾已恢复；所有推理仍正常。 | `resource_budget=false`。 |

反例同步修改同一观测在调用、尝试和轮次记录中的副本。所有记录通过结果 Schema 校验及离线重放。[生成程序](verify_controlled.py)

回归测试另外覆盖时长少一秒、资源样本缺失以及进程身份变化；缺失中间采样不能得到通过。[判据测试](../../tests/test_pressure_soak_cases.py)

## 实机入口

安装 Harness 和 Benchmark wheel，在已准备目标容器与模型的 airr20 上执行：

```sh
python validation/pressure-soak/run_cases.py --engine sglang --output-dir /tmp/sglang-pressure-soak
python validation/pressure-soak/run_cases.py --engine vllm --output-dir /tmp/vllm-soak
```

SGLang 使用正式两卡模板；vLLM 使用修复提交的 PP=2 模板，将设备分配为 GPU 6、7。两侧都显式选择上述两条生命周期用例，先检查推理、公开指标、重启后推理和释放，再在独立会话执行选定用例。程序保存安装路径、包版本、用例和部署摘要、操作目录及正常 CLI 输出。设备分配需要在提交前核对。
