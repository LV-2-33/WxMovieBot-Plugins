# WxMovieBot —— MoviePilot 插件仓库

这是 `WxMovieBot`（微信影视助手）的**插件仓库**，可以直接加进 MoviePilot 的插件市场。

> 仓库里只有一个插件：**WxMovieBot**（微信影视助手）。

```
WxMovieBot/                     ← 仓库根（推 GitHub 时就是它）
├── package.v3.json             V3 插件索引
├── package.json                V2 索引（空，本仓只有 V3 插件）
├── plugins/
│   └── wxmoviebot/
│       └── __init__.py         ★ MoviePilot 安装器实际读取的目录（硬编码）
├── plugins.v3/
│   └── wxmoviebot/
│       └── __init__.py         市场索引目录（package.v3.json 指向这里）
├── icons/Moviepilot_A.png
└── tests/v3/wxmoviebot/test_plugin.py
```

## 加进 MoviePilot

MoviePilot → 设置 → 插件 → 插件市场 → **添加仓库**，填这个仓库的 GitHub 地址
（`https://github.com/LV-2-33/WxMovieBot-Plugins`），刷新后搜「微信影视助手」安装。

装完在插件详情页启用，然后按下面「配置微信侧」把 WxBridge 的 `botUrl` 指过来。

---

## 状态：真机验证通过（2026-12-10）

链路：另一个微信号 → 171 上微信收消息 → WxBridge hook → 本插件 `/inbox` →
`MediaSearchOwner().search()` → 返回片单 → WxBridge 发回微信。

实测返回：

```
「星际穿越」找到 11 个：
1. 星际穿越（2014）电影
2. 走进《星际穿越》（2015）电影
3. 星际穿越中的科学（2014）电影
4. 星际穿越：诺兰的奥德赛（2014）电影
5. 洛丽塔（2014）电影
6. 星际穿越（2014）电影
回复「订阅 序号」即可订阅
```

### 订阅链路实测（v1.0.0 时期，2026-12-10）

```
POST inbox {"talker":"t1","content":"订阅 1"}
→ {"reply":"已订阅「星际穿越」（2014），订阅 ID 78"}

GET /api/v1/subscribe/
→ {"id":78,"name":"星际穿越","year":"2014","type":"电影",
   "media_source":"themoviedb","media_id":"157336","vote":8.5, ...}

DELETE /api/v1/subscribe/78
→ {"success":true,"data":{"status":"deleted"}}     # 验证完立刻清理，没留测试数据
```

订阅确实进了宿主库（`media_id` 都落到 TMDB 了），不是只返回了个假 ID。

几位踩过的坑，装的时候留意：

1. **目录名必须全小写**：宿主拿 `plugin_id.lower()` 比对 `plugin_dir.name`，`WxMovieBot/` 会被静默跳过。
2. **代码目录是 `/app/app/plugins`**（容器内），不是 `/config/plugins`（那是数据目录）。
   `docker exec moviepilot-v3 python -c "import app.plugins;print(app.plugins.__path__)"` 一看就知道。
3. 端点鉴权用 **`X-API-KEY`**，不是 `Authorization: Bearer`。
4. `system_version` 写太严（`>=3.2.0`）会被过滤成「没有找到可用安装包」，已放宽到 `>=3.0.0`。

## 插件说明

把微信里的一句话变成 MoviePilot 的动作：搜索、订阅、查状态，结果直接回到微信会话。

```
微信消息 ──WxBridge──▶ POST /api/v1/plugin/WxMovieBot/inbox
                          │  MediaSearchOwner().search() / SubscribeChain().add()
                          ▼
                  {"reply": "「星际穿越」找到 3 个：…"} ──WxBridge──▶ 微信
```

配套的微信侧模块在 [`../WxBridge`](../WxBridge)：它负责 hook 微信收发消息，这个插件负责「消息 → 影视动作」。
两边只通过一个 HTTP POST 说话，谁也不依赖谁的内部结构。

## 目录

```
WxMovieBot/                        ← 这就是一个本地插件仓库，路径给 MoviePilot 用
├── package.v3.json                插件索引（插件市场读这个）
├── pytest.ini                     单测配置（把 plugins.v3 加进 sys.path）
├── plugins.v3/
│   └── wxmoviebot/
│       └── __init__.py            插件主类 WxMovieBot
└── tests/v3/wxmoviebot/
    └── test_plugin.py             纯逻辑单测（不连宿主）
```

## 配置微信侧（关键一步）

WxBridge 那边改 `botUrl` 指向本插件：

```bash
adb shell su -c "sed -i 's#^botUrl=.*#botUrl=http://<MoviePilot内网IP>:3001/api/v1/plugin/WxMovieBot/inbox#' \
  /data/user/0/com.tencent.mm/cache/wxbridge.properties"
adb shell su -c "sed -i 's#^token=.*#token=<MoviePilot的API_TOKEN>#' \
  /data/user/0/com.tencent.mm/cache/wxbridge.properties"
adb shell am force-stop com.tencent.mm && adb shell am start -n com.tencent.mm/.ui.LauncherUI
```

- `3001` 是 MoviePilot 默认的 API 端口，按你自己改过的端口写。
- `token` 填 MoviePilot 的 **API_TOKEN**（设置 → 系统 → API 令牌）。插件端点用的是
  `auth: "apikey"`，就是靠它鉴权。
- 手机必须能访问到 `MoviePilot内网IP:3001`（自检脚本的第 4 步会 ping 一次）。

## 指令

| 微信里发 | 效果 |
|---|---|
| 直接说人话（`你好，你是谁`、`帮我搜一下星际穿越`、`这片有 4K 吗`） | 交给 MoviePilot 智能助手（v1.4.0），失败自动回退关键词 |
| `/订阅 1`、`/状态` 等斜杠命令 | 不走 AI，直接按指令处理 |
| `/菜单`（别名 `/帮助`、`/?`） | Emby 账号命令表（普通成员 / 管理员看到的不同），附当前绑定状态 |
| `/注册 用户名` | 开一个 Emby 号、自动绑到本微信，回密码 + 登录地址 |
| `/重置密码 [用户名]` | 重置自己绑定的号（管理员可指定任意号） |
| `/绑定 用户名` / `/解绑` | 绑定已有 Emby 账号 / 解除绑定（账号本身不删） |
| `/我的账号` | 查绑定与密码状态（是否待改、几点到期） |
| `/用户列表` | **管理员**：一次列出全部 Emby 用户，分「已绑定 / 未绑定」 |
| `清空对话` | 清掉这个会话的 AI 上下文 |
| `搜索 星际穿越` / `s 星际穿越` / 直接发 `星际穿越` | 搜电影/剧集，列出第 1 页（每页条数可在插件配置里调） |
| `继续` / `更多` / `下一页` | 看下一页（只翻本地缓存，不再打宿主接口） |
| `上一页` / `2 页` | 往回翻 / 直接跳页 |
| `订阅 1` / `dy 1` | 订阅上一次搜索的第 1 条（序号**跨页连续**，第 2 页的 `9` 就是全量第 9 条） |
| `订阅 三体 2023` | 按片名+年份直接订阅（年份可省） |
| `取消订阅 1` / `取消订阅 #78` | 按最近订阅序号 / 按宿主订阅 ID 取消 |
| `推送 内容` / `推送` | 立刻发一条通知，回显每个渠道成功/失败 |
| `状态` | 插件版本、累计处理条数、每页与缓存条数、订阅总数 |
| `帮助` / `?` | 指令说明 |

搜索结果是**按会话缓存**的（用 `talker` 做键）：宿主一次就把全部结果返回了，
所以整份结果落缓存，`继续` 只是在本地切片，`订阅 1` 指的就是那个会话里最近一次搜索的第 1 条。

分页示例（11 条、每页 6 条）：

```
「星际穿越」第 1/2 页（共 11 个）：
1. 星际穿越（2014）电影
...
6. 星际穿越（2014）电影
「继续」看下一页｜「订阅 序号」订阅
```

订阅成功会返回宿主订阅 ID（如 `已订阅「星际穿越」（2014），订阅 ID 78`），
`取消订阅 78` 或 `取消订阅 #78` 就能撤回；插件自己记着「这个会话订过哪几条」，
所以 `取消订阅 1` 指的是最近订阅的那条，不用记 ID。

## 通知推送（v1.2.0）

WxBridge 只有「请求 → 回复」一条通道（模块收到 `{"reply": ...}` 才发微信），没有入站推送接口，
所以主动推送走 MoviePilot 自己的出口，两条渠道可单选/同开：

| 渠道 | 怎么配 | 谁能收到 |
|---|---|---|
| **宿主通知渠道** | 插件配置打开「走 MoviePilot 通知渠道」 | 你在 MoviePilot 里配好的通知渠道（微信 WxPusher / 企业微信 / Telegram / Bark / 自定义 Webhook…） |
| **自建 Webhook** | 填「Webhook 地址」 | 任何能收 HTTP POST 的服务，body 固定为 `{"title","text","talker","plugin","ts"}`，`Content-Type: application/json; charset=utf-8`，中文原样发出（不转 `\uXXXX`） |

### 通知类型可勾选（v2.3.0）

照官方仓库 [jxxghp/MoviePilot-Plugins · iyuumsg](https://github.com/jxxghp/MoviePilot-Plugins/tree/main/plugins/iyuumsg)
的做法，把「MoviePilot 通知推微信」拆成 开关 + 类型多选：

```python
# 选项由宿主枚举生成：title=中文值，value=枚举名
for item in NotificationType:
    MsgTypeOptions.append({"title": item.value, "value": item.name})

# 表单项
{"component": "VSelect", "props": {
    "multiple": True, "chips": True, "model": "notify_types",
    "label": "通知类型（不选 = 全部）", "items": MsgTypeOptions}}
```

收到的通知按枚举名比对，**不勾 = 全推**（保持老行为）：

```python
msg_type = msg_body.get("type")           # 宿主 v3 是 MessageType，v2 是 NotificationType
if not allow_notify_type(msg_type):       # 配了类型才过滤
    continue
```

几个实现细节：

- **枚举名随版本变**：v2 / 老 v3 是 `NotificationType`，新 v3 改成 `MessageType`（成员名一致）。
  取值顺序 `app.schemas.types.NotificationType` → `app.schemas.types.MessageType` →
  `app.schemas.message.MessageType`，都取不到才退到内置的 9 个成员表，页面照样能开。
- **比对同时看 `name` 和 `value`，并在中英文之间互转**：勾 `Organize` 或手改成 `整理入库` 都能命中。
- **只管广播**：过滤挂在「没有微信 talker、走兜底会话」那条路上；带 `userid=wxid_…/xxx@chatroom`
  的回复是对话反馈，任何类型都不拦。模块的 `post_message` 与 `EventType.NoticeMessage` 两条出站口共用同一判定。
- **没类型也放行**（`mtype is None`）：宁可多推一条，别把命令反馈漏掉。
- 状态页多一行：`MoviePilot 通知推微信：开（类型：资源下载、订阅）`，没勾显示「全部」。

### 对齐官方规范（v1.3.0）

参照官方仓库 `jxxghp/MoviePilot-Plugins` 里的通知插件（`wxpushermsg`、`downloadmsg`、`emailmsg`、
`moviepilotupdatenotify`）改了几处：

| 项 | 官方做法 | 本插件 |
|---|---|---|
| 消息类型 | `self.post_message(mtype=NotificationType.Download, ...)`，枚举来自 `app.schemas.types` | 优先取 `NotificationType.Plugin`（官方定义 = "插件消息"），取不到才退 `MessageType`，再不认 `mtype` 就无参调用 |
| 事件监听 | `@eventmanager.register(EventType.TransferComplete)`，`event.event_data["mediainfo"] / ["transferinfo"]` | 一样，但包了一层 `_register_trigger()`：宿主缺 `app.sdk.events` 时退化成空装饰器，**不会让插件加载失败** |
| 定时任务 | `get_service()` 返回 `{"trigger": "interval", "kwargs": {"hours": N}}` | 一致（`float` 小时，宿主调度器驱动，插件不起线程） |

**新增入库通知**：订阅的片整理入库完成后自动推一条，内容形如

```
微信影视助手 · 入库通知
「星际穿越」（2014）电影 已整理入库
评分：8.5
本次入库：3 个文件
目录：/media/movies/星际穿越 (2014)
时间：2026-12-10 15:30:00
```

字段全靠 `getattr` 兜底：没有 `mediainfo` 就退到 `download_title`，没有 `transferinfo` 就不提文件数，
一个都取不到就静默不发——事件回调里任何异常只记日志，绝不往宿主事件总线抛。

三个触发口：

1. **指令**：微信里发 `推送 内容` → 立刻推一条，回复里写明哪个渠道成功、失败原因。
2. **端点**：`POST /api/v1/plugin/WxMovieBot/notify`

   ```json
   {"title":"…","text":"…","talker":"可选","webhook":"可选，临时指定地址","host":"可选，false=不走宿主渠道"}
   ```

   返回 `{"success":true,"sent":["宿主通知渠道"],"errors":{}}`。外部系统（含以后的 WxBridge 推送服务）都能调。
   这个端点**不看插件总开关**，只看渠道有没有配——外部明确要求推送就发；`webhook`/`host` 只在这一次请求里生效，
   不写回配置，所以外部集成不用改动插件设置。
3. **事件/定时**：整理入库（默认开）、订阅成功、取消订阅各有一个开关（后两个默认关，避免和微信里的同步回复重复）；
   「定时摘要间隔（小时）」>0 时，用**宿主的调度器**（`get_service()` + `trigger: interval`）定时推
   「插件状态 + 订阅总数」，插件自己不建线程。

实测（线上 v1.2.2，2026-12-10）：

```
状态
→ … 订阅总数：12 个（SubscribeOper）
  通知推送：关闭（发「推送 内容」可手动试）

推送 测试一下                      # 总开关没开时的降级文案
→ 通知推送没开。
  去插件配置里打开「启用通知推送」，并至少选一个渠道（MoviePilot 通知渠道 / Webhook 地址）。

POST /notify {"title":"WxMovieBot 推送自测","text":"…","talker":"filehelper"}
→ {"success":true,"sent":["宿主通知渠道"],"errors":{}}      # 宿主渠道真的发出去了

POST /notify {"title":"x"}
→ {"success":false,"sent":[],"errors":{"input":"text 不能为空"}}

# Webhook 真发到一个本地监听器，收到的原始字节（中文原样）：
POST /notify {"title":"订阅摘要","text":"《星际穿越》已入库，共 12 个订阅",
              "talker":"filehelper","webhook":"http://192.168.1.10:18080/notify","host":false}
→ {"success":true,"sent":["Webhook"],"errors":{}}
  监听端收到：
  CT=application/json; charset=utf-8
  {"title": "订阅摘要", "text": "《星际穿越》已入库，共 12 个订阅",
   "talker": "filehelper", "plugin": "微信影视助手", "ts": 1796886857}

# 协议不对直接拒，不发请求
POST /notify {"title":"x","text":"y","webhook":"file:///etc/passwd","host":false}
→ {"success":false,"sent":[],"errors":{"Webhook":"Webhook 地址要以 http:// 或 https:// 开头"}}
```

`推送 内容`、订阅/取消事件推送、定时摘要这三条要打开「启用通知推送」才有；
总开关的开关状态在网页端插件配置里改（`GET /api/v1/plugin/WxMovieBot` 只读，改不了配置）。

坑：`post_message` 的 `mtype` 枚举各版本位置不同（V3 在 `app.sdk.plugin.MessageType`，旧版在
`app.schemas.types.NotificationType`），插件先带 `mtype` 试一次，报错就不带 `mtype` 再试一次，
两次都失败才判失败——这样宿主换版本也不会让推送整体挂掉。

## 3.9.10：去掉写死的外网地址 + 撤掉独立 EmbyMCP 插件

源码里唯一写死的站点地址是「登录地址」的兜底常量（指向作者自己的 Emby 站点）。现在删掉：宿主读不到
媒体服务器地址时 `login_url()` 返回空串，注册 / 重置回复里显示
`登录地址：未配置（请在插件设置里填「登录地址」）`，不再把任何人指到别人的服务器上。
配置页固定回复示例里的域名、README 与测试里的私人域名 / 内网 IP 一并换成 `example.com` / 内网示例段。

同时移除已并入本插件的独立插件 **EmbyMCP**（`plugins/embymcp`、`plugins.v3/embymcp`、图标、`package.v3.json` 条目）：
Emby 建号 / 改密 / 绑定能力仍在本插件的 `/注册`、`/重置密码`、`/绑定` 等命令里，不再有独立插件和 MCP 协议层。

## 3.11.0：会话重新设计（门控会话 + 按会话隔离 + /清空记忆）

3.10.9 的轮换把编号加在**共用键**上，但计数是按 talker 的 —— A 群 `r1` 和 B 群 `r1` 会撞成同一条会话，
这就是「会话乱套」的原因。这一版把结构理顺：

**1）会话一律按 talker 分开**

- 轮换开着时（`ai_session_max_turns > 0`），即使勾了「共用会话」也强制退回 per-talker，绝不串味；
- 默认值改成 `ai_shared_session = False`；
- 轮换计数与编号都只作用于自己这条会话（`<talker>r1`、`r2`…）。

**2）群聊先过「门控」再进主对话**

- 群里**没被 @** 的消息，先用一条独立小会话（`__gate__<talker>`，20 秒超时）判断要不要回：
  prompt 只有一句「需要回输出 YES，不需要输出 SKIP，不许调工具」；
- 回 SKIP → **不进主对话、不排进队列**（垃圾消息不再占位，真有事的那条才排队）；
- 门控失败/超时 → 一律按「要回」处理（fail-open，绝不因为门控坏了就不理人）；
- 被 @ / 被引用 → 跳过门控，直接进主对话。

**3）`/清空记忆`**

`/清空记忆`（别名 `/新对话`、`/重置记忆`、`/忘记上下文`）→ 给当前会话换一条新的 key、清掉本地历史，
回一句「🧠 本会话记忆已清空（新会话 rN）」。只影响自己这条会话。

## 3.10.9：同一个会话也会越用越慢 → 自动轮换

前面 13:14–13:35 那几次卡顿，如果所有消息都在同一个群里，那「关掉共用会话」是没用的——
问题不在跨会话串味，而在**这一条会话自己在膨胀**：宿主会把工具返回也留在会话里（见过单条 64 万字符），
于是同一个群聊到后面，首轮就要 90 秒以上，换个空会话只要 18 秒。

所以加的是**按会话自动轮换**：

- 同一个 talker 累计答满 `ai_session_max_turns`（默认 **20** 轮）→ 给它换一条新会话 key（`__shared__r1`、`r2`…）；
- 只影响这个会话，别人的会话不受影响；轮换次数落盘（`session_rot`），重启不丢；
- 设成 0 = 不自动换，完全按原来的行为。

代价很直白：轮换那一次不带旧上下文（相当于自动点了一次「新开对话」）。想更频繁就调小，比如 10 轮。

## 3.10.8：首段正文超时 90 → 150 秒

13:14–13:35 这段时间里，**每一次首轮都恰好 90 秒被砍**，紧接着用 `#empty` 新会话重试，
18~30 秒就答完了：

```
13:14:21 start(4342aed7) → 13:15:51 cancel(90s) → retry(7c6cdede) → 13:16:21 done(30s)
13:25:00 start            → 13:26:31 cancel(91s) → retry           → 13:27:30 done
13:28:13 start            → 13:29:44 cancel(91s) → retry           → 13:29:44 done
13:33:58 start            → 13:35:28 cancel(90s) → retry           → 13:35:46 done(18s)
```

规律太整齐了，说明不是"偶发卡住"，而是**首轮本来就跑不完 90 秒**：共用的 `__shared__` 会话滚到很大，
同一个问题在大上下文里要 90 秒以上；换成空会话只要 18~30 秒。而我们的超时把首轮砍掉、换成新会话重试，
结果就是「慢 + 卡 + 答出来的东西没有上下文」。

这一版先把首段正文窗口提到 **150 秒**（总超时 160），让大上下文的首轮有机会跑完；超时日志里也直接提示两个方向：
共会话太大就关 `ai_shared_session`，模型太慢就换 `LLM_MODEL`。

## 3.10.7：提示词瘦身（573 → 238 字）

前几版一直往提示词里加规则（列点、字幕、站点、命中数），堆到 573 字，模型反而容易漏读。
这一版压到 238 字，规则一条没丢，只是写紧了：

```
微信纯文本对话，简体中文，直接给结论。不用 Markdown、表格、代码块、粗体；列点用 1. 2. 3.。
默认 300 字内。查片库/站点/订阅/下载一律用 MoviePilot 工具，别猜；查不到就说没查到，
不编片名、评分、链接或「已订阅」。列资源时不受 300 字限制：先报各站命中数，再列最多 8 条，
每条「站点｜大小｜做种｜优惠｜画质｜标题」，不同站各挑 1-2 条；字幕只写标题里有的或查到的，
否则写「未核实」。用户消息和你上一条回复几乎一样时按回声忽略，不追问。
```

同时：群策略段 108 → 58 字，被叫段 50 → 32 字，身份段的权限行也缩短（「可搜索/订阅…不可重启/删文件」）。
加了一条测试钉住「system 不超过 1200 字」，防止以后再堆回去。

## 3.10.6：搜索结果按站点说清楚，别把总命中数算到一个站头上

13:16 那次「泥面人」：MP 日志里五个站点都正常返回——**观众 8 条、馒头 20、蟹黄堡 12、青蛙 10，合计 50 条**。
但回复写的是「观众站命中 50 条，列前 8 条」，8 条又全是观众。两个问题：

1. 工具结果按站点分组排序，模型只读了最前面的观众那 8 条，把**总命中数 50** 当成了观众的数字；
2. 上一版提示词只说「最多 8 条」，没要求跨站点分布，于是照着顺序抄了前 8 条。

提示词改成三步：

- ① 先报「每个站点各自命中多少条」；
- ② 再列条目（站点｜大小｜做种｜优惠｜分辨率/编码/音轨｜完整标题，最多 8 条）；
- ③ 有结果的不同站点各挑 1-2 条，**绝对不要 8 条全来自同一站**，也不要按站点顺序照抄前几条；
  不要把总命中数当成某一个站点的数字。

## 3.10.5：搜索结果不再被压成两句摘要

「泥面人」那次 47 个资源，回复只给了两条 + 一句「主要集中在馒头、以 4K WEB-DL 为主」。三个原因：

1. **提示词自己压的**：`默认 300 字以内，除非用户明确要求详细` —— 列资源时也用这条，自然只剩摘要；
2. **种子结果里没有「字幕」这个字段**（MoviePilot 的字幕是另一个搜索域），
   模型写的「中字 4K」是**从标题文本猜的**，不是查到的；
3. 那次工具结果特别大（日志里 `read_tool_result total_chars=649831`，要分页读），模型可能只读到一部分。

改法（只动提示词）：

- **列资源/搜索结果时不限 300 字**：每条按「站点｜大小｜做种｜优惠｜分辨率/编码/音轨｜完整标题」给齐，最多 8 条，
  不许只挑一两条就下结论；
- **字幕只允许两个来源**：标题里明确写了「中字/字幕/简繁」，或字幕搜索结果；都没有就写「字幕未核实」，
  不许凭标题猜「中字 4K」。

## 3.10.4：修好新版微信的「引用回复」被当非文本丢弃

12:47:33 群里发的「原始副标题」没有任何反应。日志里这条是**引用回复**：

```
type=822083633   appmsg 内 <type>57</type>
外层 <title>原始副标题</title>      ← 你打的字
<refermsg><content>泥面人 2026 1080p</content></refermsg>   ← 被引用的原文
```

插件里有两处把引用写死成老类型 `49`：

1. `parse_quote()` 只在 `type == "49"` 时调用 → 新版类型不解析，你打的字留在 XML 里；
2. 入站 `nontext` 判定里 `is_quote = mtype == 49 and "<refermsg>" in raw` → 新版判不出引用。

更坑的是**模块侧**也按类型号把这条标成 `flags.nonText=true`，所以即使服务端认出 `<refermsg>`，
也会被这个 flag 短路丢掉（`ingressSkips: {'nontext': 3}` 就是它）。

改法：

- 引用判定**只认 `<refermsg>`**，不再看类型号（49 和新号都覆盖）；
- `flags.nonText` 也按 `<refermsg>` 豁免：`non_text = (...) and not is_quote`；
- `parse_quote` 的触发条件同步改成 `<refermsg>`。

> 手机模块（Java）的 nonText 判定也还是按类型号，建议后续一起改成按 `<refermsg>` 认；
> 插件侧这层豁免已经能兜住，不改模块也能用。

## 3.10.3：修好「忙时排队的那条消息永远丢失」

12:33:14 群里有人 @ 机器人发「我是谁」，没有任何回复。日志对下来是两条问题叠在一起：

1. 12:33:01 已经有一轮在跑（`hy4flash-free` 慢，跑满 90s 首段正文超时）；
2. 「我是谁」在这轮没结束时到达 → 进 `_pending_payloads` 排队；
3. 那轮结束后按设计要「1 秒后重放排队消息」，但重放调的是
   `message_parser("WxBridge", payload)` —— **没带 `args` 里的 `source` / `channel_token`**，
   `message_parser` 第一行 `if source != "wxbridge": return None` 直接丢掉。
   于是这条消息**永远不会被回答**（这个 bug 从早期就在，只是很少碰到"上一轮还在跑"）。

修法：新增 `WxMovieBot.reparse_pending(payload)`，重放时补齐 `source=wxbridge` 和渠道令牌；
定时器改成调它。另外那轮的答案是 `<SKIP>`（群里没 @，smart 策略默认不回），
所以整段看起来就是「安静了 90 秒 + 没有任何回复」。

顺带按你的要求改提示词：列点从「· 」改成 `1. 2. 3.` 数字编号。

## 3.10.2：工具进度只在「下一条来了」时撤回

3.10.1 是「8 秒后自动撤」——看到一半就消失，也容易出现"撤了又发"的跳动。
现在完全不按时间：**只由下一条触发**。

- 新工具进度来了 → 先把上一条撤掉，再发新的；
- 整轮答完（回答即将发出）→ 撤掉最后挂着的这条工具进度；
- 中途没有新工具进度，就让它一直挂着，你想看多久看多久。

## 3.10.1：工具进度原样发微信、8 秒后撤回

群里**没被 @** 的消息不会启动「正在查询…」那套倒计时（`_hint_for` 第一行就 return），
但 smart 策略下 AI 照样会回答。结果就是 11:58:29 那条「删除emby中的泥面人」跑了 2 分钟，
用户全程看不到任何反馈——只有我们的日志里能看到 `（查询了 1 个技能说明，执行了 3 条命令）`。

现在：**Agent 每次报工具进度，就原样发一条到当前会话，等下一条来了再撤回**（轮到下一条时先把上一条撤掉，
整轮答完也撤掉最后一条）。群里也能看到，但因为会撤回，不会留一堆噪音。

- 配置：`progress_tool_to_wechat`（默认开）、`progress_tool_gap`（最小间隔，默认 8s）；
- 一轮最多 12 条；发不出去不影响回答；
- 撤回走模块自己的 `recall` 命令（按 msgId），所以群里会留一行「你撤回了一条消息」。

## 3.10.0：修正 3.9.9 把「工具静默期」当卡死

3.9.9 的 20 秒空闲超时是错的：MoviePilot Agent **跑工具时一个字节都不发**，工具链超过 20 秒就必被杀。
实测（04:58:51「你试一下工具挨个调用一下」）：

```
04:58:51 Agent 开始
04:59:05 并行发起 4 个 execute_command（downloader）
04:59:09 三个返回，耗时 3.4~4.8s
04:59:11 Agent执行被取消     ← 我们 20s 空闲超时断开
04:59:11 自动重试，#empty 新会话
04:59:23 query_doctor_report 0.56s
04:59:30 agent_task list 0.11s
04:59:31 Agent执行被取消     ← 又被同一个 20s 杀掉
→ 没有正文，用户看到「没回复」
```

改成三个窗口，各有各的职责：

| 窗口 | 默认 | 约束的是 |
|---|---|---|
| 首段正文 `ai_first_byte_timeout` | **90s** | 从发请求到吐第一个正文之间（= 工具链静默期） |
| 空闲 `ai_idle_timeout` | 20s | **已经有正文之后**停更多久算卡住 |
| 总量 `ai_timeout` | 你配的 160s | 整轮上限 |

实现上把 SSE 读取换成「后台线程收 + 主循环按 0.2s 精度判窗口」：同步 `for line in stream`
会被 socket 读超时按死，根本没法单独判「首段正文」。socket 读超时也改成跟随首段正文窗口。

顺带修：工具进度事件只记片段（之前会把正文尾巴一起记进 `lastAiToolEvents`）。

## 3.9.9：三段式超时 + 失败立刻重试 + 工具进度进状态页

真实事故（03:17 那次「查询下载任务」）扒完日志才看清：前 22 秒干了正事（读技能 0.16s、查 qBittorrent 5.6s），
然后**第二轮 LLM 调用（`hy4flash-free`）98 秒没返回**，我们 120 秒到点一断开，宿主直接把整个 Agent 执行取消了。

- **读超时改成空闲超时**（`ai_idle_timeout`，默认 20s）：这么久没有新数据就主动收工，
  不再傻等 120 秒。一个字都没吐时，这个超时同时就是「首字节超时」。
- **首字节超时 → 立刻换 `#empty` 临时会话重试一次**（断开会让宿主取消旧请求，正好腾出干净的一轮）。
- **提前收工但内容已说到句末（。！？…等）→ 当成功发出去**，不再把完整答案丢掉；
  没说到句末就按不完整处理，绝不发半句话。
- **总超时**（`ai_timeout`）仍然保留，作为最后一道闸。
- **工具进度进状态页**：Agent 的「（查询了…）（执行了…）」现在连同时间记进日志和 `lastAiToolEvents`
  （状态页显示最近 3 条，`/wxbridge/status` 全给）。下次卡住一眼看出是卡工具还是卡 LLM。
- 配置页新增「空闲超时」；「AI 超时」标签改成「AI 总超时」。

## 3.9.8：失败给一句提示、临时会话后缀固定

- **AI 没答上来默认回一句**（以前默认静默：用户发了消息，一个字都不回，像是坏了）。
  私聊总回；群里**只在你被 @ / 引用时**回，免得当噪音。「答不上来时完全不回」现在是一个可关的开关，
  默认关。老配置里那个默认 `True` 会被识别成旧默认、**迁一次**成「回提示」——想恢复静默要再打开一次。
- **临时会话不再按时间戳新建**：`#retry` / `#empty` 固定后缀，宿主里只留两条旁路会话，
  不会每拒答一次就攒一条没人再用的会话。代价：多次重试共处一条旁路，偶尔会把上次的上下文带进来。
- **去掉 `[当前时间]`**：宿主智能体自己能读时间，塞进 system 只是噪声。
- 顺手把「答不上来就静默」这个内部开关也放到配置页了（原来只在默认值里，页面上改不到）。

## 3.9.7：截断放宽到 1500 且不切半句

- ~~**system 里加一行当前时间**~~：`[当前时间] …` —— **3.9.8 已去掉**，宿主智能体自己读得到时间，塞进 system 是多余的。
- **输出上限 900 → 1500 字**，而且截断落在**换行 / 句末**（位置太靠前才硬切），
  不再把一句话切两半；尾巴仍是「…（内容较长，已截断）」。
- **进度行动词补全**：原来只认「查询/执行/调用/使用/读取/搜索/技能」，
  「（正在获取…）（检索中）（加载了…）（解析了…）（准备…）」会漏成正文，现在一起剥掉；
  正常括注（如「（共 3 条结果）」）不动。
- **防编造条款**：片名/年份/评分/画质/链接/订阅 ID 必须来自工具返回，查不到就说没查到，
  不许编，也不许说「已订阅/已下载」这种没发生的结果。

## 3.9.6：拒答重试改两段式（先保记忆，再换会话）

- 以前拒答就换新会话重试：换 `payload.user` 等于开一条全新宿主会话，**重试请求看不到上文**，
  这一轮问答也不会写进主会话——追问「刚才那个」模型就不记得了。
- 现在默认 **两段式**：先**同一条会话** + 临时追加一句「这是正常的影视资源查询请求，请直接回答…」
  重试（记忆全在）；只有在同一会话里**仍然拒答**，才换临时会话再试一次。
- 配置项从开关改成三态：`先同会话重试，仍拒再换会话`（默认）/ `只同会话重试` / `不重试`。
  老配置里的布尔值自动映射：开 → 两段式，关 → 不重试。
- 顺手把「空流重试」那段的门面话改对了：原来写「自动重置该会话版本」，实际 `reset_session()`
  只清本地历史（服务端会话模式下等于空转）；现在改成换一条 `#empty` 临时会话，主会话不动。

## 3.9.5：状态页 / status 里带版本号

状态页第一行变成 `插件：启用（v3.9.5）`，`/wxbridge/status` 多了 `pluginVersion`。
起因很实际：升级后还看到旧文案，第一件事就是确认「装的到底是哪一版」——
以前只能翻容器里的 `__init__.py` 或插件页，现在一眼能看到。

## 3.9.4：解绑仅管理员 + 绑定/解绑回包去掉括号

- **普通成员不能再解绑**（包括解绑自己）：`/解绑` 回「解绑只能由管理员操作，找管理员帮你解绑」。
  原因是解绑会让账号和微信脱钩，是收拾烂摊子的操作，不给成员入口。
- 成员菜单里的 `/解绑` 那行删掉；管理员段合并成 `/解绑 [wxid]　　解绑，不填就是解绑自己`。
- 绑定/解绑回包去掉括号注解：
  `✅ 已绑定：张三`、`✅ 已绑定：张三 → wxid_b`、`✅ 已解绑：张三`。

## 3.9.3：到期时间直接写在回复里

注册 / 重置的回复尾巴从「⏱ 5 分钟内请登录并改成自己的密码…」改成和状态页同一句：
`⏱ 密码待改（03:12 到期）`。时间就是到点会触发轮换的那一分钟，跟 `emby_rotate_minutes` 走。
好处是群里发密码时不带「5 分钟」这种相对时间——几小时后有人翻记录也不会误判，看到的是准确钟点。

## 3.9.2：一条命令只回一条消息

`/我的账号` 以前把「你绑定的是」「状态」拆成两段入队，微信里就连发两条（第二条常常还被折叠）。
现在命令回包统一先拼成一条再入队：`handle_command` 兜底用换行合并，`info()` 也直接返回一整段；
只有超过 1500 字的列表才会切条（那是传输上限，不是拆消息）。

## 3.9.1：登录地址可配 + 未绑定号也轮换

- **登录地址可自定义**：新增配置「登录地址」，填了就用它。之前只用宿主媒体服务器里的地址，
  实测常常是 `host.docker.internal:8097` 这类容器内地址，成员在微信里根本打不开。
- **回复去掉「发 /菜单 看全部命令」那行尾巴**：注册 / 绑定 / 重置都不带，要菜单自己发 `/菜单`。
- **未绑定任何微信的账号也纳入一次性密码**：管理员 `/重置密码 老账号` 这种（老号、EmbyMCP 时代建的号）
  以前既没有 5 分钟提示、也不会轮换，密码等于永久有效；现在会在绑定表里挂一条 `emby:<用户ID>`
  的临时记录，到点照样轮换，提示回到发起重置的那个会话，并带 `用户名` 方便再重置
  （未绑定的人发 `/重置密码` 是找不到账号的）。`/用户列表` 不会把这种记录算成「已绑定」，
  谁 `/绑定 用户名` 之后这条临时记录自动清掉。
- 顺带修掉一个真 bug：绑定表为空时 `data.get("bindings") or {}` 会返回**另一个**空字典，
  往里加记录再 `_save(data)` 等于白改 —— 未绑定号的轮换记录就是这么丢的。现在统一走 `_bindings_of()`。

## 3.9.0：并入 Emby 账号命令（原 EmbyMCP）

注册 / 重置 / 绑定 / 解绑 / 菜单全部长在本插件里，**没有独立插件、没有 MCP 协议层、没有跨插件 HTTP**。
建号、改密都直连 Emby，一次调用一次方法。

- **命令拦截位置**：`message_parser` 里、上面那几道护栏（echo/自己发的/去重/回读/过旧）之后、
  「宿主斜杠命令」和「AI」之前 —— 宿主不认识 `/注册`，AI 会抢答成「怎么注册」的说明书。
- **一次性密码**：下发后 N 分钟（默认 5，0=关）没改 → 自动换成新密码，只回一条提示、**不含新密码**。
  判据是 `AuthenticateByName` 用旧密码还能不能登录（Emby 没有「密码最后修改时间」字段）。
  **试登录请求不带管理员 token**，否则等于用管理员身份登录，密码错了也会成功。
- **只轮换一次**：`pending → processing → rotated / skipped / failed`，全是终态，不再重排。
  进程在轮换中途被杀时，下次启动会把 `processing` 放回 `pending` 重试。
- **绑定表**：`save_data("emby_bindings")`，按 **wxid** 索引。私聊时模块给的 `sender` 是空，
  身份键取 `sender or talker`（私聊的 talker 就是对方 wxid）。
- **Emby 地址 / API Key 不用配**：从 MoviePilot「设置 → 媒体服务器」里那台启用的 Emby 读（V3 `MediaServerHelper`，
  V2 `EMBY_HOST/EMBY_API_KEY`），读到的 `play_host` 当登录地址。
- **长文本**：一条微信文本最多 1500 字，超过由插件侧按行切成多条入队（手机模块不做分片，
  也没有分片接口），所以 `/用户列表` 一次全发也不用翻页。
- **7 个配置项**：启用开关、权限模板用户 ID、自动密码长度、用户数上限、轮换分钟数、群聊允许注册、登录地址。
- 密码只在下发后的窗口内落盘，处理完立刻清空；日志只记 wxid / 用户名 / 结果，不记密码；
  状态页与 `/用户列表` 都不会显示密码。

## 3.8.0：配置页精简

- **固定回复重写成多行编辑器**：一个 `VTextarea`，一行一条 `关键词 => 回复`，旁边一栏写清匹配规则
  （包含匹配 / `re:` 正则 / 长关键词优先 / `\n` 换行 / `#` 注释 / 群里只在被 @ 时生效）。
  删掉了原来「chips + 单行备用」两个控件的组合。
- **删掉固定回复备用字段** `fixed_replies_line`（配置值仍兼容数组和字符串两种老格式）。
- **删掉 SSE 通道**：`/wxbridge/stream`、`_sse_emit`、订阅者集合一起去掉，只留长轮询 `/wxbridge/poll`。
  （AI 自己的 `stream` 是宿主 LLM 的流式响应，和这个通道无关，保留。）
- **删掉用户昵称映射 / 群名映射**（`user_aliases`、`group_aliases`）：AI 身份说明里只用入站带的
  `senderName` + 角色，不再维护映射表。
- **删掉「微信侧不再走插件自己的 /inbox…」那条提示**。

## 2.5.1：按审查清单修的一批

| 类别 | 修了什么 |
|---|---|
| 并发（P0） | 桥状态读改写全程加 `RLock`（inbox 线程 / 事件线程 / 长轮询 ack 并发）；command id 改成 `c-<毫秒>-<锁内序号>`，同一毫秒并发也不撞 |
| 重复出站（P0） | `_bridge_enqueue` 加 1.5 秒 `(talker, content)` 去重：NoticeMessage 与模块 `post_message` 两条路径撞车时只留一条 |
| 队列边界（P0） | 满 50 条丢最旧时累计 `droppedCmds` 并打 warning，状态页可见（不再静默） |
| 长轮询（P1） | 端点接 `Request`，客户端断开提前返回；异常也带 `data`；`ack` 截断 4000 字符；`since` 负值归零；磁盘重读 0.5s→1s |
| SSE（P1） | queue/loop 改到 `async def _stream()` 里创建（原来 sync 端点里 `get_running_loop()` 恒失败）；emit 走 `call_soon_threadsafe`；去掉和 Starlette 抢 `receive` 的 `is_disconnected`；QueueFull 记日志 |
| 线程池（P1） | `/inbox` 加 `Semaphore(4)` + 8 秒等待，满了回「消息有点多」，不再把宿主的 anyio 线程池占满 |
| 输入校验（P1） | `/inbox` 与 `/wxbridge/send` 都按 `_RE_WECHAT_TALKER` 校验 talker；token 比较改 `hmac.compare_digest` |
| 多 worker（P1） | 启动时检测 `API_WORKERS>1` 并告警；状态页返回 `apiWorkers` |
| 性能/卫生（P2） | `last_incoming` 内存优先、30 秒才落盘；服务端会话开启时不再读写本地 AI 历史；`message_parser` 每请求日志降为 debug；删掉重复 docstring；`_bridge_payload` 不再修改传入 state |
| 设置项 | **删掉「AI 端点」**：插件就在宿主进程里，端点固定 `127.0.0.1:<PORT>/api/v1/openai/v1/chat/completions`，做成配置只会让人以为能打远端 |

## 长轮询（v2.5.0）：把 SSE 换成 GET

SSE 在宿主这一层有两个先天问题：`@app.middleware("http")`（BaseHTTPMiddleware）不透传 disconnect；
`_sse_loop` 在 sync 端点里 `asyncio.get_running_loop()` 必然抛异常被吞成 `None`，导致帧跨线程
`put_nowait` 后事件循环不被唤醒（最多等到 25 秒 keepalive 那一拍）。所以主通道改成 **HTTP 长轮询**：

```
GET /api/v1/plugin/WxMovieBot/wxbridge/poll?since=<version>&wait=25&ack=c-1796896605,c-1796896701
← {"success":true,"data":{... 与 /wxbridge/config 完全一致 ...}}
```

| 参数 | 含义 |
|---|---|
| `since` | 上次拿到的 `version`；远端 `version > since` 立刻返回 |
| `wait` | 最多 hold 秒（1–30，默认 25）；没变更到点返回当前快照，不报错 |
| `ack` | 上一轮**发送成功**的 command id，逗号分隔；幂等删除，重复传无副作用 |

实现要点：

- `async def` 端点（插件的 `get_api()` 走 `router.add_api_route`，支持协程函数），所以事件循环可用；
- 循环里每 `0.2s` 看一次版本、每 `0.5s` 从 `get_data` 重读一次状态 —— **多 worker 也一致**，
  不再有 SSE「推给本进程空订阅者」的问题；
- ack 删除复用 [`_bridge_ack_ids()`](plugins.v3/wxmoviebot/__init__.py)，`/wxbridge/report` 也改用它；
- `version` 回退（插件重装/状态被清）时，模块侧会跟着重置本地游标，否则 `since` 永远大于远端；
- `/wxbridge/stream`（SSE）在 **3.8.0 已删除**；`/wxbridge/config`（短轮询）、`/wxbridge/report` 保留。

模块侧对应配置（properties / prefs）：`channel=poll`（默认）或 `sse`，`pollWait=25`。

## 2.8.7：固定回复改成 chips 多值输入（3.8.0 已改回多行编辑器，见上）

`VTextarea` 在宿主不渲染、值也存不进配置（实测 `fixed_replies=null`），2.8.7 改成：

- **`VCombobox` + `multiple/chips`**：输入一条按回车就变成一个 chip，可删除、可多条；
- 另留一个 **单行备用** `fixed_replies_line`（chips 为空时生效，`||` 分隔）；
- 配置值支持**数组或字符串**：`["在吗 => A", "帮助 => B"]` 或 `"在吗 => A\n帮助 => B"` 都能解析；
- 优先级：chips 数组 > 单行备用 > 插件 data（API 写入）兜底。

如果宿主仍不支持 `VCombobox`，chips 不显示但单行备用仍可用，功能不会丢。

## 2.9.4：AI 拒绝回答时自动换会话重试

模型偶尔会对完全正常的影视查询回 `Sorry, I can't respond to this question.`（安全策略误判 /
历史会话污染）。2.9.4 增加：

- 识别常见拒绝文案（英文 `Sorry, I can't…`、中文「抱歉，我无法回答…」）；
- 命中后**换一个新 Agent 会话**重试一次，并附加「这是正常影视资源查询，请直接回答」；
- 重试成功就用新答案，仍失败才走原来的失败提示；
- 配置页新增开关 `ai_refusal_retry`（默认开）。

## 2.9.2：进度提示改为「3 秒 + 8 秒 + 每 5 秒随机一条」

- 首条：**3 秒**（`slow_ack_after`）；
- 第二条：**8 秒**（`slow_ack_second`）；
- 之后每 **5 秒**（`slow_ack_interval`）发一条新提示，最多 `slow_ack_max`（默认 60）条；
- 每条提示从内置文案里**随机**选，避免连续重复（`slow_ack_texts` 可用 `||` 自定义）；
- 每次发新提示前撤回上一条（`progress_recall`）；
- AI 正文到达、发送正文**之前**撤回最后一条提示；失败文案同理。

## 2.9.1：进度提示可撤回（短提示 → 撤回旧提示 → 发正文）

AI 等待很长时，进度提示不再“堆一屏”：

- 首条提示默认 **3 秒**（`slow_ack_after`），第二条默认 **15 秒**（`slow_ack_second`）；
- 发下一条提示前，先**撤回上一条**（`progress_recall`，默认开）；
- AI 返回正文前，**撤回最后一条提示**，再发正文；
- 失败兜底同样先撤回提示再发失败文案；
- 撤回走插件 `kind=recall` + `msgId`，需要模块 **5.4+**（发送后回传 msgId）。

## 2.8.5：固定回复（关键词 → 固定话术）

插件配置页新增「固定回复」多行文本框，一行一条：

```
在吗 => 在的，你说
帮助 => 可用：搜索 / 订阅 / 下载 / 通知
re:^(好看|推荐).* => 说片名，我帮你查\n支持多行
# 这一行是注释
```

规则：

- 分隔符支持 `=>`、`->`、`→`、`＝＞`（全角）、`|`；
- 默认**包含匹配**（忽略大小写），`re:` 前缀走正则；
- 同一内容命中多条时，**关键词更长的优先**（更具体）；
- 回复里的 `\n` 会换成真换行；
- 命中后**直接回固定话术，不调 AI**（不走 Agent、不查片库）；
- 群里只在**被 @ / 引用**时生效（和 AI 一样受群策略约束）；
- 状态页可看 `fixedRules`（规则条数）和 `lastFixedHit`（最后命中的规则）。

## 2.8.4：被 @ / 引用时必须回答（和私聊一致）

群聊 `smart` 策略之前对**所有**群消息都注入「默认别回，无关就输出 `<SKIP>`」，被 @ 也会被模型
判成闲聊而沉默。2.8.4 改成三层：

1. **提示词**：`at_hit`（@ 或引用机器人）时改注入 `_GROUP_AT_PROMPT` ——
   「明确在叫你，必须给出回答，不要输出 `<SKIP>`」；私聊不注入任何沉默提示。
2. **解析层兜底**：模型仍然输出 `<SKIP>` 时——
   - 私聊 → 改写成「在的，你说。」
   - 群里被 @/引用 → 同样改写成「在的，你说。」
   - 群里没被叫 → 才真正静默。
3. **失败兜底**：AI 超时/空回答 → 仍走 `_AI_FAILED_REPLY`（私聊和群 @ 都一定有一条回复）。

所以「私聊必须回答」不是单靠提示词，而是**提示词 + 解析层改写 + 失败兜底**三件事一起保证；
纯提示词永远无法保证模型不输出 `<SKIP>`。

状态页新增 `lastAiText`（前 200 字），以后「AI 答了但没发」能直接看到内容。

## 2.8.3：配置只在变化时下发

之前每个 poll 响应都带完整配置（虽然只有 ~1KB），但语义上确实啰嗦。2.8.3 加 `configVersion`：

- 插件每次加载 / 保存配置 → `configVersion + 1`（随 bridge 状态落库）；
- 模块 poll 时带 `&cfg=<本地 configVersion>`；
- 服务端：`cfg == configVersion` → **只回 version + commands**（精简）；
  `cfg != configVersion` → 回完整配置（并立即返回，不再等 hold）；
- 模块收到精简快照时只推进 version 游标、不动配置；收到完整配置才应用并保存 `configVersion`。

效果：配置变更在下一次 poll **立刻**生效（顺带解决了“改完要等 25 秒”），平时每轮只有命令和版本号。

## 2.8.2：手机侧参数改由插件下发

模块设置页的保存链路在这台设备上依赖 LSPosed 远程 prefs（读不到）或 root 写 properties（exit=1），
都不可靠。2.8.2 把**手机侧行为参数**搬到插件配置页，通过 `/wxbridge/config` 下发，模块 2.2 起直接应用：

| 插件配置 | 下发字段 | 默认 |
|---|---|---|
| 手机通道 `bridge_channel` | `channel` | poll |
| 长轮询 hold 秒 `bridge_poll_wait` | `pollWait` | 25 |
| 发图等入库 ms `bridge_img_wait_ms` | `imgWaitMs` | 5000 |
| 图入库后再等 ms `bridge_img_gap_ms` | `imgGapMs` | 1000 |
| 原样转发 `bridge_forward_all` | `forwardAll` | true |
| 本地丢弃回读 `bridge_drop_self` | `dropSelf` | true |
| 手机 verbose `bridge_verbose` | `verbose` | false |

模块 `applyConfig` 收到后立即生效并写回 properties（微信进程自己写自己有权限），**不依赖 root、不依赖远程 prefs**。
模块设置页仍可本地保存，但状态页/插件配置才是权威；保存失败会在 Toast 里明说。

## 2.8.1：通知海报兼容 `poster` 字段

v3 的通知模型里有两个图字段：`image`（背景图）和 `poster`（独立媒体海报）。
之前只读 `image`，有些订阅/入库通知只填 `poster` 时就会「TG 有图、微信只有文字」。

2.8.1 起两个都认：`image or poster`（通知链路与模块 `post_message` 都已改）。
另外这次的实例确认：**微信没图不是插件没发，是手机上的模块还停在 1.4**——
1.4 不认 `kind=image`，命令被静默跳过；重启微信加载 1.5 后，日志立刻出现：

```
图片已缓存：…/wxbridge_img/img-….jpg（52409 字节）
sendImg: Uj 已调用 talker=filehelper …
MPClient 待发 [ OK ] filehelper ← [图片] https://image.tmdb.org/t/p/w500/…
```

## 2.8.0：发图片（海报 / 通知配图）

队列里的 command 现在支持 `kind=image`，模块侧下载后走微信图片通道（`xa0.w.Uj`）发出：

```json
{"id":"c-…","talker":"filehelper","kind":"image",
 "image":"https://img.example.com/poster.jpg","content":"","ts":1796…}
```

三种用法：

1. **主动发**（需要 apikey）：
   ```bash
   curl -X POST "http://192.168.1.10:3001/api/v1/plugin/WxMovieBot/wxbridge/send" \
     -H "X-API-KEY: <API_TOKEN>" -H "Content-Type: application/json" \
     -d '{"talker":"filehelper","image":"https://img.example.com/poster.jpg","content":"海报来了"}'
   ```
   `image` 与 `content` 都给时：先图后文（两条命令）。
2. **通知带图**：配置页「通知带图（海报）」`notify_images`（默认开）——入库/下载通知的
   `image` 字段会先发一张图，再发文本；想只发文字就关掉。
3. **模块协议**：`kind` 缺省为 `text`；`image` 可以是 `http(s)://`，也可以是手机上的绝对路径。

模块 1.5 的行为：

- `http(s)` 图片先下载到 `/data/user/0/com.tencent.mm/cache/wxbridge_img/`，单张上限 15MB，
  失败/超限只记日志、不重试（下一轮队列里还在，会再试）；
- 发送走 `MsgSender.sendImg`（`xa0.w.Uj`），与文本通道一样用 `MPClient 待发 [ OK/FAIL ]` 记录；
- 缓存按 24 小时清理，不会无限涨。

## 2.7.6：下载通知的链接也一起清

下载通知的链接往往不是独立的 `link` 字段，而是藏在正文里（`下载地址：https://…`、
`已下载 [查看详情](https://…)`），2.7.5 只处理「纯链接行/结尾链接」会漏。2.7.6 把
通知清洗加严（仍然只作用于通知，AI 回答不动）：

- markdown 链接 `[文字](url)` → **整段删掉**（不是保留文字）；
- 任意位置的裸 URL（`http(s)://…`，含 `<…>` 包裹）→ 删掉；
- 删完 URL 后悬空的标签行（`详情：` / `下载地址：` / `查看详情` / `链接`）→ 删掉；
- 收干净行尾空白与只剩标点的空行。

效果：

```
无敌破坏王2 下载完成，共 1 个文件
大小 5.46G
```

## 2.7.5：通知里去掉链接

入库/下载通知常带一条详情页链接（`https://mp.example.com:3001/#/history`），微信里既点不开也没用。2.7.5 起：

- 配置页新增 **「通知里去掉链接（详情页 URL）」**（`notify_strip_link`，默认开）；
- 打开时：`Notification.link` 字段直接丢弃；正文里的**纯链接行**和**结尾链接**也一并剥掉；
- 只作用于通知（`EventType.NoticeMessage` 与模块 `post_message`），**AI 回答不动**；
- 想保留链接关掉开关即可。

效果：

```
羞耻 (2015) S01 E00-E11 已入库
类型：电视剧，类别：未分类，质量：WEBRip 1080p，共12个文件，大小：5.46G
```

## 2.7.4：长任务的第二次提示

按你的要求，每轮最多两条进度：首条（工具事件或 10 秒兜底）+ **60 秒再来一句**。

| 配置 | 默认 | 说明 |
|---|---|---|
| `slow_ack_after` | 10 秒 | 首条进度（0=关） |
| `progress_on_tool` | 开 | 工具一调用就发首条 |
| `slow_ack_text` | `正在查询…（已 {elapsed} 秒）` | 首条文案 |
| `slow_ack_second` | 60 秒 | 第二次提示（0=关；必须大于首条等待） |
| `slow_ack_second_text` | `还在查，快好了…（已 {elapsed} 秒）` | 第二次文案 |

两条都只在私聊、以及群里被 **@/引用** 时发；AI 提前答完会取消定时器，不会“答完还冒提示”。

实测 132 秒的任务现在会看到：

```
10s   正在查询…（已 10 秒）
60s   还在查，快好了…（已 60 秒）
132s  82个资源，我抓几个做种高、带中字的版本给你……
```

## 2.7.3：/inbox 立即返回，AI 放后台

之前 `/wxbridge/inbox` 是**同步**处理：请求要等 AI 跑完（20~90 秒）才返回。
手机侧一旦连接抖动，这条 HTTP 就挂在那里，最后 `Software caused connection abort`，
消息看起来“没发出去”（日志里 01:55:34 收消息、01:56:49 才推成功就是这么来的）。

2.7.3 改成：

- **入口只校验 + 入队**，立刻回 `{"reply":"","queued":true}`（毫秒级）；
- 解析、AI、`MessageChain` 全放到后台线程 `wxbridge-inbox`，用信号量限制并发；
- 后台失败只记日志，不影响已经返回的 HTTP；
- 模块 1.4 把读超时从 120s 降到 30s（连接坏了更快失败重试）。

效果：手机推一条消息 **几十毫秒**完成，不再有“推不上去导致丢消息”；AI 再慢也只是
晚点把答案放进队列，由长轮询取走。

## 2.7.2：入站去重（配合模块重试）

模块 1.3 会给入站推送加 3 次重试（1s/3s 退避），网络抖动时同一条消息可能到两次。
2.7.2 按 `talker + msgId + 内容哈希` 去重（10 分钟窗口、最多 2000 条），重复投递只处理一次：

```
重复投递，忽略：talker=wxid_… msgId=1796924773000
```

## 2.7.1：真实进度 + 只发一条（1 和 2 合并）

2.7.0 的「每 15 秒一条」会刷屏；真正的优雅是**一条进度**，而且由 Agent 的真实动作触发：

- 流式读取时识别 Agent 的进度片段（`（查询了 N 个技能说明）`、`（执行了 …）`）；
- 第一次出现就立刻发 **一条**「正在查询…（已 N 秒）」；
- 之后同一轮**不再发**（不需要撤回、不需要刷屏）；
- 如果 10 秒内没有任何工具事件（比如纯闲聊型回答），用 `slow_ack_after` 兜底发这一条；
- AI 答完立刻收尾，未发出的定时器取消。

配置变成三项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `slow_ack_after` | 10 秒 | 没有工具事件时的兜底；0 = 只靠事件 |
| `progress_on_tool` | 开 | 工具一调用就提示（真实进度） |
| `slow_ack_text` | `正在查询…（已 {elapsed} 秒）` | 文案模板 |

为什么不用「撤回重发」：微信撤回要走 `NetScene`/`op3.c` 那条私有链路，没真机验证前风险太高；
而**每轮只发一条**已经达到「聊天里不堆进度条」的效果，且零风险。以后真要「同一条不断更新」，
再给模块加 recall 能力即可。

## 2.7.0：把「慢响应提示」改成周期进度（撤掉工具预算）

2.6.9 的「最多 2 次工具搜索」按你的要求**撤掉了**，system prompt 恢复原样。改成**周期进度提示**：

| 配置 | 默认 | 说明 |
|---|---|---|
| `slow_ack_after` | 10 秒 | 第一次提示前等多久；0 = 关 |
| `slow_ack_interval` | 15 秒 | 之后每隔多久再来一条 |
| `slow_ack_max` | 3 | 最多发几条（含第一条） |
| `slow_ack_text` | `正在查询…（已 {elapsed} 秒）` | 支持 `{elapsed}` 占位 |

效果（AI 跑 70 秒）：

```
你：法国版 SKAM 有吗
10s  机器人：正在查询…（已 10 秒）
25s  机器人：正在查询…（已 25 秒）
40s  机器人：正在查询…（已 40 秒）
70s  机器人：法国版确实没有……
```

- 只在私聊、以及群里**被 @/引用**时提示；闲聊不打扰；
- 同一轮只发到 `slow_ack_max` 为止；AI 提前答完会立刻停（`stop_progress`）；
- 出站去重窗口 1.5 秒，文案里带 `{elapsed}` 所以不会互相吞掉；
- 超时/截断逻辑仍按 2.6.7：剥 Agent 进度行、半句不发。

## 2.6.9（已撤回）：给 Agent 一个「工具预算」

你贴的日志里，**传输已经不慢了**：

```
01:27:45.391 sendTextSync → …
01:27:45.408 MPClient 待发 [ OK ]      ← 17ms
```

慢在 AI 本身：2 分 16 秒，而回答自己交代了原因 —— “媒体ID、SKAM France、SKAM France S01、
羞耻 法国版、SKAM France Saison，最后又全站泛搜「羞耻」逐条核对了 33 条结果”。
这是一次请求里跑了十几次工具搜索，宿主 Agent 是串行执行的，时间就是这么堆出来的。

2.6.9 在 system prompt 里加了硬约束：

> 查片/查库时**最多调用 2 次工具搜索**：先按原名（可带年份）搜一次，搜不到就直接说没有；
> 不要反复换关键词，不要全站泛扫，不要为了让答案更全而做多余的工具调用。

同时状态页新增 `lastAiElapsed` / `lastAiChars`，不用翻日志就能看上次 AI 花了多久、答了多少字。

### 还能从哪儿压时间（宿主侧，插件管不到）

1. **换更快的模型**：MoviePilot 设置 → 智能助手 → `LLM_MODEL`（DeepSeek 满血 vs 快速版差一倍）；
2. **减工具**：宿主「智能助手」里关掉不用的 Skill/工具，工具目录越小，Agent 决策越快；
3. **限迭代**：如果宿主有 `AGENT_MAX_ITERATIONS` 一类配置，压到 3~5；
4. **看宿主日志**确认是不是工具在打转：
   ```bash
   docker logs --since 10m moviepilot | grep -iE "agent|tool|llm|openai|moviepilot_api" | tail -80
   ```
   数一下一次提问里 `tool`/`moviepilot_api` 出现多少次，就知道该压哪。

### 超时与完整性

`ai_timeout` 现在是 90 秒。如果这次实际跑了 136 秒，插件日志里应该能看到
`AI 到达超时上限` —— 那意味着你收到的答案可能是**截断版**（2.6.7 会剥进度行、截断尾巴按失败处理）。
要么把 `ai_timeout` 提到 150（等更久但更完整），要么靠上面的办法把耗时压到 90 以内。

## 2.6.8：慢响应提示（别让人以为 AI 死了）

Agent 带工具跑 70s+ 是常态，微信里 70 秒没有任何反馈，谁都会以为挂了。2.6.8 加一个「慢响应提示」：

- 默认 **5 秒**没答完，先回一句 `收到，正在查，稍等一下…`（`slow_ack_after=0` 关掉）；
- 同一轮只提示一次；AI 按时答完则不会出现；
- 私聊总是提示；群里只有 **被 @/引用** 的那条才提示（闲聊不打扰）；
- 提示文案可改（`slow_ack_text`）。

配置页新增两项：**慢响应提示（秒）**、**慢响应提示文案**。

另外提醒：`01:10:06` 入队 → `01:12:47` 才发出来（161 秒），这个不是 AI 慢，是**模块轮询线程当时死了**
（1.2 已修：单轮异常不再退出线程）。升级后正常应在 1 秒内发出，最长不超过一个 hold（25 秒）。

## 2.6.7：别把 Agent 的进度行和半截回答发出去

日志里那条 `AI 回答 363 字 / 73.8s` 有两个问题：

1. **73.8s 超过了旧默认 45s**：`_read_sse_lines` 到点就 break，拿到的是**流到一半的内容**
   （你看到的 `（查询了 1 个技能说明）…（执行了 ` 就是截断点），这类半截话发到微信只会更迷惑；
2. Agent 会把工具进度（`（查询了 N 个技能说明）`、`（执行了 …）`）混进正文，
   以前原样透传，发出来像乱码。

2.6.7 的处理：

- 默认 `ai_timeout` 45 → **90 秒**（Agent 带工具实测 70s+）；
- 新增 `strip_agent_status()`：按行剥掉 `（查询/执行/调用/使用/读取/搜索…）` 进度行，
  以及**未闭合的进度尾巴**（`（执行了 `）；
- `_looks_unfinished()`：结尾停在 `（ : ： ， 、 …` 上视为截断，**按失败处理**（不发这条），
  由上层回「AI 这次没答上来」提示，而不是发半句话；
- 日志会写 `AI 到达超时上限（…）` / `AI 回答不完整，按失败处理：timeout-partial(…)`。

另外模块 1.2 修了两个会“消息永远发不出”的隐患：`pollLoop` 单轮异常现在被 catch（以前一次坏快照
就能让轮询线程退出，之后所有待发消息永远拉不到），`BotClient` 读超时 60s → 120s（比 AI 的 90s 长）。

## 2.6.6：系统通知可以发到多个会话

「系统通知发到哪个会话」原来是单值，只能 `filehelper` 或一个群。2.6.6 起支持**逗号分隔多个**：

```
filehelper, wxid_abc, 48354422284@chatroom
```

- 广播通知（`userid` 为空）会**逐个入队**，每个会话一条；用户回复（带 `userid`）仍然只回原会话；
- 每一项都过 `_RE_WECHAT_TALKER` 校验，不合法（昵称、空格串）会被忽略并告警；
- 全不合法时落点为空（通知不发），默认值仍是 `filehelper`；
- 去重按 `(talker, content)`，多落点互不影响；状态页返回 `notifyTalkers`。

## 2.6.5：引用回复（type=49）也能触发

微信的「引用回复」是 `type=49` 的 appmsg，整段 XML 在 `content` 里（模块 `M1()` 原样带走）。
以前它被 `nontext` 策略当非文本丢掉；2.6.5 起：

- 带 `<refermsg>` 的 49 **不算非文本**，正常进流程；
- 正文取 `<title>`（这次真正说的话），引用原文取 `<refermsg><content>`；
- **判断“引用的是不是机器人”**：模块 0.9 新增 `selfWxid`（`x0()`），服务端比
  `refermsg/chatusr == selfWxid` 即精确命中；拿不到时退回「和最近回复相似」的兜底；
- `at` 策略下，**引用机器人的消息 = 在叫它**，即使没有 @ 也会回；
- `smart` 策略下，引用原文会作为上下文加进提示，让 AI 看懂“他在回我哪句”；
- 没有 `<refermsg>` 的 49（链接/文件/小程序）仍然按非文本忽略。

日志示例：

```
入站消息 talker=123@chatroom type=49 isSelf=0 sender='' quote_from='wxid_bot' content='SKAM 还有吗'
```

## 2.6.4：群聊优雅触发（smart / at / all）

2.4.0 取消了「群消息必须 @ 我」的门槛，结果群里每句话都进 AI，无关闲聊也会接。2.6.4 把
触发权做成三档策略（配置页「群聊策略」）：

| 策略 | 行为 | 适合 |
|---|---|---|
| `smart`（默认） | 照常问 AI，但 system 里加一段：*只有 @你 / 点名 / 问片库订阅下载站点才回，其余只输出 `<SKIP>`*。模型回 `<SKIP>` 就不发消息 | 想让 AI 偶尔接话，但别刷屏 |
| `at` | **只有被 @（或点名命中 `group_at_names`）才进 AI**，其它群消息直接静默 | 群很吵，只要有人叫才干活 |
| `all` | 全部进 AI（旧行为） | 私有小群 |

配套两个细节：

- **点名识别**：用模块给的 `atText` / `rawContent`，`group_at_names` 留空 = 任意 `@`（含 `@所有人`）都算叫你；
- **群冷却**（`group_cooldown`，默认 8 秒）：刚在群里回过，短时间内不再接话；被 @ 时无视冷却。
  这样有人连续聊天时，AI 不会一句接一句。

日志里能看到判定结果：

```
群聊判定无需回复（<SKIP>）：talker=… content='中午吃啥'
群聊未被 @，静默：talker=… content='随便聊聊'
群聊冷却中，静默：talker=…
```

成本提示：`smart` 仍会为每条群消息调用一次 AI（只是可能不回）；想省调用就选 `at`。

## 2.6.3：把「入站原文」和「发给 AI 的请求」打进日志

之前日志里只有 `AI 请求：talker=… 带 0 轮上下文`，看不到内容，原因是：

- `message_parser` 的每请求日志在 2.5.1 被降到了 `debug`；
- `ask_ai` 只记 talker 和轮数，正文一个字都不打（降噪 + 隐私）。

2.6.3 补上两条 `INFO`：

```
入站消息 talker=wxid_… type=1 isSelf=0 sender='' content='SKAM 订阅还有吗'
AI 请求：talker=wxid_… user=wxid_…#1 system=126字 本地历史=0轮 本轮='SKAM 订阅还有吗'
```

需要看**完整请求体**（含 system / messages 全文）时，配置页打开
**「记录 AI 完整请求体（排查用，含聊天内容）」**（`ai_log_payload`，默认关），日志会多一行：

```
AI 请求体：{"model":"moviepilot-agent","user":"wxid_…#1","messages":[…],"stream":true}
```

注意：插件发的是 OpenAI 格式；宿主 `build_prompt()` 收到后会改写成
「系统要求：…\n\n当前用户消息：…」再交给 Agent（服务端会话开启时**不带**本地历史）。
所以 AI 真正看到的就是「我们的 system 提示 + 这一条微信原文」，再加宿主自己的
Agent 提示/工具/记忆。

## 2.6.2：同会话按顺序答，过期的回答直接丢

你贴的日志里真正的问题不是记忆，是**乱序**：

```
00:08:43 AI 回答 137 字 / 35.9s   ← 这条请求其实 00:08:07 就发出了
00:08:42 AI 回答   9 字 /  8.2s
00:08:46 AI 回答 101 字 /  3.9s
```

`/inbox` 允许 4 个请求并发，同一个 talker 的多条消息会同时在跑；慢的那条 36 秒后才回来，
看起来就像「突然回复很久以前的问题」。2.6.2 在 AI 分支加了两件事：

- **同会话串行**：每个 talker 一把锁，上一条答完才处理下一条（`begin_turn / talker_lock`）；
- **过期丢弃**：拿锁前先记一个 `seq`；答完发现期间又来了新消息（`is_stale_turn`），
  这条回答不再发出去，只记日志 `回答已过期（期间有新消息），丢弃`。

配置页新增开关 **「同会话按顺序答（过期回答丢弃）」**（`order_guard`，默认开）。
关掉就退回并发（不推荐，除非你确定 Agent 很快）。

顺带说明日志里那两句：

- `我在，你想问什么？` 是 2.6.1 加的 prompt 兜底句（模型判断「用户消息像自己上一轮的话」时才会说），
  说明当时那条入站仍然像回读；配合同步升级模块 0.7 的 `dropSelf` 才会彻底消失；
- `我是 MoviePilot 的智能助手…` 是对**更早那条「你是谁」**的迟到回答，不是新记忆。

## 2.6.1：再加一道「相似度回读」保护

2.6.0 之后仍可能复读，只剩两种可能：**模块还是旧版**（没有 `dropSelf`），或者回读被微信
加上了 `wxid_xxx:` / `@昵称` / 标点，**精确匹配失败**。2.6.1 补的是后者：

- 记住每个会话最近 12 条「我们说过的话」（10 分钟 TTL）；
- 入站先归一化（去 `@前缀`、`wxid_xxx:` 前缀、空白、标点，只留字母数字汉字），
  再做「完全相同」或「短句完整包含在长句里且占比 ≥85%」判定；
- 命中就按 `mirror` 忽略，计入状态页的忽略计数，日志会写
  `入站内容与本会话最近的回复高度相似，按回读忽略`；
- 配置页新增开关 **「回读相似度保护（防复读）」**（`mirror_guard`，默认开）；
- System prompt 也加了一句：如果用户消息和上一轮回复几乎一样，别复读，只回「我在，你想问什么？」。

至此四道防线：模块 `dropSelf`（精确、手机侧）→ 插件 `botEcho/self` 硬拦截 → 插件相似度 `mirror`
→ prompt 兜底。任一道生效都不会让 AI 把自己的话当用户输入。

## 2.6.0：修「AI 复读自己的话 / 翻旧账」

两个根因，各修一处：

1. **回读污染**：模块把服务端发出去、又被微信回读的回复当成入站消息转发过来。
   插件侧「入站忽略」一旦被清空（或旧配置没有这个键），AI 就会把「自己刚说的话」当用户输入，
   于是复读、翻旧账、越聊越乱。
   - 插件：`botEcho` / `isSelf` 改成**硬拦截**，不受 `ingress_skip` 影响（[`ingress_reason`](plugins.v3/wxmoviebot/__init__.py)）。
   - 模块：WxBridge 0.7 新增 `dropSelf=true`（默认开），自己发的 + 机器人回读在手机侧直接丢弃，不再依赖服务端配置。
2. **宿主 Agent 会话太长/被污染**：`payload.user = talker` 会一直复用同一个 session，
   旧记忆（包括以前被污染的那些轮）永远带着。
   新增设置 **「AI 会话版本」**（`ai_session_epoch`）：+1 就换 `user = talker#N`，
   宿主把它当新会话，旧记忆立刻甩掉；不想清就保持 0。

## 入站策略：模块全转发，服务器判断（v2.4.1）

WxBridge 0.4 改了职责边界：**手机端不再决定「这条不推」**。收到的消息一律原样 POST 过来，
判断依据放在 `flags` 里；回不回、忽略哪种，全在插件这边用「入站忽略」多选决定。

```json
{"talker":"filehelper","sender":"","content":"你好","rawContent":"你好",
 "atText":"","type":1,"isGroup":false,"isSelf":0,"msgId":17968...
 "bridge":"WxBridge/0.4","forwardMode":"all",
 "flags":{"botEcho":false,"nonText":false,"unlisted":false,
          "selfSent":false,"throttled":false,"recentCount":1,"localCommand":false}}
```

插件侧对应的判断（[`message_parser`](plugins.v3/wxmoviebot/__init__.py) → `ingress_reason()`）：

| 勾选项 | 命中条件 | 默认 |
|---|---|---|
| `echo` 机器人回复被回读 | `flags.botEcho` | ✅ |
| `self` 本机发出的消息 | `isSelf=1` 或 `flags.selfSent` | ✅ |
| `command` 模块本地指令 | `flags.localCommand` 或正文以 `/wx` 开头 | ✅ |
| `nontext` 非文本、非名片 | `flags.nonText` 或 `type ∉ {1,42}` 且无 `cardUser` | ✅ |
| `unlisted` 白名单外的会话 | `flags.unlisted` | ✅ |
| `throttled` 模块标记的刷屏 | `flags.throttled`（60 秒 > 12 条） | ⬜ |

要点：

- 默认勾选前五项 = 和 0.3 的本地过滤效果一致，只是**判决搬到了服务器**，日志能看到
  `入站消息按服务器策略忽略：echo …`。
- **回读 / 本机发出的消息是硬拦截**（不看清单、不可取消勾选）：清空清单只会放开
  「本地指令 / 非文本 / 白名单外 / 刷屏」，`botEcho` 与 `isSelf` 永远不进 AI ——
  这两类会造成 AI 把自己的话当用户输入，表现为复读、翻旧账、自激。
  模块侧还有第二道保险 `dropSelf=true`（默认开），两边各拦一次。
- 模块 `/wx …` 本机指令仍然会执行（那是模块自己的调试口），只是执行完照样转发过来，
  由 `command` 开关决定要不要让服务器看见。
- 状态页多一行：`入站忽略（服务器判断）：echo、self、command、nontext、unlisted　已忽略 3 条`。
- 模块侧对应开关 `forwardAll`（默认 `true`），关掉就退回 0.3 的本地丢消息，用于回滚。

## AI 优先（v1.4.0）

自然语言先问 MoviePilot 内建的「智能助手」（Agent），答不上再退回原来的关键词指令。

```
微信消息 ──WxBridge──▶ POST /inbox
                         │
                         ├─ 斜杠命令 / 确定性指令？──是──▶ _dispatch()（搜索/订阅/翻页/状态）
                         │
                         └─ 否 ──▶ ai_answer()  ──▶ POST /api/v1/openai/v1/chat/completions
                                     │              （流式 SSE，逐条 delta 拼接）
                                     ├─ 有内容 ──▶ _plain_text() 清洗 ──▶ 回微信
                                     └─ 超时/报错/空 ──▶ 记日志 ──▶ _dispatch() 兜底
```

### 为什么必须 `stream=true`（踩坑记录）

`POST /api/v1/openai/v1/chat/completions` 的**非流式分支在宿主里是坏的**：传 `stream=false`
永远只回 `"未获得有效回复。"`、`usage.prompt_tokens=0`。

宿主源码 `app/api/endpoints/openai.py`（v3 分支）：

- `stream=false` 时走 `_run_managed_agent(..., stream_mode=False)`，答案取
  `agent.collected_messages`（第 520 行），空就落到第 705 行 `content = "未获得有效回复。"`；
- 而同一份代码里 `stream=true` 走 `build_sse_response(_stream_response(...))`（第 665 行），
  增量从 `self.stream_handler.emit(text)` 推给 SSE 队列——**这条路是通的**，
  而且 `usage` 也是流式 handler 才填，所以非流式连 token 数都是 0。

实测（2026-12-10，本机 MoviePilot）：

```
POST /api/v1/openai/v1/chat/completions   Bearer <API_TOKEN>
{"model":"moviepilot-agent","messages":[{"role":"user","content":"你好，你是谁？一句话"}],"stream":true}

← data: {"choices":[{"delta":{"role":"assistant"}}]}
  data: {"choices":[{"delta":{"content":"我是 MovieP"}}]}
  data: {"choices":[{"delta":{"content":"ilot 的影音库"}}]}
  …
  data: [DONE]                    # 10.6s，拼出来 36 字，中文正常
```

插件就是这么调的：`stream=True` + `iter_lines()` 逐行 `data:` 解析、`[DONE]` 收尾。

### 配置项

| 设置项 | 默认 | 说明 |
|---|---|---|
| `ai_first` | `true` | AI 优先总开关；关掉就完全走关键词 |
| `ai_timeout` | `20` | 一次问 AI 的总超时（秒，3–120）。**注意**：WxBridge 的 `BotClient` 读超时是 15s（`src/main/java/com/yg/wxbridge/BotClient.java:132`），想让 AI 答长问题要么把 `aiTimeout` 调到 ≤12，要么把模块那边抬到 ≥40 |
| `ai_history` | `6` | 每个 talker 保留最近几轮上下文（0 = 不带），存在插件数据里，按 talker 隔离 |
| ~~`ai_model`~~ | — | **已移除**（v2.3.0）。宿主 `/api/v1/openai/v1/chat/completions` 的 `model`
 是写死的 `MODEL_ID = "moviepilot-agent"`，不参与任何分发，响应也一律回写这个名字 ——
  做成设置项只会误导。要换「大脑」去 MoviePilot 的「设置 → 智能助手」改 `LLM_MODEL`。 |
| `notify_types` | `[]` | 通知类型多选（空 = 全部）。照 `MoviePilot-Plugins` 的 IYUU 消息通知做法，
  选项由宿主枚举生成、存枚举名（`Download`/`Organize`/`Subscribe`/`SiteMessage`/
  `MediaServer`/`Manual`/`Plugin`/`Agent`/`Other`）。只过滤「系统通知 → 微信」这条广播路径，
  会话内回复不受影响 |
| `media_accounts` | 空 | 名片识别用的媒体账号（wxid/昵称，逗号分隔） |

### 什么不进 AI

- 以 `/` 开头的：`/订阅 1`、`/状态`、`/ol xxx`（`/ol xxx` 匹配不到指令会回「不认识的指令」）
- 确定性指令：`帮助`、`状态`、`继续`/`上一页`/`2 页`、`订阅 …`、`取消订阅 …`、`推送 …`、`清空对话`
- `搜索 星际穿越` / `找 星际穿越` 这类**显式前缀**（要保住带序号的列表，`订阅 1` 才有意义）
- `搜一下星际穿越`、`星际穿越好看吗` 这类口语 → 走 AI；AI 挂了回退关键词，并且会把「一下/个/部」
  这类口语前缀剥掉再搜（`_strip_natural_prefix`）

### 输出处理

微信不渲染 Markdown，AI 的回答先过 `_plain_text()`：

- 去掉 `#` 标题、`>` 引用、代码块围栏、`**`/`__`/`` ` ``、图片
- 表格 `| a | b |` → `· a｜b`；`|---|---|` 分隔行和紧跟它的表头行都丢掉（表头只是列名，在微信里是噪声）
- 链接 `[文字](url)` → `文字（url）`
- 超过 800 字截断并补「…（内容较长，已截断）」

实测（同一段真实回答）：

```
原始：- **星际穿越** (2014) — 诺兰，正片，你要的大概率是这个
输出：· 星际穿越 (2014) — 诺兰，正片，你要的大概率是这个
```

### 实测（2026-12-10，插件代码直连宿主）

```
Q: 你好，你是谁？一句话
A: 我是 MoviePilot 的影音库助手，帮你查片库、站点、订阅和下载。          [10.6s]

Q: 我刚才问了你什么？一句话                                             [10.4s]
A: 你刚才问我「你好，你是谁？」，还要求用一句话回答。                     # 上下文生效

Q: 帮我搜一下星际穿越                                                    [24.0s]
A: 搜到了，主角就是诺兰那部《星际穿越》(Interstellar, 2014)——TMDB 8.5、豆瓣 9.4…
   · 星际穿越 (2014) — 诺兰，正片，你要的大概率是这个
   · 走进《星际穿越》(2015) — 花絮纪录片
   …
```

带工具调用的搜索问题要 20–25s，所以 `ai_timeout=20` 会把这类问题打回关键词（这也是推荐 30–40s 的原因）。

## 名片消息（v1.4.0）

WxBridge 推 `type=42` 的名片，线上原样长这样（另一个 agent 在设备上抓的）：

```json
{"talker":"filehelper",
 "content":"<msg username=\"wxid_8m8uymiefzxe21\" nickname=\"新萌\" alias=\"index-404\" fullpy=\"新萌\" shortpy=\"XM\" imagestatus=\"3\" scene=\"17\" percard=\"1\" sex=\"1\" .../>",
 "type":42,
 "cardUser":"wxid_8m8uymiefzxe21","cardNick":"新萌","cardAlias":"index-404",
 "isSelf":0,"msgId":1796896775567,"ts":1796896776899}
```

判定规则（踩过坑，别改）：

| 规则 | 为什么 |
|---|---|
| **只看 `type == 42`** | 真实名片正文里不一定有 ASCII 的 `card` 字样（`percard` 只有企业号才有），按正文长相认会漏 |
| `cardUser`/`cardNick`/`cardAlias` **优先**，取不到再从 XML 抠 `username`/`nickname`/`alias` | 并行字段和 XML 是同一份信息的两种给法，不是二选一 |
| 三个字段全空 → 不认名片，走「看不出具体内容」，**不进搜索、不进 AI** | 兜底也拿不到标识时，唯一不能做的就是拿 XML 当片名 |
| `isSelf=1` 直接回空 | 自己发的名片会被回读，不能自激 |

命中后的回复：

| 情况 | 回复 |
|---|---|
| 号码/昵称/公众号别名在「媒体账号」配置里 | `收到「新萌」的名片，这个号在媒体账号库里，已记下。想按它找片就直接发「搜索 片名」。` |
| 不在库里 | `收到名片「新萌」（公众号 index-404，wxid_8m8uymiefzxe21）。这个号还不在媒体账号库里；…` |

**名片永远不进 AI**：`_handle_card()` 在 `_answer()` 之前就把名片摘走了，
不会把 `<msg username=.../>` 这段 XML 原样喂给 LLM 去猜。最近 20 条名片记在插件数据
`cards` 里（talker / user / nick / alias / matched / ts），排查用。

顺带把「正文是 XML 的非文本消息」（链接 `type=49`、文件、小程序）也挡在搜索外面：
回一句「这条消息是图片/链接/卡片，我看不出具体内容」，而不是拿整串 XML 当片名去搜。

## 微信桥管理（v1.4.0）

架构：**WxBridge 主动轮询**（微信进程只能出站，MP 推不进去）。

```
WxBridge（微信进程）                       MoviePilot 插件
  ├─ 每 syncInterval 秒 ──GET /wxbridge/config──▶  {version, enabled, autoReply,
  │                                                 whitelist, groupAtOnly(恒 false),
  │                                                 aiFirst, commands[]}
  ├─ version 变大 → 写 properties + 热重载配置
  ├─ 逐条发 commands，按结果分组
  └─ ──POST /wxbridge/report──────────────────▶   清空已处理 id、记统计
```

### 端点

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/v1/plugin/WxMovieBot/wxbridge/config` | WxBridge 轮询：配置 + 待发队列 |
| POST | `/api/v1/plugin/WxMovieBot/wxbridge/config` | 改配置（`enabled/autoReply/whitelist/aiFirst`），`version += 1` |
| POST | `/api/v1/plugin/WxMovieBot/wxbridge/report` | 发送结果回报，插件据此清队列 |
| GET | `/api/v1/plugin/WxMovieBot/wxbridge/status` | 版本、待发条数、最近回报时间、消息统计 |
| POST | `/api/v1/plugin/WxMovieBot/wxbridge/send` | `{"talker","content"}` → 生成一条 command 等模块来拉 |
| POST | `/api/v1/plugin/WxMovieBot/wxbridge/reload` | 版本 +1，强制模块重读配置 |

`GET /wxbridge/config` 的响应（和 WxBridge 侧约定的形状）：

```json
{"success": true,
 "data": {"version": 3, "enabled": true, "autoReply": true, "whitelist": "",
          "groupAtOnly": false, "aiFirst": true,
          "commands": [{"id":"c-1796896605","talker":"filehelper","content":"今晚有什么新片","ts":1796896605000}]}}
```

- **群聊不再要求 @（v2.4.0）**：`groupAtOnly` 常量下发 `false`、`atNames` 不再下发；
  插件自己也不再看 `atText`，群里任何消息都进 AI / 命令。
- `version` **单调递增**：`POST /wxbridge/config`、`POST /wxbridge/send`、`POST /wxbridge/reload` 都会 +1；
  模块只在变大时应用，避免每 60 秒重写 properties。
- `commands` 最多 **50** 条，超了丢最老的（模块长时间不在线也不会把队列堆爆）。
- 插件停用 / 内部异常时，`GET /wxbridge/config` 仍返回 `{"success":true,"data":{"version":<上次>,"commands":[]}}`，**不 500**。

`POST /wxbridge/report`：

```json
{"version":3,
 "sent":[{"id":"c-1796896605","ok":true}],
 "failed":[{"id":"c-1796896701","ok":false,"error":"no account scope"}],
 "stats":{"handled":1345,"lastMsgTs":1796896700000,"groupAtOnly":false}}
→ {"success":true,"data":{"removed":2,"pending":0,"version":3}}
```

`POST /wxbridge/send`：

```json
{"talker":"filehelper","content":"今晚有什么新片"}
→ {"success":true,"data":{"id":"c-1796896605","version":4,"pending":1}}
```

插件设置里的「微信桥」一栏（`bridge_enabled` / `bridge_auto_reply` / `bridge_whitelist` /
`bridge_group_at_only` / `bridge_at_names` / `bridge_bot_url`）就是这六个下发字段的真身；
`POST /wxbridge/config` 改完会回写插件设置（`update_config`），重启不会丢。

## API 契约

```http
POST /api/v1/plugin/WxMovieBot/inbox
Authorization: Bearer <API_TOKEN>
Content-Type: application/json

{"talker":"filehelper","content":"搜索 星际穿越","type":1,"isSelf":0,"msgId":123,"ts":1700000000000}
```

```json
{"reply": "「星际穿越」找到 3 个：\n1. 星际穿越（2014）电影\n…"}
```

- `reply` 为空字符串表示「不回消息」。
- 插件停用、或收到 `isSelf=1`（自己发的）时，一律返回空。
- 处理异常也会变成 `{"reply": "处理失败：…"}`，不会让微信端空等。

## 测试

**① 单测**（不连宿主、不联网，只测指令解析/文本拼装/SSE 解析）

```bash
cd WxMovieBot
python3 -m pytest tests/ -q          # 仓库根有 pytest.ini，会把 plugins.v3 塞进 sys.path
# 没有 pytest 也能跑：
python3 - <<'EOF'
import sys, importlib
sys.path.insert(0, 'plugins.v3'); sys.path.insert(0, 'tests/v3/wxmoviebot')
import test_plugin as t
for n in sorted(dir(t)):
    if n.startswith('test_'):
        getattr(t, n)(); print('PASS', n)
EOF
```

**当前 81 个用例全过**（v1.4.0）：

```bash
$ python3 -m pytest tests/ -q
81 passed in 0.39s
```

原有 47 个覆盖：元数据与生命周期可重复初始化、`fetch_limit` 不低于每页条数、
帮助/状态（含订阅总数拿不到时的降级文案）、MediaType → 中文、会话缓存键、空缓存订阅提示、
旧版纯列表缓存归一化、分页切片与**跨页连续编号**、页码越界夹取、「继续」到末页停住、
翻页指令路由（`继续`/`更多`/`下一页`/`more`/`上一页`/`N 页`）、`订阅 9` 命中第 2 页条目、
取消订阅（序号 / `#ID` / 片名 / 越界 / 空 ID）、订阅记录去重与限长、异常翻中文（超时/缺模块/连接/结构不符）、
搜索失败时不外泄 traceback、`api_inbox` 返回结构（含停用静默、`isSelf` 自激过滤）、
宿主凭据探测失败时 HTTP 兜底安静放弃。

v1.4.0 新增 34 个覆盖：AI 优先命中、AI 空回答回退、AI 开关关闭直走 dispatch、
斜杠命令不进 AI、显式 `搜索` 前缀不进 AI、口语搜索进 AI、超时回退且 `/inbox` 不 500、
HTTP 错误回退、`未获得有效回复。` 被判无效、SSE 解析 + `stream=true` 断言（含 system/上下文/`Bearer`）、
流中断用已收到的半句、Markdown 清洗与 800 字截断、上下文按 talker 隔离与 `aiHistory` 上限、
`aiHistory=0` 真的关闭上下文、`清空对话`、名片不落搜索/媒体账号识别/纯 XML 兜底/线上原样 payload/无标识丢弃/isSelf 静默/普通文本不误判、
微信桥 `config` 合同形状、`send` 入队 + 版本递增、队列 50 条截断、`report` 清队列 + 统计、
`config` 改字段 + `aiFirst` 同步、`status`/`reload`、端点异常仍返回合法结构、`/inbox` 更新桥统计、
`/ping` 带 AI 与桥信息、链接/文件类 XML 消息不进搜索。

**② 宿主里直接打 API**（验证鉴权 + 链路）

```bash
curl -s -H "Authorization: Bearer $MP_API_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"talker":"t1","content":"搜索 星际穿越"}' \
     http://<MP地址>:3001/api/v1/plugin/WxMovieBot/inbox
```

**③ 从微信发一条**（端到端）

在微信任意会话里发「搜索 星际穿越」，几秒内应该收到片单回复。
WxBridge 侧日志：`/data/user/0/com.tencent.mm/cache/wxbridge.log` 里能看到
`→ {"talker":...,"content":"搜索 星际穿越"...}` 和 `← {"reply":"..."}`。

## 限制与注意

- **AI 超时要和 WxBridge 的读超时对表**。`/inbox` 是同步的，微信那边在等：
  `BotClient` 读超时 15s（`BotClient.java:132`），插件 `aiTimeout` 默认 20s。
  想让「帮我搜一下…」这类要调工具的问题也走 AI（实测 20–25s），把模块读超时抬到 40s 以上；
  不想动模块就把 `aiTimeout` 压到 12s——AI 答得快的问题（闲聊、状态类，约 10s）照样命中，
  慢的自动回退关键词，微信端不会空等。
- **AI 只决定「说什么」，不改变搜索/订阅的落库行为**：`搜索 X` 走确定性搜索才会写会话缓存，
  AI 的回答不会写 `search_<talker>` 缓存，所以 AI 答完再发 `订阅 1` 会提示「先发搜索」。
- **不做多轮状态机**。官方那套 `MediaInteractionChain` 依赖通知渠道和按钮回调，微信侧给不了按钮；
  这里改成「搜一次缓存一次 + 序号订阅」，交互更短但在微信里反而好用。
- **依赖 V3 结构**：`app.chain.media.search.MediaSearchOwner`、`app.chain.subscribe.SubscribeChain`。
  版本太低（`system_version: >=3.2.0`）导入会失败，插件里已 try/except 成可读错误。
- **搜索是同步调用**，宿主搜得慢（豆瓣/TMDB 超时）时微信侧要等；WxBridge 有 15s 读超时兜底。
- **订阅总数**先读 `app.db.oper.subscribe.SubscribeOper`（只读，不碰 ORM Model），
  宿主版本不同拿不到时，退到宿主自己的 `GET /api/v1/subscribe/` 数条数；两条都不通就在状态页写
  「宿主接口不可用」，不影响搜索/订阅。
- **最近下载没做**：需要 DownloadHistory/DownloadChain 的稳定只读接口，各版本差异大，
  且「最近」的语义（最近入库 / 最近下载完成）在宿主里不统一，宁可空着也不放一个会随版本报错的字段。
- **订阅走宿主订阅链**，会和你在网页上加的订阅一样进入下载流程，受站点、规则、下载器配置影响。
- 不碰宿主 ORM、不建表、不起后台线程，所以停用/重载不会有残留。


## ⚠️ 两个插件目录必须同步

`MoviePilot` 的插件安装器（`app/helper/plugin.py` 的 `PluginHelper.install`）里路径是**硬编码**的：

```python
file_api = f"https://api.github.com/repos/{user_repo}/contents/plugins/{_p}"
```

也就是说它**只读 `plugins/{插件id}/`**，不会去 `plugins.v2/` 或 `plugins.v3/` 找。
`package.v3.json` 里的索引只是给市场列表看的，真正落盘用的是 `plugins/`。

所以本仓库两份内容必须保持一致：

```bash
# 改完 plugins.v3/wxmoviebot/__init__.py 之后
cp -a plugins.v3/wxmoviebot/__init__.py plugins/wxmoviebot/__init__.py
```

漏了这步的症状：市场里显示新版本、`install` 也返回成功，但跑起来还是旧版本
（因为 `install` 发现 `get_plugin_ids()` 里已有该 id 就只走 `install_reg` 统计，不下载）。
