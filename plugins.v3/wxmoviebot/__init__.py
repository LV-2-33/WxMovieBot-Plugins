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
from app.log import logger
from app.plugins import _PluginBase

try:  # 宿主版本差异一律降级，不能让一行 import 把插件加载搞挂
    from app.core.event import eventmanager  # noqa: F401
except ImportError:  # pragma: no cover
    eventmanager = None  # type: ignore[assignment]

from .wxbridge_module import WxBridgeModule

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


class WxMovieBot(_PluginBase):
    """微信 ↔ MoviePilot 的桥。"""

    # ---- 元数据 ----
    plugin_name = "微信影视助手"
    plugin_desc = "把微信桥接成 MoviePilot 的正式消息渠道：原生媒体/种子列表、命令、通知、AI 优先对话。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "2.0.0"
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
    _ai_timeout: int = 35
    _ai_history: int = 12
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

    # ------------------------------------------------------------------ 生命周期

    def init_plugin(self, config: dict | None = None) -> None:
        self._plugin_config = dict(config or {})
        cfg = self._plugin_config

        self._enabled = self._as_bool(cfg.get("enabled"), False)
        # AI
        self._ai_first = self._as_bool(cfg.get("ai_first"), True)
        try:
            self._ai_timeout = max(5, min(120, int(cfg.get("ai_timeout") or 35)))
        except (TypeError, ValueError):
            self._ai_timeout = 35
        try:
            self._ai_history = max(0, min(50, int(cfg.get("ai_history") or 12)))
        except (TypeError, ValueError):
            self._ai_history = 12
        self._ai_model = str(cfg.get("ai_model") or _AI_MODEL_DEFAULT).strip()
        self._ai_base_url = str(cfg.get("ai_base_url") or "").strip()
        self._ai_token = str(cfg.get("ai_token") or "").strip()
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

    def register_module(self) -> None:
        """
        把 `WxBridgeModule` 塞进 `ModuleManager`。

        MoviePilot 没有「插件注册模块」的公开 API（`_modules` / `_running_modules` 是下划线属性），
        这是这条路唯一的技术债。全程 try/except，注入失败只影响渠道能力，不影响插件本身。
        """
        if self._module is not None:
            return
        try:
            from app.core.module import ModuleManager

            manager = ModuleManager()
            module = WxBridgeModule(self)
            module_id = module.__class__.__name__

            manager._modules[module_id] = module.__class__   # noqa: SLF001 - 无公开 API
            manager._running_modules[module_id] = module     # noqa: SLF001
            self._module = module
            self._module_id = module_id
            logger.info(f"{self.plugin_name} 渠道模块已注入：{module_id}（渠道位 {module.get_name()}）")
        except Exception as error:  # noqa: BLE001 - 注入失败不能影响插件加载
            logger.error(f"{self.plugin_name} 渠道模块注入失败：{error!r}")
            self._module = None

    def unregister_module(self) -> None:
        """从 `ModuleManager` 摘除，并 `stop()` 掉实例。"""
        module_id = self._module_id or "WxBridgeModule"
        try:
            from app.core.module import ModuleManager

            manager = ModuleManager()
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

        payload = {"model": self._ai_model, "messages": messages, "stream": True}
        started = time.monotonic()
        try:
            status, lines = self._ai_stream(
                self._ai_endpoint(), self._ai_credential(), payload, self._ai_timeout
            )
        except Exception as error:  # noqa: BLE001
            logger.warning(f"{self.plugin_name} AI 请求失败：{type(error).__name__}: {error}")
            return None

        if status and status >= 400:
            logger.warning(f"{self.plugin_name} AI 端点返回 HTTP {status}")
            return None

        raw = self._ai_collect(lines)
        elapsed = time.monotonic() - started
        text = self._plain_text(raw, _AI_TEXT_LIMIT)
        if not text or text.strip() in _AI_INVALID_REPLIES:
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
        deadline = time.monotonic() + max(1.0, float(timeout or 35))

        import requests

        pair = (min(5.0, max(1.0, float(timeout or 35))), max(1.0, float(timeout or 35)))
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
            "aiTimeout": self._ai_timeout,
            "aiHistory": self._ai_history,
            "notifyToWechat": self._notify_enabled,
            "stats": state.get("stats") or {},
            "lastIncoming": self.get_data("last_incoming") or {},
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

    # ------------------------------------------------------------------ 端点

    def get_api(self) -> List[Dict[str, Any]]:
        """WxBridge 用的 HTTP 契约（这一层保持不变，模块侧才重写了）。"""
        return [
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
                                "model": "enabled", "title": "启用插件"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "ai_first", "title": "AI 优先（自然语言先问智能助手）"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "notify_enabled", "title": "MoviePilot 通知推微信"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_timeout", "title": "AI 超时（秒）",
                                "placeholder": "35"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_history", "title": "上下文轮数",
                                "placeholder": "12"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 4}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "notify_talker", "title": "系统通知发到哪个会话",
                                "placeholder": "filehelper"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_model", "title": "AI 模型",
                                "placeholder": _AI_MODEL_DEFAULT}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "ai_base_url", "title": "AI 端点（留空=宿主自身）",
                                "placeholder": "http://127.0.0.1:3001"}}]},
                    ]},
                    {"component": "VRow", "content": [
                        {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
                            {"component": "VTextField", "props": {
                                "model": "bridge_at_names", "title": "群里识别「@我」的昵称（逗号分隔）",
                                "placeholder": "あ,文件助手"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "bridge_group_at_only", "title": "群聊只看 @"}}]},
                        {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                            {"component": "VSwitch", "props": {
                                "model": "bridge_enabled", "title": "允许收发"}}]},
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
            "ai_timeout": 35,
            "ai_history": 12,
            "ai_model": _AI_MODEL_DEFAULT,
            "ai_base_url": "",
            "ai_token": "",
            "notify_enabled": False,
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
        rows = [
            ("插件状态", "启用" if self._enabled else "停用"),
            ("渠道模块", f"{status['channel']}（{'已注入' if status['module'] else '未注入'}）"),
            ("AI 优先", f"开（超时 {status['aiTimeout']}s / 上下文 {status['aiHistory']} 轮）"
             if status["aiFirst"] else "关"),
            ("待发消息", f"{status['pendingCmds']} 条（version {status['version']}）"),
            ("宿主命令菜单", f"{status['mpCommands']} 条"),
            ("通知推微信", "开" if status["notifyToWechat"] else "关"),
        ]
        return [{
            "component": "VTable",
            "props": {"density": "compact"},
            "content": [
                {"component": "tr", "props": {"class": "text-h6"},
                 "content": [{"component": "td", "text": "项目"},
                             {"component": "td", "text": "状态"}]},
                *[
                    {"component": "tr", "content": [
                        {"component": "td", "text": name},
                        {"component": "td", "text": value}]}
                    for name, value in rows
                ],
            ],
        }]
