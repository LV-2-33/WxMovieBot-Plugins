"""WxMovieBot 内斗鱼简洁交互 / 统一菜单 / 账号过期提醒的纯逻辑测试。"""

import copy
import json
import time

import test_plugin as base

_MSG_SEQ = 0


def _task_defaults():
    return {
        "collectGift": {
            "enabled": True,
            "cron": "0 10 3,5 * * *",
        },
        "keepalive": {
            "enabled": True,
            "cron": "0 0 8 * * 3",
            "allocationMode": "fixed",
            "roomAllocations": {},
        },
        "doubleCard": {
            "enabled": True,
            "cron": "0 20 17,20,22,23 * * *",
            "giftScope": "glowStick",
            "participatingRoomIds": [],
            "allocationMode": "weighted_multiplier",
            "roomAllocations": {},
        },
        "expiringGift": {
            "enabled": True,
            "cron": "0 45 23 * * *",
            "thresholdHours": 24,
            "allocationMode": "weighted",
            "roomAllocations": {"428250": {"weight": 100}},
        },
        "yubaCheckIn": {
            "enabled": False,
            "cron": "0 23 0 * * *",
            "mode": "followed",
        },
        "signIn": {
            "enabled": False,
            "cron": "0 5 0,19 * * *",
        },
    }


class FakeDouyu:
    def __init__(self):
        self.accounts = [{
            "account_id": "acc_1",
            "douyu_uid": "12345678",
            "display_name": "新萌",
            "enabled": True,
            "login_status": "active",
            "last_login_at": 1790000000,
            "task_summary": {
                "collectGift": True, "keepalive": True, "doubleCard": True,
                "expiringGift": True, "yubaCheckIn": False, "signIn": False,
            },
        }]
        self.configs = {
            "acc_1": {
                "account_id": "acc_1",
                "douyu_uid": "12345678",
                "display_name": "新萌",
                "tasks": _task_defaults(),
            },
        }
        self.fans = {
            "acc_1": [
                {"roomId": 100, "name": "主播A"},
                {"roomId": 200, "name": "主播B"},
            ],
        }
        self.logs = {
            "acc_1": [
                {"timestamp": "2026-12-19T01:30:00", "category": "系统", "message": "运行正常"},
            ],
        }
        self.requests = []
        self.qr_starts = []
        self.qr_polls = []
        self.upstream_error = None

    def request(self, method, path, body=None, timeout=20):
        self.requests.append((method, path, copy.deepcopy(body)))
        if self.upstream_error:
            raise self.upstream_error
        if method == "GET" and path == "/api/integration/accounts":
            return {"accounts": copy.deepcopy(self.accounts)}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/config"):
            aid = path.split("/")[4]
            if aid not in self.configs:
                return {"_http_status": 404, "error": "账号不存在"}
            return {"ok": True, "data": copy.deepcopy(self.configs[aid])}
        if method == "POST" and path.startswith("/api/integration/accounts/") and path.endswith("/config"):
            aid = path.split("/")[4]
            if aid not in self.configs:
                return {"_http_status": 404, "error": "账号不存在"}
            tasks = (body or {}).get("tasks") or {}
            for name, value in tasks.items():
                self.configs[aid]["tasks"][name] = copy.deepcopy(value)
            return {"ok": True, "data": copy.deepcopy(self.configs[aid])}
        if method == "POST" and "/tasks/" in path and path.endswith("/run"):
            return {"ok": True, "data": {"started": True}}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/fans"):
            aid = path.split("/")[4]
            return {"ok": True, "data": {"account_id": aid, "fans": copy.deepcopy(self.fans.get(aid, []))}}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/logs"):
            aid = path.split("/")[4]
            return {"ok": True, "data": {"account_id": aid, "logs": copy.deepcopy(self.logs.get(aid, []))}}
        if method == "DELETE" and path.startswith("/api/integration/accounts/") and path.endswith("/logs"):
            aid = path.split("/")[4]
            self.logs[aid] = []
            return {"ok": True, "data": {"account_id": aid, "cleared": True}}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/glowsticks"):
            return {"ok": True, "data": {"account_id": "acc_1", "count": 151, "glow_stick_count": 151}}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/balance"):
            return {"ok": True, "data": {"account_id": "acc_1", "balance": 10451, "fish_ball_balance": 10451}}
        if method == "GET" and path.startswith("/api/integration/accounts/") and path.endswith("/overview"):
            aid = path.split("/")[4]
            return {"ok": True, "data": copy.deepcopy(self.configs.get(aid, {}))}
        if method == "DELETE" and path.startswith("/api/integration/accounts/") and len(path.split("/")) == 5:
            aid = path.split("/")[4]
            self.accounts = [a for a in self.accounts if a.get("account_id") != aid]
            self.configs.pop(aid, None)
            self.fans.pop(aid, None)
            self.logs.pop(aid, None)
            return {"ok": True, "data": {"account_id": aid}}
        if method == "POST" and path == "/api/integration/qr/start":
            self.qr_starts.append(copy.deepcopy(body or {}))
            return {
                "session_id": "sess-1",
                "status": "waiting",
                "qr_image_data_url": "data:image/png;base64,AAAA",
                "expires_at": time.time() + 300,
            }
        if method == "POST" and path.startswith("/api/integration/qr/") and path.endswith("/poll"):
            if self.qr_polls:
                return self.qr_polls.pop(0)
            return {"session_id": "sess-1", "status": "waiting"}
        return {"_http_status": 404, "error": f"未模拟 {method} {path}"}


def _setup(**cfg):
    plugin, module = base._module(
        douyu_enabled=True,
        douyu_url="http://douyu.test",
        douyu_integration_token="tok",
        douyu_command_targets="filehelper,wxid_a,wxid_b,wxid_admin,123@chatroom",
        admin_talkers="wxid_admin",
        **cfg,
    )
    bot = plugin._douyu
    bot.stop()
    fake = FakeDouyu()
    bot._request = fake.request
    return plugin, module, bot, fake


def _clear(plugin):
    plugin._bridge.setdefault("cmds", []).clear()
    try:
        plugin._dedupe.clear()
    except Exception:
        pass


def _replies(plugin):
    return [c.get("content", "") for c in plugin._bridge_payload().get("commands", [])]


def _reply(plugin):
    return "\n".join(_replies(plugin))


def _send(plugin, module, content, **over):
    global _MSG_SEQ
    _MSG_SEQ += 1
    _clear(plugin)
    opts = {"talker": "wxid_a", **over}
    payload = base._payload(
        content=content, msgId=900000 + _MSG_SEQ, **opts)
    base._parse(module, payload)
    return _reply(plugin)


def _bind(bot, plugin, wxid="wxid_a", account_id="acc_1", bind_talker="filehelper", **extra):
    bindings = bot._load_bindings()
    bindings[wxid] = {
        "wxid": wxid,
        "talker": wxid,
        "bind_talker": bind_talker,
        "account_id": account_id,
        "douyu_uid": "12345678",
        "display_name": "新萌",
        "bound_at": 1790000000,
        **extra,
    }
    bot._save_bindings(bindings)


# ---------------------------------------------------------------- 统一菜单

def test_unified_menu_aliases_and_farm_submenu():
    plugin, module = base._module()
    for alias in ("/菜单", "/帮助", "/?"):
        text = _send(plugin, module, alias)
        assert "📋 主菜单" in text
        assert "Emby 账号命令" in text and "/注册" in text and "/用户列表" in text
        assert "扩展功能" in text and "/农场" in text and "/斗鱼" in text
        assert "当前状态" not in text and "还没绑定" not in text
        assert "/农场登录" not in text
    farm = _send(plugin, module, "/农场")
    assert "/农场登录" in farm and "/农场状态" in farm
    assert "/农场信息 <账号ID>" in farm and "/农场删除 <账号ID>" in farm
    assert "/斗鱼" not in farm


def test_default_config_has_douyu_and_no_notify_keys():
    plugin, _ = base._module()
    defaults = plugin._default_config()
    assert defaults["douyu_enabled"] is False
    assert defaults["douyu_url"]
    assert defaults["douyu_integration_token"] == ""
    assert defaults["douyu_command_targets"] == ""
    assert not any("douyu_notify" in k for k in defaults)


# ---------------------------------------------------------------- 主菜单与上下文

def test_douyu_main_menu_has_all_items():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼")
    assert "🐟 斗鱼" in text
    assert "账号：新萌（正常）" in text
    for idx, label in enumerate(
            ["领取荧光棒", "粉丝牌保活", "双倍礼物", "临期礼物", "鱼吧签到", "每日签到"], 1):
        assert f"{idx}. {label}" in text
    assert "7. 我的账号" in text and "8. 运行状态" in text
    assert "/取消" in text
    for removed in ("任务", "分配", "房间", "权重倍率"):
        assert removed not in text


def test_douyu_command_only_in_configured_targets():
    plugin, module, bot, fake = _setup()
    _clear(plugin)
    msg = base._parse(module, base._payload(talker="other_wxid", content="/斗鱼"))
    # 不在 douyu_command_targets：不会回复，也不会交给宿主/AI
    assert msg is None
    assert _replies(plugin) == []
    # 未开启斗鱼命令时插件也不注册上下文
    plugin2, module2 = base._module(douyu_enabled=False, douyu_command_targets="filehelper")
    _clear(plugin2)
    assert base._parse(module2, base._payload(talker="filehelper", content="/斗鱼")) is not None


def test_menu_context_digits_and_ttl():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    # 无上下文纯数字不拦截
    assert bot.handle_command({"talker": "wxid_a"}, "1") is False
    assert bot.handle_command({"talker": "wxid_a"}, "0") is False

    _send(plugin, module, "/斗鱼 2")
    assert "粉丝牌保活" in _reply(plugin)
    # 上下文存在：回复序号进入时间菜单
    text = _send(plugin, module, "2")
    assert "请选择保活时间" in text and "6. 保持当前" in text
    # TTL 过期后纯数字不再拦截
    bot._menus[("wxid_a", "wxid_a")]["expires"] = time.time() - 1
    assert bot.handle_command({"talker": "wxid_a"}, "2") is False


def test_menu_context_isolated_by_wxid_and_talker():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    _send(plugin, module, "/斗鱼", talker="123@chatroom", sender="wxid_a", isGroup=True)
    # 同群另一个人没有自己的上下文
    _clear(plugin)
    assert bot.handle_command(
        base._payload(talker="123@chatroom", sender="wxid_b", isGroup=True), "2") is False
    assert _replies(plugin) == []
    # 本人回复序号生效
    text = _send(plugin, module, "2", talker="123@chatroom", sender="wxid_a", isGroup=True)
    assert "粉丝牌保活" in text


def test_fixed_time_presets_and_combined_command():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 2 2 5")
    assert "时间：每 6 小时" in text
    task = fake.configs["acc_1"]["tasks"]["keepalive"]
    assert task["cron"] == "0 0 */6 * * *"
    # 固定选项，不允许输入 cron
    _send(plugin, module, "/斗鱼 2 2")
    text = _send(plugin, module, "0 0 1 * * *")
    # 非纯数字输入不拦截，走普通消息；菜单上下文仍在
    assert "cron" not in text
    assert bot._menus[("wxid_a", "wxid_a")]["view"] == "time"
    # 1 默认推荐
    text = _send(plugin, module, "/斗鱼 2 2 1")
    assert "每周三 08:00" in text
    assert fake.configs["acc_1"]["tasks"]["keepalive"]["cron"] == "0 0 8 * * 3"
    # /取消 退出
    text = _send(plugin, module, "/取消")
    assert "已退出" in text
    assert ("wxid_a", "wxid_a") not in bot._menus


def test_toggle_and_immediate_run():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 2 1")
    assert "状态：关闭" in text
    body = fake.requests[-1][2]
    assert fake.requests[-1][1].endswith("/accounts/acc_1/config")
    full = body["tasks"]["keepalive"]
    # POST 单个任务完整配置，校验所需字段齐全
    assert full["enabled"] is False
    assert full["cron"] == "0 0 8 * * 3"
    assert full["allocationMode"] == "fixed"
    assert isinstance(full["roomAllocations"], dict)
    text = _send(plugin, module, "1")
    assert "状态：开启" in text
    text = _send(plugin, module, "/斗鱼 2 4")
    assert "已开始执行粉丝牌保活" in text
    assert any(m == "POST" and path.endswith("/tasks/keepalive/run")
               for m, path, _ in fake.requests)


# ---------------------------------------------------------------- 改送给谁 / 权重 / 专属选项

def test_target_all_fans_and_clear():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 2 3 1")
    assert "对象：全部粉丝牌" in text
    task = fake.configs["acc_1"]["tasks"]["keepalive"]
    assert task["allocationMode"] == "fixed"
    assert task["roomAllocations"] == {"100": {"count": 1}, "200": {"count": 1}}
    # 保留已有房间数量
    fake.configs["acc_1"]["tasks"]["keepalive"]["roomAllocations"]["100"] = {"count": 3}
    _send(plugin, module, "/斗鱼 2 3 1")
    task = fake.configs["acc_1"]["tasks"]["keepalive"]
    assert task["roomAllocations"]["100"] == {"count": 3}
    assert task["roomAllocations"]["200"] == {"count": 1}
    text = _send(plugin, module, "/斗鱼 2 3 3")
    assert "对象：未设置" in text
    assert fake.configs["acc_1"]["tasks"]["keepalive"]["roomAllocations"] == {}


def test_target_specified_hosts_and_weights_double_card():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 3 3 2")
    assert "请选择主播" in text
    assert "1. 主播A" in text and "2. 主播B" in text
    # 多选
    text = _send(plugin, module, "1,2")
    assert "已选择：" in text and "2. 主播B" in text
    # 设置权重
    text = _send(plugin, module, "2")
    assert "请输入权重" in text and "1=70,2=30" in text
    text = _send(plugin, module, "1=70,2=30")
    assert "对象：全部粉丝牌" in text  # 选中全部粉丝牌房间
    task = fake.configs["acc_1"]["tasks"]["doubleCard"]
    assert task["allocationMode"] == "weighted_multiplier"
    assert task["roomAllocations"] == {"100": {"weight": 70}, "200": {"weight": 30}}
    assert task["participatingRoomIds"] == [100, 200]
    # 只选一个主播，任意正数权重
    _send(plugin, module, "/斗鱼 2 3 2")
    _send(plugin, module, "2")  # 仅选主播B
    _send(plugin, module, "2")
    _send(plugin, module, "1=3")
    task = fake.configs["acc_1"]["tasks"]["keepalive"]
    assert task["allocationMode"] == "weighted"
    assert task["roomAllocations"] == {"200": {"weight": 3}}
    # 等权重恢复当前模式
    _send(plugin, module, "/斗鱼 2 3 2")
    _send(plugin, module, "1,2")
    _send(plugin, module, "1")
    task = fake.configs["acc_1"]["tasks"]["keepalive"]
    assert task["allocationMode"] == "weighted"
    assert task["roomAllocations"] == {"100": {"weight": 1}, "200": {"weight": 1}}


def test_double_scope_and_expiring_threshold():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    page = _send(plugin, module, "/斗鱼 3")
    assert "5. 双倍范围" in page and "范围：荧光棒" in page
    text = _send(plugin, module, "/斗鱼 3 5 2")
    assert "范围：限时礼物" in text
    assert fake.configs["acc_1"]["tasks"]["doubleCard"]["giftScope"] == "limitedTime"
    page = _send(plugin, module, "/斗鱼 4")
    assert "5. 提前时间" in page and "提前：24 小时" in page
    text = _send(plugin, module, "/斗鱼 4 5 3")
    assert "提前：48 小时" in text
    assert fake.configs["acc_1"]["tasks"]["expiringGift"]["thresholdHours"] == 48
    yuba = _send(plugin, module, "/斗鱼 5")
    assert "3. 改送给谁" not in yuba and "5. 提前时间" not in yuba
    assert "4. 马上执行" in yuba


def test_signin_task_menu_and_toggle():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 6")
    assert "每日签到" in text and "账号：新萌" in text and "状态：关闭" in text
    assert "4. 马上执行" in text
    toggled = _send(plugin, module, "/斗鱼 6 1")
    assert "每日签到" in toggled and "状态：开启" in toggled
    assert fake.configs["acc_1"]["tasks"]["signIn"]["enabled"] is True
    direct = _send(plugin, module, "/斗鱼签到")
    assert "每日签到" in direct and "状态：开启" in direct
    started = _send(plugin, module, "/斗鱼 6 4")
    assert "已开始执行每日签到" in started and "完成后会回报" in started
    assert any(method == "POST" and path.endswith("/tasks/signIn/run")
               for method, path, _ in fake.requests)


def test_task_result_message_shows_success_failure_and_logs():
    plugin, module, bot, fake = _setup()
    ok_text = bot._format_task_result("signIn", {
        "type": "signIn", "label": "签到任务", "ok": True,
        "finishedAt": "2026-12-19T05:51:33.469Z",
        "logs": ["开始执行斗鱼签到任务", "客户端今日已签到", "签到任务执行完毕"],
    })
    assert "✅ 签到任务执行成功" in ok_text
    assert "运行状态：成功" in ok_text
    assert "日志：" in ok_text and "客户端今日已签到" in ok_text
    bad_text = bot._format_task_result("collectGift", {
        "type": "collectGift", "label": "领取任务", "ok": False,
        "error": "Cookie 已过期", "logs": ["开始执行领取任务"],
    })
    assert "❌ 领取任务执行失败" in bad_text
    assert "运行状态：失败" in bad_text
    assert "错误：Cookie 已过期" in bad_text


# ---------------------------------------------------------------- 账号 / 状态 / 删除

def test_my_account_and_unbind_keeps_local_account():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 7")
    assert "我的斗鱼账号" in text and "账号 ID：acc_1" in text
    assert "UID：12345678" in text and "昵称：新萌" in text and "登录：正常" in text
    assert "剩余荧光棒：151" in text
    assert "剩余鱼丸：10,451" in text
    assert "1. 重新登录" in text and "2. 解绑" in text
    text = _send(plugin, module, "2")
    assert "已解绑" in text and "未删除" in text
    assert bot._binding("wxid_a") is None
    assert any(a.get("account_id") == "acc_1" for a in fake.accounts)
    assert not any(m == "DELETE" for m, _, _ in fake.requests)
    assert "还没有绑定" in _send(plugin, module, "/斗鱼 7")


def test_expired_account_shows_expired_line():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    fake.accounts[0]["login_status"] = "expired"
    text = _send(plugin, module, "/斗鱼 7")
    assert "登录：登录已过期，请重新登录" in text


def test_status_logs_and_admin_clear():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼 8")
    assert "运行状态" in text and "账号：新萌" in text
    assert "领取：开" in text and "鱼吧：关" in text
    assert "1. 最近日志" in text and "2. 清空今日日志（管理员）" in text
    logs = _send(plugin, module, "1")
    assert "最近日志（新萌）" in logs and "运行正常" in logs
    back = _send(plugin, module, "0")
    assert "运行状态" in back
    # 普通成员不能清空日志
    text = _send(plugin, module, "/斗鱼 8 2")
    assert "只有管理员" in text
    assert fake.logs["acc_1"]
    # 管理员可清空
    _send(plugin, module, "/斗鱼 8", talker="wxid_admin")
    text = _send(plugin, module, "/斗鱼 8 2", talker="wxid_admin")
    assert "已清空今日日志" in text
    assert fake.logs["acc_1"] == []
    # 运行状态只展示当前绑定账号，不再展开全部账号
    fake.accounts.append({"account_id": "acc_2", "douyu_uid": "2",
                          "display_name": "另一个号", "login_status": "expired",
                          "enabled": True, "task_summary": {}})
    text = _send(plugin, module, "/斗鱼 8", talker="wxid_admin")
    assert "全部账号" not in text and "acc_2" not in text
    text = _send(plugin, module, "/斗鱼 8")
    assert "全部账号" not in text and "acc_2" not in text


def test_admin_delete_account_and_permission():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    text = _send(plugin, module, "/斗鱼删除 acc_1")
    assert "只有管理员" in text
    assert bot._binding("wxid_a") is not None and fake.accounts
    text = _send(plugin, module, "/斗鱼删除 acc_1", talker="wxid_admin")
    assert "已删除斗鱼账号：acc_1" in text
    assert any(m == "DELETE" and path.endswith("/accounts/acc_1")
               for m, path, _ in fake.requests)
    assert fake.accounts == []
    assert bot._binding("wxid_a") is None


def test_removed_direct_douyu_commands_not_implemented():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin)
    for command in ("/斗鱼绑定", "/斗鱼重登", "/斗鱼任务", "/斗鱼分配",
                    "/斗鱼房间", "/斗鱼通知", "/斗鱼状态", "/斗鱼日志"):
        text = _send(plugin, module, command)
        assert "斗鱼命令已精简" in text
        assert not any(path.endswith("/config") or "/run" in path
                       for _, path, _ in fake.requests)


# ---------------------------------------------------------------- 扫码登录与绑定

def test_login_qr_start_and_auto_bind_and_clear_alert():
    plugin, module, bot, fake = _setup()
    plugin._bridge_public_base = "http://mp.test"
    started = []
    bot._poll_loop = lambda sid: started.append(sid)
    _clear(plugin)
    _send(plugin, module, "/斗鱼登录")
    assert fake.qr_starts and fake.qr_starts[-1].get("mode") == "auto"
    assert fake.qr_starts[-1].get("target_account_id") is None
    assert started == ["sess-1"]
    cmds = plugin._bridge_payload().get("commands", [])
    assert any(c.get("kind") == "image" and "chat_file_get" in str(c.get("image") or "")
               for c in cmds)
    assert any("请用微信扫一扫" in str(c.get("content") or "") for c in cmds)
    # 扫码完成 -> 自动绑定，记录 bind_talker
    bot._complete_login("sess-1", {
        "account_id": "acc_1", "douyu_uid": "12345678",
        "display_name": "新萌", "status": "complete",
    })
    rec = bot._binding("wxid_a")
    # 私聊 filehelper: sender 空 -> wxid 是 talker
    assert rec is None or rec.get("account_id") == "acc_1"
    # 用群聊执行登录验证 wxid 与 bind_talker
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1", bind_talker="123@chatroom")
    bot._bind_account({"wxid": "wxid_a", "talker": "123@chatroom"}, "acc_1",
                      "12345678", "新萌", "active")
    rec = bot._binding("wxid_a")
    assert rec["account_id"] == "acc_1" and rec["bind_talker"] == "123@chatroom"
    assert "alert_state" not in rec


def test_relogin_uses_relogin_mode_and_keeps_single_account():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1", bind_talker="123@chatroom")
    fake.accounts[0]["login_status"] = "expired"
    bot.monitor_tick()
    assert bot._binding("wxid_a").get("alert_state") == "invalid"
    started = []
    bot._poll_loop = lambda sid: started.append(sid)
    _send(plugin, module, "/斗鱼登录", talker="123@chatroom", sender="wxid_a", isGroup=True)
    assert fake.qr_starts[-1].get("mode") == "auto"
    assert fake.qr_starts[-1].get("target_account_id") is None
    bot._complete_login("sess-1", {
        "account_id": "acc_1", "douyu_uid": "12345678",
        "display_name": "新萌", "status": "active",
    })
    rec = bot._binding("wxid_a")
    assert rec["account_id"] == "acc_1"
    assert "alert_state" not in rec
    assert len(bot._load_bindings()) == 1
    assert len(fake.accounts) == 1


# ---------------------------------------------------------------- 账号过期提醒

def test_expiry_monitor_group_mention_once_and_private():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1",
          bind_talker="123@chatroom", wx_nickname="群昵称A")
    _bind(bot, plugin, wxid="wxid_b", account_id="acc_1", bind_talker="wxid_b")
    fake.accounts[0]["login_status"] = "expired"
    _clear(plugin)
    assert bot.monitor_tick(now=1790000000) == 2
    cmds = plugin._bridge_payload().get("commands", [])
    group_cmds = [c for c in cmds if c.get("talker") == "123@chatroom"]
    private_cmds = [c for c in cmds if c.get("talker") == "wxid_b"]
    assert len(group_cmds) == 1
    assert group_cmds[0]["content"].startswith("@群昵称A\u2005你的斗鱼账号「新萌」登录已过期")
    assert group_cmds[0].get("mention") == "wxid_a"
    assert len(private_cmds) == 1
    assert private_cmds[0]["content"] == "你的斗鱼账号「新萌」登录已过期，请发送 /斗鱼登录 重新扫码。"
    # 同状态只提醒一次
    _clear(plugin)
    assert bot.monitor_tick(now=1790000100) == 0
    assert _replies(plugin) == []
    # 上游读取失败不误报
    fake.upstream_error = Exception("net down")
    fake.accounts[0]["login_status"] = "expired"
    assert bot.monitor_tick() == 0
    fake.upstream_error = None
    # 恢复 active 后清除提醒状态
    fake.accounts[0]["login_status"] = "active"
    bot.monitor_tick()
    assert "alert_state" not in bot._binding("wxid_a")
    assert "alert_state" not in bot._binding("wxid_b")


def test_api_client_tolerates_direct_and_wrapped_shapes():
    plugin, module, bot, fake = _setup()

    def wrapped_request(method, path, body=None, timeout=20):
        if path.endswith("/config"):
            return {"ok": True, "data": {"tasks": _task_defaults(), "account_id": "acc_1"}}
        if path.endswith("/fans"):
            return {"ok": True, "data": {"fans": [{"roomId": 100, "name": "主播A"}]}}
        if path.endswith("/logs"):
            return {"data": {"logs": [{"timestamp": "2026-12-19T01:30:00",
                                       "category": "系统", "message": "ok"}]}}
        return {"accounts": []}

    bot._request = wrapped_request
    assert bot.config("acc_1")["tasks"]["keepalive"]["cron"]
    fans = bot.fans("acc_1", refresh=True)
    assert fans == [{"room_id": 100, "name": "主播A", "level": None,
                     "rank": None, "intimacy": "", "today": 0}]
    logs = bot.logs("acc_1")
    assert logs[0]["message"] == "ok"

    def direct_request(method, path, body=None, timeout=20):
        if path.endswith("/config"):
            return {"account": {"tasks": _task_defaults()}}
        if path.endswith("/fans"):
            return {"data": [{"room_id": "200", "nickname": "主播B"}]}
        if path.endswith("/logs"):
            return [{"ts": 1790000000, "msg": "direct"}]
        return []

    bot._request = direct_request
    assert bot.config("acc_1")["tasks"]["doubleCard"]["giftScope"] == "glowStick"
    fans = bot.fans("acc_1", refresh=True)
    assert fans[0]["room_id"] == 200 and fans[0]["name"] == "主播B"
    logs = bot.logs("acc_1")
    assert logs[0]["message"] == "direct"


def test_binding_owner_is_immutable_for_other_wxid():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1")
    bot._poll_loop = lambda sid: None
    _clear(plugin)
    _send(plugin, module, "/斗鱼登录", talker="wxid_b")
    # 通用 auto 扫码；即使别人扫到了已归属 wxid_a 的账号，也只更新原绑定，不转移。
    assert fake.qr_starts[-1].get("mode") == "auto"
    result = bot._bind_account({"wxid": "wxid_b", "talker": "wxid_b"},
                               "acc_1", "12345678", "新萌", "active")
    assert result.get("_owner_wxid") == "wxid_a"
    assert bot._binding("wxid_a")["account_id"] == "acc_1"
    assert bot._binding("wxid_b") is None


def test_admin_can_unbind_other_wxid():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1")
    text = _send(plugin, module, "/斗鱼解绑 wxid_a", talker="wxid_admin")
    assert "已解绑" in text
    assert bot._binding("wxid_a") is None


def test_cross_scan_updates_owner_account_but_keeps_owner():
    plugin, module, bot, fake = _setup()
    _bind(bot, plugin, wxid="wxid_a", account_id="acc_1",
          bind_talker="wxid_a", display_name="旧昵称", wx_nickname="原主昵称")
    bot._poll_loop = lambda sid: None
    _clear(plugin)
    _send(plugin, module, "/斗鱼登录", talker="wxid_b")
    assert fake.qr_starts[-1].get("mode") == "auto"
    bot._complete_login("sess-1", {
        "account_id": "acc_1", "douyu_uid": "12345678",
        "display_name": "新萌232", "status": "complete",
    })
    rec = bot._binding("wxid_a")
    assert rec["account_id"] == "acc_1"
    assert rec["display_name"] == "新萌232"
    assert bot._binding("wxid_b") is None
    text = _reply(plugin)
    assert "新萌232" in text and "登录成功" in text
    assert "原主昵称" in text and "wxid_a" not in text
