# GenUI 收尾与隔离验收

状态：已完成（2026-12-12）  
开始日期：2026-12-12

## 目标与背景

按[当前契约](../../design-docs/genui.md)收紧边界，验证真实持久化与浏览器行为。

## 步骤与验收标准

- [x] 修复清洗、状态追加、指令与数值边界。运行共享夹具和工程检查。
- [x] 临时 PostgreSQL 验证建库、升级回滚与重放、并发、恢复和监控。
- [x] 使用合成数据验证真实模型与浏览器交互，单独记录确定性测试和未触达场景。

## 决策日志与风险

2026-12-12 使用私有临时实例，禁止对业务库执行迁移。外部模型依赖现有可用配置，测试记录不保留凭据。

2026-12-12 私有 Unix socket 上的临时 PostgreSQL 18 启用 pgvector。空库初始化完成，定向后端 51 项通过，含事务回滚、并发升级和重复登记检查、同请求与不同请求并发提交、重放、恢复和内存追踪导出。

2026-12-12 清洗覆盖供应商副本与错误字段，整卡按最坏展开累计 128 步，浏览器拒绝超过 20 项的追加。前后端共用数值夹具。已完成[浏览器十项场景记录](2026-12-11-genui-browser-qa.md)，据实测补充工具用法、保留同步时的控件状态、提供刷新后的待确认同步按钮。

关闭测试 Web 后，仅在隔离库副本还原缺少 ui_specs 的结构并移除该步登记。连续两次运行 `uv run melonclaw-db-update`，首次应用 `20261211_chat_message_ui_specs`，第二次无更新。原 20 条消息均保留且新列均为默认空数组，升级记录一条。

首次含 PostgreSQL 的全量测试暴露短信回滚用例未计入迁移预建的 default 租户。修正测试预期，未改短信业务逻辑。前端生产构建通过，GenUIBlock 和 ResultChartCanvas 分包分别为 222.49 kB 和 546.79 kB，图表分包仍有体积警告。追踪验证使用内存导出器，未向外部 Langfuse 发送数据。

## 最终检查与范围外发现

`scripts/check.sh` 退出码 0。前端 525 项通过。后端 1440 项通过、25 项跳过、2 项既有预期失败（后台流清理），另有 27 个子测试通过。GenUI 数据库恢复与升级测试已实际执行。

25 项跳过中，3 项为需要显式开启的 Langfuse 实网测试，22 项为知识库用例要求隔离库名含 test。另建符合要求的隔离库执行 `uv run pytest -q tests/test_knowledge*postgres.py`，21 项通过，1 项失败。`tests/test_knowledge_search_postgres.py::test_open_text_limits_offsets_and_retained_published_history` 在打开上下文时报 UndefinedColumnError。HEAD 与工作区的 `repository/knowledge_search.py` 均引用缺失的 c.document_id。已另记技术债，未更改该业务逻辑。
