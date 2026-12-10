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
| `搜索 星际穿越` / `s 星际穿越` / 直接发 `星际穿越` | 搜电影/剧集，列出前 N 条（N 可在插件配置里调） |
| `订阅 1` / `dy 1` | 订阅上一次搜索的第 1 条 |
| `订阅 三体 2023` | 按片名+年份直接订阅（年份可省） |
| `状态` | 插件版本、累计处理条数、订阅开关 |
| `帮助` / `?` | 指令说明 |

搜索结果是**按会话缓存**的（用 `talker` 做键），所以「订阅 1」指的就是那个会话里最近一次搜索的第一条。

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

已覆盖：元数据与生命周期可重复初始化、帮助/状态、MediaType → 中文、会话缓存键、空缓存订阅提示。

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
- **订阅走宿主订阅链**，会和你在网页上加的订阅一样进入下载流程，受站点、规则、下载器配置影响。
- 不碰宿主 ORM、不建表、不起后台线程，所以停用/重载不会有残留。
