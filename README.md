# Work Intensity

## 运行方法（仅可用于 macOS）

```bash
pip3 install rumps pynput chinese-calendar pyobjc-framework-Quartz pyobjc-framework-ApplicationServices pyobjc-framework-Cocoa "websockets>=17,<18"

python3 main.py
```

读取压缩的 Codex 历史日志还需要 `zstd`（`brew install zstd`）。

## 状态栏显示设置

点击菜单中的「Setting」打开原生设置窗口，可以分别显示或隐藏：

* 今日工作时长
* 今日 Token 用量（Codex 与 Antigravity 合计）
* Codex 剩余额度百分比
* Codex 额度重置剩余时间（在该行的下拉菜单选择「倒计时与百分比」`2d20h(40%)` 或「仅百分比」`40%`）
* Codex 总输出 TPS（例如 `32.0 TPS`）
* 今日 Codex Token 用量（例如 `800`）
* 今日 Antigravity Token 用量（例如 `400`）

默认全部显示，顺序与以上列表一致。按住每行右侧的手柄拖动即可调整顺序，勾选和排序后立即使用最近一次刷新数据更新状态栏。TPS 每 5 秒刷新，其余数据每 10 分钟刷新。全部取消时仅保留图标。显示和排序设置只保存在本机 `log/local_settings.sqlite3`，重启后继续使用。

设置窗口还提供「启用 iCloud 云同步」开关，默认关闭，修改后立即生效，重启后保留选择。关闭时不执行 iCloud 备份或恢复；开启后使用原有的自动备份与恢复逻辑。

## 复制凭证

点击菜单中的「Copy」，会读取 `/Users/bytedance/WorkSpace/amd_gpu_monitor/.data/tos-credentials.json` 的 `AK`、`SK`、`TOKEN`，将 `export AK="xxx" && export SK="yyy" && export TOKEN="zzz"` 格式的命令复制到剪贴板。每次点击都会重新读取文件，并转义 shell 特殊字符。发生错误时，剪贴板会改为保存具体报错信息；若错误信息也无法写入剪贴板，则弹窗提示。

## 图表解释

![](imgs/example.png)

上半部分用热力图展示 24 周滚动窗口内每天的「工作时长」（单位：小时），下半部分展示 12 周滚动窗口内的每日工作时长与 token 用量趋势曲线。

将鼠标悬停在单日热力图格子或趋势图日期上时，会显示当天每小时活跃度、每小时 token 用量，以及当天各项目 token 用量占比。

热力图每天的工时数字下方显示预计下班时间，⁺¹ 表示次日，* 表示暂定；悬浮详情也会显示该时间及「暂定」状态。

* 在任意 30 分钟滑动窗口内，累计至少 15 分钟活跃量（25 个不同的 36 秒时间块），才算持续活动，包含输入与会议活动。
* 预计下班时间取最后一个达标窗口内最后活跃块的起点，按分钟显示。较晚的零星操作若未使窗口达标，不会推迟下班时间；晚间再次持续工作并达标，则更新预计下班时间。
* 从该活跃块结束起满 30 分钟、没有新的达标活动，才确认时间；此前标为暂定，确认期不计入预计下班时间。状态按打开 Plot 时的记录计算，重新打开 Plot 可更新。
* 有活动但未达到持续活动阈值时，不显示下班时间，悬浮详情显示「无持续活动」；没有活动记录时显示「暂无记录」。该判定只影响预计下班时间，每日活跃工时仍累计全部活跃块。

统计日按 Mac 本地时间 **05:00 到次日 05:00（不含）** 划分。例如 9 月 2 日凌晨 04:59 属于 9 月 1 日，05:00 开始计入 9 月 2 日。状态栏、每日汇总、星期归属和图表均使用这个口径；小时图从 05 时排列到次日 04 时。

## 每日工作时间计算方式

「每日工作时间」是基于输入事件（鼠标/键盘）与会议检测日志，对「活跃时长」的估算：

* 将一天按小时划分为 24 个统计周期（每小时一个）
* 每个小时再切成 100 个小时间块（每块 36 秒）
* 只要某个 36 秒时间块内出现过一次鼠标/键盘事件（或会议检测事件），就认为该时间块“活跃”
* 该小时的活跃时长 = 活跃块数 / 100（单位：小时）
* 当天工作时间（小时）= 24 个小时的活跃时长求和

## 每日 token 用量计算方式

Token 用量按 Mac 本地统计日（05:00 切换）和小时汇总。菜单栏和图表统计全部输入和输出，缓存读取计入输入用量。Codex 扫描范围如下，包含 `.jsonl.zst` 压缩日志。

* `~/.codex/sessions`
* `~/.codex/archived_sessions`

Codex 用量来自 `event_msg.payload.type == "token_count"` 事件。优先使用 `last_token_usage.total_tokens` 的单次用量，其他记录按 `total_token_usage.total_tokens` 的累计用量计算增量。两个字段都已包含缓存输入和输出。项目维度来自会话里的 `session_meta.payload.cwd`，显示时使用路径 basename。

如果 token 事件同时包含足够的 `last_token_usage` / `total_token_usage` 细项，程序会为该事件生成不依赖 timestamp 的内容指纹。这样 Codex fork 或 subagent replay 复制历史 `token_count` 事件时，重复历史用量会被折叠，只保留 fork 后新增的 token。

Antigravity 会话来自 `~/.gemini/antigravity`、`~/.gemini/antigravity-cli`、`~/.gemini/antigravity-ide` 和 T3 Code 的本地目录 `~/.t3/userdata/providers/antigravity/*/antigravity-acp`。每个会话优先读取 `brain/<会话 ID>/.system_generated/logs/transcript.jsonl`，缺少时读取同目录的 `transcript_full.jsonl`。模型回复和上下文压缩步骤按 `created_at` 归档，累加未缓存输入 `input_tokens`、缓存读取 `cache_read_tokens` 和输出 `output_tokens`，在项目占比中统一显示为 `Antigravity`。

对于缺少原生会话日志的 T3 Code Antigravity 会话，程序从会话所在机器的 `~/.t3/userdata/statev2.sqlite` 读取完整的轮次用量，按完成时间归档。T3 Code 的轮次输入已包含缓存读取，汇总时直接加输出。

状态栏定时刷新和打开 Plot 时也会通过 SSH 查询 `devbox_sg`。远端用同一套规则统计 Codex 和 Antigravity，并发回小时、项目和每日 Antigravity 汇总。程序通过事件指纹去除本机 `~/.codex/archived_sessions/kaboo-remote/devbox` 镜像里已计入的 Codex 用量。远端需要可非交互登录的 SSH 和 `python3`，读取压缩日志时需要 `zstd`。

远端增量缓存保存在 `~/.cache/workintensity/token_usage.sqlite3`。本机保留最近一次成功的远端汇总，SSH 查询失败时继续用它计算菜单栏和图表。

## 数据存储与 iCloud 备份

程序使用 SQLite 存储活动数据，本地数据库文件位于 `log/work_intensity.sqlite3`。

* 云同步默认关闭，需在「Setting」中开启「启用 iCloud 云同步」
* 开关开启且 iCloud Drive 可用时，会自动备份到 `~/Library/Mobile Documents/com~apple~CloudDocs/WorkIntensity/work_intensity.sqlite3`
* 开关开启、本地数据库缺失且 iCloud 备份存在时，程序会自动从 iCloud 恢复

活动记录保留原始自然日和 36 秒时间块，查询时合并当天 05:00 后与次日 05:00 前的数据；历史活动和旧日志无需修改。

token 小时聚合结果和按天/项目聚合结果会缓存在同一个 SQLite 数据库中。缓存版本升级时，会从本地 JSONL 完整重建缓存；之后通过文件清单指纹检查变化。增量读取前会校验已读内容的 SHA-256，仅解析新追加的内容；遇到文件截断或历史内容被改写（即使文件变大）时则完整重建，避免把历史累计值误计为新增用量。

压缩日志通过本地 `zstd` 流式读取，不会解压或修改原始文件；压缩文件变化时完整重建缓存，未变化时复用缓存。缺少解压工具或解压失败时保留已有缓存，避免历史统计被不完整结果覆盖。

## Codex 套餐余量

菜单栏通过官方 `codex app-server` 的 `account/rateLimits/read` 接口读取 Codex 主额度桶，默认显示剩余额度百分比、重置倒计时和按 7 天窗口计算的剩余时间百分比，例如 `82% · 2d20h(40%)`。剩余时间选择「仅百分比」时显示为 `82% · 40%`。额度与工时、token 用量共用同一个 10 分钟刷新周期。查询失败时，两种样式分别显示 `--% · --` 和 `--% · --%`。

该功能要求已使用 ChatGPT 账号登录 Codex。程序优先使用 PATH 中的 `codex` 命令，否则使用 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex` 中客户端自带的命令。

## Codex 实时 TPS

勾选「Codex 总输出 TPS」会显示状态栏总值和下拉菜单里的对话明细（标题、ID 后缀与 TPS）。TPS 每 5 秒刷新，先按最近 5 秒收到的输出 token 增量除以 5 计算基础速率，再做时间常数为 5 秒的指数平滑；菜单展开时也持续更新。批量上报后数值逐步上升，事件间隙平缓下降，低于 0.05 TPS 时显示 0。总 TPS 等于各对话平滑速率之和；结束的对话在平滑速率归零后移出列表。

子代理的 TPS 沿 `parentThreadId` 父子关系合并到最外层主对话，不单独显示；多层子代理同样合并，每个线程的用量只计一次。主对话已空闲但子代理仍在执行时，菜单仍保留主对话这一行。普通分叉对话不按 `forkedFromId` 合并。

`codex_tps.py` 通过本机 Unix WebSocket 控制 socket 连接桌面已经运行的共享后端（默认 `~/.codex/app-server-control/app-server-control.sock`），每 5 秒发现已加载对话，再通过不带配置覆盖的 `thread/resume` 加入事件订阅；缺少父对话元数据时通过不含历史消息的 `thread/read` 补齐归属和标题。它不会启动新的模型任务或独立后端，也不读取历史对话正文。需要桌面已有可连接的共享控制 socket；未连接时显示 `-- TPS` 并自动重连，已连接但没有输出时显示 `0.0 TPS`。

实时计数读取本地 `thread/tokenUsage/updated` 的累计 `total.outputTokens`，按对话分别计算增量，包含回复文字、推理以及模型生成的工具调用。`reasoningOutputTokens` 已包含在输出总量中，不再另加；输入、缓存和工具返回内容不计入。无需 tokenizer，也不对正文流重复计数。

首次收到用量事件只建立基线，后续才计入新增输出，避免将历史用量算入当前速度；重连后同样重新建立基线。重复事件不会增加用量或重新开始平滑；累计计数下降时重新建立基线。用量批量上报和平滑都会带来显示延迟；这里显示的是近期收到用量的平滑速率，而非逐 token 的即时生成速度。断开连接立即清空平滑数据。实时窗口仅保存在内存中，与每日 JSONL token 统计、SQLite 缓存及 iCloud 备份独立。

## 开发验证

```bash
python3 -m unittest
python3 -c "import ast, pathlib; [ast.parse(pathlib.Path(p).read_text(encoding='utf-8')) for p in ['main.py','record.py','storage.py','plot.py','token_usage.py','remote_token_usage.py','codex_quota.py','codex_tps.py','day_boundary.py','settings_window.py']]"
```

更多数据流与表结构见 [`docs/architecture.md`](docs/architecture.md)。
