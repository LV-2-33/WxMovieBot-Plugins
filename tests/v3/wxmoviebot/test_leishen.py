"""雷神加速器微信绑定 / 备注 / 不显示手机号的纯逻辑测试。"""

import copy

import test_plugin as base


class FakePlugin:
    _leishen_enabled = True
    _leishen_url = "http://leishen.test"
    _leishen_integration_token = "tok"
    _leishen_command_targets = "wxid_a,wxid_b,filehelper,123@chatroom"

    def __init__(self):
        self.data = {}
        self.replies = []
        self.images = []

    def get_data(self, key):
        return copy.deepcopy(self.data.get(key))

    def save_data(self, key, value):
        self.data[key] = copy.deepcopy(value)

    def enqueue_for_wechat(self, talker, text):
        self.replies.append((talker, text))

    def enqueue_image_for_wechat(self, talker, image):
        self.images.append((talker, image))

    def is_admin_talker(self, talker, sender):
        return sender == "wxid_admin" or talker == "wxid_admin"


def _make_bot():
    mod = base._load_plugin()
    plugin = FakePlugin()
    bot = mod.LeishenBot(plugin)
    accounts = [
        {"account_id": "ls_1", "remark": "主号", "pause_status": 1,
         "expired_time": "100小时", "auto_pause": {"enabled": False, "time": "02:00"}},
        {"account_id": "ls_2", "remark": "小号", "pause_status": 0,
         "expired_time": "20小时", "auto_pause": {"enabled": True, "time": "03:00"}},
    ]
    bot.accounts = lambda: copy.deepcopy(accounts)

    def set_remark(aid, remark):
        for item in accounts:
            if item["account_id"] == aid:
                item["remark"] = remark
                return {"account": copy.deepcopy(item)}
        raise mod._LeishenError("账号不存在")

    bot.set_remark = set_remark
    bot._accounts_ref = accounts
    return bot, plugin


def _payload(content, wxid="wxid_a", talker=None, sender=""):
    return {"talker": talker or wxid, "wxid": wxid, "sender": sender, "content": content}


def _last(plugin):
    return plugin.replies[-1][1]


def test_leishen_bind_requires_remark_and_never_shows_phone():
    bot, plugin = _make_bot()
    assert bot.handle_command(_payload("/雷神"), "/雷神") is True
    menu = _last(plugin)
    assert "⚡ 雷神加速器" in menu and "账号：未绑定" in menu
    assert "1. 登录" in menu and "2. 绑定已有账号" in menu
    assert "13800138000" not in menu

    bot.handle_command(_payload("/雷神绑定"), "/雷神绑定")
    listing = _last(plugin)
    assert "1. 主号" in listing and "2. 小号" in listing
    assert "136" not in listing and "phone" not in listing

    # 绑定时直接改备注
    bot.handle_command(_payload("/雷神绑定 1 游戏主号"), "/雷神绑定 1 游戏主号")
    assert "已绑定雷神账号：游戏主号" in _last(plugin)
    binding = bot._binding("wxid_a")
    assert binding["account_id"] == "ls_1" and binding["remark"] == "游戏主号"

    # 绑定后改备注
    bot.handle_command(_payload("/雷神备注 新备注"), "/雷神备注 新备注")
    assert "备注已更新：新备注" in _last(plugin)
    assert bot._binding("wxid_a")["remark"] == "新备注"

    bot.handle_command(_payload("/雷神账号"), "/雷神账号")
    account_text = _last(plugin)
    assert "账号：新备注" in account_text
    assert "状态：暂停中" in account_text
    assert "13800138000" not in account_text and "ls_1" not in account_text

    # 一个微信只能绑定一个账号
    bot.handle_command(_payload("/雷神绑定 2"), "/雷神绑定 2")
    assert "当前微信已绑定" in _last(plugin)


def test_leishen_binding_cannot_steal_account_owned_by_other_wxid():
    bot, plugin = _make_bot()
    bot.handle_command(_payload("/雷神绑定 1 主号"), "/雷神绑定 1 主号")
    assert bot._binding("wxid_a")["account_id"] == "ls_1"
    bot.handle_command(_payload("/雷神", wxid="wxid_b"), "/雷神")
    # wxid_b 的列表里不再出现已被绑定账号
    bot.handle_command(_payload("/雷神绑定", wxid="wxid_b"), "/雷神绑定")
    listing = _last(plugin)
    assert "1. 小号" in listing and "主号" not in listing
    try:
        bot._bind("wxid_b", "wxid_b", {"account_id": "ls_1", "remark": "主号"}, "主号")
        assert False, "应当拒绝抢占已绑定账号"
    except Exception as exc:  # noqa: BLE001
        assert "已被其他微信绑定" in str(exc)


def test_leishen_login_image_captcha_sms_and_only_owner_can_continue():
    bot, plugin = _make_bot()
    captured = {}

    def login_start(phone, remark=""):
        captured["phone"] = phone
        captured["remark"] = remark
        return {"session_id": "sid-1", "sent": True}

    def login_captcha(session_id, code):
        captured["captcha"] = (session_id, code)
        return {"sent": True}

    def login_sms(session_id, smscode):
        captured["sms"] = (session_id, smscode)
        return {"account": {"account_id": "ls_new", "remark": "新号备注", "pause_status": 1,
                            "expired_time": "10小时"}}

    bot.login_start = login_start
    bot.login_captcha = login_captcha
    bot.login_sms = login_sms

    # /雷神登录 只对发起人建立会话
    bot.handle_command(_payload("/雷神登录", wxid="wxid_a", talker="123@chatroom",
                                sender="wxid_a"), "/雷神登录")
    assert "手机号" in _last(plugin)
    bot.handle_command(_payload("13800138000 新号备注", wxid="wxid_a",
                                talker="123@chatroom", sender="wxid_a"),
                       "13800138000 新号备注")
    assert "后台已完成极验并发送短信" in _last(plugin) and "短信验证码" in _last(plugin)
    assert not plugin.images
    assert "13800138000" not in _last(plugin)

    # 另一个群成员输入短信验证码，不应被这个登录会话消费，也不应收到回复
    before = len(plugin.replies)
    handled = bot.handle_command(_payload("5678", wxid="wxid_b", talker="123@chatroom",
                                          sender="wxid_b"), "5678")
    assert handled is False
    assert len(plugin.replies) == before
    assert "sms" not in captured

    # 发起人输入短信验证码
    bot.handle_command(_payload("5678", wxid="wxid_a", talker="123@chatroom",
                                sender="wxid_a"), "5678")
    assert "已登录并绑定雷神账号：新号备注" in _last(plugin)
    assert captured == {"phone": "13800138000", "remark": "新号备注",
                        "sms": ("sid-1", "5678")}
    assert bot._binding("wxid_a")["remark"] == "新号备注"
    assert "13800138000" not in _last(plugin)


def test_leishen_group_menu_isolated_by_sender():
    bot, plugin = _make_bot()
    bot.handle_command(_payload("/雷神", wxid="wxid_a", talker="123@chatroom", sender="wxid_a"),
                       "/雷神")
    bot.handle_command(_payload("/雷神账号", wxid="wxid_b", talker="123@chatroom", sender="wxid_b"),
                       "/雷神账号")
    assert "账号：未绑定" in _last(plugin)


def test_leishen_menu_numbers_work_without_repeating_prefix():
    bot, plugin = _make_bot()
    bot.handle_command(_payload("/雷神"), "/雷神")
    assert "1. 登录" in _last(plugin) and "2. 绑定已有账号" in _last(plugin)
    # 普通数字 2 进入绑定列表，再回复 1 新备注
    assert bot.handle_command(_payload("2"), "2") is True
    listing = _last(plugin)
    assert "请选择要绑定的雷神账号" in listing
    assert bot.handle_command(_payload("1 菜单主号"), "1 菜单主号") is True
    assert "已绑定雷神账号：菜单主号" in _last(plugin)
    # 打开 /雷神 自动刷新并显示账号信息；数字 3 进入改备注
    bot.handle_command(_payload("/雷神"), "/雷神")
    menu_after = _last(plugin)
    assert "账号：菜单主号" in menu_after and "状态：" in menu_after
    bot.handle_command(_payload("3"), "3")
    assert "请回复新备注" in _last(plugin)
    bot.handle_command(_payload("后续改备注"), "后续改备注")
    assert "备注已更新：后续改备注" in _last(plugin)
    assert bot._binding("wxid_a")["remark"] == "后续改备注"
    # 0 能从备注输入返回菜单
    bot._store_menu({"view": "remark"}, "wxid_a", "wxid_a")
    bot.handle_command(_payload("0"), "0")
    assert "1. 暂停计时" in _last(plugin)


def test_leishen_auto_pause_toggle_and_time():
    bot, plugin = _make_bot()
    bot.handle_command(_payload("/雷神绑定 1 主号"), "/雷神绑定 1 主号")

    def set_auto(account_id, enabled=None, time_text=""):
        for item in bot._accounts_ref:
            if item["account_id"] == account_id:
                auto = item.setdefault("auto_pause", {"enabled": False, "time": "02:00"})
                if enabled is not None:
                    auto["enabled"] = bool(enabled)
                if time_text:
                    auto["time"] = time_text
                return {"account": copy.deepcopy(item)}
        raise AssertionError("account missing")

    bot.set_auto = set_auto
    bot.handle_command(_payload("/雷神"), "/雷神")
    assert "5. 自动暂停开关" in _last(plugin)
    bot.handle_command(_payload("5"), "5")
    assert "自动暂停：已开启" in _last(plugin)
    assert bot._accounts_ref[0]["auto_pause"]["enabled"] is True
    bot.handle_command(_payload("/雷神自动 关 03:15"), "/雷神自动 关 03:15")
    assert "自动暂停：已关闭" in _last(plugin) and "03:15" in _last(plugin)
    assert bot._accounts_ref[0]["auto_pause"]["time"] == "03:15"
    # 菜单 6：只改时间，保留关闭状态
    bot.handle_command(_payload("/雷神"), "/雷神")
    assert "6. 修改自动暂停时间" in _last(plugin)
    bot.handle_command(_payload("6"), "6")
    assert "自动暂停时间" in _last(plugin)
    bot.handle_command(_payload("04:20"), "04:20")
    assert "04:20" in _last(plugin)
    assert bot._accounts_ref[0]["auto_pause"]["time"] == "04:20"
    assert bot._accounts_ref[0]["auto_pause"]["enabled"] is False
