# 聊天结果组件

普通回复使用 Markdown。数据图表、结构化数据表与差异视图使用 [GenUI](genui.md) 中校验过的组件配置，由浏览器按需加载。前端共用 `ResultTable`、`ResultChartCanvas`、`TextDiff`、`ResultSources` 和 `ResultAsset`。图表和表格沿用已有复制、下载及来源展示，Markdown 表格和 Mermaid 仍可独立使用。

图表只接受有限数值和受控来源，不执行模型提供的页面代码或图表 option。文件预览和附件图片经现有权限接口读取；知识库链接只对命中本次检索结构化来源的内容开放。详情见[对话产物与 HTML 预览](conversation-artifacts.md)。

旧 `melon-result` 围栏在历史问答中显示为普通代码。仅通过旧围栏交付的历史文件可能仍出现在已保存的会话产物索引。显式重建产物索引时，索引按最终正文中的标准 Markdown 链接和图片重建。
