# WxMovieBot —— MoviePilot 插件仓库

这是 `WxMovieBot`（微信影视助手）的**插件仓库**，可以直接加进 MoviePilot 的插件市场。

```
WxMovieBot/                     ← 仓库根（推 GitHub 时就是它）
├── package.v3.json             V3 插件索引
├── package.json                V2 索引（空，本仓只有 V3 插件）
├── plugins.v3/
│   └── wxmoviebot/
│       └── __init__.py         插件主类 WxMovieBot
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

**① 单测**（不连宿主，只测指令解析/文本拼装）

```bash
cd WxMovieBot
python3 -m pytest tests/v3/wxmoviebot -q     # 有 pytest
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

已覆盖 25 个用例：元数据与生命周期可重复初始化、`fetch_limit` 不低于每页条数、
帮助/状态（含订阅总数拿不到时的降级文案）、MediaType → 中文、会话缓存键、空缓存订阅提示、
旧版纯列表缓存归一化、分页切片与**跨页连续编号**、页码越界夹取、「继续」到末页停住、
翻页指令路由（`继续`/`更多`/`下一页`/`more`/`上一页`/`N 页`）、`订阅 9` 命中第 2 页条目、
取消订阅（序号 / `#ID` / 片名 / 越界 / 空 ID）、订阅记录去重与限长、异常翻中文（超时/缺模块/连接/结构不符）、
搜索失败时不外泄 traceback、`api_inbox` 返回结构（含停用静默、`isSelf` 自激过滤）、
宿主凭据探测失败时 HTTP 兜底安静放弃。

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
