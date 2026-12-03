# 推理引擎系统可靠性调研

[打开调研报告 HTML](推理引擎系统可靠性Benchmark_调研报告.html)。下载本目录后，在浏览器打开该文件即可阅读；正文样式和图形内嵌，无需构建。

HTML 报告介绍系统可靠性研究脉络、工业保护机制、评测工具和 Benchmark 定位。正文中行业资料截至 2026 年 11 月 6 日，工具资料截至 11 月 12 日，项目实现状态截至 11 月 16 日。项目的当前接口、部署和执行方式以 [Harness](../../inference-reliability-harness/README.md) 与 [Benchmark](../../inference-reliability-benchmark/README.md) 文档为准。

[MindIE Motor 的推理服务可靠性：调度框架视角](mindie-motor-scheduler-reliability.md)按服务承诺与控制权分析请求连续性、故障实例恢复、容量保障及其适用边界。

`candidates/` 保留报告引用的候选用例、[C3 候选说明](candidates/c3-first-round/C3_常规服务操作候选.html)及验证脚本。它们属于历史研究材料，其中的旧模板路径和候选判据不能代替当前安装包中的正式入口。`evidence/` 中的原始记录与压缩归档仅在本地保留，不进入 Git；页面中的对应证据链接需要配套本地归档。
