"""
微信影视助手（WxMovieBot）

把「微信桥（WxBridge）」转发过来的微信消息，变成 MoviePilot 里的搜索 / 订阅 / 状态查询，
再把结果作为 `{"reply": "..."}` 同步返回，由 WxBridge 发回原来的微信会话。

链路：

    微信消息 ──WxBridge──▶ POST /api/v1/plugin/WxMovieBot/inbox
                              │
                              ▼
                        MediaSearchOwner().search()  /  SubscribeChain().add()
                              │
                              ▼
                        {"reply": "…"} ──WxBridge──▶ 微信会话

    通知推送（主动、单向，不经 WxBridge）：

        订阅成功 / 取消订阅 / 定时摘要 / 外部 POST /notify
                              │
                              ▼
                    _notify() ──▶ 宿主通知渠道 post_message()   （微信/Telegram/Bark…）
                              └──▶ 自建 Webhook POST JSON      （可对接任意推送服务）

设计取向：

- **AI 优先**：自然语言先交给 MoviePilot 内建「智能助手」（/api/v1/openai/v1 兼容端点，
  必须 stream=true，SSE 增量拼接）；AI 超时 / 报错 / 空回答 → 记日志并回退到关键词指令。
  斜杠命令（``/订阅 1``）和确定性指令（``搜索 X``、``继续``、``状态``）不进 AI。
- AI 回复会过一层 ``_plain_text()``：微信不渲染 Markdown，表格/粗体/代码块在聊天窗口里只是噪声。
- 只用 V3 稳定入口（``app.sdk`` / ``app.chain.media.search`` / ``app.chain.subscribe``），
  不碰宿主 ORM 和内部会话。
- 不做多轮状态机（那套 ``MediaInteractionChain`` 要配通知渠道和按钮回调，微信侧给不了），
  改为「搜索结果按会话缓存 → 回复序号订阅」，一条消息一轮，微信里读起来也干净。
- 端点同步返回，不排队、不起后台线程；搜索本身是宿主同步方法，超时由 WxBridge 侧兜底。
- 搜索结果整份缓存（宿主一次就返回全部），只在展示时分页，所以「继续」不重复打宿主接口，
  序号在全量列表里连续编号，「订阅 9」在第 2 页也能用。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Body, Request
from fastapi.responses import StreamingResponse

from app import schemas

# V3 稳定入口在 app.sdk.plugin，旧包根 app.plugins 只在宿主挂了兼容层时才可用。
# 两种都试一遍，避免因为一行 import 让整个插件加载失败。
try:
    from app.sdk.plugin import _PluginBase
except ImportError:  # pragma: no cover - 兼容旧宿主
    from app.plugins import _PluginBase

try:
    from app.sdk.logging import logger
except ImportError:  # pragma: no cover - 兼容极早期 V3 快照
    try:
        from app.log import logger
    except ImportError:
        import logging

        logger = logging.getLogger("wxmoviebot")


# 事件系统：官方 V3 用 app.sdk.events，旧宿主在 app.core.event；都缺就退化成空注册。
try:  # pragma: no cover - 依赖宿主
    from app.sdk.events import Event as _Event
    from app.sdk.events import eventmanager as _eventmanager
except ImportError:  # pragma: no cover
    try:
        from app.core.event import Event as _Event
        from app.core.event import eventmanager as _eventmanager
    except ImportError:
        _Event = None  # type: ignore[assignment]
        _eventmanager = None  # type: ignore[assignment]

try:  # pragma: no cover - 依赖宿主
    from app.schemas.types import EventType as _EventType
except ImportError:  # pragma: no cover
    _EventType = None  # type: ignore[assignment]


def _register_trigger(event_name: str):
    """
    官方写法 ``@eventmanager.register(EventType.X)`` 的安全版。

    宿主缺事件模块、或该版本没有这个 EventType 时，退化成空装饰器，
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


# 指令正则：允许「订阅 1」「dy 1」「订阅 片名 2014」这些写法
_RE_SUB_INDEX = re.compile(r"^(?:订阅|dy|sub)\s*(\d{1,2})$", re.IGNORECASE)
_RE_SUB_TEXT = re.compile(r"^(?:订阅|dy|sub)\s+(.+)$", re.IGNORECASE)
_RE_SEARCH = re.compile(r"^(?:搜索|找|搜|s|search)\s*(.+)$", re.IGNORECASE)
_RE_YEAR = re.compile(r"^(.*?)[\s（(]+((?:19|20)\d{2})[)）]?$")

# 翻页
_RE_NEXT_PAGE = re.compile(r"^(?:继续|更多|下一页|下页|more|next|n)$", re.IGNORECASE)
_RE_PREV_PAGE = re.compile(r"^(?:上一页|上页|prev|back)$", re.IGNORECASE)
_RE_GOTO_PAGE = re.compile(r"^(?:第\s*)?(\d{1,2})\s*页$", re.IGNORECASE)

# 取消订阅：「取消订阅 1」按最近订阅序号，「取消订阅 #78」按宿主订阅 ID
_RE_CANCEL = re.compile(r"^(?:取消订阅|退订|unsub|unsubscribe)\s*(.+)$", re.IGNORECASE)

# 通知推送：「推送 内容」发一条测试通知，「推送」空参发默认测试文本
_RE_PUSH = re.compile(r"^(?:推送|通知|push|notify)\s*(.*)$", re.IGNORECASE)

# 「订阅 N」/「取消订阅 N」里 N 的最大值，防手抖打一串数字
_MAX_INDEX = 50
# 搜索缓存里最多留多少条（宿主的搜索本身有上限，这里只是兜底裁剪）
_MAX_CACHE_ITEMS = 50
# 每个会话记最近多少条订阅，供「取消订阅 N」用
_MAX_REMEMBERED = 20

# ---------------------------------------------------------------- AI 优先
# MP 的 OpenAI 兼容端点：**只有 stream=true 这条路径是通的**，
# stream=false 在宿主里返回 "未获得有效回复。"、usage.prompt_tokens=0（2026-12 实测）。
_AI_MODEL_DEFAULT = "moviepilot-agent"
_AI_OPENAI_PATH = "/api/v1/openai/v1/chat/completions"
_AI_MODELS_PATH = "/api/v1/openai/v1/models"
# 宿主 Agent 已经自己挂了 MP 的工具与技能，这里只交代「在微信里说话」的格式约束。
_AI_SYSTEM_PROMPT = (
    "你在微信里跟用户对话，用户看不到网页，只能看纯文本。"
    "用简体中文，直接给结论；不要用 Markdown 表格、代码块、标题或 ** 粗体，"
    "需要列点就用「· 」。默认 300 字以内，除非用户明确要求详细。"
    "需要片库/站点/订阅/下载信息时，直接用 MoviePilot 的工具去查，不要猜。"
)
# 宿主 Agent 没真正跑起来时的占位回答：当成「AI 无效」处理，回退关键词逻辑
_AI_INVALID_REPLIES = ("未获得有效回复", "未获得有效回复。", "未获得有效回复!", "No valid reply")
# AI 没答上来时回什么。**绝不能**默默把原句当片名去搜 —— 用户会以为 AI 变傻了。
_AI_FAILED_REPLY = (
    "AI 这次没答上来（超时或服务繁忙）。\n"
    "换个说法再试一次；要直接查片就用「搜索 片名」。"
)
# 什么输入在 AI 失败后才值得回退成关键词搜索：短、没有疑问/动词、像片名
_RE_TITLE_LIKE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9·\-\s:：]+$")
# 「搜一下 X」「搜个 X」这类明确要搜的：剥掉口语前缀后剩下的是片名
_RE_SEARCH_INTENT = re.compile(
    r"^(?:搜索|找|搜|s|search)\s*(?:一下|下|个|部|点|看看|看)?\s*(.+)$", re.IGNORECASE
)
_TITLE_STOPWORDS = (
    "？", "?", "吗", "呢", "怎么", "为什么", "什么", "哪", "记住", "你", "我",
    "请", "帮", "能不能", "可以", "一下", "觉得", "推荐", "介绍", "说说",
)
# 微信单条消息太长体验差，AI 回答截到这里
_AI_TEXT_LIMIT = 800
# 「搜一下/搜个/搜部」后面跟的是自然语言 → 交给 AI；「搜索 星际穿越」是确定性命令
_NATURAL_SEARCH_PREFIXES = ("一下", "下", "个", "部", "点", "看", "找", "几", "片")
# 清空某个会话的 AI 上下文
_RE_AI_RESET = re.compile(r"^(?:清空对话|重置对话|清空上下文|忘掉上下文|reset)$", re.IGNORECASE)

# ---------------------------------------------------------------- 微信桥（WxBridge）管理
# WxBridge 在微信进程里 60 秒轮询 GET /wxbridge/config，version 变大才应用配置。
_MAX_BRIDGE_CMDS = 50
# SSE 长连接：多久没事件就发一次 keepalive（客户端用它判断连接还活着）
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

# MoviePilot 命令通道：微信里发 /xxx 直接交给宿主的命令链执行
_MP_CMD_TTL_SECONDS = 300          # 命令表缓存
_RE_WECHAT_TALKER = re.compile(
    r"^(?:wxid_[0-9a-zA-Z_-]+|gh_[0-9a-zA-Z_-]+|\d+@chatroom|filehelper|weixin)$"
)

# 名片消息（WxBridge type=42）：判据是 type，正文 XML 只用来兜底取字段
_MAX_CARD_HISTORY = 20

HELP_TEXT = (
    "微信影视助手\n"
    "· 直接说人话 —— 交给 MoviePilot 智能助手（不用记指令）\n"
    "· 搜索 片名 —— 搜电影/剧集\n"
    "· 继续 —— 看下一页结果\n"
    "· 订阅 1 —— 订阅第 1 条（序号跨页连续）\n"
    "· 订阅 片名 2014 —— 直接按片名+年份订阅\n"
    "· 取消订阅 1 —— 取消刚订阅的那条\n"
    "· 推送 内容 —— 试一下通知推送通不通\n"
    "· 状态 —— 看插件状态\n"
    "· 清空对话 —— 清掉这个会话的 AI 上下文\n"
    "· 帮助 —— 看这份说明"
)


class WxMovieBot(_PluginBase):
    """接收微信消息并在 MoviePilot 中执行搜索/订阅的桥接插件。"""

    # ---- 插件元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "接收微信桥（WxBridge）推送的微信消息，自动搜索/订阅影视，并把结果回给微信"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.6.2"
    plugin_author = "YG"
    author_url = "https://github.com/"
    plugin_config_prefix = "wxmoviebot_"
    plugin_order = 20
    auth_level = 1

    # ---- 运行时状态（init_plugin 重建，stop_service 释放）----
    _enabled: bool = False
    _search_limit: int = 6
    _fetch_limit: int = 20
    _allow_subscribe: bool = True
    _message_count: int = 0
    # 通知推送
    _notify_enabled: bool = False
    _notify_host: bool = True
    _notify_webhook_url: str = ""
    _notify_talker: str = ""
    _notify_on_subscribe: bool = False
    _notify_on_cancel: bool = False
    _notify_on_transfer: bool = True
    _notify_interval: int = 0
    # AI 优先
    _ai_first: bool = True
    _ai_timeout: int = 35
    _ai_history: int = 12
    _ai_model: str = _AI_MODEL_DEFAULT
    _ai_base_url: str = ""
    _ai_token: str = ""
    _bridge_bot_url: str = ""
    # 宿主命令通道：/xxx 交给 MessageChain 执行
    _mp_commands_enabled: bool = True
    # 宿主通知 → 微信（userid 为空时发到这个兜底会话）
    _bridge_notify_enabled: bool = False
    _bridge_notify_talker: str = "filehelper"
    # 名片识别：哪些 wxid / 昵称算「媒体相关账号」
    _media_accounts: Tuple[str, ...] = ()
    # SSE 长连接订阅者（每个在线连接一个 asyncio.Queue）+ 事件循环引用
    _sse_subscribers: set = set()
    _sse_loop: Any = None
    # 微信桥（WxBridge）配置快照 + 下发版本
    _bridge: Dict[str, Any] = {}
    _plugin_config: Dict[str, Any] = {}

    # ------------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict | None = None) -> None:
        """读取配置并重建运行状态；必须可重复调用。"""
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        try:
            self._search_limit = max(1, min(15, int(config.get("search_limit") or 6)))
        except (TypeError, ValueError):
            self._search_limit = 6
        try:
            self._fetch_limit = max(
                self._search_limit, min(50, int(config.get("fetch_limit") or 20))
            )
        except (TypeError, ValueError):
            self._fetch_limit = 20
        self._allow_subscribe = bool(config.get("allow_subscribe", True))
        # 通知推送：全部字段都给默认值，老配置升级上来不会因为缺键报错
        self._notify_enabled = bool(config.get("notify_enabled", False))
        self._notify_host = bool(config.get("notify_host", True))
        self._notify_webhook_url = str(config.get("notify_webhook_url") or "").strip()
        self._notify_talker = str(config.get("notify_talker") or "").strip()
        self._notify_on_subscribe = bool(config.get("notify_on_subscribe", False))
        self._notify_on_cancel = bool(config.get("notify_on_cancel", False))
        self._notify_on_transfer = bool(config.get("notify_on_transfer", True))
        try:
            self._notify_interval = max(0, min(168, int(config.get("notify_interval") or 0)))
        except (TypeError, ValueError):
            self._notify_interval = 0
        # AI 优先：aiFirst / aiTimeout / aiHistory 三个开关，老配置缺键走默认
        self._plugin_config = dict(config)
        self._ai_first = self._as_bool(
            config.get("ai_first", config.get("aiFirst")), True
        )
        try:
            self._ai_timeout = max(3, min(120, int(config.get("ai_timeout") or 20)))
        except (TypeError, ValueError):
            self._ai_timeout = 20
        try:
            self._ai_history = max(0, min(50, int(config.get("ai_history", 12))))
        except (TypeError, ValueError):
            self._ai_history = 12
        self._ai_model = (
            str(config.get("ai_model") or "").strip() or _AI_MODEL_DEFAULT
        )
        self._ai_base_url = str(config.get("ai_base_url") or "").strip()
        # 默认空 = 用宿主自己的 API_TOKEN 打 127.0.0.1（插件就跑在 MP 进程里）
        self._ai_token = str(config.get("ai_token") or "").strip()
        self._bridge_bot_url = str(config.get("bridge_bot_url") or "").strip()
        self._mp_commands_enabled = self._as_bool(config.get("mp_commands"), True)
        self._bridge_notify_enabled = self._as_bool(
            config.get("bridge_notify_enabled"), False
        )
        self._bridge_notify_talker = (
            str(config.get("bridge_notify_talker") or "filehelper").strip() or "filehelper"
        )
        self._media_accounts = self._split_accounts(
            config.get("media_accounts") or config.get("bridge_media_accounts") or ""
        )
        # 微信桥：配置项是宿主侧的真身，快照里的 version 才是下发判据
        self._bridge = self._load_bridge(config)
        # 重载时旧连接本来就断了，清掉订阅者
        self._sse_subscribers = set()
        # 消息计数放插件数据里，重启后仍然可读
        try:
            self._message_count = int(self.get_data("message_count") or 0)
        except (TypeError, ValueError):
            self._message_count = 0
        logger.info(
            f"{self.plugin_name} 初始化：enabled={self._enabled} "
            f"limit={self._search_limit} fetch={self._fetch_limit} "
            f"allow_subscribe={self._allow_subscribe} "
            f"ai_first={self._ai_first}(timeout={self._ai_timeout}s,"
            f"history={self._ai_history},model={self._ai_model}) "
            f"bridge=v{self._bridge.get('version', 0)} "
            f"notify={self._notify_enabled}(host={self._notify_host},"
            f"webhook={'有' if self._notify_webhook_url else '无'})"
        )

    def get_state(self) -> bool:
        """插件是否启用。"""
        return self._enabled

    def stop_service(self) -> None:
        """没有后台线程/连接，停用只需要落一下计数。"""
        self._enabled = False
        try:
            self.save_data("message_count", self._message_count)
        except Exception as error:  # noqa: BLE001 - 停用阶段不抛
            logger.warning(f"{self.plugin_name} 停用时保存计数失败：{error}")

    # ------------------------------------------------------------------ 配置页/详情页

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """Vuetify JSON 配置页。"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "allow_subscribe",
                                            "label": "允许通过微信添加订阅",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "search_limit",
                                            "label": "每页显示条数",
                                            "min": 1,
                                            "max": 15,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "fetch_limit",
                                            "label": "一次缓存的最大结果数（决定「继续」能看到多少）",
                                            "min": 1,
                                            "max": 50,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VDivider",
                        "props": {"text": "AI 优先（先在 MoviePilot 智能助手里问，答不上再走关键词）"},
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "ai_first",
                                            "label": "启用 AI 优先",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "ai_timeout",
                                            "label": "AI 超时（秒）",
                                            "min": 3,
                                            "max": 120,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "ai_history",
                                            "label": "每会话保留上下文（轮，0 = 不带）",
                                            "min": 0,
                                            "max": 30,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "ai_model",
                                            "label": "模型名",
                                            "placeholder": "moviepilot-agent",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "ai_base_url",
                                            "label": "AI 端点（留空 = 用本机 MoviePilot 的 /api/v1/openai/v1）",
                                            "placeholder": "http://127.0.0.1:3001",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "media_accounts",
                                            "label": "媒体账号（名片识别用，逗号分隔）",
                                            "placeholder": "wxid_xxx,某影视公众号",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VDivider",
                        "props": {"text": "微信桥（WxBridge）"},
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "bridge_enabled",
                                            "label": "启用微信桥",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "bridge_auto_reply",
                                            "label": "自动回复",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "bridge_group_at_only",
                                            "label": "群聊只回 @",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "bridge_at_names",
                                            "label": "自己的群昵称/微信号（@ 判定用）",
                                            "placeholder": "あ",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "bridge_whitelist",
                                            "label": "白名单（会话 id，逗号分隔，空 = 不限制）",
                                            "placeholder": "filehelper,12345@chatroom",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "bridge_bot_url",
                                            "label": "插件回调地址（给 WxBridge 填 botUrl 用，仅展示）",
                                            "placeholder": "http://192.168.1.10:3001/api/v1/plugin/WxMovieBot/inbox",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VDivider",
                        "props": {"text": "通知推送（主动发，不需要微信先说话）"},
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_enabled",
                                            "label": "启用通知推送",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_host",
                                            "label": "走 MoviePilot 通知渠道",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_on_subscribe",
                                            "label": "订阅成功也推一条",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_on_transfer",
                                            "label": "整理入库后推一条",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "notify_webhook_url",
                                            "label": "Webhook 地址（可选，POST JSON）",
                                            "placeholder": "http://192.168.1.10:8000/notify",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "notify_talker",
                                            "label": "Webhook 默认会话（可选）",
                                            "placeholder": "filehelper",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "notify_on_cancel",
                                            "label": "取消订阅也推一条",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 8},
                                "content": [
                                    {
                                        "component": "VSlider",
                                        "props": {
                                            "model": "notify_interval",
                                            "label": "定时摘要间隔（小时，0 = 关闭）",
                                            "min": 0,
                                            "max": 168,
                                            "step": 1,
                                            "thumb-label": True,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VAlert",
                        "props": {
                            "type": "info",
                            "variant": "tonal",
                            "text": (
                                "微信侧把 WxBridge 的 botUrl 指向：\n"
                                "http://<MoviePilot地址>:3001/api/v1/plugin/WxMovieBot/inbox\n"
                                "token 填 MoviePilot 的 API_TOKEN"
                            ),
                        },
                    },
                ],
            }
        ], {
            "enabled": False,
            "allow_subscribe": True,
            "search_limit": 6,
            "fetch_limit": 20,
            "notify_enabled": False,
            "notify_host": True,
            "notify_webhook_url": "",
            "notify_talker": "",
            "notify_on_subscribe": False,
            "notify_on_cancel": False,
            "notify_on_transfer": True,
            "notify_interval": 0,
            "ai_first": True,
            "ai_timeout": 20,
            "ai_history": 6,
            "ai_model": _AI_MODEL_DEFAULT,
            "ai_base_url": "",
            "media_accounts": "",
            "bridge_enabled": True,
            "bridge_auto_reply": True,
            "bridge_whitelist": "",
            "bridge_group_at_only": False,
            "bridge_at_names": "",
            "bridge_bot_url": "",
        }

    def get_page(self) -> List[dict]:
        """详情页：给一段使用说明和当前状态。"""
        return [
            {
                "component": "VAlert",
                "props": {
                    "type": "success" if self._enabled else "warning",
                    "variant": "tonal",
                    "text": f"插件{'已启用' if self._enabled else '未启用'}，累计处理 {self._message_count} 条消息",
                },
            },
            {
                "component": "VCard",
                "props": {"variant": "tonal"},
                "content": [
                    {
                        "component": "VCardText",
                        "props": {"text": HELP_TEXT},
                    }
                ],
            },
        ]

    # ------------------------------------------------------------------ API

    def get_api(self) -> List[Dict[str, Any]]:
        """注册给 WxBridge 用的两个端点。"""
        return [
            {
                "path": "/inbox",
                "endpoint": self.api_inbox,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "接收微信桥推送的消息并返回回复文本",
            },
            {
                "path": "/notify",
                "endpoint": self.api_notify,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "外部主动推送：把 title/text 发到已配置的通知渠道",
            },
            {
                "path": "/ping",
                "endpoint": self.api_ping,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "自检：插件是否就绪",
            },
            {
                "path": "/wxbridge/config",
                "endpoint": self.api_wxbridge_config_get,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "WxBridge 轮询：取配置与待发消息队列（version 变大才应用）",
            },
            {
                "path": "/wxbridge/config",
                "endpoint": self.api_wxbridge_config_post,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "改 WxBridge 配置（enabled/autoReply/whitelist/groupAtOnly/atNames/aiFirst）",
            },
            {
                "path": "/wxbridge/report",
                "endpoint": self.api_wxbridge_report,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "WxBridge 回报发送结果，插件据此清空队列",
            },
            {
                "path": "/wxbridge/status",
                "endpoint": self.api_wxbridge_status,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "微信桥状态：版本、待发条数、最近回报、消息统计",
            },
            {
                "path": "/wxbridge/send",
                "endpoint": self.api_wxbridge_send,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "主动发微信消息：塞进待发队列等 WxBridge 来拉",
            },
            {
                "path": "/wxbridge/reload",
                "endpoint": self.api_wxbridge_reload,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "强制让模块重读配置（版本号 +1）",
            },
            {
                "path": "/wxbridge/ai",
                "endpoint": self.api_wxbridge_ai,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "查看某会话的 AI 上下文轮数（排查「每次都是新开对话」）",
            },
            {
                "path": "/wxbridge/stream",
                "endpoint": self.api_wxbridge_stream,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "SSE 长连接：配置与待发消息实时下推（轮询的升级路径）",
            },
        ]

    def api_ping(self, health: bool = False) -> schemas.Response:
        """
        自检端点，确认插件启用、依赖可用。

        ``?health=1`` 额外探一次宿主的 /openai/v1/models（3 秒超时），
        平时不探，免得每次自检都要等网络。
        """
        ready, reason = self._ai_ready()
        ai_info: Dict[str, Any] = {
            "first": self._ai_first,
            "ready": ready,
            "reason": reason,
            "model": self._ai_model,
            "timeout": self._ai_timeout,
            "history": self._ai_history,
            "endpoint": self._ai_endpoint(),
        }
        if health:
            ai_info["probe"] = self._ai_health()
        state = self._bridge_state()
        return schemas.Response(
            success=True,
            data={
                "plugin": self.plugin_name,
                "version": self.plugin_version,
                "enabled": self._enabled,
                "handled": self._message_count,
                "ai": ai_info,
                "bridge": {
                    "version": int(state.get("version") or 0),
                    "pending": len(state.get("cmds") or []),
                    "enabled": state.get("enabled"),
                },
                "notify": {
                    "enabled": self._notify_enabled,
                    "host": self._notify_host,
                    "webhook": bool(self._notify_webhook_url),
                    "interval": self._notify_interval,
                    "on_transfer": self._notify_on_transfer,
                },
            },
        )

    def api_inbox(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """
        微信桥入口。

        入参（WxBridge 侧固定格式）::

            {"talker": "filehelper", "content": "搜索 星际穿越", "type": 1,
             "isSelf": 0, "msgId": 123, "ts": 1700000000000}

        返回::

            {"reply": "要发回该会话的文本"}    # 空回复表示不发
        """
        data = payload or {}
        talker = str(data.get("talker") or "").strip()
        content = str(data.get("content") or "").strip()
        # 群里发消息的人（WxBridge 会带 sender）；私聊没有就退回 talker
        nickname = str(data.get("sender") or data.get("cardNick") or "").strip() or talker

        if not self._enabled:
            # 插件停用时静默，避免 WxBridge 每次都要等超时
            return {"reply": ""}

        # 自己发出的消息不回（WxBridge 一般已经过滤，这里再兜一层，防自激）
        try:
            if int(data.get("isSelf") or 0) == 1:
                return {"reply": ""}
        except (TypeError, ValueError):
            pass

        # 名片（type=42）：先摘出来，绝不让它落进电影搜索
        card_reply = self._handle_card(data, talker) if talker else None

        if card_reply is None and (not talker or not content):
            return {"reply": HELP_TEXT}

        if talker:
            self._note_incoming(data, talker)

        try:
            if card_reply is not None:
                reply = card_reply
            elif self._is_unreadable_payload(data):
                # 链接/文件/小程序这类 XML 正文也当不了片名，别丢进搜索
                reply = "这条消息是图片/链接/卡片，我看不出具体内容。\n发文字给我就行（比如「搜索 片名」）。"
            else:
                # 宿主（MoviePilot）自己的斜杠命令优先：/sh /redo /p115_checkin …
                # 命中就交给 MessageChain，执行结果会通过 NoticeMessage 回流微信。
                handled = None
                if self._mp_commands_enabled and self._mp_command_of(content):
                    handled = self._run_mp_command(talker, nickname, content)
                reply = handled if handled else self._answer(talker, content)
        except Exception as error:  # noqa: BLE001 - 任何异常都要变成可读回复，不能让微信端空等
            logger.error(f"{self.plugin_name} 处理消息失败：content={content!r} error={error!r}")
            reply = f"处理失败：{self._friendly_error(error)}"

        logger.info(f"{self.plugin_name} [{talker}] {content!r} -> {reply[:60]!r}")
        return {"reply": reply or ""}

    def api_notify(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """
        外部主动推送入口（WxBridge 之外的服务、脚本、定时任务都能用）。

        入参::

            {"title": "标题", "text": "正文", "talker": "可选，透传给 webhook",
             "webhook": "可选，临时指定推送地址（不写回配置）",
             "host": "可选，false 表示这次不走宿主通知渠道"}

        返回::

            {"success": true, "sent": ["host"], "errors": {"webhook": "原因"}}
        """
        data = payload or {}
        title = str(data.get("title") or "微信影视助手").strip()
        text = str(data.get("text") or "").strip()
        talker = str(data.get("talker") or "").strip()
        # 可选：临时指定 webhook / 关掉宿主渠道（联调和不写配置的外部集成都用得上）
        webhook_url = str(data.get("webhook") or "").strip() or None
        use_host = data.get("host")
        use_host = None if use_host is None else bool(use_host)

        if not text:
            return {"success": False, "sent": [], "errors": {"input": "text 不能为空"}}

        results = self._notify(
            title,
            text,
            talker=talker,
            force=True,
            webhook_url=webhook_url,
            use_host=use_host,
        )
        sent = [name for name, (ok, _) in results.items() if ok]
        errors = {name: reason for name, (ok, reason) in results.items() if not ok}
        logger.info(f"{self.plugin_name} 外部推送 title={title!r} sent={sent} errors={errors}")
        return {"success": bool(sent), "sent": sent, "errors": errors}

    # ------------------------------------------------------------------ 微信桥端点

    def api_wxbridge_config_get(self) -> Dict[str, Any]:
        """
        WxBridge 每 ``syncInterval`` 秒来拉一次（微信进程只能出站）。

        返回 ``{version, enabled, autoReply, whitelist, groupAtOnly, atNames, aiFirst, commands}``；
        模块只在 ``version`` 变大时应用，避免每轮重写 properties。
        """
        try:
            payload = self._bridge_payload()
            if not payload.get("version") and not self._enabled:
                logger.debug(f"{self.plugin_name} 插件停用，给微信桥空队列")
            return {"success": True, "data": payload}
        except Exception as error:  # noqa: BLE001 - 这个端点绝不能 500，否则模块会当成断线
            logger.error(f"{self.plugin_name} 读微信桥配置失败：{error!r}")
            fallback = dict(_BRIDGE_DEFAULTS)
            fallback.update({"version": 0, "commands": []})
            return {"success": True, "data": fallback}

    def api_wxbridge_config_post(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """改微信桥配置：只认合同里的六个字段，改完版本号 +1。"""
        try:
            data = self._unwrap(payload)
            changes = {key: data[key] for key in _BRIDGE_KEYS if key in data}
            if not changes:
                return {
                    "success": False,
                    "message": "没有可用字段，允许：enabled/autoReply/whitelist/groupAtOnly/atNames/aiFirst",
                    "data": self._bridge_payload(),
                }
            applied = self._bridge_apply(changes)
            version = self._bump_bridge("POST /wxbridge/config")
            result = self._bridge_payload()
            result["version"] = version
            result["applied"] = applied
            logger.info(f"{self.plugin_name} 微信桥配置更新：{applied} → v{version}")
            return {"success": True, "data": result}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 更新微信桥配置失败：{error!r}")
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    def api_wxbridge_report(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """WxBridge 回报发送结果，插件把对应 id 从队列里删掉。"""
        try:
            data = self._unwrap(payload)
            result = self._bridge_report(
                data.get("sent") if isinstance(data.get("sent"), list) else [],
                data.get("failed") if isinstance(data.get("failed"), list) else [],
                data.get("stats") if isinstance(data.get("stats"), dict) else None,
            )
            logger.info(f"{self.plugin_name} 微信桥回报：{result}")
            return {"success": True, "data": result}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 处理微信桥回报失败：{error!r}")
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    def api_wxbridge_status(self) -> Dict[str, Any]:
        """微信桥状态：版本、待发条数、最近回报时间、消息统计、宿主命令表规模。"""
        try:
            data = self._bridge_status()
            # mpCommands 是判定「命令通道通没通」最快的信号：0 表示宿主命令表没拉到
            try:
                data["mpCommands"] = len(self._mp_commands())
                data["mpCommandChannel"] = bool(self._mp_commands_enabled)
                data["noticeToWechat"] = bool(self._bridge_notify_enabled)
            except Exception:  # noqa: BLE001
                pass
            return {"success": True, "data": data}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 读微信桥状态失败：{error!r}")
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    def api_wxbridge_ai(self, talker: str = "") -> Dict[str, Any]:
        """
        查看某个会话的 AI 上下文（排查「每次都是新开对话」用）。

        ``GET /wxbridge/ai?talker=<会话id>``  ->  ``{rounds, limit, messages}``

        ``rounds=0`` 就说明真的没存上（或者被「清空对话」清了），
        正常连续对话应该逐轮递增。
        """
        try:
            target = str(talker or "").strip()
            if not target:
                return {"success": False, "message": "需要 talker 参数", "data": {}}
            history = self._ai_messages(target)
            return {
                "success": True,
                "data": {
                    "talker": target,
                    "rounds": len(history) // 2,
                    "limit": self._ai_history,
                    "messages": history[-8:],
                },
            }
        except Exception as error:  # noqa: BLE001
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    def api_wxbridge_send(self, payload: Optional[dict] = Body(default=None)) -> Dict[str, Any]:
        """主动发微信消息：塞进待发队列，等 WxBridge 下一轮拉到。"""
        try:
            data = self._unwrap(payload)
            talker = str(data.get("talker") or "").strip()
            content = str(data.get("content") or "").strip()
            if not talker or not content:
                return {"success": False, "message": "talker 和 content 都不能为空", "data": {}}
            queued = self._bridge_enqueue(talker, content)
            logger.info(f"{self.plugin_name} 待发消息入队：{talker} -> {content[:40]!r}")
            return {"success": True, "data": queued}
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 发送微信消息失败：{error!r}")
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    def api_wxbridge_reload(self) -> Dict[str, Any]:
        """让模块重读配置：版本号 +1，WxBridge 下一轮就会应用。"""
        try:
            version = self._bump_bridge("POST /wxbridge/reload")
            state = self._bridge_state()
            return {
                "success": True,
                "data": {"version": version, "pendingCmds": len(state.get("cmds") or [])},
            }
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 重载微信桥配置失败：{error!r}")
            return {"success": False, "message": self._friendly_error(error), "data": {}}

    @staticmethod
    def _unwrap(payload: Any) -> Dict[str, Any]:
        """兼容 ``{...}`` 与 ``{"data": {...}}`` 两种请求体写法。"""
        data = payload if isinstance(payload, dict) else {}
        inner = data.get("data")
        if isinstance(inner, dict):
            merged = dict(inner)
            for key, value in data.items():
                if key != "data":
                    merged.setdefault(key, value)
            return merged
        return data

    # ------------------------------------------------------------------ AI 优先

    def _answer(self, talker: str, content: str) -> str:
        """
        一条微信消息的最终回答：AI 优先，失败回退到关键词指令。

        顺序：
          1. 确定性指令 / 斜杠命令 → 直接 ``_dispatch``（不能让 Agent 把 ``/订阅 1`` 当自然语言）
          2. AI 开关打开 → ``_ai_answer``；拿到有效回答就直接回
          3. AI 关掉 / 超时 / 报错 / 空回答 → ``_dispatch``（关键词搜索、翻页、订阅…）
        """
        text = (content or "").strip()
        if self._ai_first and not self._is_command(text):
            reply = self._ai_answer(talker, text)
            if reply:
                return reply
            # AI 没答上来（超时/繁忙/空回答）。
            # 只有「确实像片名」的输入才回退成关键词搜索，否则明说失败 ——
            # 之前是无条件 _dispatch，结果「记住数字5231」被当片名搜，回了句
            # 「没搜到「记住数字5231」」，看起来像 AI 只会搜片。
            if self._looks_like_title(text):
                return self._dispatch(talker, text)
            logger.info(f"{self.plugin_name} AI 未给出回答且不像片名，回失败提示：{text[:40]!r}")
            return _AI_FAILED_REPLY
        return self._dispatch(talker, text)

    @staticmethod
    def _looks_like_title(text: str) -> bool:
        """这句输入像不像「片名」（决定 AI 失败后要不要回退成搜索）。"""
        t = (text or "").strip()
        if not t:
            return False
        # 明确说了「搜/找/搜一下 X」→ 这就是搜索意图，跟片名长度无关
        intent = _RE_SEARCH_INTENT.match(t)
        if intent and intent.group(1).strip():
            return True
        if len(t) > 20:
            return False
        lowered = t.lower()
        for word in _TITLE_STOPWORDS:
            if word in lowered:
                return False
        return bool(_RE_TITLE_LIKE.match(t))

    def _is_command(self, content: str) -> bool:
        """
        这条消息是不是「确定性指令」（不走 AI）。

        斜杠命令一律算；帮助/状态/翻页/订阅/取消/推送也算。
        「搜索 星际穿越」算命令（要保住带序号的列表，才能「订阅 1」），
        但「搜一下星际穿越」后面的自然是自然语言，交给 AI。
        """
        text = (content or "").strip()
        if not text:
            return True
        if text.startswith("/"):
            return True
        lowered = text.lower()
        if lowered in ("帮助", "help", "?", "？", "菜单", "状态", "status", "stat", "情况"):
            return True
        if _RE_AI_RESET.match(text):
            return True
        if _RE_NEXT_PAGE.match(text) or _RE_PREV_PAGE.match(text) or _RE_GOTO_PAGE.match(text):
            return True
        if _RE_CANCEL.match(text) or _RE_PUSH.match(text):
            return True
        if _RE_SUB_INDEX.match(text) or _RE_SUB_TEXT.match(text):
            return True
        match = _RE_SEARCH.match(text)
        if match:
            keyword = match.group(1).strip()
            return not keyword.startswith(_NATURAL_SEARCH_PREFIXES)
        return False

    def _ai_endpoint(self) -> str:
        """OpenAI 兼容端点地址：配置优先，否则打宿主自己（插件就在 MP 进程里）。"""
        base = (self._ai_base_url or "").strip().rstrip("/")
        if not base:
            _, port = self._host_credential()
            base = f"http://127.0.0.1:{port}"
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        if base.endswith("/api/v1"):
            return base + "/openai/v1/chat/completions"
        return base + _AI_OPENAI_PATH

    def _ai_credential(self) -> str:
        """Bearer 令牌：配置里给了就用配置的，否则用宿主自己的 API_TOKEN。"""
        if self._ai_token:
            return self._ai_token
        token, _ = self._host_credential()
        return token

    def _ai_ready(self) -> Tuple[bool, str]:
        """AI 现在能不能用（只看配置，不发请求）。返回 (可用, 原因)。"""
        if not self._ai_first:
            return False, "AI 优先已关闭"
        if not self._ai_credential():
            return False, "拿不到宿主 API_TOKEN"
        return True, ""

    def _ai_messages(self, talker: str) -> List[Dict[str, str]]:
        """取该会话最近的对话上下文（最多 aiHistory 轮）。"""
        if self._ai_history <= 0:
            return []
        raw = self.get_data(f"aihist_{self._cache_key(talker)}")
        if not isinstance(raw, list):
            return []
        messages: List[Dict[str, str]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            role = entry.get("role")
            content = entry.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                messages.append({"role": role, "content": content})
        return messages[-2 * self._ai_history :]

    def _remember_ai_turn(self, talker: str, question: str, answer: str) -> None:
        """把一轮问答写进该会话的上下文（按 talker 隔离，只留最近 aiHistory 轮）。"""
        if self._ai_history <= 0:
            return
        history = self._ai_messages(talker)
        history.append({"role": "user", "content": (question or "")[:800]})
        history.append({"role": "assistant", "content": (answer or "")[:2400]})
        self.save_data(
            f"aihist_{self._cache_key(talker)}", history[-2 * self._ai_history :]
        )

    def _clear_ai_history(self, talker: str) -> None:
        """清掉某会话的 AI 上下文（「清空对话」）。"""
        try:
            self.save_data(f"aihist_{self._cache_key(talker)}", [])
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 清空 AI 上下文失败：{error!r}")

    def _ai_answer(self, talker: str, content: str) -> Optional[str]:
        """
        问一次 MoviePilot 智能助手；失败一律返回 None（调用方回退到关键词逻辑）。

        走 ``/api/v1/openai/v1/chat/completions`` + ``stream=true``：
        宿主 stream=false 那条分支是坏的（返回「未获得有效回复。」、usage.prompt_tokens=0），
        只有 SSE 增量这条路能真跑起 Agent。
        """
        ready, reason = self._ai_ready()
        if not ready:
            logger.debug(f"{self.plugin_name} AI 不可用（{reason}），走关键词")
            return None

        history = self._ai_messages(talker)
        messages: List[Dict[str, str]] = [{"role": "system", "content": _AI_SYSTEM_PROMPT}]
        messages.extend(history)
        messages.append({"role": "user", "content": content})
        # 关键可观测点：这次到底带没带上下文。带 0 轮 = 新开对话（数据没存上/被清了）
        logger.info(
            f"{self.plugin_name} AI 请求：talker={talker} 带 {len(history) // 2} 轮上下文"
            f"（上限 {self._ai_history} 轮，本次共 {len(messages)} 条 message）"
        )

        payload = {
            "model": self._ai_model,
            "messages": messages,
            "stream": True,
        }
        started = time.monotonic()
        try:
            status, lines = self._ai_stream(
                self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout
            )
        except Exception as error:  # noqa: BLE001 - AI 出什么问题都不能让 /inbox 挂住
            logger.warning(
                f"{self.plugin_name} AI 请求失败，回退关键词：{type(error).__name__}: {error}"
            )
            return None

        if status and status >= 400:
            logger.warning(f"{self.plugin_name} AI 端点返回 HTTP {status}，回退关键词")
            return None

        raw = self._ai_collect(lines)
        elapsed = time.monotonic() - started
        text = self._plain_text(raw, _AI_TEXT_LIMIT)
        if not text or text.strip() in _AI_INVALID_REPLIES:
            logger.warning(
                f"{self.plugin_name} AI 回答为空（{len(lines)} 行 / {elapsed:.1f}s），回退关键词"
            )
            return None

        logger.info(
            f"{self.plugin_name} AI 回答 {len(text)} 字 / {elapsed:.1f}s（{len(lines)} 行 SSE）"
        )
        self._remember_ai_turn(talker, content, text)
        logger.info(
            f"{self.plugin_name} AI 已存上下文：talker={talker} "
            f"现在共 {len(self._ai_messages(talker)) // 2} 轮"
        )
        return text

    def _ai_stream(
        self,
        url: str,
        token: str,
        payload: Dict[str, Any],
        timeout: float,
    ) -> Tuple[int, List[str]]:
        """
        发一次流式请求，返回 (HTTP 状态, SSE 原始行)。

        总超时由 deadline 自己控制（socket 超时只覆盖单次读），
        读到一半断开就把已经拿到的行返回，让上面的拼接逻辑决定够不够用。
        """
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        }
        deadline = time.monotonic() + max(1.0, float(timeout or 20))
        lines: List[str] = []

        try:
            import requests
        except ImportError:  # pragma: no cover - 宿主一定有 requests
            requests = None  # type: ignore[assignment]

        if requests is not None:
            timeout_pair = (min(5.0, max(1.0, float(timeout or 20))), max(1.0, float(timeout or 20)))
            response = requests.post(
                url, data=body, headers=headers, timeout=timeout_pair, stream=True
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status >= 400:
                self._close_response(response)
                return status, []
            lines = self._read_sse_lines(response, deadline)
            self._close_response(response)
            return status, lines

        # 没有 requests 的环境：标准库兜底，逐行读同样受 deadline 约束
        import urllib.error
        import urllib.request

        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=float(timeout or 20)) as response:
                status = int(getattr(response, "status", 200) or 200)
                lines = self._read_sse_lines(response, deadline)
                return status, lines
        except urllib.error.HTTPError as error:
            return int(getattr(error, "code", 0) or 0), []
        except Exception as error:  # noqa: BLE001
            if lines:
                logger.warning(f"{self.plugin_name} AI 流读取中断，用已收到的内容：{error!r}")
                return 200, lines
            raise

    @staticmethod
    def _read_sse_lines(response: Any, deadline: float) -> List[str]:
        """逐行读 SSE；超过 deadline 或读失败就带着已经拿到的行收工。"""
        lines: List[str] = []
        # requests 用 iter_lines()；标准库的响应对象本身可迭代，直接兜底
        iterator = getattr(response, "iter_lines", None)
        stream = iterator() if callable(iterator) else response
        try:
            for raw in stream:
                if time.monotonic() > deadline:
                    logger.warning("WxMovieBot AI 响应超时，使用已收到的部分内容")
                    break
                if raw is None:
                    continue
                if isinstance(raw, bytes):
                    text = raw.decode("utf-8", "ignore")
                else:
                    text = str(raw)
                if text:
                    lines.append(text)
        except Exception as error:  # noqa: BLE001 - 读流中断不算致命
            logger.warning(f"WxMovieBot AI 流读取中断：{error!r}")
        return lines

    @staticmethod
    def _close_response(response: Any) -> None:
        """尽量把连接还回去（requests 的 response 可能没有 close）。"""
        closer = getattr(response, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _ai_collect(lines: List[str]) -> str:
        """
        把 SSE 行拼成回答文本：``data: {json}`` 取 ``choices[0].delta.content``。

        同时兼容 ``message.content``（少数实现不分增量）和裸文本行（非 SSE 的兜底）。
        """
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
            if text.startswith(":"):  # SSE 注释/心跳
                continue
            try:
                chunk = json.loads(text)
            except (ValueError, TypeError):
                # 不是 JSON：只有当整个流都没法解析时才当成裸文本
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
                delta = choice.get("delta")
                piece = None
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
        """
        Markdown → 微信能看的纯文本。

        去标题井号、引用符号、粗体/斜体/行内代码、代码块围栏、图片；
        表格行改成 ``· 单元格｜单元格``，丢掉 ``|---|---|`` 分隔行；链接保留文字。
        最后裁到 ``limit`` 字，超出加一句提示。
        """
        if not text:
            return ""
        raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
        rows = raw.split("\n")
        output: List[str] = []
        for index, line in enumerate(rows):
            stripped = line.strip()
            if stripped.startswith("```"):
                continue
            if not stripped:
                output.append("")
                continue
            if cls._is_table_separator(stripped):
                continue
            if stripped.startswith("|") and stripped.count("|") >= 2:
                # 紧跟 ``|---|---|`` 的那一行是表头（只有列名），丢掉，别在微信里当噪声
                following = rows[index + 1].strip() if index + 1 < len(rows) else ""
                if cls._is_table_separator(following):
                    continue
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                cells = [cell for cell in cells if cell and not cls._is_table_separator(cell)]
                if cells:
                    output.append("· " + "｜".join(cells))
                continue
            line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)  # 标题
            line = re.sub(r"^\s*>+\s?", "", line)  # 引用
            line = re.sub(r"^\s*[-*+]\s+", "· ", line)  # 无序列表
            line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)  # 图片
            line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（\2）", line)  # 链接
            line = line.replace("**", "").replace("__", "").replace("`", "")
            line = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", line)  # 斜体
            line = re.sub(r"^\s*-{3,}\s*$", "", line)  # 分隔线
            output.append(line.rstrip())

        text_out = re.sub(r"\n{3,}", "\n\n", "\n".join(output)).strip()
        if limit and len(text_out) > limit:
            text_out = text_out[:limit].rstrip() + "…（内容较长，已截断）"
        return text_out

    @staticmethod
    def _is_table_separator(text: str) -> bool:
        """``|---|:--:|`` 这种表格分隔行。"""
        candidate = (text or "").strip()
        if len(candidate) < 3 or "-" not in candidate:
            return False
        return bool(re.fullmatch(r"\|?[\s:|-]+\|?", candidate))

    def _ai_status_text(self) -> str:
        """状态页/命令里的一行 AI 摘要。"""
        if not self._ai_first:
            return "关闭（全部走关键词）"
        ready, reason = self._ai_ready()
        state = f"开启 → {self._ai_model}，超时 {self._ai_timeout}s，上下文 {self._ai_history} 轮"
        if not ready:
            state += f"（未就绪：{reason}）"
        return state

    def _ai_health(self, timeout: float = 3.0) -> Dict[str, Any]:
        """探一下 /api/v1/openai/v1/models，给 /ping 和状态用；失败只记日志。"""
        token = self._ai_credential()
        if not token:
            return {"ok": False, "error": "拿不到宿主 API_TOKEN"}
        url = self._ai_endpoint()
        models_url = url.replace("/chat/completions", "/models")
        try:
            import requests

            response = requests.get(
                models_url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=max(1.0, float(timeout)),
            )
            if int(getattr(response, "status_code", 0) or 0) >= 400:
                return {"ok": False, "error": f"HTTP {response.status_code}"}
            payload = response.json()
            model_id = payload.get("id") if isinstance(payload, dict) else None
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                first = payload["data"][0] if payload["data"] else {}
                model_id = model_id or (first.get("id") if isinstance(first, dict) else None)
            return {"ok": True, "model": model_id or self._ai_model}
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} AI 健康检查失败：{error!r}")
            return {"ok": False, "error": self._friendly_error(error)}

    # ------------------------------------------------------------------ 指令分发

    def _dispatch(self, talker: str, content: str) -> str:
        """
        把一条微信文本路由到具体动作。

        斜杠命令（``/订阅 1``、``/状态``）先去掉斜杠再匹配；斜杠开头但匹配不上时
        回帮助提示，而不是把整串当片名去搜。
        """
        raw = (content or "").strip()
        slash = raw.startswith("/")
        command = raw[1:].strip() if slash else raw
        lowered = command.lower()

        if lowered in ("/cmds", "mp命令", "宿主命令"):
            return self.mp_command_menu()

        if lowered in ("帮助", "help", "?", "？", "菜单"):
            return HELP_TEXT

        if _RE_AI_RESET.match(command):
            self._clear_ai_history(talker)
            return "这个会话的 AI 上下文已清空。"

        if lowered in ("状态", "status", "stat", "情况"):
            return self._status()

        if _RE_NEXT_PAGE.match(command):
            return self._turn_page(talker, 1)

        if _RE_PREV_PAGE.match(command):
            return self._turn_page(talker, -1)

        match = _RE_GOTO_PAGE.match(command)
        if match:
            return self._goto_page(talker, int(match.group(1)))

        match = _RE_CANCEL.match(command)
        if match:
            return self._cancel(talker, match.group(1).strip())

        match = _RE_PUSH.match(command)
        if match:
            return self._push_command(talker, match.group(1).strip())

        match = _RE_SUB_INDEX.match(command)
        if match:
            return self._subscribe_by_index(talker, int(match.group(1)))

        match = _RE_SUB_TEXT.match(command)
        if match:
            return self._subscribe_by_text(talker, match.group(1).strip())

        match = _RE_SEARCH.match(command)
        if match:
            return self._search(talker, self._strip_natural_prefix(match.group(1).strip()))

        if slash:
            return f"不认识的指令：{raw}\n\n{HELP_TEXT}"

        # 没有指令前缀：当成直接搜索，微信里少打几个字
        return self._search(talker, command)

    # ------------------------------------------------------------------ 搜索 / 翻页

    def _search(self, talker: str, keyword: str) -> str:
        """搜索媒体，整份结果按会话缓存，展示第 1 页。"""
        keyword = (keyword or "").strip()
        if not keyword:
            return HELP_TEXT

        try:
            from app.chain.media.search import MediaSearchOwner

            _, medias = MediaSearchOwner().search(keyword, limit=self._fetch_limit)
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 搜索失败：{keyword!r} error={error!r}")
            return f"搜索「{keyword}」失败：{self._friendly_error(error)}"

        if not medias:
            return f"没搜到「{keyword}」。换个更短的片名，或者加上年份再试。"

        items: List[Dict[str, Any]] = []
        for media in list(medias)[: self._fetch_limit]:
            items.append(
                {
                    "title": getattr(media, "title", None) or "未知",
                    "year": str(getattr(media, "year", None) or ""),
                    "type_text": self._type_text(getattr(media, "type", None)),
                    "media_source": self._str_of(getattr(media, "media_source", None)),
                    "media_id": self._str_of(getattr(media, "media_id", None)),
                }
            )

        cache = {
            "keyword": keyword,
            "items": items,
            "page": 1,
            "page_size": self._search_limit,
        }
        self.save_data(f"search_{self._cache_key(talker)}", cache)
        return self._render_page(cache, 1)

    def _turn_page(self, talker: str, delta: int) -> str:
        """「继续」/「上一页」：只翻本地缓存，不再打宿主接口。"""
        cache = self._load_cache(talker)
        if not cache:
            return "还没有搜索记录，先发「搜索 片名」"
        page = int(cache.get("page") or 1) + delta
        return self._render_page(cache, page, persist=True, talker=talker)

    def _goto_page(self, talker: str, page: int) -> str:
        """「2 页」：直接跳到某一页。"""
        cache = self._load_cache(talker)
        if not cache:
            return "还没有搜索记录，先发「搜索 片名」"
        return self._render_page(cache, page, persist=True, talker=talker)

    def _render_page(
        self,
        cache: Dict[str, Any],
        page: int,
        persist: bool = False,
        talker: str = "",
    ) -> str:
        """渲染某一页；页码自动夹在 [1, pages] 内。"""
        items = cache.get("items") or []
        if not items:
            return "搜索结果为空，重新发「搜索 片名」"

        size = int(cache.get("page_size") or self._search_limit or 6)
        size = max(1, size)
        total = len(items)
        pages = (total + size - 1) // size
        page = max(1, min(int(page or 1), pages))

        if persist and talker:
            cache["page"] = page
            self.save_data(f"search_{self._cache_key(talker)}", cache)

        keyword = cache.get("keyword") or ""
        lines = [f"「{keyword}」第 {page}/{pages} 页（共 {total} 个）："]
        start = (page - 1) * size
        for offset, item in enumerate(items[start : start + size]):
            index = start + offset + 1
            title = item.get("title") or "未知"
            year = item.get("year") or ""
            type_text = item.get("type_text") or ""
            line = f"{index}. {title}"
            if year:
                line += f"（{year}）"
            if type_text:
                line += type_text
            lines.append(line)

        hints: List[str] = []
        if page < pages:
            hints.append("「继续」看下一页")
        if page > 1:
            hints.append("「上一页」往回翻")
        if self._allow_subscribe:
            hints.append("「订阅 序号」订阅")
        if hints:
            lines.append("｜".join(hints))
        return "\n".join(lines)

    def _load_cache(self, talker: str) -> Optional[Dict[str, Any]]:
        """读会话的搜索缓存，兼容 v1.0.0 的纯列表格式。"""
        raw = self.get_data(f"search_{self._cache_key(talker)}")
        return self._normalize_cache(raw, page_size=self._search_limit)

    # ------------------------------------------------------------------ 订阅

    def _subscribe_by_index(self, talker: str, index: int) -> str:
        """按上次搜索结果的序号订阅（序号在全量列表里连续，跨页可用）。"""
        if not self._allow_subscribe:
            return "本插件未开放微信订阅"

        cache = self._load_cache(talker)
        if not cache or not cache.get("items"):
            return "还没有搜索记录，先发「搜索 片名」"

        items = cache["items"]
        if index < 1 or index > len(items):
            return f"序号超出范围（1-{len(items)}）"

        item = items[index - 1]
        return self._do_subscribe(
            talker=talker,
            title=item.get("title") or "",
            year=item.get("year") or "",
            media_source=item.get("media_source") or None,
            media_id=item.get("media_id") or None,
        )

    def _subscribe_by_text(self, talker: str, text: str) -> str:
        """直接按「片名 年份」订阅。"""
        if not self._allow_subscribe:
            return "本插件未开放微信订阅"

        title, year = text, ""
        match = _RE_YEAR.match(text)
        if match:
            title, year = match.group(1).strip(), match.group(2)
        return self._do_subscribe(talker=talker, title=title, year=year)

    def _do_subscribe(
        self,
        talker: str,
        title: str,
        year: str = "",
        media_source: Optional[str] = None,
        media_id: Optional[str] = None,
    ) -> str:
        """调用宿主的订阅链。"""
        if not title:
            return "订阅需要一个片名"
        try:
            from app.chain.subscribe import SubscribeChain
            from app.schemas.types import MediaSource

            source_enum = None
            if media_source:
                try:
                    source_enum = MediaSource(media_source)
                except (ValueError, KeyError):
                    source_enum = None

            sid, message = SubscribeChain().add(
                title=title,
                year=str(year or ""),
                media_source=source_enum,
                media_id=media_id or None,
                exist_ok=True,
            )
        except Exception as error:  # noqa: BLE001
            logger.error(f"{self.plugin_name} 订阅失败：{title!r} error={error!r}")
            return f"订阅「{title}」失败：{self._friendly_error(error)}"

        if sid:
            self._remember_subscription(talker, int(sid), title, str(year or ""))
            self._notify_event(
                "subscribe",
                "已添加订阅",
                f"「{title}」{('（' + year + '）') if year else ''}\n订阅 ID {sid}",
                talker=talker,
            )
            return f"已订阅「{title}」{('（' + year + '）') if year else ''}，订阅 ID {sid}"
        return f"订阅「{title}」未成功：{self._friendly_text(message) or '未知原因'}"

    # ------------------------------------------------------------------ 取消订阅

    def _cancel(self, talker: str, argument: str) -> str:
        """「取消订阅 1」按最近订阅序号；「取消订阅 #78」按宿主订阅 ID。"""
        argument = (argument or "").strip()
        if not argument:
            return "用法：取消订阅 1（按最近订阅序号）或 取消订阅 #78（按订阅 ID）"

        if argument.startswith("#") or argument.lower().startswith("id"):
            digits = re.sub(r"[^0-9]", "", argument)
            if not digits:
                return "取消订阅 ID 要写数字，例如 取消订阅 #78"
            return self._do_cancel(int(digits))

        if argument.isdigit():
            index = int(argument)
            remembered = self._load_remembered(talker)
            if not remembered:
                return "没有本插件创建的订阅记录。可以直接发「取消订阅 #订阅ID」"
            if index < 1 or index > len(remembered):
                return f"序号超出范围（1-{len(remembered)}），最近一条是「{remembered[0].get('title')}」"
            entry = remembered[index - 1]
            return self._do_cancel(int(entry.get("sid") or 0), str(entry.get("title") or ""))

        # 「取消订阅 片名」：在最近订阅里按标题找
        remembered = self._load_remembered(talker)
        for entry in remembered:
            if argument in str(entry.get("title") or ""):
                return self._do_cancel(int(entry.get("sid") or 0), str(entry.get("title") or ""))
        return f"最近订阅里没找到「{argument}」。可以直接发「取消订阅 #订阅ID」"

    def _do_cancel(self, sid: int, title: str = "") -> str:
        """先走宿主订阅链，再用只读接口核对，没删干净就走宿主 HTTP API。"""
        if not sid:
            return "取消订阅需要一个有效的订阅 ID"
        label = f"「{title}」" if title else ""

        # 先看一眼还在不在：已经删掉的就别谎报「已取消」
        existed = self._sid_exists(sid)
        if existed is False:
            self._forget_subscription(sid)
            return f"没找到订阅 ID {sid}（可能已经取消过了）"

        chain_error = ""
        try:
            from app.chain.subscribe import SubscribeChain

            chain = SubscribeChain()
            deleter = getattr(chain, "delete", None)
            if callable(deleter):
                deleter(sid)
            else:
                chain_error = "宿主订阅链没有 delete 方法"
        except Exception as error:  # noqa: BLE001
            chain_error = self._friendly_error(error)
            logger.warning(f"{self.plugin_name} 订阅链取消失败 sid={sid} error={error!r}")

        # 核对：宿主列表里还在不在
        exists = self._sid_exists(sid)
        if exists is False:
            self._forget_subscription(sid)
            self._notify_event("cancel", "已取消订阅", f"{label or ''}订阅 ID {sid} 已删除")
            return f"已取消订阅{label}（ID {sid}）"

        # 查不到状态或还在：走宿主 HTTP API 兜底（DELETE /api/v1/subscribe/{sid}）
        if exists is None or exists:
            if self._delete_via_api(sid):
                self._forget_subscription(sid)
                self._notify_event("cancel", "已取消订阅", f"{label or ''}订阅 ID {sid} 已删除")
                return f"已取消订阅{label}（ID {sid}）"

        reason = f"（{chain_error}）" if chain_error else ""
        return f"取消订阅 ID {sid} 未成功{reason}，可能已被删除或接口不匹配"

    def _remember_subscription(self, talker: str, sid: int, title: str, year: str) -> None:
        """记一条本插件创建的订阅，供「取消订阅 N」定位。"""
        cache_key = self._cache_key(talker)
        entries = self._load_remembered(talker)
        entries = [e for e in entries if int(e.get("sid") or 0) != sid]
        entries.insert(0, {"sid": sid, "title": title, "year": year})
        self.save_data(f"mysub_{cache_key}", entries[:_MAX_REMEMBERED])
        # 记下出现过哪些会话，取消成功后好把该 sid 从各会话的记录里抹掉
        known = self.get_data("mysub_talkers")
        known = known if isinstance(known, list) else []
        if cache_key not in known:
            known = (known + [cache_key])[-200:]
            self.save_data("mysub_talkers", known)

    def _load_remembered(self, talker: str) -> List[Dict[str, Any]]:
        """读本会话最近的订阅记录（只用于定位，不作为数据源）。"""
        raw = self.get_data(f"mysub_{self._cache_key(talker)}")
        if not isinstance(raw, list):
            return []
        entries: List[Dict[str, Any]] = []
        for entry in raw:
            if isinstance(entry, dict) and entry.get("sid"):
                entries.append(entry)
        return entries

    def _forget_subscription(self, sid: int) -> None:
        """取消成功后从所有会话的最近订阅记录里抹掉，避免重复取消。"""
        known = self.get_data("mysub_talkers")
        for cache_key in (known if isinstance(known, list) else []):
            key = f"mysub_{cache_key}"
            raw = self.get_data(key)
            if not isinstance(raw, list):
                continue
            filtered = [
                entry
                for entry in raw
                if not (isinstance(entry, dict) and int(entry.get("sid") or 0) == sid)
            ]
            if len(filtered) != len(raw):
                self.save_data(key, filtered)

    # ------------------------------------------------------------------ 通知推送

    def _push_command(self, talker: str, text: str) -> str:
        """「推送 内容」：立刻发一条通知，并把每个渠道的结果回显出来。"""
        body = text or (
            f"这是一条来自「{self.plugin_name}」的测试通知。\n"
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}"
        )
        results = self._notify(f"{self.plugin_name} 测试推送", body, talker=talker)
        if not results:
            return (
                "通知推送没开。\n"
                "去插件配置里打开「启用通知推送」，并至少选一个渠道"
                "（MoviePilot 通知渠道 / Webhook 地址）。"
            )
        return self._format_notify_result(results)

    def _notify_summary(self) -> str:
        """一行话描述推送配置，给状态页和定时摘要共用。"""
        if not self._notify_enabled:
            return "关闭（发「推送 内容」可手动试）"
        channels: List[str] = []
        if self._notify_host:
            channels.append("宿主渠道")
        if self._notify_webhook_url:
            channels.append("Webhook")
        text = "开启 → " + ("、".join(channels) if channels else "无可用渠道")
        events: List[str] = []
        if self._notify_on_transfer:
            events.append("入库")
        if self._notify_on_subscribe:
            events.append("订阅")
        if self._notify_on_cancel:
            events.append("取消")
        if events:
            text += "，事件：" + "/".join(events)
        if self._notify_interval:
            text += f"，每 {self._notify_interval} 小时摘要"
        return text

    @staticmethod
    def _format_notify_result(results: Dict[str, Tuple[bool, str]]) -> str:
        """把 {渠道: (是否成功, 原因)} 拼成一句人话。"""
        ok = [name for name, (sent, _) in results.items() if sent]
        bad = [(name, reason) for name, (sent, reason) in results.items() if not sent]
        lines = [f"推送完成：{'、'.join(ok)} 成功" if ok else "推送失败"]
        for name, reason in bad:
            lines.append(f"· {name}：{reason or '未知原因'}")
        return "\n".join(lines)

    def _notify(
        self,
        title: str,
        text: str,
        talker: str = "",
        force: bool = False,
        webhook_url: Optional[str] = None,
        use_host: Optional[bool] = None,
    ) -> Dict[str, Tuple[bool, str]]:
        """
        统一推送出口。返回 {渠道: (是否成功, 失败原因)}。

        ``force=True`` 给 /notify 端点用：外部明确要求推送时，不再看总开关，
        只看渠道有没有配（总开关管的是「事件自动推送」，不该拦手动请求）。
        ``webhook_url`` / ``use_host`` 给调用方临时指定渠道，不写回配置。
        """
        if not force and not self._notify_enabled:
            return {}
        if not (title or text):
            return {}

        want_host = self._notify_host if use_host is None else bool(use_host)
        target_url = (self._notify_webhook_url if webhook_url is None else webhook_url) or ""
        target_url = target_url.strip()

        results: Dict[str, Tuple[bool, str]] = {}
        if want_host:
            results["宿主通知渠道"] = self._notify_via_host(title, text)
        if target_url:
            results["Webhook"] = self._notify_via_webhook(target_url, title, text, talker)
        if not results:
            # 一个渠道都没配：别静默，让调用方知道为什么没发出去
            results["未配置"] = (False, "没有可用的推送渠道")
        return results

    def _notify_via_host(self, title: str, text: str) -> Tuple[bool, str]:
        """走 MoviePilot 自己的通知渠道（用户配了微信/TG/Bark 就能收到）。"""
        poster = getattr(self, "post_message", None)
        if not callable(poster):
            return False, "宿主没有 post_message"

        message_type = self._plugin_message_type()
        attempts: List[Dict[str, Any]] = []
        if message_type is not None:
            attempts.append({"mtype": message_type, "title": title, "text": text})
        # 兜底：某些版本 post_message 的 mtype 有默认值，不给也能发
        attempts.append({"title": title, "text": text})

        last_error = ""
        for kwargs in attempts:
            try:
                poster(**kwargs)
                return True, ""
            except Exception as error:  # noqa: BLE001
                last_error = self._friendly_error(error)
                logger.debug(f"{self.plugin_name} post_message 失败：{error!r}")
        return False, last_error or "宿主通知渠道调用失败"

    @staticmethod
    def _plugin_message_type() -> Any:
        """拿宿主「插件消息」的枚举；V3 在 app.sdk.plugin，旧版在 app.schemas.types。"""
        candidates = []
        # 官方通知插件都用 app.schemas.types.NotificationType（Plugin = "插件消息"）
        try:
            from app.schemas.types import NotificationType

            candidates.append(NotificationType)
        except Exception:  # noqa: BLE001
            pass
        try:
            from app.sdk.plugin import MessageType

            candidates.append(MessageType)
        except Exception:  # noqa: BLE001
            pass
        for enum in candidates:
            for name in ("Plugin", "PluginMessage", "PluginNotify"):
                member = getattr(enum, name, None)
                if member is not None:
                    return member
        return None

    def _notify_via_webhook(
        self,
        url: str,
        title: str,
        text: str,
        talker: str = "",
    ) -> Tuple[bool, str]:
        """POST 一个 JSON 到自建地址，任何能收 HTTP 的推送服务都能接。"""
        url = (url or "").strip()
        if not url:
            return False, "未配置 Webhook 地址"
        if not url.lower().startswith(("http://", "https://")):
            return False, "Webhook 地址要以 http:// 或 https:// 开头"
        payload = {
            "title": title,
            "text": text,
            "talker": talker or self._notify_talker,
            "plugin": self.plugin_name,
            "ts": int(time.time()),
        }
        try:
            import json as _json

            import requests

            # 自己序列化并显式声明 UTF-8：requests 的 json= 会把中文转成 \uXXXX，
            # 虽然合法，但接收端记日志/做字符串匹配时很难看
            body = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
            response = requests.post(
                url,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                timeout=8,
            )
            if response.status_code >= 400:
                return False, f"Webhook 返回 HTTP {response.status_code}"
            return True, ""
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} Webhook 推送失败：{url} error={error!r}")
            return False, self._friendly_error(error)

    def _notify_event(self, event: str, title: str, text: str, talker: str = "") -> None:
        """事件推送：按配置决定推不推，出错只记日志（绝不能影响主流程）。"""
        if not self._notify_enabled:
            return
        if event == "subscribe" and not self._notify_on_subscribe:
            return
        if event == "cancel" and not self._notify_on_cancel:
            return
        try:
            results = self._notify(title, text, talker=talker)
            failed = {name: reason for name, (ok, reason) in results.items() if not ok}
            if failed:
                logger.warning(f"{self.plugin_name} 事件推送部分失败：{failed}")
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 事件推送异常：event={event} error={error!r}")

    def _summary_text(self) -> str:
        """定时摘要的正文。"""
        count, source = self._subscribe_count()
        count_text = f"{count} 个" if count is not None else "宿主接口不可用"
        return "\n".join(
            [
                f"插件：{self.plugin_name} v{self.plugin_version}",
                f"状态：{'启用' if self._enabled else '停用'}",
                f"累计处理：{self._message_count} 条消息",
                f"订阅总数：{count_text}",
                f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            ]
        )

    def get_service(self) -> List[Dict[str, Any]]:
        """注册给宿主调度器的定时摘要（宿主驱动，插件自己不起线程）。"""
        if not self._enabled or not self._notify_enabled or not self._notify_interval:
            return []
        try:
            return [
                {
                    "id": f"{self.__class__.__name__}NotifySummary",
                    "name": "微信影视助手定时摘要",
                    "trigger": "interval",
                    "func": self._scheduled_summary,
                    "kwargs": {"hours": self._notify_interval},
                }
            ]
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 注册定时摘要失败：{error!r}")
            return []

    def _scheduled_summary(self, **kwargs) -> None:
        """宿主定时回调：推一条订阅摘要。"""
        try:
            self._notify(f"{self.plugin_name} 定时摘要", self._summary_text())
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 定时摘要推送失败：{error!r}")

    # ------------------------------------------------------------------ 事件：整理入库

    @_register_trigger("TransferComplete")
    def on_transfer_complete(self, event: Any = None) -> None:
        """
        官方事件 ``EventType.TransferComplete``（整理入库完成）→ 推一条通知。

        事件数据结构（MoviePilot 主仓 ``app/chain/transfer.py``）::

            event.event_data = {"mediainfo": MediaInfo, "transferinfo": TransferInfo, ...}

        这里只读不写，字段全靠 getattr 兜底：宿主换版本顶多少显示几行，不会抛。
        """
        try:
            if not self._notify_enabled or not self._notify_on_transfer:
                return
            data = getattr(event, "event_data", None)
            if not isinstance(data, dict):
                return
            title, text = self._transfer_message(data)
            if not text:
                return
            results = self._notify(title, text)
            failed = {name: reason for name, (ok, reason) in results.items() if not ok}
            if failed:
                logger.warning(f"{self.plugin_name} 入库通知部分失败：{failed}")
        except Exception as error:  # noqa: BLE001 - 事件回调绝不能把宿主带崩
            logger.warning(f"{self.plugin_name} 处理入库事件失败：{error!r}")

    @classmethod
    def _transfer_message(cls, data: Dict[str, Any]) -> Tuple[str, str]:
        """把 TransferComplete 的 event_data 拼成（标题, 正文）；没有可读信息就返回空正文。"""
        media = data.get("mediainfo")
        transfer = data.get("transferinfo")

        title = str(getattr(media, "title", "") or "").strip()
        year = str(getattr(media, "year", "") or "").strip()
        type_text = cls._type_text(getattr(media, "type", None))
        vote = getattr(media, "vote", None)

        if not title:
            # 有些版本 mediainfo 缺失，退到下载标题
            title = str(
                data.get("download_title") or getattr(transfer, "title", "") or ""
            ).strip()
        if not title:
            return "", ""

        lines: List[str] = []
        headline = f"「{title}」"
        if year:
            headline += f"（{year}）"
        if type_text and type_text != "未知":
            headline += type_text
        lines.append(f"{headline} 已整理入库")
        if vote:
            lines.append(f"评分：{vote}")

        file_count = cls._transfer_file_count(transfer)
        if file_count:
            lines.append(f"本次入库：{file_count} 个文件")

        target = str(getattr(transfer, "target_path", "") or "").strip()
        if target:
            lines.append(f"目录：{target}")

        lines.append(f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
        return f"{cls.plugin_name} · 入库通知", "\n".join(lines)

    @staticmethod
    def _transfer_file_count(transfer: Any) -> int:
        """不同版本分别用 file_list_new / target_diritems，取得到的那个。"""
        if transfer is None:
            return 0
        for attr in ("file_list_new", "target_diritems", "file_list"):
            value = getattr(transfer, attr, None)
            if isinstance(value, (list, tuple, set)):
                return len(value)
        return 0

    # ------------------------------------------------------------------ 名片消息

    def _handle_card(self, data: Dict[str, Any], talker: str) -> Optional[str]:
        """
        名片消息（WxBridge ``type=42``）。

        返回 ``None`` = 不是名片，交给正常流程；返回字符串 = 已经答完。
        名片正文是一段 ``<msg username=.. nickname=.. alias=.. />`` XML，
        **绝不能**当片名搜，也**不能**塞给 AI 让它猜（那等于让模型读 XML）。
        """
        card = self._card_of(data)
        if card is None:
            return None
        user, nick, alias = card
        if not (user or nick or alias):
            # 连兜底都取不到标识：交给后面「看不出具体内容」那一步，仍然不进搜索、不进 AI
            return None
        label = nick or alias or user or "（无备注名片）"
        accounts = {account.lower() for account in self._media_accounts}
        matched = bool(accounts) and any(
            value and value.lower() in accounts for value in (user, nick, alias)
        )
        self._remember_card(talker, user, nick, alias, matched)

        if matched:
            return (
                f"收到「{label}」的名片，这个号在媒体账号库里，已记下。\n"
                "想按它找片就直接发「搜索 片名」。"
            )
        extra_bits: List[str] = []
        if alias and alias != nick:
            extra_bits.append(f"公众号 {alias}")
        if user and user != nick:
            extra_bits.append(user)
        extra = f"（{'，'.join(extra_bits)}）" if extra_bits else ""
        return (
            f"收到名片「{label}」{extra}。\n"
            "这个号还不在媒体账号库里；要用它找片的话，把它加进插件配置的「媒体账号」"
            "（多个用逗号分隔），或者直接发「搜索 片名」。"
        )

    @classmethod
    def _card_of(cls, data: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
        """
        判断是不是名片，并取出 ``(wxid, 昵称, 别名)``；不是名片返回 None。

        判据只看 ``type == 42``：真实名片正文里不一定有 ASCII 的 "card" 字样
        （``percard`` 只有企业号才有），按字面认会漏掉正常名片。
        ``cardUser`` / ``cardNick`` / ``cardAlias`` 是并行字段，优先用它们，
        取不到再从 XML 里抠 ``username`` / ``nickname`` / ``alias``。
        """
        if not isinstance(data, dict):
            return None
        try:
            msg_type = int(data.get("type") or 0)
        except (TypeError, ValueError):
            return None
        if msg_type != 42:
            return None
        content = str(data.get("content") or "")
        user = str(data.get("cardUser") or data.get("card_user") or "").strip()
        nick = str(data.get("cardNick") or data.get("card_nick") or "").strip()
        alias = str(data.get("cardAlias") or data.get("card_alias") or "").strip()
        if not user:
            user = cls._xml_field(content, "username")
        if not nick:
            nick = cls._xml_field(content, "nickname")
        if not alias:
            alias = cls._xml_field(content, "alias")
        return user, nick, alias

    @staticmethod
    def _xml_field(content: str, name: str) -> str:
        """从名片 XML 里取一个属性值（``username="wxid_x"``），取不到给空串。"""
        match = re.search(
            rf"{re.escape(name)}\s*=\s*[\"']([^\"']*)[\"']", content or "", re.IGNORECASE
        )
        return match.group(1).strip() if match else ""

    @classmethod
    def _is_unreadable_payload(cls, data: Dict[str, Any]) -> bool:
        """
        图片/链接/文件/小程序这类消息的正文是 XML（``<msg>…``），当片名搜没有意义。

        名片已经在上一步被 ``_handle_card`` 摘走了，这里只管剩下的非文本类型。
        """
        if not isinstance(data, dict):
            return False
        content = str(data.get("content") or "").lstrip()
        if not content.startswith("<msg"):
            return False
        try:
            msg_type = int(data.get("type") or 0)
        except (TypeError, ValueError):
            return False
        return msg_type not in (0, 1)

    def _remember_card(
        self, talker: str, user: str, nick: str, alias: str, matched: bool
    ) -> None:
        """名片历史留一份，状态页能看到（限长，写失败只记日志）。"""
        try:
            raw = self.get_data("cards")
            cards = raw if isinstance(raw, list) else []
            cards.append(
                {
                    "talker": talker,
                    "user": user,
                    "nick": nick,
                    "alias": alias,
                    "matched": bool(matched),
                    "ts": int(time.time()),
                }
            )
            self.save_data("cards", cards[-_MAX_CARD_HISTORY:])
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 记录名片失败：{error!r}")

    # ------------------------------------------------------------------ 微信桥（WxBridge）管理

    def _load_bridge(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        读微信桥配置快照。

        配置项（``bridge_*``）是宿主侧真身；``version``/``cmds``/``stats`` 是下发状态，
        WxBridge 只在 ``version`` 变大时才应用配置，所以版本号必须单调递增。
        """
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
            if isinstance(cmds, list)
            else []
        )
        stats = saved.get("stats")
        state["stats"] = dict(stats) if isinstance(stats, dict) else {}
        try:
            state["lastReportAt"] = int(saved.get("lastReportAt") or 0)
        except (TypeError, ValueError):
            state["lastReportAt"] = 0
        return state

    @classmethod
    def _bridge_from_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """插件设置项 → WxBridge 的 properties 键。"""
        state = {
            "enabled": cls._as_bool(config.get("bridge_enabled"), True),
            "autoReply": cls._as_bool(config.get("bridge_auto_reply"), True),
            "whitelist": str(config.get("bridge_whitelist") or "").strip(),
            "groupAtOnly": cls._as_bool(config.get("bridge_group_at_only"), True),
            "aiFirst": cls._as_bool(config.get("ai_first", config.get("aiFirst")), True),
        }
        # atNames 空 = 「不干预」：不下发这个键，模块保留它自己配的群昵称。
        # 否则每次轮询都会把设备上填好的 atNames（比如「あ」）清成空串，
        # 群里「@ 我」就再也匹配不上了。
        at_names = str(config.get("bridge_at_names") or "").strip()
        if at_names:
            state["atNames"] = at_names
        return state

    def _bridge_state(self) -> Dict[str, Any]:
        """保证 ``self._bridge`` 是个可用的 dict（插件刚实例化时也能用）。"""
        if not isinstance(self._bridge, dict) or "version" not in self._bridge:
            self._bridge = self._load_bridge(self._plugin_config or {})
        if not isinstance(self._bridge.get("cmds"), list):
            self._bridge["cmds"] = []
        return self._bridge

    def _bridge_stats(self) -> Dict[str, Any]:
        """消息统计：WxBridge 侧也会回报自己那份，这里存插件视角的。"""
        state = self._bridge_state()
        stats = state.get("stats")
        if not isinstance(stats, dict):
            stats = {}
        stats.setdefault("handled", 0)
        stats.setdefault("sent", 0)
        stats.setdefault("failed", 0)
        stats.setdefault("lastMsgTs", 0)
        stats.setdefault("lastTalker", "")
        state["stats"] = stats
        return stats

    def _save_bridge(self) -> None:
        """落盘；失败只记日志，不影响回复。"""
        try:
            self.save_data("wxbridge", self._bridge_state())
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 保存微信桥配置失败：{error!r}")

    def _bump_bridge(self, reason: str) -> int:
        """版本号 +1 并落盘（WxBridge 只在版本变大时重写配置）。"""
        state = self._bridge_state()
        try:
            state["version"] = int(state.get("version") or 0) + 1
        except (TypeError, ValueError):
            state["version"] = 1
        logger.info(f"{self.plugin_name} 微信桥 version → {state['version']}（{reason}）")
        self._save_bridge()
        # 立刻推给所有在线 SSE 长连接（没有连接时这步是空操作）
        self._sse_emit()
        return int(state["version"])

    def _bridge_apply(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        """把 ``/wxbridge/config`` 的改动写进快照，并同步回插件设置（表单能看到）。"""
        state = self._bridge_state()
        applied: Dict[str, Any] = {}
        for key in _BRIDGE_KEYS:
            if key not in changes:
                continue
            value = changes[key]
            if key in ("enabled", "autoReply", "groupAtOnly", "aiFirst"):
                state[key] = self._as_bool(value, bool(state.get(key)))
            else:
                state[key] = str(value or "").strip()
            applied[key] = state[key]
        if "aiFirst" in applied:
            self._ai_first = bool(applied["aiFirst"])
        if applied:
            self._persist_bridge_config(applied)
        return applied

    def _persist_bridge_config(self, applied: Dict[str, Any]) -> None:
        """合同字段 → 插件设置键，走宿主 update_config，重启后不丢。"""
        mapping = {
            "enabled": "bridge_enabled",
            "autoReply": "bridge_auto_reply",
            "whitelist": "bridge_whitelist",
            "groupAtOnly": "bridge_group_at_only",
            "atNames": "bridge_at_names",
            "aiFirst": "ai_first",
        }
        config = dict(self._plugin_config or {})
        for key, value in applied.items():
            target = mapping.get(key)
            if target:
                config[target] = value
        self._plugin_config = config
        updater = getattr(self, "update_config", None)
        if callable(updater):
            try:
                updater(config)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 回写插件设置失败：{error!r}")

    def _bridge_payload(self) -> Dict[str, Any]:
        """``GET /wxbridge/config`` 的 data：合同字段 + 待发队列。"""
        state = self._bridge_state()
        payload: Dict[str, Any] = {"version": int(state.get("version") or 0)}
        for key in _BRIDGE_KEYS:
            # atNames 空 = 「不干预」：不下发这个键，WxBridge 端 `d.has("atNames")`
            # 为假就不覆盖，设备上配好的群昵称（比如「あ」）才不会被每 60 秒清一次。
            if key == "atNames" and not state.get("atNames"):
                continue
            payload[key] = state.get(key, _BRIDGE_DEFAULTS.get(key))
        payload["commands"] = [dict(cmd) for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
        return payload

    # ------------------------------------------------------------------ SSE 长连接
    #
    # WxBridge 只能出站，所以由手机侧连进来。轮询 60 秒太慢，换成 SSE：
    #   GET /wxbridge/stream   -> text/event-stream
    #     event: snapshot  data: <完整 payload，和 /wxbridge/config 同一个结构>
    #     : keepalive      （25 秒没事件就发一次，客户端靠它判断连接还活着）
    #
    # 推的是**全量快照**而不是增量：客户端按 command.id 去重，逻辑和轮询完全一致，
    # 断线重连后也能自然对齐状态，不用维护增量游标。
    #
    # 连接断了 / MP 重启 -> 手机侧指数退避重连；再连不上就退回定时轮询。

    @staticmethod
    def _sse_frame(event: str, data: Any) -> str:
        """按 SSE 规范拼一帧（data 必须是单行 JSON，不能有裸换行）。"""
        payload = json.dumps(data, ensure_ascii=False)
        return f"event: {event}\ndata: {payload}\n\n"

    def _sse_emit(self) -> None:
        """把当前全量快照推给所有在线连接。可以在任意线程调用（事件回调里也会调）。"""
        subs = getattr(self, "_sse_subscribers", None)
        if not subs:
            return
        try:
            frame = self._sse_frame("snapshot", self._bridge_payload())
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} 拼 SSE 快照失败：{error!r}")
            return

        loop = getattr(self, "_sse_loop", None)
        for queue in list(subs):
            try:
                # 事件回调可能跑在非事件循环线程里，必须 thread-safe 地投递
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(queue.put_nowait, frame)
                else:
                    queue.put_nowait(frame)
            except Exception:
                # 队列满/连接已断：丢掉这一帧，等下一轮快照对齐
                pass

    def api_wxbridge_stream(self, request: Request) -> Any:
        """
        SSE 长连接：配置变更与待发消息实时下推。

        用法（手机侧）::

            GET /api/v1/plugin/WxMovieBot/wxbridge/stream?apikey=<token>
            Accept: text/event-stream
            -> 事件流，直到断开

        首帧一定是 ``snapshot``（当前全量状态），之后有任何变化（入队、改配置）
        再推新的 ``snapshot``。
        """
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
                # 首帧：立刻给全量，客户端不用再拉一次 /config
                yield self._sse_frame("snapshot", self._bridge_payload())
                while True:
                    try:
                        if await request.is_disconnected():
                            break
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        frame = await asyncio.wait_for(
                            queue.get(), timeout=_SSE_KEEPALIVE_SECONDS
                        )
                        yield frame
                    except asyncio.TimeoutError:
                        # 注释行，客户端不解析，只用来判活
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

    # ------------------------------------------------------------------ MP 命令通道
    #
    # WxBridge 不是 MoviePilot 的「通知渠道」（MessageChannel 是固定枚举，插件注册不了新的），
    # 但它可以**借用 MessageChain**：把微信消息喂给宿主自己的消息链，命令、序号选择、
    # 自然语言搜索全都不用我们重写。命令执行是「触发式」的（EventType.CommandExcute 广播），
    # 结果通过 NoticeMessage 回来 —— 那个我们监听，塞进待发队列，WxBridge 轮询拉走发出去。
    #
    # 于是形成闭环：
    #   微信 /p115_checkin
    #     -> /inbox -> MessageChain.handle_message(MessageChannel.Wechat, ...)
    #     -> EventType.CommandExcute -> 命令插件执行
    #     -> post_message -> EventType.NoticeMessage -> _bridge_enqueue
    #     -> WxBridge 60 秒内拉到 -> 发回微信

    @staticmethod
    def _looks_like_wechat(talker: Any) -> bool:
        """这个 userid 像不像一个微信会话（用来判断通知该不该转给微信）。"""
        text = str(talker or "").strip()
        return bool(text) and bool(_RE_WECHAT_TALKER.match(text))

    def _mp_api_url(self, path: str) -> str:
        """宿主 API 地址：插件就跑在 MP 进程里，走 127.0.0.1。"""
        _, port = self._host_credential()
        return f"http://127.0.0.1:{port}/api/v1{path}"

    def _mp_commands(self) -> Dict[str, Dict[str, Any]]:
        """宿主的命令表 ``{"/sh": {...}}``，缓存 5 分钟；拿不到就空表（退化成普通文本）。"""
        now = time.time()
        cache = getattr(self, "_mp_cmd_cache", None)
        stamp = getattr(self, "_mp_cmd_at", 0.0)
        if isinstance(cache, dict) and now - stamp < _MP_CMD_TTL_SECONDS:
            return cache

        cmds: Dict[str, Dict[str, Any]] = {}
        try:
            # 注意认证方式：MoviePilot 里两套并存
            #   /openai/v1/*     只认 Authorization: Bearer
            #   /message/agent/*  只认 ?apikey=（Bearer 会 401）
            token, _ = self._host_credential()
            if not token:
                logger.warning(f"{self.plugin_name} 拿不到宿主 API_TOKEN，命令通道不可用")
                self._mp_cmd_cache = {}
                self._mp_cmd_at = now
                return cmds
            url = self._mp_api_url("/message/agent/commands")
            url = f"{url}?apikey={quote_plus(token)}"

            # 用 requests 直连：宿主就在本进程的 127.0.0.1，没必要绕 RequestUtils
            import requests

            resp = requests.get(url, timeout=10)
            if resp.status_code != 200:
                logger.warning(
                    f"{self.plugin_name} 命令表 HTTP {resp.status_code}（url={url[:80]}）"
                )
            else:
                payload = resp.json() or {}
                for item in (payload or {}).get("data") or []:
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get("command") or "").strip()
                    if key.startswith("/"):
                        cmds[key] = item
                logger.info(f"{self.plugin_name} 拉到宿主命令 {len(cmds)} 条")
        except Exception as error:  # noqa: BLE001 - 拿不到命令表不能影响正常收发
            logger.warning(f"{self.plugin_name} 拉宿主命令表失败：{error!r}")

        self._mp_cmd_cache = cmds
        self._mp_cmd_at = now
        return cmds

    def _mp_command_of(self, text: str) -> Optional[str]:
        """这条消息是不是宿主的斜杠命令；是就返回命中的 ``/xxx``，否则 None。"""
        raw = (text or "").strip()
        if not raw.startswith("/"):
            return None
        head = raw.split()[0]
        if head in self._mp_commands():
            return head
        return None

    def _run_mp_command(self, talker: str, nickname: str, text: str) -> Optional[str]:
        """
        把一条命令交给宿主的执行链（``MessageChain`` → ``EventType.CommandExcute``）。

        注意：命令是**触发式**的，这里只能确认"已提交"；真正的执行结果会以
        ``NoticeMessage`` 的形式回来，由 ``on_notice`` 转进微信待发队列。
        """
        try:
            from app.chain.message import MessageChain
            from app.schemas.types import MessageChannel
        except Exception as error:  # noqa: BLE001 - 宿主版本差异，退化成不接管
            logger.warning(f"{self.plugin_name} 宿主没有 MessageChain，命令不走宿主：{error!r}")
            return None

        try:
            MessageChain().handle_message(
                channel=MessageChannel.Wechat,
                userid=talker,
                username=nickname or talker,
                text=text,
            )
        except Exception as error:  # noqa: BLE001 - 命令链异常不能让微信端空等
            logger.error(f"{self.plugin_name} 宿主命令执行失败：text={text!r} error={error!r}")
            return None

        desc = (self._mp_commands().get(text.split()[0]) or {}).get("description") or ""
        logger.info(f"{self.plugin_name} [{talker}] 已提交宿主命令 {text!r}（{desc}）")
        return f"已交给 MoviePilot 执行：{text}" + (f"（{desc}）" if desc else "")

    def mp_command_menu(self) -> str:
        """把宿主命令按类目渲染成微信能看的文本（微信没有菜单 UI）。"""
        cmds = self._mp_commands()
        if not cmds:
            return "MoviePilot 命令表拿不到（宿主 API 未就绪）。"
        grouped: Dict[str, List[str]] = {}
        for key, item in cmds.items():
            category = str(item.get("category") or "其他").strip() or "其他"
            desc = str(item.get("description") or "").strip()
            grouped.setdefault(category, []).append(f"{key} {desc}".strip())
        lines = [f"MoviePilot 命令（共 {len(cmds)} 条）"]
        for category in sorted(grouped):
            lines.append("")
            lines.append(f"【{category}】")
            lines.extend(f"  {row}" for row in sorted(grouped[category]))
        lines.append("")
        lines.append("直接发命令即可，执行结果会回到这里。")
        return "\n".join(lines)

    @_register_trigger("NoticeMessage")
    def on_notice(self, event: Any = None) -> None:
        """
        宿主通知 → 微信待发队列。

        这是「命令结果回流」的唯一通道：``MessageChain`` 内部所有 ``post_message``
        都会发 ``EventType.NoticeMessage``，我们在这里接住。

        只转两类：
          * ``userid`` 本身就是微信会话（命令回复天然带 talker）
          * ``userid`` 为空时，发到配置的兜底会话（``bridge_notify_talker``，默认 filehelper）
        """
        try:
            if not self._enabled:
                return
            data = getattr(event, "event_data", None)
            if not isinstance(data, dict):
                return

            userid = data.get("userid")
            title = str(data.get("title") or "").strip()
            text = str(data.get("text") or "").strip()
            image = str(data.get("image") or "").strip()
            if not title and not text:
                return

            if self._looks_like_wechat(userid):
                talker = str(userid).strip()
            elif not userid and self._bridge_notify_enabled and self._bridge_notify_talker:
                talker = self._bridge_notify_talker
            else:
                return

            content = "\n".join(part for part in (title, text) if part)
            if image:
                content = f"{content}\n{image}" if content else image
            if not content:
                return

            result = self._bridge_enqueue(talker, content)
            logger.info(
                f"{self.plugin_name} 通知转微信：{talker} <- {content[:50]!r} "
                f"(id={result.get('id')}, pending={result.get('pending')})"
            )
        except Exception as error:  # noqa: BLE001 - 事件回调绝不能把宿主带崩
            logger.warning(f"{self.plugin_name} 通知转微信失败：{error!r}")

    def _bridge_enqueue(self, talker: str, content: str) -> Dict[str, Any]:
        """塞一条待发消息进队列（超过 50 条丢最老的），并让版本号 +1。"""
        state = self._bridge_state()
        cmds = [cmd for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
        stamp = int(time.time())
        cid = f"c-{stamp}"
        existing = {cmd.get("id") for cmd in cmds}
        counter = 1
        while cid in existing:
            counter += 1
            cid = f"c-{stamp}{counter}"
        command = {"id": cid, "talker": talker, "content": content, "ts": stamp * 1000}
        cmds.append(command)
        state["cmds"] = cmds[-_MAX_BRIDGE_CMDS:]
        version = self._bump_bridge(f"新增待发消息 {cid}")
        return {"id": cid, "version": version, "pending": len(state["cmds"])}

    def _bridge_report(
        self,
        sent: List[Any],
        failed: List[Any],
        stats: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """WxBridge 回报发送结果：把已处理的 id 从队列里删掉，并记统计。"""
        state = self._bridge_state()
        done: set = set()
        for item in list(sent or []) + list(failed or []):
            if isinstance(item, dict) and item.get("id"):
                done.add(str(item["id"]))
            elif isinstance(item, str):
                done.add(item)
        before = [cmd for cmd in state.get("cmds") or [] if isinstance(cmd, dict)]
        state["cmds"] = [cmd for cmd in before if str(cmd.get("id")) not in done]
        removed = len(before) - len(state["cmds"])

        counters = self._bridge_stats()
        counters["sent"] = int(counters.get("sent") or 0) + len([i for i in (sent or []) if i])
        counters["failed"] = int(counters.get("failed") or 0) + len([i for i in (failed or []) if i])
        if isinstance(stats, dict):
            for key in ("handled", "lastMsgTs", "groupAtOnly"):
                if key in stats:
                    counters[key] = stats[key]
            if "groupAtOnly" in stats:
                state["groupAtOnly"] = self._as_bool(stats["groupAtOnly"], state.get("groupAtOnly"))
        state["lastReportAt"] = int(time.time())
        self._save_bridge()
        return {
            "removed": removed,
            "pending": len(state["cmds"]),
            "version": int(state.get("version") or 0),
        }

    def _bridge_status(self) -> Dict[str, Any]:
        """``GET /wxbridge/status``：配置 + 待发数 + 最近回报 + 统计。"""
        state = self._bridge_state()
        stats = self._bridge_stats()
        payload = self._bridge_payload()
        payload.pop("commands", None)
        payload.update(
            {
                "pendingCmds": len(state.get("cmds") or []),
                "lastReportAt": int(state.get("lastReportAt") or 0),
                "stats": dict(stats),
                "botUrl": self._bridge_bot_url,
                "plugin": self.plugin_name,
                "pluginVersion": self.plugin_version,
                "mediaAccounts": list(self._media_accounts),
            }
        )
        return payload

    def _note_incoming(self, data: Dict[str, Any], talker: str) -> None:
        """进来一条消息：插件计数 + 微信桥统计（节流落盘）。"""
        self._message_count += 1
        try:
            ts = int(data.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        stats = self._bridge_stats()
        stats["handled"] = int(stats.get("handled") or 0) + 1
        stats["lastMsgTs"] = ts or int(time.time() * 1000)
        stats["lastTalker"] = talker
        if self._message_count % 10 == 0:
            try:
                self.save_data("message_count", self._message_count)
            except Exception as error:  # noqa: BLE001
                logger.warning(f"{self.plugin_name} 保存消息计数失败：{error!r}")
        if stats["handled"] % 5 == 0:
            self._save_bridge()

    # ------------------------------------------------------------------ 宿主只读查询

    def _subscribe_count(self) -> Tuple[Optional[int], str]:
        """订阅总数：先问宿主 DB 只读接口，再兜底问宿主自己的 HTTP API。"""
        count = self._count_via_oper()
        if count is not None:
            return count, "SubscribeOper"
        count = self._count_via_api()
        if count is not None:
            return count, "HTTP API"
        return None, ""

    def _count_via_oper(self) -> Optional[int]:
        """``app.db.oper.subscribe.SubscribeOper`` 的只读计数（不碰 ORM Model）。"""
        try:
            from app.db.oper.subscribe import SubscribeOper
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} 导入 SubscribeOper 失败：{error!r}")
            return None

        try:
            oper = SubscribeOper()
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} 实例化 SubscribeOper 失败：{error!r}")
            return None

        # 计数方法优先，其次退化成「取列表数长度」
        for name in ("count", "async_count", "get_count"):
            value = self._call_oper(oper, name)
            if isinstance(value, int):
                return value
        for name in ("list", "async_list", "all", "get_all"):
            value = self._call_oper(oper, name)
            if isinstance(value, (list, tuple)):
                return len(value)
        return None

    @staticmethod
    def _call_oper(oper: Any, name: str) -> Any:
        """调 oper 上的一个方法；协程就丢到没有事件循环的线程里跑一次。"""
        fn = getattr(oper, name, None)
        if not callable(fn):
            return None
        try:
            value = fn()
        except TypeError:
            # 需要参数的 list(page=...) 之类，跳过
            return None
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{name} 调用失败：{error!r}")
            return None
        if inspect.isawaitable(value):
            return WxMovieBot._run_awaitable(value)
        return value

    @staticmethod
    def _run_awaitable(awaitable: Any) -> Any:
        """在同步上下文里跑一次协程；已有事件循环就放弃（不阻塞主循环）。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            try:
                return asyncio.run(awaitable)
            except Exception as error:  # noqa: BLE001 - 宿主连接池可能绑在别的 loop
                logger.debug(f"同步等待协程失败：{error!r}")
                return None
        close = getattr(awaitable, "close", None)
        if callable(close):
            close()
        return None

    @staticmethod
    def _host_credential() -> Tuple[str, int]:
        """拿宿主自己的 API_TOKEN 和监听端口；配置对象读不到就退到环境变量。"""
        token, port = "", 3001
        try:
            from app.core.config import settings

            token = str(getattr(settings, "API_TOKEN", "") or "")
            port = int(getattr(settings, "PORT", 0) or 0) or 3001
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{WxMovieBot.plugin_name} 读 settings 失败：{error!r}")
        if not token:
            import os

            token = os.environ.get("API_TOKEN", "") or os.environ.get("MP_API_TOKEN", "")
        if not token:
            # 最后一条：宿主自己的配置文件（容器里 /config/app.env 也可能挂着令牌）
            try:
                import os

                for candidate in ("/config/app.env", "/app/app.env"):
                    if not os.path.exists(candidate):
                        continue
                    with open(candidate, "r", encoding="utf-8", errors="ignore") as handle:
                        for line in handle:
                            if line.strip().startswith("API_TOKEN="):
                                token = line.split("=", 1)[1].strip().strip('"').strip("'")
                                break
                    if token:
                        break
            except Exception as error:  # noqa: BLE001
                logger.debug(f"{WxMovieBot.plugin_name} 读 app.env 失败：{error!r}")
        return token, port

    def _host_api(self, method: str, path: str, timeout: int = 8) -> Any:
        """调宿主自己的 HTTP API（只读查询/兜底删除）。拿不到就返回 None。"""
        try:
            token, port = self._host_credential()
            if not token:
                logger.debug(f"{self.plugin_name} 拿不到宿主 API_TOKEN，跳过 HTTP 兜底")
                return None
            url = f"http://127.0.0.1:{port}/api/v1{path}"

            import requests

            response = requests.request(
                method,
                url,
                headers={"X-API-KEY": token},
                timeout=timeout,
            )
            if response.status_code >= 400:
                logger.debug(
                    f"{self.plugin_name} 宿主 API {method} {path} -> {response.status_code}"
                )
                return None
            return response.json()
        except Exception as error:  # noqa: BLE001
            logger.debug(f"{self.plugin_name} 宿主 API {method} {path} 失败：{error!r}")
            return None

    def _subscribe_list_via_api(self) -> Optional[List[Dict[str, Any]]]:
        payload = self._host_api("GET", "/subscribe/")
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return None

    def _count_via_api(self) -> Optional[int]:
        items = self._subscribe_list_via_api()
        return None if items is None else len(items)

    def _sid_exists(self, sid: int) -> Optional[bool]:
        """订阅还在不在：True/False；宿主接口不可用时 None。"""
        items = self._subscribe_list_via_api()
        if items is None:
            return None
        return any(int(item.get("id") or 0) == sid for item in items)

    def _delete_via_api(self, sid: int) -> bool:
        payload = self._host_api("DELETE", f"/subscribe/{sid}")
        return isinstance(payload, dict) and bool(payload.get("success"))

    # ------------------------------------------------------------------ 状态

    def _status(self) -> str:
        """状态：插件自身 + 订阅总数（只读接口），拿不到的项如实标注。"""
        lines = [
            f"插件：{self.plugin_name} v{self.plugin_version}",
            f"状态：{'启用' if self._enabled else '停用'}",
            f"已处理消息：{self._message_count} 条",
            f"每页 {self._search_limit} 条，缓存上限 {self._fetch_limit} 条",
            f"微信订阅：{'允许' if self._allow_subscribe else '关闭'}",
            f"AI 优先：{self._ai_status_text()}",
        ]

        state = self._bridge_state()
        lines.append(
            f"微信桥：v{state.get('version', 0)}，"
            f"{'启用' if state.get('enabled') else '停用'}，"
            f"待发 {len(state.get('cmds') or [])} 条，"
            f"群聊只看@{'是' if state.get('groupAtOnly') else '否'}"
        )

        count, source = self._subscribe_count()
        if count is None:
            lines.append("订阅总数：宿主接口不可用（不影响搜索/订阅）")
        else:
            lines.append(f"订阅总数：{count} 个（{source}）")

        lines.append(f"通知推送：{self._notify_summary()}")

        # 「最近下载」需要 DownloadHistory/DownloadChain 的只读接口，宿主各版本差异大，
        # 且插件拿不到稳定的「最近」语义，这里不做，免得版本一升级整个状态页报错。
        return "\n".join(lines)

    # ------------------------------------------------------------------ 小工具

    @staticmethod
    def _as_bool(value: Any, default: bool = False) -> bool:
        """各种来源的布尔值（Vuetify 给 bool，配置文件里可能是 "true"/"1"/"开"）。"""
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "y", "on", "开", "启用"):
            return True
        if text in ("0", "false", "no", "n", "off", "关", "关闭"):
            return False
        return default

    @staticmethod
    def _split_accounts(raw: Any) -> Tuple[str, ...]:
        """「媒体账号」配置：逗号/分号/空白分隔，去重排序。"""
        if isinstance(raw, (list, tuple, set)):
            parts = [str(item) for item in raw]
        else:
            parts = re.split(r"[,，;；\s]+", str(raw or ""))
        return tuple(sorted({part.strip() for part in parts if part and part.strip()}))

    @staticmethod
    def _strip_natural_prefix(keyword: str) -> str:
        """
        「搜一下星际穿越」→「星际穿越」。

        AI 超时回退时会走到这条确定性搜索，顺手把口语前缀去掉，
        免得拿「一下星际穿越」去搜。
        """
        text = (keyword or "").strip()
        stripped = re.sub(r"^(?:一下|一把|一手|个|部|点|下)\s*", "", text)
        return stripped or text

    @staticmethod
    def _cache_key(talker: str) -> str:
        """会话 id 可能带特殊字符，做个稳定短键。"""
        return re.sub(r"[^0-9A-Za-z_@.-]", "_", talker)[:80] or "default"

    @staticmethod
    def _normalize_cache(raw: Any, page_size: int = 6) -> Optional[Dict[str, Any]]:
        """把缓存统一成 {keyword, items, page, page_size}；兼容 v1.0.0 的纯列表。"""
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            cache = dict(raw)
            cache["items"] = [item for item in raw["items"] if isinstance(item, dict)]
            cache.setdefault("keyword", "")
            cache.setdefault("page", 1)
            cache.setdefault("page_size", page_size)
            return cache
        if isinstance(raw, list):
            items = [item for item in raw if isinstance(item, dict)]
            if not items:
                return None
            return {"keyword": "", "items": items, "page": 1, "page_size": page_size}
        return None

    @staticmethod
    def _str_of(value: Any) -> str:
        """枚举/None 统一转字符串（枚举取 .value，避免拼出 'MediaSource.TMDB'）。"""
        if value is None:
            return ""
        inner = getattr(value, "value", None)
        if isinstance(inner, str):
            return inner
        return str(value)

    @staticmethod
    def _type_text(media_type: Any) -> str:
        """把 MediaType 变成「电影 / 剧集」。"""
        text = WxMovieBot._str_of(media_type)
        if "电影" in text or text.upper() == "MOVIE":
            return "电影"
        if "电视剧" in text or text.upper() in ("TV", "TV_SERIES"):
            return "剧集"
        if "音乐" in text:
            return "音乐"
        return text or "未知"

    @staticmethod
    def _friendly_error(error: BaseException) -> str:
        """把宿主抛出来的原始异常翻成微信里能看懂的一句话。"""
        name = type(error).__name__
        text = str(error).strip()
        lowered = text.lower()

        if isinstance(error, TimeoutError) or "timeout" in lowered or "timed out" in lowered:
            return "宿主响应超时，稍后再试一次"
        if isinstance(error, ImportError) or "no module named" in lowered:
            return f"宿主版本不匹配，缺少模块（{text[:80] or name}）"
        if isinstance(error, ConnectionError) or "connection" in name.lower():
            return "宿主网络接口不可达，检查 MoviePilot 是否正常"
        if isinstance(error, (KeyError, AttributeError, TypeError)):
            detail = text or name
            return f"宿主返回的数据结构和预期不符（{detail[:80]}）"
        if isinstance(error, ValueError):
            return f"参数不对（{text[:80] or name}）"
        if not text:
            return f"未知错误（{name}）"
        return f"{name}: {text[:160]}"

    @classmethod
    def _friendly_text(cls, message: Any) -> str:
        """宿主返回的 message 可能是异常对象、字符串或 None。"""
        if message is None:
            return ""
        if isinstance(message, BaseException):
            return cls._friendly_error(message)
        return str(message)[:160]
