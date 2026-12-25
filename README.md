# Paperdesk

**论文投稿状态桌面工作台 · Apple Silicon Mac**

[下载 Paperdesk 1.3 Mac 离线安装包](https://github.com/jiahangli-Buaa/paperdesk/releases/download/v1.3/Paperdesk-1.3-Mac.dmg) · [使用指南](docs/使用指南.md) · [支持的平台](docs/平台适配范围.md) · [问题反馈](https://github.com/jiahangli-Buaa/paperdesk/issues)

Paperdesk 把多个期刊账号下的稿件、审稿进度、返修期限和状态历史汇总到一个桌面窗口。稿件与设置保存在自己的电脑，账号密码由系统凭据存储保护。

**非商业用途免费使用。** 个人科研与学习，以及教育机构、公共科研机构等条款允许的用途可免费使用、修改和分享。商业销售或提供商业服务需要另行授权，改名或修改软件仍须遵守许可。见 [许可说明](docs/许可说明.md)。

![Paperdesk 投稿总览](docs/images/overview.png)

## 1.3 更新亮点

- **跟踪修回稿**。在期刊网站提交修回稿后，点击“已提交修回稿”恢复查询。详情按轮次显示网站提供的初投、修回和决定日期。
- **按篇重试**。同一账号下的稿件分别保存刷新结果。遇到未匹配或读取失败，可单独重试一篇，也可以只重试本轮未完成的稿件。
- **核对审稿进度**。新版改进了 ScholarOne 和 Editorial Manager 的状态识别。总览的“审稿中”只统计已进入审稿阶段的稿件。

[1.3 发布说明](docs/发布说明.md) · [完整更新记录](CHANGELOG.md) · [GitHub 下载页](https://github.com/jiahangli-Buaa/paperdesk/releases/tag/v1.3)

## 功能

- **投稿总览**：按期刊、状态和作者身份筛选，查看第一作者与通讯作者稿件。
- **期刊账号**：自行添加期刊与投稿网址，集中管理多个账号。
- **状态记录**：读取支持平台的稿件状态，保留原始状态、投稿日期和变化历史。
- **返修提醒**：记录返修截止日期，通过桌面通知及时查看。
- **桌面体验**：Mac 菜单栏入口、后台驻留、定时刷新与可选开机启动。
- **个人设置**：姓名、其他署名、时区、主题与背景。
- **数据管理**：导出和恢复稿件备份，支持旧版 Mac 数据导入。

支持 ScholarOne、Editorial Manager、PaperCept，提供 Open Journal Systems 3.4 试用读取。具体入口与登录方式见 [支持的平台](docs/平台适配范围.md)。

## 安装与升级

**[下载 Paperdesk 1.3 Mac 离线安装包](https://github.com/jiahangli-Buaa/paperdesk/releases/download/v1.3/Paperdesk-1.3-Mac.dmg)**，适用于 Apple Silicon Mac（M 系列芯片），要求 macOS 14 或更高版本。

1. 如果已安装旧版，先从菜单中退出 Paperdesk。
2. 打开 DMG，将 Paperdesk 拖入“应用程序”。升级时选择替换，已有稿件、账号和设置会保留。
3. 首次使用时填写姓名，再添加期刊、账号和需要跟踪的稿件。

安装包已包含 Python、Node.js 和浏览器组件，安装与首次启动无需额外下载。刷新投稿状态时需要联网。本版采用本地签名，未经 Apple 公证，首次打开时 macOS 可能显示安全提示。

后续版本仅面向 Mac。Windows 已停止开发，历史版本可在 [1.1 发布页](https://github.com/jiahangli-Buaa/paperdesk/releases/tag/v1.1) 查看。

## 本地数据

账号密码存入 macOS 钥匙串。稿件数据库、浏览器会话与个人设置位于本机应用数据目录。备份包含稿件和设置，恢复或换电脑后重新登录账号即可。

## 从源码运行

准备 Node.js 24 和 Python 3.13，在项目目录执行：

```sh
npm ci
python3 scripts/prepare_runtime.py macos-arm64
npm start
```

Mac 构建方式见 [开发与构建](docs/开发与构建.md)。

## 项目结构

| 目录 | 内容 |
| --- | --- |
| `src/desktop/` | 桌面窗口、组件管理、托盘与更新入口 |
| `src/backend/` | 稿件、刷新任务、凭据和备份恢复 |
| `src/readers/` | 投稿平台读取组件 |
| `src/ui/` | 界面和样式 |
| `assets/` | 图标 |
| `build/config/` | 打包配置 |
| `scripts/`、`tests/` | 开发工具与测试 |

## 贡献与许可证

欢迎提交 Issue 和 Pull Request，见 [贡献指南](CONTRIBUTING.md)。安全问题请参阅 [SECURITY.md](SECURITY.md)。

源码公开，使用 [PolyForm Noncommercial 1.0.0 许可](LICENSE)。使用范围及商业授权见 [许可说明](docs/许可说明.md)。第三方组件保留各自许可，见 [第三方组件说明](docs/第三方组件说明.md)。
