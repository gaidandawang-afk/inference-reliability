# 推理引擎可靠性 Benchmark

本仓库包含可靠性测试执行框架 Harness、定义用例与评分的 Benchmark，以及推理引擎系统可靠性调研报告。两个 Python 项目独立打包，通过统一用例协议协作。

| 目录 | 职责与入口 |
|---|---|
| [inference-reliability-harness](inference-reliability-harness/README.md) | 部署环境、操作执行、请求负载、资源采样与控制、结果归档及判据重放。 |
| [inference-reliability-benchmark](inference-reliability-benchmark/README.md) | 可靠性用例、判据和评分声明，以及自然语言用例编写工具。 |
| [docs/research](docs/research/README.md) | 系统可靠性调研报告及其引用的候选用例材料。 |

## 安装与使用

需要 Python 3.10 或更新版本。在仓库根目录执行：

```sh
python -m pip install ./inference-reliability-harness ./inference-reliability-benchmark
reliability-benchmark list
```

真实引擎测试在准备好模型、设备和目标服务的 Linux 环境运行。部署模板、镜像配方及其依赖见 [部署目录](inference-reliability-harness/deploy/README.md)。选择与实际环境相符的模板后执行：

```sh
reliability-benchmark run --template /path/to/deployment.yaml --output-dir results/suite
```

默认套件包含 25 个用例、42 个评分项，覆盖进程故障、外部资源约束、请求生命周期和持续运行。普通用例按整体结果计一分，多项计分用例由 `metadata.scoring.criteria` 声明各评分项。[用例与评分](inference-reliability-benchmark/doc/cases.md) · [资源约束与持续运行判据](inference-reliability-benchmark/doc/pressure-soak.md)

## 架构与实现

- [Harness 工程文档索引](inference-reliability-harness/doc/README.md)
- [总体架构](inference-reliability-harness/doc/architecture.md) · [实现导读](inference-reliability-harness/doc/implementation.md)
- [模块、类型与操作接口（HTML）](inference-reliability-harness/doc/class-diagrams.html) · [实际执行路径（HTML）](inference-reliability-harness/doc/sequence-diagrams.html)
- [统一用例协议](inference-reliability-harness/doc/case-protocol.md) · [机器可读 Schema](inference-reliability-harness/doc/case.schema.json)
- [用例编写工具](inference-reliability-benchmark/.agents/skills/reliability-author/SKILL.md)

HTML 文档可下载后在浏览器打开。修改任一项目之前，阅读该项目的 `AGENTS.md` 及其要求的设计规范。

## 实机验证材料

两个项目的 `validation/` 跟踪验收报告、验证脚本和 YAML 输入。GPU 验收原始观测、运行日志、压缩归档和安装包保留在本地，通过 `.gitignore` 排除；报告中指向这些原始材料的链接需要配套本地归档才能访问。仅保留 C3 单元测试必需的约 46 KB 受控响应夹具。每份报告对应其注明的安装包、部署、用例与判据，历史分数不代表其他版本或部署的结果。

- [vLLM #6586 问题提交与修复提交对照](inference-reliability-benchmark/validation/c3-stream/issue-6586/2026-11-19/README.md)
- [外部资源约束 Linux/GPU 验收](inference-reliability-benchmark/validation/external-resource/2026-11-23/README.md)
- [持续运行 Linux/GPU 验收](inference-reliability-benchmark/validation/sustained-load/2026-11-23-calibrated/README.md)
- [持续负载判据校准实测](inference-reliability-benchmark/validation/sustained-load/2026-11-23-calibrated/calibration.md)
- [Harness 验证索引](inference-reliability-harness/validation/README.md)
