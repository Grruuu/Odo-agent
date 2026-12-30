---
title: 取在线文档、云盘里的原文件
summary: 他要「导出给我」「发我 Excel」，或文档里的视频附件、云盘里的 PDF 表格要下来看的时候用
commands: doc-export,drive-file,doc-media,send-file
files: codex/handbook/data-and-commands.md
---
- 在线文档、电子表格、多维表格 → `doc-export --format xlsx|csv|docx|pdf`。
- 链接是 `…/file/…` 的云盘文件 → `drive-file`。
- 文档正文里的视频、附件 → `doc-media --media <附件标识或文件名>`，只下他点名的。
- 只要里面几个数，用 `knowledge-read`，不整份导。
- 返回 `waiting_auth`：授权卡已经发了，跟他说点一下，点完自动接着办，不让他改发原文件。`failed` 写着没权限或关了导出，才请文档所有者打开，或请他自己下载发来。
