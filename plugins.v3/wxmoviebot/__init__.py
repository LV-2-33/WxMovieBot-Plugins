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
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Body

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

HELP_TEXT = (
    "微信影视助手\n"
    "· 搜索 片名 —— 搜电影/剧集\n"
    "· 继续 —— 看下一页结果\n"
    "· 订阅 1 —— 订阅第 1 条（序号跨页连续）\n"
    "· 订阅 片名 2014 —— 直接按片名+年份订阅\n"
    "· 取消订阅 1 —— 取消刚订阅的那条\n"
    "· 推送 内容 —— 试一下通知推送通不通\n"
    "· 状态 —— 看插件状态\n"
    "· 帮助 —— 看这份说明"
)


class WxMovieBot(_PluginBase):
    """接收微信消息并在 MoviePilot 中执行搜索/订阅的桥接插件。"""

    # ---- 插件元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "接收微信桥（WxBridge）推送的微信消息，自动搜索/订阅影视，并把结果回给微信"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.3.0"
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
        # 消息计数放插件数据里，重启后仍然可读
        try:
            self._message_count = int(self.get_data("message_count") or 0)
        except (TypeError, ValueError):
            self._message_count = 0
        logger.info(
            f"{self.plugin_name} 初始化：enabled={self._enabled} "
            f"limit={self._search_limit} fetch={self._fetch_limit} "
            f"allow_subscribe={self._allow_subscribe} "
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
        ]

    def api_ping(self) -> schemas.Response:
        """自检端点，确认插件启用、依赖可用。"""
        return schemas.Response(
            success=True,
            data={
                "plugin": self.plugin_name,
                "version": self.plugin_version,
                "enabled": self._enabled,
                "handled": self._message_count,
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

        if not self._enabled:
            # 插件停用时静默，避免 WxBridge 每次都要等超时
            return {"reply": ""}
        if not talker or not content:
            return {"reply": HELP_TEXT}

        # 自己发出的消息不回（WxBridge 一般已经过滤，这里再兜一层，防自激）
        try:
            if int(data.get("isSelf") or 0) == 1:
                return {"reply": ""}
        except (TypeError, ValueError):
            pass

        self._message_count += 1
        if self._message_count % 10 == 0:
            self.save_data("message_count", self._message_count)

        try:
            reply = self._dispatch(talker, content)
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

    # ------------------------------------------------------------------ 指令分发

    def _dispatch(self, talker: str, content: str) -> str:
        """把一条微信文本路由到具体动作。"""
        lowered = content.lower()

        if lowered in ("帮助", "help", "?", "？", "菜单"):
            return HELP_TEXT

        if lowered in ("状态", "status", "stat", "情况"):
            return self._status()

        if _RE_NEXT_PAGE.match(content):
            return self._turn_page(talker, 1)

        if _RE_PREV_PAGE.match(content):
            return self._turn_page(talker, -1)

        match = _RE_GOTO_PAGE.match(content)
        if match:
            return self._goto_page(talker, int(match.group(1)))

        match = _RE_CANCEL.match(content)
        if match:
            return self._cancel(talker, match.group(1).strip())

        match = _RE_PUSH.match(content)
        if match:
            return self._push_command(talker, match.group(1).strip())

        match = _RE_SUB_INDEX.match(content)
        if match:
            return self._subscribe_by_index(talker, int(match.group(1)))

        match = _RE_SUB_TEXT.match(content)
        if match:
            return self._subscribe_by_text(talker, match.group(1).strip())

        match = _RE_SEARCH.match(content)
        if match:
            return self._search(talker, match.group(1).strip())

        # 没有指令前缀：当成直接搜索，微信里少打几个字
        return self._search(talker, content)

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
        ]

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
