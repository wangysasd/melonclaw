# Phase 5 生产构建网络采样

2026-12-13。Chromium 156.0.8078.4，1440 × 900，每个场景创建独立浏览器上下文，直接请求本机静态服务器上的生产 dist。使用 Playwright 在浏览器拦截 API 并返回合成响应。静态正文来自网络，没有启用 HTTP 压缩。各场景运行三次。首屏在 networkidle 后等待 1 秒，操作后再等待 networkidle 和 1.2 秒。对比口径见 [Phase 1](2026-12-12-phase1.md)。

登录返回未授权。空工作台是无管理权限、无切换入口、无模型、无项目和会话的普通用户。其他场景给同一用户一个可用文本模型。聊天通过输入框发送，完成帧使用对应版本的协议返回相同的简短回复。拓展首次打开技能页。PDF 通过拖放进入，分别为单页 431 B 和三页 671 B，上限 2 页，单页进入上传后模拟服务端 413，超页在本地拒绝。

下表给出静态路径数、响应正文合计、PerformanceResourceTiming 与导航 transferSize 合计、API 请求次数的中位数。请求名录按路径列出三次观测的最小至最大次数。静态路径数按不同响应 URL 去重，响应来自 context 的 response 事件，包括 worker。transferSize 是浏览器观测值，含协议开销，不能当作线上压缩传输量。API 只计请求数。

| 阶段 | 场景 | 静态路径 | 正文 B | transferSize B | API |
|---|---|---:|---:|---:|---:|
| 5A 前 | 匿名登录 | 5 | 1,923,845 | 1,925,345 | 2 |
| 5A 前 | 空工作台 | 18 | 1,892,935 | 1,898,335 | 10 |
| 5A 前 | 首次聊天 | 25 | 1,902,129 | 1,909,629 | 18 |
| 5A 前 | 首次拓展 | 27 | 1,895,928 | 1,904,028 | 11 |
| 5A 前 | 单页 PDF | 24 | 3,418,217 | 3,425,417 | 15 |
| 5A 前 | 超页 PDF | 24 | 3,418,217 | 3,425,417 | 14 |
| 5D 前 | 匿名登录 | 5 | 1,924,468 | 1,925,968 | 2 |
| 5D 前 | 空工作台 | 18 | 1,893,558 | 1,898,958 | 10 |
| 5D 前 | 首次聊天 | 25 | 1,902,752 | 1,910,252 | 18 |
| 5D 前 | 首次拓展 | 27 | 1,896,551 | 1,904,651 | 11 |
| 5D 前 | 单页 PDF | 24 | 3,418,840 | 3,426,040 | 15 |
| 5D 前 | 超页 PDF | 24 | 3,418,840 | 3,426,040 | 14 |
| 完成版 | 匿名登录 | 5 | 880,632 | 882,132 | 2 |
| 完成版 | 空工作台 | 19 | 1,495,146 | 1,500,846 | 10 |
| 完成版 | 首次聊天 | 27 | 1,504,591 | 1,512,691 | 18 |
| 完成版 | 首次拓展 | 30 | 1,516,635 | 1,525,635 | 11 |
| 完成版 | 单页 PDF | 26 | 3,020,679 | 3,028,479 | 15 |
| 完成版 | 超页 PDF | 25 | 3,020,428 | 3,027,928 | 14 |

## 请求名录

每组数字从左至右依次对应匿名登录、空工作台、首次聊天、首次拓展、单页 PDF、超页 PDF。短横线表示整组无请求。列出路径，不记录查询值、请求头或用户数据。

| 请求路径 | 5A 前 | 5D 前 | 完成版 |
|---|---|---|---|
| `/` | 1 1 1 1 1 1 | 1 1 1 1 1 1 | 1 1 1 1 1 1 |
| `/api/attachments/capabilities` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/api/auth/config` | 1 1 1 1 1 1 | 1 1 1 1 1 1 | 1 1 1 1 1 1 |
| `/api/auth/session` | 1 1 1 1 1 1 | 1 1 1 1 1 1 | 1 1 1 1 1 1 |
| `/api/conversations` | 0 2 5 2 3 3 | 0 2 5 2 3 3 | 0 2 5 2 3 3 |
| `/api/conversations/c1/artifacts` | 0 0 2 0 1 1 | 0 0 2 0 1 1 | 0 0 2 0 1 1 |
| `/api/conversations/c1/attachments` | 0 0 0 0 1 0 | 0 0 0 0 1 0 | 0 0 0 0 1 0 |
| `/api/conversations/c1/messages` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/api/knowledge-bases` | 0 1 3 1 3 3 | 0 1 3 1 3 3 | 0 1 3 1 3 3 |
| `/api/models` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/api/projects` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/api/skills` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/api/skills/manage` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/api/status` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/ResourceView-5i3N9bjE.js` | — | — | 0 0 0 1 0 0 |
| `/assets/Workspace-CEEUdPQY.js` | — | — | 0 1 1 1 1 1 |
| `/assets/Workspace-OMaLDu0D.css` | — | — | 0 1 1 1 1 1 |
| `/assets/WorkspaceHeader-CHHCcERv.js` | — | — | 0 0 0 1 0 0 |
| `/assets/brand/melonclaw-login-glass.webp` | 1 0 0 0 0 0 | 1 0 0 0 0 0 | 1 0 0 0 0 0 |
| `/assets/brand/melonclaw-mark-transparent.webp` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/brand/melonclaw-word-transparent.webp` | 1 1 1 1 1 1 | 1 1 1 1 1 1 | 1 1 1 1 1 1 |
| `/assets/icons/alarm-clock.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/arrow-up.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/blocks-filled.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/blocks.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/book-open.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/brain.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/chevron-down.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 0–1 1 1 1 1 |
| `/assets/icons/chevron-right.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/circle-check.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/copy.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/file-text.svg` | 0 0 0 0 1 1 | 0 0 0 0 1 1 | 0 0 0 0 1 1 |
| `/assets/icons/folder.svg` | 0 1 1 1 1 1 | 0 0–1 1 1 1 1 | 0 0–1 1 1 1 1 |
| `/assets/icons/home-filled.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/home.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/knowledge-books.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/loader-circle.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 0 1 0 0–1 0–1 |
| `/assets/icons/message-circle-plus.svg` | 0 1 1 1 1 1 | 0 0–1 1 1 1 0–1 | 0 0–1 1 0–1 1 1 |
| `/assets/icons/message-circle.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/mic.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/panel-left.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 0–1 | 0 1 1 1 1 1 |
| `/assets/icons/panel-right.svg` | 0 1 1 1 1 1 | 0 0–1 1 1 1 0–1 | 0 0–1 1 1 1 1 |
| `/assets/icons/plug.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/plus.svg` | 0 1 1 1 1 1 | 0 0–1 1 0–1 1 1 | 0 0–1 1 0–1 1 1 |
| `/assets/icons/refresh-cw.svg` | 0 0 0 1 1 1 | 0 0 0 1 1 1 | 0 0 0 1 1 1 |
| `/assets/icons/search.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/shield-check.svg` | 0 1 1 1 1 1 | 0 1 1 1 1 1 | 0 1 1 1 1 1 |
| `/assets/icons/square.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/terminal.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/upload.svg` | 0 0 0 1 0 0 | 0 0 0 1 0 0 | 0 0 0 1 0 0 |
| `/assets/icons/volume-2.svg` | 0 0 1 0 0 0 | 0 0 1 0 0 0 | 0 0 1 0 0 0 |
| `/assets/icons/x.svg` | 0 0 0 0 1 1 | 0 0 0 0 1 1 | 0 0 0 0 1 1 |
| `/assets/index-B2MPZeMf.css` | 1 1 1 1 1 1 | — | — |
| `/assets/index-B8Ewzwdh.js` | 1 1 1 1 1 1 | — | — |
| `/assets/index-Clq46ClT.css` | — | — | 1 1 1 1 1 1 |
| `/assets/index-D5SjFsDg.js` | — | 1 1 1 1 1 1 | — |
| `/assets/index-DV6ENiYe.js` | — | — | 1 1 1 1 1 1 |
| `/assets/index-Ddpk_b2x.css` | — | 1 1 1 1 1 1 | — |
| `/assets/pdf-C2NMrW9w.js` | 0 0 0 0 1 1 | 0 0 0 0 1 1 | 0 0 0 0 1 1 |
| `/assets/pdf.worker.min--zrQhpvR.js` | 0 0 0 0 1 1 | 0 0 0 0 1 1 | 0 0 0 0 1 1 |
| `/assets/pdf.worker.min-wgc6bjNh.mjs` | 0 0 0 0 1 1 | 0 0 0 0 1 1 | 0 0 0 0 1 1 |
