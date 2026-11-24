# Benchmark 用例协作约定

选择、新建或调整 Harness 部署前，必须先读配套 Harness 的[设计准则](../inference-reliability-harness/doc/design-rules.md)与[环境管理规范](../inference-reliability-harness/doc/environment-management.md)，从[部署目录](../inference-reliability-harness/deploy/README.md)选取模板。

以自然语言新增或修改用例时，使用本项目的 [reliability-author](.agents/skills/reliability-author/SKILL.md)。编写用例时优先复用已有部署模板。

编写或评审用例前，阅读配套 Harness 仓库的 [doc/GOD.md](../inference-reliability-harness/doc/GOD.md)。先从将要使用的构建运行 `reliability-harness operations`，用导出的参数、返回 Schema 和完成条件编写 YAML。对于保留原始引擎正文的字段，还要核对实际公开响应。

提交用例时用 `reliability-benchmark validate` 核对评分声明并调用 Harness 编译器检查绑定，再给出至少一个调用正常返回、目标行为却错误的结果，说明哪一条判据识别了它。多项计分在用例的 `metadata.scoring.criteria` 声明，不在 Python 中登记用例 ID。真实引擎上的结论须能定位到相应部署和本次运行记录。
