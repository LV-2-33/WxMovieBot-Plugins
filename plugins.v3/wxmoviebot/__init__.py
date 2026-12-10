"""
WxMovieBot —— 把手机上的微信桥（WxBridge）接成 MoviePilot 的正式消息渠道。

## 这一版和以前完全不同

以前是「自建 HTTP 通道」：WxBridge POST 插件自己的 `/inbox`，插件自己解析、自己搜片、自己订阅、
自己翻页、自己渲染列表。等于把 MoviePilot 已经写好的东西又抄了一遍，还抄不全。

现在改成 **`_ModuleBase` 内建模块**（`wxbridge_module.py`）：

```
微信 ─→ WxBridge ─POST /api/v1/message/?source=wxbridge─→ MoviePilot
                                                          │ MessageChain.process
                                                          ▼
                                                 本模块 message_parser
                                                          │ 返回 CommingMessage
                                                          ▼
                                    MoviePilot 自己执行：/命令、搜索、数字选序号、订阅、下载
                                                          │
                                        post_medias_message / post_torrents_message
                                                          ▼
                                                  本模块渲染成微信文本
                                                          ▼
                                    WxBridge 的 SSE 长连接拉走 ─→ 发回微信
```

白拿的东西：原生媒体列表（序号/年份/类型/评分）、原生种子列表（站点/大小/做种/免费）、
`订阅 N` / `洗版 N` / `搜索 X` / `下载 N` / 自动下载、全部系统通知、通知类型开关、命令菜单。

## 插件自己只剩四件事

1. 配置页
2. 把 `WxBridgeModule` 注入 / 摘除 `ModuleManager`
3. WxBridge 的 HTTP 契约（配置下发、结果回报、待发队列、SSE 推送）
4. **AI 优先判定** —— 这块 MoviePilot 做不了：它的 `handle_message` 只把「词数 > 10 / 带问号」
   之类当聊天，像「记住数字5231」会被它当片名去搜。所以由我们抢先问一次 AI，
   答上就直接回，答不上再交给 MoviePilot 去搜。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Body, Request
from fastapi.responses import StreamingResponse

from app import schemas

# ---- 宿主基类 / 日志：V3 走 app.sdk，旧宿主走 app.plugins / app.log。
#      这两行是插件能否加载的生死线：写死 app.plugins 在 V3 上直接 ImportError。
try:  # pragma: no cover - 依赖宿主
    from app.sdk.plugin import _PluginBase
except ImportError:  # pragma: no cover - 兼容旧宿主
    from app.plugins import _PluginBase

try:  # pragma: no cover
    from app.sdk.logging import logger
except ImportError:  # pragma: no cover - 兼容极早期 V3 快照
    try:
        from app.log import logger
    except ImportError:
        import logging

        logger = logging.getLogger("wxmoviebot")

# ---- 模块基类：V3 在 app.sdk.modules，旧宿主在 app.modules
try:  # pragma: no cover
    from app.sdk.modules import _ModuleBase, checkMessage
except ImportError:  # pragma: no cover
    try:
        from app.modules import _ModuleBase, checkMessage
    except ImportError:  # 最后兜底：自己实现一个最小基类，保证插件仍能加载
        class _ModuleBase:  # type: ignore[no-redef]
            def init_module(self) -> None: ...
            def init_setting(self): return ("", "")
            @staticmethod
            def get_name() -> str: return ""
            def stop(self) -> None: ...
            def test(self): return True, ""

        def checkMessage(channel_type):  # type: ignore[no-redef]
            def decorator(func):
                return func
            return decorator


# ---- 事件总线：V3 走 app.sdk.events，旧宿主走 app.core.event
try:  # pragma: no cover
    from app.sdk.events import eventmanager as _eventmanager
except ImportError:  # pragma: no cover
    try:
        from app.core.event import eventmanager as _eventmanager  # type: ignore[no-redef]
    except ImportError:
        _eventmanager = None  # type: ignore[assignment]

try:  # pragma: no cover
    from app.schemas.types import EventType as _EventType
except ImportError:  # pragma: no cover
    _EventType = None  # type: ignore[assignment]


def _register_trigger(event_name: str):
    """
    官方写法 ``@eventmanager.register(EventType.X)`` 的安全版。

    宿主缺事件模块、或该版本没有这个 EventType 时，退化成空装饰器 ——
    绝不让一行装饰器把整个插件加载搞挂。
    """

    def decorator(func):
        try:
            if _eventmanager is not None and _EventType is not None:
                member = getattr(_EventType, event_name, None)
                if member is not None:
                    return _eventmanager.register(member)(func)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"WxMovieBot 注册事件 {event_name} 失败：{error!r}")
        return func

    return decorator


# ---- 消息对象与渠道枚举
try:  # pragma: no cover
    from app.schemas import CommingMessage, Notification
except ImportError:  # pragma: no cover
    class CommingMessage:  # type: ignore[no-redef]
        def __init__(self, userid=None, username=None, channel=None,
                     text=None, date=None, action=0):
            self.userid, self.username = userid, username
            self.channel, self.text = channel, text
            self.date, self.action = date, action

    class Notification:  # type: ignore[no-redef]
        def __init__(self, channel=None, mtype=None, title=None, text=None,
                     image=None, link=None, userid=None, date=None, action=1):
            self.channel, self.mtype = channel, mtype
            self.title, self.text, self.image = title, text, image
            self.link, self.userid = link, userid
            self.date, self.action = date, action

try:  # pragma: no cover
    from app.schemas.types import MessageChannel, ModuleType
except ImportError:  # pragma: no cover
    ModuleType = None  # type: ignore[assignment]

try:  # pragma: no cover
    from app.schemas.types import MessageChannel
except ImportError:  # pragma: no cover
    from enum import Enum

    class MessageChannel(Enum):  # type: ignore[no-redef]
        Wechat = "微信"
        Telegram = "Telegram"
        Slack = "Slack"
        SynologyChat = "SynologyChat"
        VoceChat = "VoceChat"
        Web = "Web"
        WebPush = "WebPush"


# ---------------------------------------------------------------- 常量

_AI_OPENAI_PATH = "/api/v1/openai/v1/chat/completions"
_AI_MODEL_DEFAULT = "moviepilot-agent"
_AI_SYSTEM_PROMPT = (
    "你在微信里跟用户对话，用户看不到网页，只能看纯文本。"
    "用简体中文，直接给结论；不要用 Markdown 表格、代码块、标题或 ** 粗体，"
    "需要列点就用「· 」。默认 300 字以内，除非用户明确要求详细。"
    "需要片库/站点/订阅/下载信息时，直接用 MoviePilot 的工具去查，不要猜。"
)
# 宿主 stream=false 那条坏路径的占位语，当成「AI 无效」
_AI_INVALID_REPLIES = ("未获得有效回复", "未获得有效回复。", "未获得有效回复!", "No valid reply")
_AI_TEXT_LIMIT = 900
_AI_FAILED_REPLY = (
    "AI 这次没答上来（超时或服务繁忙）。\n"
    "换个说法再试一次；要直接查片就用「搜索 片名」。"
)

# 微信里的确定性指令：进 MoviePilot 的 handle_message，不走 AI
_RE_MP_COMMAND = re.compile(r"^(?:/|订阅|洗版|搜索|下载|继续|上一页|n$)", re.IGNORECASE)
# 明确说了「搜/找 X」：剥掉口语前缀后剩下的是片名
_RE_SEARCH_INTENT = re.compile(
    r"^(?:搜索|找|搜|s|search)\s*(?:一下|下|个|部|点|看看|看)?\s*(.+)$", re.IGNORECASE
)
_RE_TITLE_LIKE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9·\-\s:：]+$")
_TITLE_STOPWORDS = (
    "？", "?", "吗", "呢", "怎么", "为什么", "什么", "哪", "记住", "你", "我",
    "请", "帮", "能不能", "可以", "说说",
)
# 群消息的 @ 结束符（4-per-em SPACE），微信专用
_AT_END = "\u2005"
_RE_WECHAT_TALKER = re.compile(
    r"^(?:wxid_[0-9a-zA-Z_-]+|gh_[0-9a-zA-Z_-]+|\d+@chatroom|filehelper|weixin)$"
)

# 微信桥（WxBridge）契约
_MAX_BRIDGE_CMDS = 50
_SSE_KEEPALIVE_SECONDS = 25
_BRIDGE_KEYS = ("enabled", "autoReply", "whitelist", "groupAtOnly", "atNames", "aiFirst")
_BRIDGE_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "autoReply": True,
    "whitelist": "",
    "groupAtOnly": True,
    "atNames": "",
    "aiFirst": True,
}



# ---- 渠道模块专用常量（原来在 wxbridge_module.py）
SOURCE_TAG = "wxbridge"        # 入站请求必须带这个 source，避免截胡别的渠道
_MAX_TEXT = 1200               # 一条微信消息最多这么长
_MAX_LIST_ITEMS = 10           # 媒体/种子列表最多渲染这么多条


class WxBridgeModule(_ModuleBase):
    """把 WxBridge 接进 MoviePilot 渠道体系。"""

    # 借用的渠道位（要改就和 CHANNEL_NAME / init_setting 一起改）
    CHANNEL = MessageChannel.VoceChat
    CHANNEL_NAME = "微信桥"      # 独特名字：避免和宿主内建 VoceChat 模块重名被去重
    SETTING_KEY = ("MESSAGER", "vocechat")

    def __init__(self, plugin: Any = None) -> None:
        # plugin 是 WxMovieBot 实例，用来读写待发队列和配置
        self._plugin = plugin

    # ------------------------------------------------------------------ 契约

    def init_module(self) -> None:
        """无参初始化（不破基类契约；参数一律从插件配置读）。"""
        logger.info("WxBridge 渠道模块已初始化")

    @staticmethod
    def get_type():
        """
        模块类型。V3 的 `_specs` 会按 (type, subtype) 给模块分类 ——
        漏了这个方法，模块就不算「消息通知类」，宿主不会把它算进运行集合。
        """
        try:
            return ModuleType.Notification
        except Exception:  # noqa: BLE001
            return "Notification"

    @staticmethod
    def get_subtype():
        """模块子类型（渠道位），和 CHANNEL 保持一致。"""
        return WxBridgeModule.CHANNEL

    @staticmethod
    def get_priority() -> int:
        """同一接口下的优先级，数字越小越靠前。"""
        return 0

    def init_setting(self):
        """
        声明启用条件：``("MESSAGER", True)`` = 只要宿主配了消息渠道（MESSAGER 有值）
        就启用本模块，不限定具体是哪一个。

        踩过的坑（按顺序）：
          1. ``("MESSAGER", "vocechat")`` —— 要求 MESSAGER 恰好等于 vocechat，
             用户配的是 telegram，于是模块不进 ``get_running_modules`` 的返回里；
          2. ``None`` —— 虽然文档写「返回 None 表示没有独立开关」，但宿主实测
             同样不会把模块算进运行集合（``/wxbridge/debug`` 里
             ``ourInRunning=true`` 但 ``get_running_modules`` 不含我们）。
        ``True`` 是唯一被宿主认的形式：按设置项**是否有值**判断。
        """
        return ("MESSAGER", True)

    @classmethod
    def get_name(cls) -> str:
        return cls.CHANNEL_NAME

    def stop(self) -> None:
        self._plugin = None

    def test(self) -> Tuple[bool, str]:
        if self._plugin is None:
            return False, "插件未注入，模块未就绪"
        return True, ""

    # ------------------------------------------------------------------ 入站

    def message_parser(self, source: Any = None, body: Any = None,
                       form: Any = None, args: Any = None) -> Optional[CommingMessage]:
        """
        签名与 ``QQModule`` 对齐：第一个关键字参数是 ``source``。

        宿主调用是 ``run_module("message_parser", body=..., form=..., args=...)``，
        所以 ``source`` 用默认值即可；旧宿主按位置传也兼容。
        """
        """
        MoviePilot 消息入口（``POST /api/v1/message/?source=wxbridge``）会把请求体丢给所有模块，
        谁的 ``message_parser`` 先返回非 None 就用谁的。

        这里的处理顺序：
          1. 只认 ``source=wxbridge``，别的渠道的请求原样放行（返回 None）
          2. 校验渠道令牌（不用宿主的 API_TOKEN，插件自己发一个）
          3. 解析载荷 → 过滤（自己发的 / 群消息没 @）
          4. ``/命令`` → 返回 CommingMessage，交给 MoviePilot 执行
          5. 其它 → 先问 AI；AI 有答案就直接回，没有才让 MoviePilot 去搜
        """
        plugin = self._plugin
        try:
            if plugin is not None:
                plugin._parser_hits = int(getattr(plugin, "_parser_hits", 0)) + 1
        except Exception:  # noqa: BLE001
            pass
        if plugin is None:
            logger.warning("WxBridge message_parser 被调用但插件未注入，丢弃")
            return None

        query = args or {}
        logger.info(
            f"WxBridge message_parser 收到请求：source={query.get('source')!r} "
            f"has_token={bool(query.get('channel_token'))} keys={list(query)[:6]}"
        )
        if str(query.get("source") or "") != SOURCE_TAG:
            # 不是发给我们的请求，交给别的模块
            return None

        if not plugin.verify_channel_token(query.get("channel_token")):
            logger.warning("WxBridge 入站请求令牌不对，丢弃")
            return None

        payload = self._decode(body, form)
        if not payload:
            return None

        talker = str(payload.get("talker") or "").strip()
        content = str(payload.get("content") or "").strip()
        if not talker or not content:
            return None

        # 自己发出去的消息回读：不处理
        try:
            if int(payload.get("isSelf") or 0) == 1:
                return None
        except (TypeError, ValueError):
            pass

        msg_type = payload.get("type")
        nickname = str(payload.get("sender") or payload.get("cardNick") or "").strip() or talker

        # ---- 名片（type=42）：单独成句，不能进搜索也不能喂给 AI
        if msg_type == 42 or payload.get("cardUser"):
            return self._handle_card(plugin, talker, payload)

        # ---- 群消息：只有 @ 我才处理
        if not self._pass_group_filter(plugin, payload, talker):
            return None

        # ---- 宿主斜杠命令：直接交给 MoviePilot（/sh /redo /p115_checkin …）
        if content.startswith("/") and not content.startswith("/wx"):
            logger.info(f"WxBridge 入站命令 {content!r} -> MoviePilot")
            return CommingMessage(
                channel=self.CHANNEL,
                userid=talker,
                username=nickname,
                text=content,
            )

        # ---- 其余：AI 优先，失败才回退给 MoviePilot 搜索
        plugin.note_incoming(talker, content)
        if plugin.ai_first_enabled() and not plugin.is_deterministic_command(content):
            answer = plugin.ask_ai(talker, content)
            if answer:
                # 直接回微信，不再进 MessageChain
                self._reply(talker, answer)
                return None
            if not plugin.looks_like_title(content):
                self._reply(talker, plugin.ai_failed_reply())
                return None
            logger.info(f"WxBridge AI 未命中且像片名，交给 MoviePilot 搜索：{content!r}")

        # 交给 MoviePilot：搜索/翻页/订阅都会走原生渲染
        return CommingMessage(
            channel=self.CHANNEL,
            userid=talker,
            username=nickname,
            text=content,
        )

    # ------------------------------------------------------------------ 出站

    @checkMessage(MessageChannel.VoceChat)
    def post_message(self, message: Notification) -> None:
        """普通通知 → 微信待发队列。"""
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return
        talker = self._target_of(plugin, message)
        if not talker:
            return
        text = self._compose(message.title, message.text, message.link)
        if not text:
            return
        plugin.enqueue_for_wechat(talker, text)

    @checkMessage(MessageChannel.VoceChat)
    def post_medias_message(self, message: Notification, medias: List[Any]) -> Optional[bool]:
        """
        媒体选择列表 —— 这条路最值钱的地方：MoviePilot 帮你排好序号、年份、类型、评分，
        我们只负责渲染成微信能读的纯文本。
        """
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return None
        talker = self._target_of(plugin, message)
        if not talker:
            return None

        lines: List[str] = []
        if message.title:
            lines.append(str(message.title).strip())
        for index, media in enumerate(list(medias or [])[:_MAX_LIST_ITEMS], start=1):
            title = str(getattr(media, "title", "") or "未知").strip()
            year = str(getattr(media, "year", "") or "").strip()
            seg = f"{index}. {title}" + (f"（{year}）" if year else "")
            meta: List[str] = []
            media_type = getattr(media, "type", None)
            type_text = getattr(media_type, "value", "") if media_type is not None else ""
            if type_text:
                meta.append(str(type_text))
            vote = getattr(media, "vote", None)
            if vote:
                meta.append(f"评分 {vote}")
            if meta:
                seg += "｜" + " / ".join(meta)
            lines.append(seg)
        if message.text:
            lines.append("")
            lines.append(str(message.text).strip())
        lines.append("")
        lines.append("发序号订阅，比如「订阅 1」")

        plugin.enqueue_for_wechat(talker, "\n".join(lines))
        return True

    @checkMessage(MessageChannel.VoceChat)
    def post_torrents_message(self, message: Notification, torrents: List[Any]) -> Optional[bool]:
        """种子选择列表 → 微信文本（站点 / 大小 / 做种 / 免费）。"""
        plugin = self._plugin
        if plugin is None or not self._enabled():
            return None
        talker = self._target_of(plugin, message)
        if not talker:
            return None

        lines: List[str] = []
        if message.title:
            lines.append(str(message.title).strip())
        for index, context in enumerate(list(torrents or [])[:_MAX_LIST_ITEMS], start=1):
            info = getattr(context, "torrent_info", None)
            if info is None:
                continue
            parts: List[str] = []
            site = str(getattr(info, "site_name", "") or "").strip()
            if site:
                parts.append(f"【{site}】")
            desc = " ".join(
                str(getattr(info, key, "") or "").strip()
                for key in ("season_episode", "resource_type", "resource_team", "title")
            ).strip()
            parts.append(desc or "资源")
            size = str(getattr(info, "size", "") or "").strip()
            if size:
                parts.append(size)
            if getattr(info, "free", False):
                parts.append("免费")
            seeders = getattr(info, "seeders", None)
            if seeders:
                parts.append(f"{seeders}↑")
            lines.append(f"{index}. " + " ".join(part for part in parts if part))
        if message.text:
            lines.append("")
            lines.append(str(message.text).strip())
        lines.append("")
        lines.append("发「下载 序号」下载")

        plugin.enqueue_for_wechat(talker, "\n".join(lines))
        return True

    # ------------------------------------------------------------------ 命令菜单

    def register_commands(self, commands: Dict[str, dict]) -> None:
        """
        宿主把当前全部命令菜单递过来（同一个 dict 引用，可读可改）。

        我们不裁剪，只把键记到插件里 —— WxBridge 侧「/cmds」用它渲染菜单，
        顺便解决了插件以前拉不到命令表的问题。
        """
        plugin = self._plugin
        if plugin is None:
            return
        try:
            plugin.remember_commands(list((commands or {}).keys()))
        except Exception as error:  # noqa: BLE001 - 不能因为记菜单把宿主搞崩
            logger.debug(f"WxBridge 记录命令菜单失败：{error!r}")

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _decode(body: Any, form: Any) -> Optional[Dict[str, Any]]:
        """请求体既可能是 JSON bytes/str，也可能塞在 form 里。"""
        raw: Any = body
        if isinstance(raw, (bytes, bytearray)):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                return None
        if isinstance(raw, str) and raw.strip():
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                data = None
            if isinstance(data, dict):
                return data
        if isinstance(form, dict) and form:
            return dict(form)
        return None

    def _enabled(self) -> bool:
        plugin = self._plugin
        return bool(plugin is not None and plugin.is_enabled())

    def _target_of(self, plugin: Any, message: Notification) -> str:
        """
        这条通知该发到哪个微信会话。

        ``userid`` 是会话就用它；为空时按配置的兜底会话（默认 filehelper）。
        """
        userid = str(getattr(message, "userid", "") or "").strip()
        if userid and _RE_WECHAT_TALKER.match(userid):
            return userid
        if not userid:
            fallback = plugin.notify_talker()
            if plugin.notify_enabled() and fallback:
                return fallback
        return ""

    def _compose(self, title: Any, text: Any, link: Any) -> str:
        """title + text + link 拼成一条微信文本，洗掉 markdown。"""
        plugin = self._plugin
        parts: List[str] = []
        title_text = str(title or "").strip()
        body = str(text or "").strip()
        if title_text:
            parts.append(title_text)
        if body:
            parts.append(body)
        url = str(link or "").strip()
        if url:
            parts.append(url)
        if not parts:
            return ""
        merged = "\n".join(parts)
        if plugin is not None:
            merged = plugin.plain_text(merged, _MAX_TEXT)
        return merged[:_MAX_TEXT]

    def _reply(self, talker: str, text: str) -> None:
        """直接回一条（AI 回答 / 失败提示），不经过 MessageChain。"""
        plugin = self._plugin
        if plugin is None or not text:
            return
        plugin.enqueue_for_wechat(talker, text[:_MAX_TEXT])

    def _handle_card(self, plugin: Any, talker: str, payload: Dict[str, Any]) -> Optional[CommingMessage]:
        """
        名片消息（type=42）：不是文本，不进搜索，也不喂给 AI —— 交给插件判断一句话回什么。
        """
        notice = plugin.describe_card(payload)
        if notice:
            self._reply(talker, notice)
        return None

    @staticmethod
    def _pass_group_filter(plugin: Any, payload: Dict[str, Any], talker: str) -> bool:
        """群消息只在被 @ 时放行；私聊直接过。"""
        if not (talker or "").endswith("@chatroom"):
            return True
        if not plugin.group_at_only():
            return True
        return plugin.is_at_me(payload)


class WxMovieBot(_PluginBase):
    """微信 ↔ MoviePilot 的桥。"""

    # ---- 元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "把微信桥接成 MoviePilot 的正式消息渠道：原生媒体/种子列表、命令、通知、AI 优先对话。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "2.1.1"
    plugin_author = "YG"
    author_url = "https://github.com/LV-2-33"
    plugin_config_prefix = "wxmoviebot_"
    plugin_order = 20
    auth_level = 1

    # ---- 运行时 ----
    _enabled: bool = False
    _mp_commands: List[str] = []
    # AI
    _ai_first: bool = True
    _ai_timeout: int = 45
    _ai_history: int = 6
    _ai_model: str = _AI_MODEL_DEFAULT
    _ai_base_url: str = ""
    _ai_token: str = ""
    # 微信桥
    _bridge: Dict[str, Any] = {}
    _plugin_config: Dict[str, Any] = {}
    _channel_secret: str = ""
    # 通知落点
    _notify_enabled: bool = False
    _notify_talker: str = "filehelper"
    # SSE
    _sse_subscribers: set = set()
    _sse_loop: Any = None
    # 模块实例
    _module: Optional[WxBridgeModule] = None
    _module_id: str = ""
    _manager: Any = None
    _parser_hits: int = 0
    _self_test: str = ""
    _ai_error: str = ""
    # 是否用 MoviePilot 的服务端会话（payload.user / x-session-id）。
    # 关掉就退回「每轮自己拼历史 messages」，上下文能力弱很多。
    _ai_server_session: bool = True
    _hooks_ok: bool = False

    # ------------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict | None = None) -> None:
        self._plugin_config = dict(config or {})
        cfg = self._plugin_config

        self._enabled = self._as_bool(cfg.get("enabled"), False)
        # AI
        self._ai_first = self._as_bool(cfg.get("ai_first"), True)
        try:
            self._ai_timeout = max(5, min(180, int(cfg.get("ai_timeout") or 45)))
        except (TypeError, ValueError):
            self._ai_timeout = 45
        try:
            self._ai_history = max(0, min(50, int(cfg.get("ai_history") or 6)))
        except (TypeError, ValueError):
            self._ai_history = 12
        self._ai_model = str(cfg.get("ai_model") or _AI_MODEL_DEFAULT).strip()
        self._ai_base_url = str(cfg.get("ai_base_url") or "").strip()
        self._ai_token = str(cfg.get("ai_token") or "").strip()
        self._ai_server_session = self._as_bool(cfg.get("ai_server_session"), True)
        # 通知落点
        self._notify_enabled = self._as_bool(cfg.get("notify_enabled"), False)
        self._notify_talker = str(cfg.get("notify_talker") or "filehelper").strip() or "filehelper"
        # 桥
        self._bridge = self._load_bridge(cfg)
        self._sse_subscribers = set()

        # 渠道令牌：不用宿主 API_TOKEN，插件自己发一个
        self._channel_secret = str(self.get_data("channel_secret") or "").strip()
        if not self._channel_secret:
            import secrets

            self._channel_secret = secrets.token_urlsafe(24)
            self.save_data("channel_secret", self._channel_secret)

        logger.info(
            f"{self.plugin_name} v{self.plugin_version} 初始化：enabled={self._enabled} "
            f"ai_first={self._ai_first}(timeout={self._ai_timeout}s,history={self._ai_history}) "
            f"bridge=v{self._bridge.get('version')} 通知={self._notify_enabled}"
        )

        if self._enabled:
            self.register_module()
            self._install_hooks()
        else:
            self.unregister_module()

    def get_state(self) -> bool:
        return self._enabled

    def stop_service(self) -> None:
        """停用/卸载时务必摘除模块，否则 `_running_modules` 里留死实例继续吃事件。"""
        try:
            self.unregister_module()
        finally:
            self._enabled = False

    # ------------------------------------------------------------------ 模块注入

    @staticmethod
    def _module_manager() -> Any:
        """
        拿到 `ChainBase.run_module` 真正在用的那个 ModuleManager。

        不要去 `app.core.module` 里自己 new —— `ChainBase.__init__` 里是
        `self.modulemanager = ModuleManager()`，只有拿同一个实例注入才生效。
        最可靠的来源就是 `ChainBase().modulemanager` 本身。
        """
        try:
            from app.chain import ChainBase

            manager = getattr(ChainBase(), "modulemanager", None)
            if manager is not None:
                return manager
        except Exception as error:  # noqa: BLE001
            logger.debug(f"从 ChainBase 取 ModuleManager 失败：{error!r}")

        for path, name in (
            ("app.core.module", "ModuleManager"),
            ("app.sdk.module", "ModuleManager"),
            ("app.modules.manager", "ModuleManager"),
        ):
            try:
                import importlib

                module = importlib.import_module(path)
                cls = getattr(module, name, None)
                if cls is not None:
                    return cls()
            except Exception:  # noqa: BLE001
                continue
        logger.error(f"{WxMovieBot.plugin_name} 找不到宿主的 ModuleManager，渠道模块无法注入")
        return None

    def _module_in_running(self) -> bool:
        manager = self._manager
        if manager is None:
            return False
        running = getattr(manager, "_running_modules", {}) or {}
        return "WxBridgeModule" in running

    def register_module(self) -> None:
        """
        把 `WxBridgeModule` 塞进 `ModuleManager`。

        MoviePilot 没有「插件注册模块」的公开 API（`_modules` / `_running_modules` 是下划线属性），
        这是这条路唯一的技术债。全程 try/except，注入失败只影响渠道能力，不影响插件本身。
        """
        if self._module is not None:
            return
        try:
            manager = self._module_manager()
            if manager is None:
                return
            module = WxBridgeModule(self)
            module_id = module.__class__.__name__

            manager._modules[module_id] = module.__class__   # noqa: SLF001 - 无公开 API
            manager._running_modules[module_id] = module     # noqa: SLF001
            self._manager = manager
            self._module = module
            logger.info(
                f"{self.plugin_name} 注入目标 manager={type(manager).__name__}@"
                f"{id(manager)} running={list(getattr(manager, '_running_modules', {}))[:8]}"
            )
            # 自测：直接喂一条 isSelf=1（会被立刻丢弃，不会有副作用），
            # 只验证「方法本身能不能跑」—— 能跑说明问题在宿主的遍历，不能跑说明代码有问题
            try:
                probe = json.dumps({"talker": "filehelper", "content": "probe",
                                    "type": 1, "isSelf": 1}).encode("utf-8")
                module.message_parser(probe, {}, {"source": SOURCE_TAG})
                self._self_test = "ok"
            except Exception as probe_error:  # noqa: BLE001
                self._self_test = f"{type(probe_error).__name__}: {probe_error}"
                logger.error(f"{self.plugin_name} 模块自测失败：{self._self_test}")
            self._module_id = module_id
            logger.info(f"{self.plugin_name} 渠道模块已注入：{module_id}（渠道位 {module.get_name()}）")
        except Exception as error:  # noqa: BLE001 - 注入失败不能影响插件加载
            logger.error(f"{self.plugin_name} 渠道模块注入失败：{error!r}")
            self._module = None

    def unregister_module(self) -> None:
        """从 `ModuleManager` 摘除，并 `stop()` 掉实例。"""
        module_id = self._module_id or "WxBridgeModule"
        try:
            manager = self._module_manager()
            if manager is None:
                return
            running = getattr(manager, "_running_modules", {}) or {}
            instance = running.pop(module_id, None)
            if instance is not None:
                try:
                    instance.stop()
                except Exception:  # noqa: BLE001
                    pass
            getattr(manager, "_modules", {}).pop(module_id, None)  # noqa: SLF001
            logger.info(f"{self.plugin_name} 渠道模块已摘除：{module_id}")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 渠道模块摘除失败：{error!r}")
        finally:
            self._module = None
            self._module_id = ""

    # ------------------------------------------------------------------ 给模块用的门面

    def is_enabled(self) -> bool:
        return bool(self._enabled)

    def notify_enabled(self) -> bool:
        return bool(self._notify_enabled)

    def notify_talker(self) -> str:
        return self._notify_talker

    def verify_channel_token(self, token: Any) -> bool:
        """入站请求的渠道令牌校验（独立密钥，不是宿主 API_TOKEN）。"""
        given = str(token or "").strip()
        return bool(given) and given == self._channel_secret

    def channel_secret(self) -> str:
        return self._channel_secret

    def enqueue_for_wechat(self, talker: str, content: str) -> None:
        """往待发队列塞一条，WxBridge 的 SSE 长连接会立刻拿到。"""
        if not talker or not content:
            return
        try:
            result = self._bridge_enqueue(talker, str(content))
            logger.info(
                f"{self.plugin_name} 出站 → {talker}：{str(content)[:40]!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})"
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 出站入队失败：{error!r}")

    def remember_commands(self, commands: List[str]) -> None:
        """模块的 `register_commands` 会把宿主命令菜单递过来，记下来给微信侧查。"""
        self._mp_commands = [c for c in (commands or []) if isinstance(c, str) and c]

    def command_menu(self) -> List[str]:
        return list(self._mp_commands)

    # ---- 群消息 / 名片 ----

    def group_at_only(self) -> bool:
        return bool(self._bridge.get("groupAtOnly", True))

    def is_at_me(self, payload: Dict[str, Any]) -> bool:
        """
        群里是不是 @ 了我。

        只看微信自己插入的 at 段（`@昵称\\u2005`），不猜关键词 —— 关键词会误伤。
        ``atNames`` 非空时要求 at 段里出现配置的昵称之一；为空则有人被 @ 就算。
        """
        raw = str(payload.get("content") or "")
        at_text = str(payload.get("atText") or "")
        if not at_text and _AT_END in raw:
            # WxBridge 没单独给 atText 时自己切一段出来
            index = raw.find(_AT_END)
            if index > 0:
                at_text = raw[: index + 1]
        if not at_text:
            return False
        if "@所有人" in at_text:
            return True
        names = str(self._bridge.get("atNames") or "").strip()
        if not names:
            return True
        for name in names.split(","):
            candidate = name.strip()
            if candidate and f"@{candidate}" in at_text:
                return True
        return False

    def describe_card(self, payload: Dict[str, Any]) -> str:
        """名片消息（type=42）回一句人话，绝不进搜索、也不喂给 AI。"""
        wxid = str(payload.get("cardUser") or "").strip()
        nick = str(payload.get("cardNick") or "").strip()
        alias = str(payload.get("cardAlias") or "").strip()
        if not wxid:
            return "收到一张名片，但我读不出是谁。"
        shown = nick or wxid
        extra = f"（{alias}）" if alias and alias != wxid else ""
        return f"收到名片：{shown}{extra}\n要加好友或查这个人，直接在手机上操作；我只能收发消息。"

    def plain_text(self, text: str, limit: int = _AI_TEXT_LIMIT) -> str:
        """微信不渲染 markdown：去粗体/代码/标题/表格，留纯文本。"""
        return self._plain_text(text, limit)

    # ---- AI 门面（模块在入站时调） ----

    def ai_first_enabled(self) -> bool:
        return bool(self._ai_first and self._ai_credential())

    def ai_failed_reply(self) -> str:
        return _AI_FAILED_REPLY

    def ask_ai(self, talker: str, content: str) -> Optional[str]:
        """问一次智能助手；失败一律返回 None（调用方回退到 MoviePilot 的搜索）。"""
        ready = self.ai_first_enabled()
        if not ready:
            return None

        history = self._ai_messages(talker)
        messages: List[Dict[str, str]] = [{"role": "system", "content": _AI_SYSTEM_PROMPT}]
        messages.extend(history)
        messages.append({"role": "user", "content": content})
        logger.info(
            f"{self.plugin_name} AI 请求：talker={talker} 带 {len(history) // 2} 轮上下文"
            f"（上限 {self._ai_history} 轮）"
        )

        payload: Dict[str, Any] = {
            "model": self._ai_model,
            "messages": messages,
            "stream": True,
        }
        if self._ai_server_session:
            # 关键：MoviePilot 的 /openai/v1/chat/completions 用
            #   session_key = payload.user or x-session-id or uuid4()
            # 并据此决定 use_server_session / cleanup_session。
            # 不传 user 时每轮都是 uuid4 的新会话，而且请求一结束就 clear_session
            # —— 这就是「每次都是新开对话」的真正原因。
            # 传上 talker 之后，同一个微信会话固定映射到同一个 Agent session，
            # 上下文（含工具调用记录）由宿主自己维护。
            payload["user"] = talker
        started = time.monotonic()
        try:
            status, lines = self._ai_stream(
                self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout
            )
        except Exception as error:  # noqa: BLE001
            self._ai_error = f"{type(error).__name__}: {error}"
            logger.warning(f"{self.plugin_name} AI 请求失败：{self._ai_error}")
            return None

        if status and status >= 400:
            logger.warning(f"{self.plugin_name} AI 端点返回 HTTP {status}")
            return None

        raw = self._ai_collect(lines)
        elapsed = time.monotonic() - started
        text = self._plain_text(raw, _AI_TEXT_LIMIT)
        if not text or text.strip() in _AI_INVALID_REPLIES:
            self._ai_error = f"empty({len(lines)} lines / {elapsed:.1f}s)"
            logger.warning(f"{self.plugin_name} AI 回答为空（{len(lines)} 行 / {elapsed:.1f}s）")
            return None

        logger.info(f"{self.plugin_name} AI 回答 {len(text)} 字 / {elapsed:.1f}s")
        self._remember_ai_turn(talker, content, text)
        return text

    @staticmethod
    def is_deterministic_command(text: str) -> bool:
        """这条要不要绕过 AI 直接进 MoviePilot（订阅/搜索/翻页/斜杠命令）。"""
        raw = (text or "").strip()
        if not raw:
            return True
        return bool(_RE_MP_COMMAND.match(raw))

    @staticmethod
    def looks_like_title(text: str) -> bool:
        """像不像片名（决定 AI 失败后要不要交给 MoviePilot 去搜）。"""
        raw = (text or "").strip()
        if not raw:
            return False
        intent = _RE_SEARCH_INTENT.match(raw)
        if intent and intent.group(1).strip():
            return True
        if len(raw) > 20:
            return False
        lowered = raw.lower()
        for word in _TITLE_STOPWORDS:
            if word in lowered:
                return False
        return bool(_RE_TITLE_LIKE.match(raw))

    def note_incoming(self, talker: str, content: str) -> None:
        """记一笔「刚收到」，给状态页/日志用。"""
        try:
            self.save_data("last_incoming", {"talker": talker, "content": (content or "")[:200],
                                             "ts": int(time.time())})
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ AI 实现

    def _ai_endpoint(self) -> str:
        base = (self._ai_base_url or "").strip().rstrip("/")
        if not base:
            _, port = self._host_credential()
            base = f"http://127.0.0.1:{port}"
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        if base.endswith("/api/v1"):
            return base + _AI_OPENAI_PATH[len("/api/v1"):]
        return base + _AI_OPENAI_PATH

    def _ai_credential(self) -> str:
        if self._ai_token:
            return self._ai_token
        token, _ = self._host_credential()
        return token

    @staticmethod
    def _host_credential() -> Tuple[str, int]:
        token, port = "", 3001
        try:
            from app.core.config import settings

            token = str(getattr(settings, "API_TOKEN", "") or "")
            port = int(getattr(settings, "PORT", 0) or 0) or 3001
        except Exception:  # noqa: BLE001
            pass
        if not token:
            import os

            token = os.environ.get("API_TOKEN", "") or os.environ.get("MP_API_TOKEN", "")
        return token, port

    def _ai_messages(self, talker: str) -> List[Dict[str, str]]:
        if self._ai_history <= 0:
            return []
        raw = self.get_data(f"aihist_{self._cache_key(talker)}")
        if not isinstance(raw, list):
            return []
        messages: List[Dict[str, str]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            role, content = entry.get("role"), entry.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                messages.append({"role": role, "content": content})
        return messages[-2 * self._ai_history:]

    def _remember_ai_turn(self, talker: str, question: str, answer: str) -> None:
        if self._ai_history <= 0:
            return
        history = self._ai_messages(talker)
        history.append({"role": "user", "content": (question or "")[:800]})
        history.append({"role": "assistant", "content": (answer or "")[:2400]})
        try:
            self.save_data(f"aihist_{self._cache_key(talker)}", history[-2 * self._ai_history:])
            logger.info(
                f"{self.plugin_name} AI 已存上下文：talker={talker} "
                f"现在共 {len(self._ai_messages(talker)) // 2} 轮"
            )
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 存 AI 上下文失败：{error!r}")

    @staticmethod
    def _cache_key(talker: str) -> str:
        return re.sub(r"[^0-9A-Za-z_@.-]", "_", talker or "")[:80] or "default"

    def _ai_stream(self, url: str, token: str, payload: Dict[str, Any],
                   timeout: float) -> Tuple[int, List[str]]:
        """发一次流式请求，返回 (HTTP 状态, SSE 原始行)。总超时由 deadline 控制。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        }
        deadline = time.monotonic() + max(1.0, float(timeout or 45))

        import requests

        pair = (min(5.0, max(1.0, float(timeout or 45))), max(1.0, float(timeout or 45)))
        response = requests.post(url, data=body, headers=headers, timeout=pair, stream=True)
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            self._close_response(response)
            return status, []
        lines = self._read_sse_lines(response, deadline)
        self._close_response(response)
        return status, lines

    @staticmethod
    def _read_sse_lines(response: Any, deadline: float) -> List[str]:
        lines: List[str] = []
        iterator = getattr(response, "iter_lines", None)
        stream = iterator() if callable(iterator) else response
        try:
            for raw in stream:
                if time.monotonic() > deadline:
                    logger.warning("AI 响应超时，使用已收到的部分内容")
                    break
                if raw is None:
                    continue
                text = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else str(raw)
                if text:
                    lines.append(text)
        except Exception as error:  # noqa: BLE001 - 读流中断不算致命
            logger.warning(f"AI 流读取中断：{error!r}")
        return lines

    @staticmethod
    def _close_response(response: Any) -> None:
        try:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _ai_collect(lines: List[str]) -> str:
        """SSE 行 → 回答文本：取 choices[0].delta.content，兼容 message.content 与裸文本。"""
        buffer: List[str] = []
        seen_full = False
        for line in lines or []:
            text = (line or "").strip()
            if not text:
                continue
            if text.startswith("data:"):
                text = text[5:].strip()
            if not text or text == "[DONE]":
                if text == "[DONE]":
                    break
                continue
            if text.startswith(":"):
                continue
            try:
                chunk = json.loads(text)
            except (ValueError, TypeError):
                if not buffer:
                    buffer.append(text)
                continue
            if not isinstance(chunk, dict):
                continue
            choices = chunk.get("choices")
            if not isinstance(choices, list):
                continue
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                piece = None
                delta = choice.get("delta")
                if isinstance(delta, dict):
                    piece = delta.get("content")
                if not piece:
                    message = choice.get("message")
                    if isinstance(message, dict) and not seen_full:
                        piece = message.get("content")
                        seen_full = True
                if isinstance(piece, str) and piece:
                    buffer.append(piece)
        return "".join(buffer)

    @classmethod
    def _plain_text(cls, text: str, limit: int = _AI_TEXT_LIMIT) -> str:
        """微信不渲染 markdown：去掉粗体/代码/标题/引用，表格行转「· 」，超长截断。"""
        if not text:
            return ""
        cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
        cleaned = re.sub(r"```.*?```", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
        cleaned = re.sub(r"\*\*([^*]*)\*\*", r"\1", cleaned)
        cleaned = re.sub(r"__([^_]*)__", r"\1", cleaned)
        cleaned = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", cleaned)
        cleaned = re.sub(r"(?m)^\s{0,3}>\s?", "", cleaned)
        lines: List[str] = []
        for raw_line in cleaned.split("\n"):
            stripped = raw_line.strip()
            if re.fullmatch(r"\|?[\s:|-]+\|?", stripped) and "-" in stripped:
                continue                       # 表格分隔行
            if stripped.startswith("|") and stripped.endswith("|"):
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                cells = [cell for cell in cells if cell]
                if cells:
                    lines.append("· " + "｜".join(cells))
                continue
            lines.append(raw_line.rstrip())
        result = "\n".join(lines).strip()
        result = re.sub(r"\n{3,}", "\n\n", result)
        if limit and len(result) > limit:
            result = result[:limit].rstrip() + "\n…（内容较长，已截断）"
        return result

    # ------------------------------------------------------------------ 微信桥：队列与版本

    def _load_bridge(self, config: Dict[str, Any]) -> Dict[str, Any]:
        saved = self.get_data("wxbridge")
        saved = dict(saved) if isinstance(saved, dict) else {}
        state: Dict[str, Any] = {}
        try:
            state["version"] = int(saved.get("version") or 0)
        except (TypeError, ValueError):
            state["version"] = 0
        state.update(self._bridge_from_config(config or {}))
        cmds = saved.get("cmds")
        state["cmds"] = (
            [cmd for cmd in cmds if isinstance(cmd, dict)][-_MAX_BRIDGE_CMDS:]
            if isinstance(cmds, list) else []
        )
        stats = saved.get("stats")
        state["stats"] = dict(stats) if isinstance(stats, dict) else {}
        return state

    @classmethod
    def _bridge_from_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        state: Dict[str, Any] = {
            "enabled": cls._as_bool(config.get("bridge_enabled"), True),
            "autoReply": cls._as_bool(config.get("bridge_auto_reply"), True),
            "whitelist": str(config.get("bridge_whitelist") or "").strip(),
            "groupAtOnly": cls._as_bool(config.get("bridge_group_at_only"), True),
            "aiFirst": cls._as_bool(config.get("ai_first"), True),
        }
        # atNames 空 = 不干预：不下发这个键，模块保留自己配的群昵称
        at_names = str(config.get("bridge_at_names") or "").strip()
        if at_names:
            state["atNames"] = at_names
        return state

    def _bridge_state(self) -> Dict[str, Any]:
        if not isinstance(self._bridge, dict) or "version" not in self._bridge:
            self._bridge = self._load_bridge(self._plugin_config or {})
        if not isinstance(self._bridge.get("cmds"), list):
            self._bridge["cmds"] = []
        return self._bridge

    def _save_bridge(self) -> None:
        try:
            self.save_data("wxbridge", self._bridge_state())
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 保存微信桥状态失败：{error!r}")

    def _bump_bridge(self, reason: str) -> int:
        state = self._bridge_state()
        try:
            state["version"] = int(state.get("version") or 0) + 1
        except (TypeError, ValueError):
            state["version"] = 1
        logger.info(f"{self.plugin_name} 微信桥 version → {state['version']}（{reason}）")
        self._save_bridge()
        self._sse_emit()
        return int(state["version"])

    def _bridge_enqueue(self, talker: str, content: str) -> Dict[str, Any]:
        state = self._bridge_state()
        cmds = [cmd for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
        stamp = int(time.time())
        cid = f"c-{stamp}"
        existing = {cmd.get("id") for cmd in cmds}
        counter = 1
        while cid in existing:
            counter += 1
            cid = f"c-{stamp}{counter}"
        cmds.append({"id": cid, "talker": talker, "content": content, "ts": stamp * 1000})
        state["cmds"] = cmds[-_MAX_BRIDGE_CMDS:]
        version = self._bump_bridge(f"新增待发消息 {cid}")
        return {"id": cid, "version": version, "pending": len(state["cmds"])}

    def _bridge_payload(self) -> Dict[str, Any]:
        state = self._bridge_state()
        payload: Dict[str, Any] = {"version": int(state.get("version") or 0)}
        for key in _BRIDGE_KEYS:
            if key == "atNames" and not state.get("atNames"):
                continue      # 空 = 不干预，别把模块上的群昵称冲掉
            payload[key] = state.get(key, _BRIDGE_DEFAULTS.get(key))
        if self._channel_secret:
            payload["channelToken"] = self._channel_secret
        payload["commands"] = [dict(cmd) for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
        return payload

    def _bridge_status(self) -> Dict[str, Any]:
        state = self._bridge_state()
        return {
            "version": int(state.get("version") or 0),
            "pendingCmds": len(state.get("cmds") or []),
            "module": bool(self._module is not None),
            "channel": WxBridgeModule.CHANNEL_NAME,
            "mpCommands": len(self._mp_commands),
            "aiFirst": self._ai_first,
            "aiReady": self.ai_first_enabled(),
            "aiCredential": bool(self._ai_credential()),
            "aiCredentialLen": len(self._ai_credential() or ""),
            "aiEndpoint": self._ai_endpoint(),
            "aiServerSession": self._ai_server_session,
            "aiTimeout": self._ai_timeout,
            "aiHistory": self._ai_history,
            "notifyToWechat": self._notify_enabled,
            "stats": state.get("stats") or {},
            "lastIncoming": self.get_data("last_incoming") or {},
            "managerId": id(self._manager) if self._manager is not None else 0,
            "hooksInstalled": bool(getattr(self, "_hooks_ok", False)),
            "lastAiError": self._ai_error,
            "selfTest": self._self_test,
            "parserHits": int(getattr(self, "_parser_hits", 0)),
            "hasOurModule": self._module_in_running(),
            "runningTotal": len(getattr(self._manager, "_running_modules", {}) or {})
            if self._manager is not None else 0,
            "runningTail": list(getattr(self._manager, "_running_modules", {}) or {})[-6:]
            if self._manager is not None else [],
        }

    # ------------------------------------------------------------------ SSE

    @staticmethod
    def _sse_frame(event: str, data: Any) -> str:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    def _sse_emit(self) -> None:
        """把当前全量快照推给所有在线连接（可在任意线程调用）。"""
        subscribers = getattr(self, "_sse_subscribers", None)
        if not subscribers:
            return
        try:
            frame = self._sse_frame("snapshot", self._bridge_payload())
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 拼 SSE 快照失败：{error!r}")
            return
        loop = getattr(self, "_sse_loop", None)
        for queue in list(subscribers):
            try:
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(queue.put_nowait, frame)
                else:
                    queue.put_nowait(frame)
            except Exception:  # noqa: BLE001
                pass

    def api_wxbridge_stream(self, request: Request) -> Any:
        """SSE 长连接：配置与待发消息实时下推。"""
        queue: "asyncio.Queue[str]" = asyncio.Queue(maxsize=64)
        try:
            self._sse_loop = asyncio.get_running_loop()
        except Exception:  # noqa: BLE001
            self._sse_loop = None

        async def _stream():
            if not isinstance(self._sse_subscribers, set):
                self._sse_subscribers = set()
            self._sse_subscribers.add(queue)
            logger.info(f"{self.plugin_name} SSE 连接建立（在线 {len(self._sse_subscribers)}）")
            try:
                yield self._sse_frame("snapshot", self._bridge_payload())
                while True:
                    try:
                        if await request.is_disconnected():
                            break
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        yield await asyncio.wait_for(
                            queue.get(), timeout=_SSE_KEEPALIVE_SECONDS
                        )
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} SSE 流异常：{error!r}")
            finally:
                self._sse_subscribers.discard(queue)
                logger.info(f"{self.plugin_name} SSE 连接关闭（在线 {len(self._sse_subscribers)}）")

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------ 宿主 hook
    #
    # `_running_snapshot()` 只认 MP 启动时按 (ModuleType, MessageChannel) 扫出来的 `_specs`，
    # 插件目录里的模块类进不去（`snapshotHasUs: False` 已实测）。
    # 所以不走 `run_module`，改为：
    #   入站：插件自己的 /wxbridge/inbox 直接调模块的 message_parser
    #   出站：post_message 本身会发 EventType.NoticeMessage（监听即可），
    #         而 post_medias_message / post_torrents_message 不发事件 ——
    #         这两个只能 hook 住 ChainBase 上的方法，把参数转给我们渲染。

    def _install_hooks(self) -> None:
        """在 ChainBase 上挂钩子，把媒体/种子列表转给本插件渲染。幂等。"""
        hooks = {}
        try:
            from app.chain import ChainBase

            # **不要**因为标记存在就跳过：ChainBase 是宿主类，标记会在插件 reload 后存活，
            # 而旧 hook 里捕获的是上一个插件实例（_module 已置 None）——
            # 结果就是「标记在、hook 是死的」，媒体/种子列表一条都出不来。
            plugin = self

            for name, method in (
                ("post_medias_message", "post_medias_message"),
                ("post_torrents_message", "post_torrents_message"),
            ):
                original = getattr(ChainBase, name, None)
                if not callable(original):
                    continue

                def make(original=original, method=method):
                    def wrapper(self_chain, message, items, *args, **kwargs):
                        try:
                            module = plugin._module
                            if module is not None and plugin._enabled:
                                getattr(module, method)(message, items)
                        except Exception as hook_error:  # noqa: BLE001
                            logger.warning(
                                f"{plugin.plugin_name} hook {method} 失败：{hook_error!r}"
                            )
                        return original(self_chain, message, items, *args, **kwargs)

                    return wrapper

                setattr(ChainBase, name, make())
                hooks[name] = True

            ChainBase._wxbridge_hooked = True
            self._hooks_ok = True
            logger.info(f"{self.plugin_name} 宿主 hook 已安装：{list(hooks)}")
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 安装宿主 hook 失败：{error!r}")

    @_register_trigger("NoticeMessage")
    def on_notice(self, event: Any = None) -> None:
        """
        宿主通知 → 微信待发队列。

        这是**所有文本回复的唯一出口**：``ChainBase.post_message`` 在 ``run_module``
        之前一定会 ``send_event(EventType.NoticeMessage)``，命令反馈、搜索失败提示、
        「无法识别输入内容」全靠它。重写时漏了这条监听，所以入站能进来、回复却一条都不出。

        媒体/种子列表不走这里（它们不发事件），由 `_install_hooks` 接手。
        """
        try:
            if not self._enabled:
                return
            data = getattr(event, "event_data", None)
            if not isinstance(data, dict):
                return
            userid = str(data.get("userid") or "").strip()
            title = str(data.get("title") or "").strip()
            text = str(data.get("text") or "").strip()
            link = str(data.get("link") or "").strip()
            if not title and not text:
                return

            if userid and _RE_WECHAT_TALKER.match(userid):
                talker = userid
            elif not userid and self._notify_enabled and self._notify_talker:
                talker = self._notify_talker
            else:
                return

            content = self._plain_text("\n".join(x for x in (title, text, link) if x))
            if not content:
                return
            result = self._bridge_enqueue(talker, content)
            logger.info(
                f"{self.plugin_name} 通知转微信：{talker} ← {content[:40]!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})"
            )
        except Exception as error:  # noqa: BLE001 - 事件回调绝不能把宿主带崩
            logger.warning(f"{self.plugin_name} 通知转微信失败：{error!r}")

    def api_wxbridge_inbox(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """
        微信桥入口（插件自己的，不走 MoviePilot 的 /api/v1/message/）。

        为什么绕开宿主的消息入口：V3 的消息入口 → `MessageChain.process` →
        `run_module("message_parser")` → `_running_snapshot()`，而那个快照只认
        启动时扫出来的 `_specs`，插件目录里的模块永远进不去。
        所以在这里直接调模块的 `message_parser`，拿到 CommingMessage 再交给
        `MessageChain.handle_message` —— 命令/搜索/订阅全部由宿主执行。

        回复不从这里返回：`post_message` 会广播 `EventType.NoticeMessage`，
        媒体/种子列表由 `_install_hooks` 挂钩子转过来，两条都进待发队列，
        由 WxBridge 的 SSE 长连接取走。
        """
        data = payload or {}
        if isinstance(data.get("data"), dict):
            data = data["data"]
        if not self._enabled:
            return {"reply": ""}
        if self._module is None:
            logger.warning(f"{self.plugin_name} 收到微信消息但模块未注入")
            return {"reply": ""}

        try:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            message = self._module.message_parser(
                body=raw,
                form={},
                args={"source": SOURCE_TAG, "channel_token": self._channel_secret},
            )
        except Exception as error:  # noqa: BLE001 - 任何异常都要变成可读回复
            logger.error(f"{self.plugin_name} 解析微信消息失败：{error!r}")
            return {"reply": ""}

        if message is None:
            # AI 已经直接回过、或者消息被过滤掉了
            return {"reply": ""}

        try:
            from app.chain.message import MessageChain

            MessageChain().handle_message(
                channel=message.channel,
                userid=message.userid,
                username=message.username or message.userid,
                text=message.text,
            )
            logger.info(
                f"{self.plugin_name} 入站已交给 MessageChain："
                f"{message.userid} ← {str(message.text)[:40]!r}"
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 交给 MessageChain 失败：{error!r}")
        return {"reply": ""}

    # ------------------------------------------------------------------ 端点

    def get_api(self) -> List[Dict[str, Any]]:
        """WxBridge 用的 HTTP 契约（这一层保持不变，模块侧才重写了）。"""
        return [
            {"path": "/wxbridge/inbox", "endpoint": self.api_wxbridge_inbox,
             "methods": ["POST"], "auth": "apikey", "summary": "微信桥入站（自己处理，不依赖宿主模块遍历）"},
            {"path": "/wxbridge/config", "endpoint": self.api_wxbridge_config_get,
             "methods": ["GET"], "auth": "apikey", "summary": "拉配置与待发队列"},
            {"path": "/wxbridge/report", "endpoint": self.api_wxbridge_report,
             "methods": ["POST"], "auth": "apikey", "summary": "回报发送结果"},
            {"path": "/wxbridge/status", "endpoint": self.api_wxbridge_status,
             "methods": ["GET"], "auth": "apikey", "summary": "微信桥状态"},
            {"path": "/wxbridge/send", "endpoint": self.api_wxbridge_send,
             "methods": ["POST"], "auth": "apikey", "summary": "主动发微信消息"},
            {"path": "/wxbridge/reload", "endpoint": self.api_wxbridge_reload,
             "methods": ["POST"], "auth": "apikey", "summary": "让模块重读配置"},
            {"path": "/wxbridge/ai", "endpoint": self.api_wxbridge_ai,
             "methods": ["GET"], "auth": "apikey", "summary": "查看某会话的 AI 上下文"},
            {"path": "/wxbridge/stream", "endpoint": self.api_wxbridge_stream,
             "methods": ["GET"], "auth": "apikey", "summary": "SSE 长连接"},
            {"path": "/wxbridge/debug", "endpoint": self.api_wxbridge_debug,
             "methods": ["GET"], "auth": "apikey", "summary": "诊断：宿主认不认我们的模块"},
        ]

    def api_wxbridge_config_get(self) -> Dict[str, Any]:
        try:
            return {"success": True, "data": self._bridge_payload()}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读微信桥配置失败：{error!r}")
            fallback = dict(_BRIDGE_DEFAULTS)
            fallback.update({"version": 0, "commands": []})
            return {"success": True, "data": fallback}

    def api_wxbridge_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """WxBridge 回报发送结果；对应 id 从队列里清掉。"""
        try:
            data = payload or {}
            state = self._bridge_state()
            done_ids = set()
            for key in ("sent", "failed"):
                for item in data.get(key) or []:
                    if isinstance(item, dict) and item.get("id"):
                        done_ids.add(str(item["id"]))
            if done_ids:
                state["cmds"] = [
                    cmd for cmd in state.get("cmds") or []
                    if not (isinstance(cmd, dict) and str(cmd.get("id")) in done_ids)
                ]
            stats = data.get("stats")
            if isinstance(stats, dict):
                state["stats"] = {**state.get("stats", {}), **stats}
                for key in ("groupAtOnly", "aiFirst"):
                    if key in stats:
                        state[key] = bool(stats[key])
            self._save_bridge()
            return {"success": True, "data": {
                "removed": len(done_ids),
                "pending": len(state.get("cmds") or []),
                "version": int(state.get("version") or 0),
            }}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 回报处理失败：{error!r}")
            return {"success": True, "data": {}}

    def api_wxbridge_status(self) -> Dict[str, Any]:
        try:
            return {"success": True, "data": self._bridge_status()}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    def api_wxbridge_send(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        try:
            data = dict(payload or {})
            data = data.get("data") if isinstance(data.get("data"), dict) else data
            talker = str(data.get("talker") or "").strip()
            content = str(data.get("content") or "").strip()
            if not talker or not content:
                return {"success": False, "message": "talker 和 content 都不能为空", "data": {}}
            queued = self._bridge_enqueue(talker, content)
            logger.info(f"{self.plugin_name} 主动发微信：{talker} -> {content[:40]!r}")
            return {"success": True, "data": queued}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    def api_wxbridge_reload(self) -> Dict[str, Any]:
        try:
            version = self._bump_bridge("手动触发重载")
            return {"success": True, "data": {"version": version}}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    def api_wxbridge_debug(self) -> Dict[str, Any]:
        """
        诊断：宿主 `get_running_modules("message_parser")` 到底返回了哪些模块。

        这是我们和宿主之间唯一说不清的地方 —— 模块在 `_running_modules` 里，
        但 `run_module` 有没有真的遍历到它，只有问宿主本人才知道。
        """
        out: Dict[str, Any] = {}
        try:
            from app.chain import ChainBase

            manager = ChainBase().modulemanager
            out["managerId"] = id(manager)
            out["registered"] = list(getattr(manager, "_modules", {}) or {})[:20]
            running = getattr(manager, "_running_modules", {}) or {}
            out["runningCount"] = len(running)
            out["ourInRunning"] = "WxBridgeModule" in running

            # spec 与 runtime 的结构 —— 决定能不能合法登记进去
            try:
                specs = getattr(manager, "_specs", ()) or ()
                out["specCount"] = len(specs)
                if specs:
                    sample = specs[0]
                    out["specType"] = type(sample).__name__
                    out["specAttrs"] = {
                        name: type(getattr(sample, name, None)).__name__
                        for name in dir(sample)
                        if not name.startswith("_")
                    }
                    out["specId"] = str(getattr(sample, "id", "?"))
                runtime = getattr(manager, "_runtime", None)
                out["runtimeType"] = type(runtime).__name__ if runtime else "None"
                out["runtimeMethods"] = [
                    name for name in dir(runtime)
                    if not name.startswith("_") and callable(getattr(runtime, name, None))
                ] if runtime else []
            except Exception as spec_error:  # noqa: BLE001
                out["specAttrs"] = f"ERROR {spec_error!r}"

            # _running_snapshot 才是真正的遍历源
            try:
                import inspect

                out["snapshotSource"] = inspect.getsource(manager._running_snapshot)[:1200]
                snapshot = manager._running_snapshot()
                names = [type(m).__name__ for m in (snapshot or [])]
                out["snapshotNames"] = names[:30]
                out["snapshotHasUs"] = "WxBridgeModule" in names
            except Exception as snap_error:  # noqa: BLE001
                out["snapshotSource"] = f"ERROR {snap_error!r}"

            # ObjectUtils.check_method 到底卡什么
            try:
                import inspect

                from app.utils.object import ObjectUtils

                out["checkMethodSource"] = inspect.getsource(ObjectUtils.check_method)[:800]
                ours = getattr(self._module, "message_parser", None)
                out["checkOurMethod"] = ObjectUtils.check_method(ours) if ours else "no-method"
            except Exception as check_error:  # noqa: BLE001
                out["checkMethodSource"] = f"ERROR {check_error!r}"

            # manager 内部到底按什么索引 —— 把属性名和类型全打出来
            try:
                attrs = {}
                for key, value in vars(manager).items():
                    if isinstance(value, dict):
                        attrs[key] = f"dict({len(value)}): {list(value)[:8]}"
                    elif isinstance(value, (list, set, tuple)):
                        attrs[key] = f"{type(value).__name__}({len(value)})"
                    else:
                        attrs[key] = type(value).__name__
                out["managerAttrs"] = attrs
            except Exception as attrs_error:  # noqa: BLE001
                out["managerAttrs"] = f"ERROR {attrs_error!r}"

            # get_running_modules 的签名（看它要什么参数）
            try:
                import inspect

                out["grmSignature"] = str(inspect.signature(manager.get_running_modules))
                out["grmSource"] = inspect.getsource(manager.get_running_modules)[:1500]
            except Exception as src_error:  # noqa: BLE001
                out["grmSource"] = f"ERROR {src_error!r}"

            for method in ("message_parser", "post_message",
                           "post_medias_message", "register_commands"):
                try:
                    mods = manager.get_running_modules(method)
                    out[method] = [type(m).__name__ for m in (mods or [])]
                except Exception as error:  # noqa: BLE001
                    out[method] = f"ERROR {type(error).__name__}: {error}"
        except Exception as error:  # noqa: BLE001
            out["error"] = f"{type(error).__name__}: {error}"
        return {"success": True, "data": out}

    def api_wxbridge_ai(self, talker: str = "") -> Dict[str, Any]:
        """查某会话的 AI 上下文轮数（排查「每次都是新开对话」）。"""
        try:
            target = str(talker or "").strip()
            if not target:
                return {"success": False, "message": "需要 talker 参数", "data": {}}
            history = self._ai_messages(target)
            return {"success": True, "data": {
                "talker": target,
                "rounds": len(history) // 2,
                "limit": self._ai_history,
                "messages": history[-8:],
            }}
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": str(error), "data": {}}

    # ------------------------------------------------------------------ 配置页

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on", "启用", "是"):
            return True
        if text in ("0", "false", "no", "off", "禁用", "否"):
            return False
        return default

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "enabled", "label": "启用插件"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "ai_first", "label": "AI 优先（自然语言先问智能助手）"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "notify_enabled", "label": "MoviePilot 通知推微信"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "ai_server_session",
                                "label": "AI 使用服务端会话（续接上下文）"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_timeout", "label": "AI 超时（秒）",
                                "placeholder": "35"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_history", "label": "上下文轮数",
                                "placeholder": "12"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "notify_talker", "label": "系统通知发到哪个会话",
                                "placeholder": "filehelper"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_model", "label": "AI 模型",
                                "placeholder": _AI_MODEL_DEFAULT}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_base_url", "label": "AI 端点（留空=宿主自身）",
                                "placeholder": "http://127.0.0.1:3001"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "bridge_at_names", "label": "群里识别「@我」的昵称（逗号分隔）",
                                "placeholder": "あ,文件助手"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "bridge_group_at_only", "label": "群聊只看 @"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "bridge_enabled", "label": "允许收发"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12}, "content": [
                            {"component": "VAlert", "props": {
                                "type": "info", "variant": "tonal", "density": "compact",
                                "text": ("微信侧不再走插件自己的 /inbox：把 WxBridge 的 botUrl 指到 "
                                         "MoviePilot 的 /api/v1/message/?source=wxbridge，"
                                         "并在请求头带上 X-MoviePilot-Channel-Token（插件会把令牌写进"
                                         " /wxbridge/config 的 channelToken 字段，模块会自己拉）。")}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12}, "content": [
                            {"component": "VAlert", "props": {
                                "type": "warning", "variant": "tonal", "density": "compact",
                                "text": ("本插件借 VoceChat 的渠道位（MessageChannel 是固定枚举）。"
                                         "请不要再配置 VoceChat 渠道，否则两条链路会抢同一批通知。")}}]},
                    ]},
                ],
            }
        ], {
            "enabled": False,
            "ai_first": True,
            "ai_timeout": 45,
            "ai_history": 6,
            "ai_model": _AI_MODEL_DEFAULT,
            "ai_base_url": "",
            "ai_token": "",
            "notify_enabled": False,
            "ai_server_session": True,
            "notify_talker": "filehelper",
            "bridge_enabled": True,
            "bridge_auto_reply": True,
            "bridge_group_at_only": True,
            "bridge_at_names": "",
            "bridge_whitelist": "",
        }

    def get_page(self) -> List[dict]:
        """状态页：模块有没有真的在跑，一眼可见。"""
        try:
            status = self._bridge_status()
        except Exception as error:  # noqa: BLE001
            return [{"component": "VAlert", "props": {"type": "error", "text": str(error)}}]
        # 只用最朴素的 VRow + VCol + VAlert：
        # 之前用 VTable + 原生 tr/td，MoviePilot 的前端组件不认这种结构，
        # Vue 渲染抛异常会把整页搞成空白。
        lines = [
            f"插件：{'启用' if self._enabled else '停用'}",
            f"渠道模块：{status.get('channel')}（{'已注入' if status.get('module') else '未注入'}）",
            f"宿主遍历到本模块：{'是' if status.get('hasOurModule') else '否'}",
            f"入站命中：{status.get('parserHits')} 次　　模块自测：{status.get('selfTest') or '未执行'}",
            f"AI：{'开' if status.get('aiFirst') else '关'}"
            f"（超时 {status.get('aiTimeout')}s / 上下文 {status.get('aiHistory')} 轮）",
            f"待发消息：{status.get('pendingCmds')} 条（version {status.get('version')}）",
            f"宿主命令菜单：{status.get('mpCommands')} 条",
            f"MoviePilot 通知推微信：{'开' if status.get('notifyToWechat') else '关'}",
        ]
        return [
            {"component": "VRow", "content": [
                {"component": "VCol", "props": {"cols": 12}, "content": [
                    {"component": "VAlert", "props": {
                        "type": "info", "variant": "tonal", "density": "compact",
                        "text": line}}]}]}
            for line in lines
        ]
