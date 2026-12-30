# dsh-kb 文档索引

产品说明与安装见根目录 [README.zh-CN.md](../README.zh-CN.md)（[English](../README.md)）。
本目录按「当前规范 / 研究记录 / 历史归档」维护；改代码或改 UI 前先读当前规范与测试约定。

## 当前规范

| 文档 | 内容 |
|---|---|
| [DESIGN.md](DESIGN.md) | 当前设计系统：视觉 token、页面骨架、文字与链接（强制）、可访问性与验收命令 |
| [TESTING.md](TESTING.md) | 测试怎么写：pytest、Playwright 验收脚本、静态规范闸门与提交前检查 |
| [TRACE.md](TRACE.md) | 检索追溯页：块模型、光线与原文定位 |
| [WIKI-SCHEMA.md](WIKI-SCHEMA.md) | LLM Wiki 的实体/页面 schema 与生成约束 |
| [WIKI-V3.md](WIKI-V3.md) | LLM Wiki v3：原文块生成/回验、事实有效期、缺口/冲突、来源笔记、运行账本与查询评估 |
| [GRAPH-VIZ.md](GRAPH-VIZ.md) | 图谱画布交互与性能设计（视觉 token 以 DESIGN.md 为准） |
| [ARCHITECTURE.html](ARCHITECTURE.html) | 写入 → 摄取 → 存储 → 读取 → 出口架构总览（2026-11-25，以代码为准） |

## 研究记录与取舍

| 文档 | 状态 |
|---|---|
| [GRAPH-WIKI.md](GRAPH-WIKI.md) | 2026-11-17 图谱 + LLM Wiki 调研与采纳清单；已落地，保留决策依据 |
| [STORAGE-MODEL.md](STORAGE-MODEL.md) | 2026-11-25 存储模型调研；v1.0 DB-first 已实施，当前 schema 以 `kb_store/schema.py` 为准 |

## 历史归档

| 文档 | 说明 |
|---|---|
| [CHANGELOG.md](CHANGELOG.md) | 设计系统与界面变更记录（v0.16 → 当前），含已退役的 Neural Studio 视觉存档 |
| [UI-IA-2026-12-02.md](UI-IA-2026-12-02.md) | v0.16.6 → v0.34.2 的信息架构与体验迭代日志 |
| [PRODUCT-REVIEW.md](PRODUCT-REVIEW.md) | v0.8.3 产品体验审计快照（历史） |
| [REF-awesome-llm-wiki.md](REF-awesome-llm-wiki.md) | 外部 Awesome LLM Wiki 清单快照（资料引用，不是项目规范） |
| [review-shots/](review-shots/) | 各轮界面验收截图（`72`–`74` 为 v0.36.2 无下划线真实 hover；`82`–`83` 为 v0.38 来源可信度，`84`–`86` 为 v0.39 Wiki v3，`97`–`106` 为 v0.40–v0.40.3 问答运营 / 召回评测 / 编译动作 / 互跳与移动端） |
