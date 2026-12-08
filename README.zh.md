<p align="center">
  <a href="./README.md">English</a> · <strong>中文</strong> · <a href="./README.ja.md">日本語</a> · <a href="./README.ko.md">한국어</a>
</p>

# VRC 社交助手（VRC Social Assistant）

面向 VRChat 玩家的桌面双功能社交辅助工具（**不依赖任何网络抓包或内存修改**，仅使用 VRChat 官方日志、OSCQuery 与 Web API）：

1. **雷达（Profile 雷达）**：进入 VRChat 实例时自动扫描房间内玩家的资料（简介、外部链接、语言、信任等级、共同好友、相遇次数等），按预设规则与插件筛选，在**深色小悬浮窗**中展示命中玩家。
2. **状态切换与提醒（自动状态灯 & 开口提醒）**：通过 OSCQuery 监听本机麦克风说话与闭麦/AFK 状态，结合房间人数、好友在场情况与雷达命中，自动切换 VRChat 在线状态灯与状态文字（例如：*没人聊天时设为 `join me` 让好友过来，已经在聊时切为 `ask me` 避免加塞*），并在长时间未开口或单人实例时通过悬浮窗高亮与轻提示音提醒。

> **安全默认值**：**「自动切换状态」默认关闭**（需在「状态切换」面板手动开启），避免初次运行误改个人状态；「启用提醒」默认开启。

日志解析格式参考了 [VRCX](https://github.com/vrcx-team/VRCX)（`Dotnet/LogWatcher.cs`）。

<p align="center">
  <img src="./docs/images/screenshot-zh.png" alt="VRC 社交助手（中文界面）" width="820" />
</p>

## 界面总览

- **悬浮窗（游戏内用）**：无边框深色小窗，大小随内容自动伸缩：
  - **顶部标题栏**：可拖动，`–` 一键折叠（折叠后仅保留一条当前状态灯颜色的细线），`⚙` 打开主面板；
  - **雷达命中列表**（在「雷达设置」中取消勾选“启用雷达”后隐藏）：小头像 + 昵称 + 彩色规则标签（悬停看命中理由，单击看完整简介、个人资料语言、相遇次数与共同好友详情）；
  - **底部状态/提醒栏**（自动切换与提醒同时关闭时自动隐藏）：显示当前状态灯颜色与规则描述；**触发提醒时整条底部栏转为醒目琥珀色高亮闪烁提示（30 秒后自动恢复）**；单击打开主面板「状态切换」或「提醒」页；
  - **右键菜单**：打开主面板 / 折叠展开 / 暂停自动切换 30 分钟 / 恢复自动切换 / 窗口置顶 / 透明度（100%~70%）/ 退出；
  - 未保存过位置时始终贴屏幕右上角，拖动后的位置会自动记住。
- **主面板（配置用）**：**关闭主窗口即退出整个程序**（悬浮窗一并关闭）。所有更改**即时生效并自动保存**，无保存按钮：
  - **雷达**：内置四个子页——`规则`（可视化规则编辑器 + 实时标签预览）、`房间`（当前实例全部玩家、检测状态与相遇次数）、`插件`（内置与外部插件管理）、`雷达设置`（启用雷达总开关、LLM 接口、扫描参数、缓存清理、雷达规则导入/导出）；
  - **状态切换**：顶部常驻实时状态面板（状态灯、当前命中规则、保持剩余时间、VRChat/OSC/说话检测/Cookie 状态、暂停/恢复按钮、自动切换开关、最短切换间隔、状态规则导入/导出），下方包含两个子页——`状态规则` 与 `切换记录`（最近 50 条状态变更与原因）；
  - **提醒**：独立顶层选项卡，顶部提供提醒总开关、启用规则计数、VRChat/OSC/说话检测指示条与提醒规则导入/导出，下方直接管理提醒规则列表与实时触发条件；
  - **配置文件**：多套规则方案管理（雷达规则 / 状态规则 / 提醒规则），切换不影响 Cookie、悬浮窗外观与大模型设置；
  - **通用设置**：VRChat Cookie（含一键测试）、悬浮窗外观（透明度/头像/置顶/单列最大行数/每人标签行数）、OSC 说话阈值、数据目录打开与立即备份；
  - **多语言切换**：顶层选项卡最右侧配备地球图标与语言下拉框，支持 **English / 中文 / 日本語 / 한국어**。首次启动自动根据系统语言选择（未匹配时默认英语），并按首次启动语言初始化内置示例规则；后续切换语言即时刷新全部界面，且不覆盖已保存的规则文本。

**高 DPI 适配**：程序启动时自动声明 DPI 感知并按系统缩放系数放大全部界面尺寸与图标，高分屏下原生清晰不发糊。

## 工作原理

```
VRChat 日志文件 ──► LogTailer(线程) ──► Matcher(线程) ──┬─► 悬浮窗（雷达命中）
                                                        │
VRChat OSCQuery ──► PresenceOSC ──────► PresenceEngine ─┴─► 悬浮窗底部栏 / VRChat API 改状态
```

1. **雷达流水线**：自动搜索 VRChat 新旧版日志目录（`%USERPROFILE%\AppData\LocalLow\VRChat\VRChat\output_log_*.txt` 及 `Output Log\` 子目录），解析进房/加人/离房事件并调 `/profile/{userId}` 获取资料（默认限流 8 请求/秒，简介缓存 4 小时，LLM 按块并发并按 `规则+uid+bio哈希` 缓存）。
2. **OSCQuery 语音与状态感知（支持与 Yakutan 等共存）**：
   - 使用 `vrchat_oscquery` + `zeroconf` 向系统注册独立服务 `VRCSocialAssistant`，**绝不直接占用 UDP 9001 端口**，可与其他 OSCQuery 程序同时运行不冲突；
   - 接收 VRChat 内置头像参数：`/avatar/parameters/Voice`、`/avatar/parameters/MuteSelf`、`/avatar/parameters/AFK`；
   - **前提条件**：请在 VRChat 游戏内动作菜单（Action Menu → Options → OSC）确认开启 **Enabled**；若 VRChat 运行中但收不到 OSC/Voice，界面与悬浮窗均会给出明确提示。
3. **状态切换防误改与防抖保护**：
   - **保持时间（`hold_seconds`）**：如「聊天中」默认保持 60 秒，仅更靠上的高优先级规则（如 AFK）能立即抢占；
   - **最短切换间隔**：默认至少间隔 60 秒才发送一次 `PUT /users/{userId}`，且 `statusDescription` 自动截断至 32 字符；
   - **防手动覆盖**：切换前及运行期间每 ~2 分钟校验远端状态；若发现用户在游戏或网页手动修改了状态，立即自动暂停并记录，直到远端状态恢复一致或点击「恢复自动切换」；
   - **一键暂停**：支持在主面板或悬浮窗右键菜单暂停自动切换 30 分钟。

## 雷达规则类型（六种 + 插件）

| 类型 | 字段 | 说明 |
| --- | --- | --- |
| 关键词 | `keywords`、`mode`、`fields` | 命中任一 / 全部命中（不区分大小写），支持简介/链接/昵称/代词/状态描述/标签 |
| 正则 | `pattern`、`fields` | 内置忽略大小写，表单内支持测试文本实时验证 |
| 语言 | `languages`、`mode` | 按个人资料设置的语言筛选（命中任一 / 全部命中）；语言列表可从 VRChat 公开接口 `GET /api/1/config` 同步 |
| AI判断 | `prompt` | 自然语言描述判断标准，发给兼容 OpenAI 的大模型逐人判断 |
| 排除 | `exclude_self`、`exclude_friends`、`users` | 命中的玩家从悬浮窗结果中**剔除**（支持搜索选人加入名单） |
| 共同好友 | `operator`、`count`、`limit_users` | 按共同好友数量筛选（24h 缓存）；规则名支持 `{count}` 动态显示实际人数 |

## 状态切换与提醒条件（14 种内置条件）

同一规则内所有条件**全部满足**才命中：

| 分类 | 条件 | 说明 |
| --- | --- | --- |
| 说话 | 距上次开口时长 | `>= / > / = / <= / <` 指定分钟数（正在说话时为 0） |
| 说话 | 最近 N 分钟累计说话 | 最近 N 分钟内累计有效开口秒数（需 `Voice > 阈值` 且未闭麦） |
| 游戏 | AFK 状态 | `是 / 否`（未收到时默认视为否） |
| 游戏 | 游戏内闭麦（MuteSelf） | `是 / 否` |
| 游戏 | OSC 在线 | 当前是否能收到 VRChat 的 OSC 数据 |
| 房间 | 房间人数 | 实例内总人数（含自己） |
| 房间 | 实例类型 | `public / friends+ / friends / invite+ / invite / group / 未知` |
| 房间 | 世界名包含关键词 | 不区分大小写的子串匹配 |
| 房间 | 进入当前房间时长 | 从进入当前实例起算（分钟） |
| 好友 | 房间里好友数 | 实例内你的 VRChat 好友数量 |
| 好友 | 房间里有指定的人 | 可选“任一在场”或“全部在场”（支持搜索选人） |
| 雷达联动 | 雷达命中人数 | 满足“任一规则”或“指定某条雷达规则”的当前房内命中人数 |
| 时间 | 时间段 | `HH:MM ~ HH:MM`，自动支持跨午夜区间（如 `22:00 ~ 06:00`） |
| 时间 | 星期几 | 勾选周一至周日 |

**文本占位符**：`{idle_min}`、`{players}`、`{friends}`、`{rule}`、`{radar_matches}`。

## 安装与运行

```bash
pip install -r requirements.txt   # requests + Pillow + python-osc + zeroconf + vrchat_oscquery
python main.py                    # 悬浮窗 + 主面板
python main.py --demo             # 演示模式：假数据跑完整流程（无需 Cookie/VRChat）
python main.py --console          # 无界面控制台模式
python main.py --check            # 自检测试（离线，不联网）
python main.py --clear-llm-cache  # 清空 LLM 结果缓存
```

游戏建议用**无边框窗口**模式运行（独占全屏时悬浮窗无法置顶显示）。

## 配置与 Cookie 设置

- 默认数据目录：`%LOCALAPPDATA%\VRCSocialAssistant\`（含 `config.json`、`cache.db`、头像缓存与 `backups/` 每日快照）。
- **旧版自动迁移与防丢备份**：支持从旧目录 `%LOCALAPPDATA%\VRCProfileRadar\` 自动无损迁移；每次保存镜像 `backups/config-latest.json` 并保留 7 天每日快照，误删或损坏时自动恢复。
- **Cookie 配置**：浏览器登录 [vrchat.com](https://vrchat.com) 后按 `F12 → 应用(Application) → Cookie → https://vrchat.com`，将 `auth`（必填）与 `twoFactorAuth`（开了两步验证时填）填入「通用设置」并点击「测试 Cookie」。**Cookie 等同账号凭证，切勿泄露给任何人。**

## 开发与多语言校验钩子

仓库内置 Git `pre-commit` 钩子，每次提交前自动校验 `locales/{en,zh,ja,ko}.json` 的四语完整性、占位符一致性以及代码中的 `t("...")` 引用：

```bash
git config core.hooksPath .githooks
python scripts/check_i18n.py
```

## 注意事项

- 仅供个人学习与自用参考；使用 VRChat API 请遵守其[使用规范](https://hello.vrchat.com/)，默认限流已保守设置，请勿调高。
- 匹配结果只在本机悬浮窗展示，不会向其他玩家发送任何消息。
