scope: 在本项目中编写和验证 Harness 部署模板与 Benchmark 用例

# 作者工具入口

从 Benchmark 仓库开始。安装本项目及配套 Harness，使编译器可以发现 Benchmark 注册的操作。用例与验收标准由本项目维护，Harness 提供[用例编写准则](../../inference-reliability-harness/doc/GOD.md)、协议、执行器和部署模板。以下源码链接按两个仓库并排检出组织；其他布局使用当前工作区的对应源码或已安装构建。

author 是编写用例的 skill 与操作指引，使用 Harness 的统一语言，不维护独立模板语法或解析器。四类用例的共同定义与文档入口见[用例与观测](../doc/cases.md#统一用例协议与作者入口)。

| 任务 | 输入与正常入口 |
|---|---|
| 选择或增加部署 | 读取 Harness 的[模板库](../../inference-reliability-harness/deploy)及[字段说明](../../inference-reliability-harness/deploy/README.md)。站点专用模板也可以位于用户指定目录。执行 `reliability-harness operations --template TEMPLATE` 同时检查模板加载、适配器和操作目录。 |
| 编写用例 | 读取[现有用例](../src/reliability_benchmark/cases)、Harness 的[用例协议](../../inference-reliability-harness/doc/case-protocol.md)与[Schema](../../inference-reliability-harness/doc/case.schema.json)。用 `reliability-benchmark list` 及 `reliability-benchmark show CASE_ID` 查看本次安装实际提供的用例。 |
| 编译并尝试 | `reliability-benchmark validate --template TEMPLATE CASE.yaml` 检查评分声明并离线构建。需要执行和计分时运行 `reliability-benchmark run CASE.yaml --template TEMPLATE --output-dir NEW_DIR`。两条命令也接受包内用例 ID；外部 YAML 无需正式收录即可执行和计分。 |
| 正式收录 | 用户明确要求加入套件时，将文件放入 Benchmark 的 `src/reliability_benchmark/cases/<id>.yaml`，文件名与 `id` 对应。该目录内的用例会自动进入默认评分清单。从重新构建的 wheel 或可编辑安装中核对 `show CASE_ID`，用 `reliability-benchmark run CASE_ID --template TEMPLATE --output-dir NEW_DIR` 获取该次评分。 |
| 声明评分项 | 普通用例省略 `metadata.scoring`，按整体 `verdict` 计一分。多项计分在同一 YAML 的 `metadata.scoring.criteria` 列出判据名，每项一分；列表必须非空、不重复，名称须存在于 `criteria`。结构定义见 [scoring.schema.json](../doc/scoring.schema.json)。核对 `score.json` 的分母、逐项结果及缺项零分，无需修改 Python。 |
| 检查结果 | 按 `session.json` 定位用例的 `record.runs`、`record.criterion_results` 和 `verdict`。执行 `reliability-harness replay RESULT.json` 使用归档内的判据。 |
