# 设计文档索引

先按领域定位现行契约。权限以服务端复验为准，页面入口和可调用接口分别描述。操作步骤、历史性能和验证结果分开维护。

## 身份、权限与安全

- [用户／租户管理与开发登录](user-management-login.md)
- [JWT 登录](jwt-login.md)
- [用户唯一租户归属](one-tenant-per-user.md)
- [短信注册与登录](sms-registration-login.md)（含可选注册邀请码）
- [隐私政策与个人信息申请](privacy-notice.md)
- [安全审计日志](security-audit-log.md)
- [投诉举报与反馈](reports.md)
- [站点备案展示](compliance-notice.md)

## 模型、执行与恢复

- [数据库模型目录与供应商配置](custom-models.md)
- [Agent 运行控制与用量观测](agent-runtime-controls.md)
- [授权工具目录与按需选择](on-demand-tool-pool.md)
- [聊天执行投影与快照契约](execution-projection.md)
- [用户决策 HITL](user-input-hitl.md)
- [环境变量与聊天准备缓存](environment-and-preparation.md)
- [DeepSeek 联网搜索与网页读取](deepseek-web-tools.md)
- [Langfuse 调用链监控](langfuse-tracing.md)

## 资源与持久文件

- [用户 Skill 与 MCP 资源管理](user-skills-and-mcp.md)
- [Skill 生命周期与一致性](skill-lifecycle.md)
- [内置教程与聊天安装 Skill](chat-skill-install.md)
- [聊天生成 Skill](chat-skill-creation.md)
- [MCP 两层配置与 JSON 单向导入](mcp-two-layer.md)
- [聊天安装与更新 MCP](chat-mcp-install.md)
- [用户持久文件与代码升级](persistent-user-files.md)
- [会话与项目工作区](conversations-and-project-workspaces.md)
- [对话产物与 HTML 预览](conversation-artifacts.md)
- [会话／项目文件浏览器](workspace-file-browser.md)

## 知识库、附件与任务

- [个人与共享知识库设计](knowledge-base.md)
- [聊天附件上传设计](chat-attachments.md)
- [普通聊天附件上传与处理](chat-attachment-processing.md)
- [定时任务](task-center.md)
- [定时任务的当前资源与执行保护](task-resources-and-execution-guards.md)

## 页面、消息与交互

- [前端视觉一致性](ui-consistency.md)
- [MelonClaw 浅蓝登录页](melonclaw-login-page.md)
- [常驻全局导航](global-navigation.md)
- [侧栏项目与会话管理](sidebar-resource-management.md)
- [Agent 执行过程展示](agent-execution-display.md)
- [长任务状态与停止反馈](long-task-feedback.md)
- [聊天错误恢复与发送前反馈](chat-error-recovery.md)
- [聊天确认与问题卡](chat-interaction-cards.md)
- [聊天结果组件](chat-result-components.md)
- [MelonClaw GenUI 实施设计（v3.0）](genui.md)
- [聊天语音输入](speech-input.md)
- [朗读助手回复](speech-read-aloud.md)

## 操作手册与可复用验收

- [安全自评与监管协查](security-assessment-operations.md)
- [定时任务简化验收](task-center-acceptance.md)
- [语音识别与合成测试用例](speech-test-cases.md)

## 部署与证据

- [部署与备份](../deployment.md) · [数据库切换与回退](../database-cutover.md) · [配置来源](../configuration.md)
- [历史决策和执行记录](../exec-plans/README.md) · [知识库设计史](../exec-plans/completed/2026-11-17-knowledge-design-history.md) · [系统复验](../exec-plans/completed/2026-12-13-phase6.md) · [Phase 6 回归修复](../exec-plans/completed/2026-12-14-phase6-regression.md)
- [当前质量](../QUALITY_SCORE.md) · [未解决问题](../exec-plans/tech-debt-tracker.md)

每篇现行设计保留一个直接入口。新增或移动时同步知识地图及所有链接。可复用场景描述环境、输入与期望，带日期的结果归执行记录。候选不可写成已上线能力。
