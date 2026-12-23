// Auto-generated config schema for WxMovieBot V3
export const categories = [
  {
    "key": "basic",
    "label": "基础",
    "icon": "mdi-tune-variant",
    "color": "#5bcffa",
    "groups": [
      {
        "key": "运行开关",
        "fields": [
          "enabled",
          "ai_first",
          "bridge_enabled"
        ]
      },
      {
        "key": "会话与并发",
        "fields": [
          "bridge_channel",
          "turn_lock_wait",
          "group_cooldown",
          "order_guard",
          "mirror_guard",
          "drop_stale_answer"
        ]
      },
      {
        "key": "调试与新对话",
        "fields": [
          "new_conversation",
          "ai_log_payload"
        ]
      }
    ]
  },
  {
    "key": "ai",
    "label": "AI 助手",
    "icon": "mdi-robot-outline",
    "color": "#8b5cf6",
    "groups": [
      {
        "key": "通道与账号",
        "fields": [
          "ai_channel",
          "admin_ai_channel",
          "ai_token",
          "ai_web_user",
          "ai_web_password",
          "ai_agent_identity",
          "ai_agent_identity_mode"
        ]
      },
      {
        "key": "超时与会话",
        "fields": [
          "ai_timeout",
          "ai_idle_timeout",
          "ai_first_byte_timeout",
          "ai_session_max_turns",
          "ai_server_session",
          "auto_session_reset",
          "ai_shared_session",
          "ai_history"
        ]
      },
      {
        "key": "失败与拒答",
        "fields": [
          "ai_refusal_retry",
          "ai_refusal_retry_mode",
          "ai_fail_silent",
          "suppress_ai_action_result",
          "admin_block_reply"
        ]
      }
    ]
  },
  {
    "key": "bridge",
    "label": "手机模块",
    "icon": "mdi-cellphone-link",
    "color": "#10b981",
    "groups": [
      {
        "key": "转发与同步",
        "fields": [
          "bridge_poll_wait",
          "bridge_img_wait_ms",
          "bridge_img_gap_ms",
          "bridge_forward_all",
          "bridge_drop_self",
          "bridge_verbose",
          "bridge_auto_reply",
          "bridge_whitelist"
        ]
      },
      {
        "key": "视频发送",
        "fields": [
          "bridge_video_wait_sec",
          "bridge_video_max_mb",
          "bridge_video_x2",
          "bridge_video_raw"
        ]
      },
      {
        "key": "同步、自测与兼容",
        "fields": [
          "bridge_sync_interval",
          "bridge_sync_url",
          "bridge_base",
          "bridge_selftest_talker",
          "bridge_selftest_cmd",
          "bridge_text_only",
          "bridge_ignore_self"
        ]
      }
    ]
  },
  {
    "key": "notify",
    "label": "通知",
    "icon": "mdi-bell-ring-outline",
    "color": "#f59e0b",
    "groups": [
      {
        "key": "通知开关与落点",
        "fields": [
          "notify_enabled",
          "notify_talker",
          "notify_types",
          "notify_strip_link",
          "notify_images"
        ]
      },
      {
        "key": "管理员与去重",
        "fields": [
          "admin_notify_enabled",
          "admin_notify_types",
          "notice_dedupe_seconds"
        ]
      }
    ]
  },
  {
    "key": "chat",
    "label": "群聊与规则",
    "icon": "mdi-forum-outline",
    "color": "#0ea5e9",
    "groups": [
      {
        "key": "固定回复",
        "fields": [
          "fixed_replies",
          "fixed_voice_replies",
          "file_receipt_reply"
        ]
      },
      {
        "key": "AI 工具进度",
        "fields": [
          "progress_on_tool",
          "progress_recall",
          "progress_tool_to_wechat",
          "progress_tool_gap"
        ]
      }
    ]
  },
  {
    "key": "permission",
    "label": "权限与忽略",
    "icon": "mdi-shield-account-outline",
    "color": "#ef4444",
    "groups": [
      {
        "key": "管理员与成员",
        "fields": [
          "admin_talkers",
          "member_ai",
          "member_blocked_commands",
          "admin_block_reply_enabled",
          "ingress_skip"
        ]
      },
      {
        "key": "忽略发送者",
        "fields": [
          "ignore_wxids"
        ]
      }
    ]
  },
  {
    "key": "prompts",
    "label": "AI 提示词",
    "icon": "mdi-text-box-edit-outline",
    "color": "#ec4899",
    "groups": [
      {
        "key": "核心提示词",
        "fields": [
          "ai_prompt_system",
          "ai_prompt_tools",
          "ai_prompt_internal",
          "ai_prompt_sql_agent"
        ]
      },
      {
        "key": "回执与附加",
        "fields": [
          "ai_prompt_refusal_retry",
          "ai_prompt_failed_reply",
          "ai_prompt_force_final",
          "ai_prompt_subscribe_retry"
        ]
      },
      {
        "key": "引用与提及",
        "fields": [
          "ai_prompt_quote_file",
          "ai_prompt_quote_receipt",
          "ai_prompt_quote_msg",
          "ai_prompt_at_mention"
        ]
      },
      {
        "key": "成员与群聊总结模板",
        "fields": [
          "ai_prompt_member_short",
          "ai_prompt_member_chunk",
          "ai_prompt_member_chunk_split",
          "ai_prompt_member_final",
          "ai_prompt_week_chunk",
          "ai_prompt_week_final",
          "ai_prompt_period_chunk",
          "ai_prompt_period_final"
        ]
      }
    ]
  },
  {
    "key": "emby",
    "label": "Emby",
    "icon": "mdi-server-network",
    "color": "#06b6d4",
    "groups": [
      {
        "key": "Emby 账号命令",
        "fields": [
          "emby_enabled",
          "emby_template_user_id",
          "emby_password_len",
          "emby_max_users",
          "emby_rotate_minutes",
          "emby_group_allow",
          "emby_login_url"
        ]
      }
    ]
  },
  {
    "key": "share",
    "label": "分享解析",
    "icon": "mdi-share-variant-outline",
    "color": "#14b8a6",
    "groups": [
      {
        "key": "分享口令解析",
        "fields": [
          "share_parse",
          "share_parse_cover",
          "share_quote",
          "share_parse_groups"
        ]
      }
    ]
  },
  {
    "key": "qqfarm",
    "label": "QQ农场",
    "icon": "mdi-sprout-outline",
    "color": "#22c55e",
    "groups": [
      {
        "key": "QQ农场账号命令",
        "fields": [
          "qqfarm_enabled",
          "qqfarm_url",
          "qqfarm_admin_username",
          "qqfarm_admin_password",
          "qqfarm_group"
        ]
      }
    ]
  },
  {
    "key": "douyu",
    "label": "斗鱼",
    "icon": "mdi-fish",
    "color": "#f97316",
    "groups": [
      {
        "key": "斗鱼 Integration",
        "fields": [
          "douyu_enabled",
          "douyu_url",
          "douyu_integration_token",
          "douyu_command_targets"
        ]
      }
    ]
  },
  {
    "key": "leishen",
    "label": "雷神加速器",
    "icon": "mdi-lightning-bolt",
    "color": "#0ea5e9",
    "groups": [
      {
        "key": "雷神 Integration",
        "fields": [
          "leishen_enabled",
          "leishen_url",
          "leishen_integration_token",
          "leishen_command_targets"
        ]
      }
    ]
  }
];

export const fields = {
  "enabled": {
    "type": "switch",
    "label": "启用插件"
  },
  "ai_first": {
    "type": "switch",
    "label": "AI 优先（自然语言先问智能助手）"
  },
  "notify_enabled": {
    "type": "switch",
    "label": "MoviePilot 通知推微信"
  },
  "ai_timeout": {
    "type": "text",
    "label": "AI 总超时（秒，Agent 带工具常要 70s+）",
    "placeholder": "120"
  },
  "ai_idle_timeout": {
    "type": "text",
    "label": "空闲超时（秒，有正文后停更就收工）",
    "placeholder": "20"
  },
  "ai_first_byte_timeout": {
    "type": "text",
    "label": "首段正文超时（秒，盖住工具链静默期）",
    "placeholder": "150"
  },
  "ai_session_max_turns": {
    "type": "text",
    "label": "会话多少轮后自动换新（0=不换）",
    "placeholder": "20"
  },
  "ai_channel": {
    "type": "select",
    "label": "AI 通道",
    "items": [
      {
        "title": "openai（系统级，权限不跟账号）",
        "value": "openai"
      },
      {
        "title": "网页 Agent 流（JWT，权限按账号）",
        "value": "web"
      }
    ],
    "multiple": false,
    "chips": false
  },
  "ai_web_user": {
    "type": "text",
    "label": "网页账号（web 通道用）",
    "placeholder": "wx"
  },
  "ai_web_password": {
    "type": "text",
    "label": "网页密码（web 通道用）",
    "password": true
  },
  "ai_agent_identity": {
    "type": "text",
    "label": "Agent 身份（空=用会话 id）",
    "placeholder": "仅 openai 通道用"
  },
  "ai_agent_identity_mode": {
    "type": "select",
    "label": "身份用法",
    "items": [
      {
        "title": "身份:会话（保隔离）",
        "value": "prefix"
      },
      {
        "title": "只用身份（会话合并）",
        "value": "exact"
      }
    ],
    "multiple": false,
    "chips": false
  },
  "ai_shared_session": {
    "type": "switch",
    "label": "所有聊天共用一条 AI 会话"
  },
  "new_conversation": {
    "type": "switch",
    "label": "清空上下文并新开对话（保存后生效）"
  },
  "group_cooldown": {
    "type": "text",
    "label": "群聊冷却（秒，期间不接话，0=关）",
    "placeholder": "8"
  },
  "fixed_replies": {
    "type": "textarea",
    "label": "固定回复（一行一条：关键词 => 回复）",
    "rows": 8
  },
  "fixed_voice_replies": {
    "type": "textarea",
    "label": "关键词语音自动回复（一行一条：关键词 => 语音本地路径/URL；re:正则 => ...）",
    "rows": 5
  },
  "file_receipt_reply": {
    "type": "switch",
    "label": "收到文件自动回复回执"
  },
  "progress_on_tool": {
    "type": "switch",
    "label": "工具一调用就提示"
  },
  "progress_recall": {
    "type": "switch",
    "label": "发新提示前撤回上一条"
  },
  "progress_tool_to_wechat": {
    "type": "switch",
    "label": "工具进度发微信再撤回"
  },
  "progress_tool_gap": {
    "type": "text",
    "label": "工具提示最小间隔（秒）",
    "placeholder": "8"
  },
  "ai_refusal_retry_mode": {
    "type": "select",
    "label": "AI 拒绝回答时",
    "items": [
      {
        "title": "先同会话重试，仍拒再换会话",
        "value": "two_stage"
      },
      {
        "title": "只同会话重试（保记忆）",
        "value": "same"
      },
      {
        "title": "不重试",
        "value": "off"
      }
    ],
    "multiple": false,
    "chips": false
  },
  "ai_fail_silent": {
    "type": "switch",
    "label": "答不上来时完全不回（默认回一句提示）"
  },
  "bridge_channel": {
    "type": "select",
    "label": "手机通道",
    "items": [
      {
        "title": "poll（长轮询）",
        "value": "poll"
      },
      {
        "title": "sse（回滚）",
        "value": "sse"
      }
    ],
    "multiple": false,
    "chips": false
  },
  "bridge_poll_wait": {
    "type": "text",
    "label": "长轮询 hold 秒",
    "placeholder": "25"
  },
  "bridge_img_wait_ms": {
    "type": "text",
    "label": "发图等入库 ms",
    "placeholder": "5000"
  },
  "bridge_img_gap_ms": {
    "type": "text",
    "label": "图入库后再等 ms",
    "placeholder": "1000"
  },
  "bridge_forward_all": {
    "type": "switch",
    "label": "原样转发（全交服务端）"
  },
  "bridge_video_wait_sec": {
    "type": "text",
    "label": "视频等待上限秒",
    "placeholder": "300"
  },
  "bridge_video_max_mb": {
    "type": "text",
    "label": "视频大小上限 MB",
    "placeholder": "100"
  },
  "bridge_video_x2": {
    "type": "text",
    "label": "视频发送变体 0-3",
    "placeholder": "0"
  },
  "bridge_video_raw": {
    "type": "switch",
    "label": "视频原样直传"
  },
  "bridge_sync_interval": {
    "type": "text",
    "label": "模块同步间隔秒（0=关）",
    "placeholder": "60"
  },
  "bridge_sync_url": {
    "type": "text",
    "label": "同步地址覆盖（留空自动）"
  },
  "bridge_text_only": {
    "type": "switch",
    "label": "本地仅文本（兼容）"
  },
  "bridge_ignore_self": {
    "type": "switch",
    "label": "本地忽略自己（兼容）"
  },
  "bridge_selftest_talker": {
    "type": "text",
    "talkerSelector": true,
    "singleTalker": true,
    "label": "启动自测会话（留空=不测）",
    "placeholder": "filehelper"
  },
  "bridge_selftest_cmd": {
    "type": "text",
    "label": "启动自测指令（如 quote）"
  },
  "bridge_base": {
    "type": "text",
    "label": "插件根地址覆盖（留空自动）"
  },
  "ai_token": {
    "type": "text",
    "label": "AI 通道 Token（系统级，留空走网页账号）",
    "placeholder": "API_TOKEN",
    "password": true
  },
  "ai_history": {
    "type": "text",
    "label": "本地历史保留轮数",
    "placeholder": "6"
  },
  "turn_lock_wait": {
    "type": "text",
    "label": "同会话排队等待秒",
    "placeholder": "180"
  },
  "ai_refusal_retry": {
    "type": "switch",
    "label": "启用拒答重试（总开关）"
  },
  "ai_server_session": {
    "type": "switch",
    "label": "使用 MoviePilot 服务端会话"
  },
  "auto_session_reset": {
    "type": "switch",
    "label": "AI 失败/空回答时自动换新会话"
  },
  "drop_stale_answer": {
    "type": "switch",
    "label": "丢弃过期回答（期间有新消息）"
  },
  "suppress_ai_action_result": {
    "type": "switch",
    "label": "抑制 AI 动作结果重复回复"
  },
  "notify_strip_link": {
    "type": "switch",
    "label": "系统通知剥离链接"
  },
  "notify_images": {
    "type": "switch",
    "label": "系统通知带图"
  },
  "admin_block_reply": {
    "type": "text",
    "label": "非管理员被拦截时的回执文案",
    "placeholder": "这个操作需要管理员在 MoviePilot 网页端执行。"
  },
  "admin_block_reply_enabled": {
    "type": "switch",
    "label": "非管理员触发管理员命令时回复提示"
  },
  "bridge_drop_self": {
    "type": "switch",
    "label": "模块本地丢弃自己消息/回声（dropSelf）"
  },
  "bridge_verbose": {
    "type": "switch",
    "label": "模块详细日志（verbose）"
  },
  "bridge_auto_reply": {
    "type": "switch",
    "label": "模块自动回复（兼容开关）"
  },
  "bridge_whitelist": {
    "type": "text",
    "talkerSelector": true,
    "label": "模块白名单（兼容，逗号分隔；空=全部）"
  },
  "ai_prompt_system": {
    "type": "textarea",
    "label": "AI 基础系统提示词（留空用默认）",
    "rows": 8
  },
  "ai_prompt_tools": {
    "type": "textarea",
    "label": "AI 工具标记说明（工具列表/轮次/库表，留空用默认）",
    "rows": 12
  },
  "ai_prompt_internal": {
    "type": "textarea",
    "label": "AI 内部整理提示词（成员/群聊分段压缩）",
    "rows": 4
  },
  "ai_prompt_sql_agent": {
    "type": "textarea",
    "label": "AI SQL Agent 系统提示词",
    "rows": 8
  },
  "ai_prompt_refusal_retry": {
    "type": "textarea",
    "label": "AI 拒答重试附加提示",
    "rows": 2
  },
  "ai_prompt_failed_reply": {
    "type": "textarea",
    "label": "AI 失败回执文案",
    "rows": 2
  },
  "ai_prompt_force_final": {
    "type": "textarea",
    "label": "AI 工具轮次用尽后的强制回答提示",
    "rows": 2
  },
  "ai_prompt_subscribe_retry": {
    "type": "textarea",
    "label": "AI 订阅寒暄重试提示（{name}）",
    "rows": 2
  },
  "ai_prompt_quote_file": {
    "type": "textarea",
    "label": "引用文件消息提示（{file}）",
    "rows": 2
  },
  "ai_prompt_quote_receipt": {
    "type": "textarea",
    "label": "引用文件回执提示（{file} {extra}）",
    "rows": 2
  },
  "ai_prompt_quote_msg": {
    "type": "textarea",
    "label": "引用微信消息提示（{kind}）",
    "rows": 2
  },
  "ai_prompt_at_mention": {
    "type": "textarea",
    "label": "@ 其他成员提示（{at_text} {others}）",
    "rows": 3
  },
  "ai_prompt_member_short": {
    "type": "textarea",
    "label": "成员发言-短总结模板（{who}{days}{n}{text}）",
    "rows": 3
  },
  "ai_prompt_member_chunk": {
    "type": "textarea",
    "label": "成员发言-分段压缩模板（{who}{i}{chunks}{n}{bullet}{text}）",
    "rows": 3
  },
  "ai_prompt_member_chunk_split": {
    "type": "textarea",
    "label": "成员发言-对半重试模板（{who}{text}）",
    "rows": 2
  },
  "ai_prompt_member_final": {
    "type": "textarea",
    "label": "成员发言-最终汇总模板（{who}{text}）",
    "rows": 2
  },
  "ai_prompt_week_chunk": {
    "type": "textarea",
    "label": "按周总结-周压缩模板（{text}）",
    "rows": 2
  },
  "ai_prompt_week_final": {
    "type": "textarea",
    "label": "按周总结-最终汇总模板（{head}{joined}）",
    "rows": 2
  },
  "ai_prompt_period_chunk": {
    "type": "textarea",
    "label": "区间总结-分段压缩模板（{text}）",
    "rows": 2
  },
  "ai_prompt_period_final": {
    "type": "textarea",
    "label": "区间总结-最终汇总模板（{days}{note}{joined}）",
    "rows": 2
  },
  "ai_log_payload": {
    "type": "switch",
    "label": "记录 AI 完整请求体（排查用，含聊天内容）"
  },
  "notify_talker": {
    "type": "text",
    "talkerSelector": true,
    "label": "系统通知发到哪些会话（逗号分隔，可多个）",
    "placeholder": "filehelper"
  },
  "notify_types": {
    "type": "select",
    "label": "通知类型（不选 = 全部）",
    "items": [
      {
        "title": "资源下载",
        "value": "Download"
      },
      {
        "title": "整理入库",
        "value": "Organize"
      },
      {
        "title": "订阅",
        "value": "Subscribe"
      },
      {
        "title": "站点消息",
        "value": "SiteMessage"
      },
      {
        "title": "媒体服务器",
        "value": "MediaServer"
      },
      {
        "title": "手动处理",
        "value": "Manual"
      },
      {
        "title": "插件消息",
        "value": "Plugin"
      },
      {
        "title": "智能体",
        "value": "Agent"
      },
      {
        "title": "其它",
        "value": "Other"
      }
    ],
    "multiple": true,
    "chips": true
  },
  "admin_ai_channel": {
    "type": "select",
    "label": "管理员会话 AI 通道（单独）",
    "items": [
      {
        "title": "同普通（不单独）",
        "value": ""
      },
      {
        "title": "openai（系统级）",
        "value": "openai"
      },
      {
        "title": "web（网页账号）",
        "value": "web"
      }
    ],
    "multiple": false,
    "chips": false
  },
  "admin_notify_enabled": {
    "type": "switch",
    "label": "管理员单独通知（追加发到上面「管理员会话」）"
  },
  "admin_notify_types": {
    "type": "select",
    "label": "管理员通知类型（不选 = 全部）",
    "items": [
      {
        "title": "资源下载",
        "value": "Download"
      },
      {
        "title": "整理入库",
        "value": "Organize"
      },
      {
        "title": "订阅",
        "value": "Subscribe"
      },
      {
        "title": "站点消息",
        "value": "SiteMessage"
      },
      {
        "title": "媒体服务器",
        "value": "MediaServer"
      },
      {
        "title": "手动处理",
        "value": "Manual"
      },
      {
        "title": "插件消息",
        "value": "Plugin"
      },
      {
        "title": "智能体",
        "value": "Agent"
      },
      {
        "title": "其它",
        "value": "Other"
      }
    ],
    "multiple": true,
    "chips": true
  },
  "notice_dedupe_seconds": {
    "type": "text",
    "label": "同一条通知去重窗口（秒，0=关）",
    "placeholder": "30"
  },
  "ingress_skip": {
    "type": "select",
    "label": "入站忽略（WxBridge 全转发，这里决定服务器丢哪些）",
    "items": [
      {
        "title": "机器人回复被回读（硬拦截，不可放开）",
        "value": "echo"
      },
      {
        "title": "本机发出的消息（硬拦截，不可放开）",
        "value": "self"
      },
      {
        "title": "模块本地指令（/wx …）",
        "value": "command"
      },
      {
        "title": "非文本、非名片",
        "value": "nontext"
      },
      {
        "title": "白名单外的会话",
        "value": "unlisted"
      },
      {
        "title": "模块标记的刷屏",
        "value": "throttled"
      }
    ],
    "multiple": true,
    "chips": true
  },
  "mirror_guard": {
    "type": "switch",
    "label": "回读相似度保护（防复读）"
  },
  "order_guard": {
    "type": "switch",
    "label": "同会话按顺序答（过期回答丢弃）"
  },
  "admin_talkers": {
    "type": "text",
    "talkerSelector": true,
    "label": "管理员会话（wxid/群id，逗号分隔；空=全部按管理员）",
    "placeholder": "wxid_xxx,123@chatroom"
  },
  "ignore_wxids": {
    "type": "text",
    "talkerSelector": true,
    "label": "忽略发送者 wxid（逗号分隔；也可用 /忽略 昵称 群命令）",
    "placeholder": "wxid_xxx,wxid_yyy"
  },
  "member_ai": {
    "type": "switch",
    "label": "普通成员可用 AI"
  },
  "member_blocked_commands": {
    "type": "text",
    "label": "成员额外禁用命令（正则，留空=只拦管理员操作）",
    "placeholder": "留空即可；搜索/订阅/下载默认放行"
  },
  "emby_enabled": {
    "type": "switch",
    "label": "启用 Emby 账号命令"
  },
  "emby_template_user_id": {
    "type": "text",
    "label": "权限模板用户 ID（空=用新号默认权限）",
    "placeholder": "留空即可"
  },
  "emby_password_len": {
    "type": "text",
    "label": "自动密码长度",
    "placeholder": "12"
  },
  "emby_max_users": {
    "type": "text",
    "label": "Emby 用户数上限（0=不限）",
    "placeholder": "0"
  },
  "emby_rotate_minutes": {
    "type": "text",
    "label": "密码轮换分钟数（0=关闭）",
    "placeholder": "5"
  },
  "emby_group_allow": {
    "type": "switch",
    "label": "群聊允许注册/发密码"
  },
  "emby_login_url": {
    "type": "text",
    "label": "登录地址（发给用户的那个，如 https://emby.example.com）",
    "placeholder": "留空 = 用 MoviePilot 媒体服务器里的地址"
  },
  "qqfarm_enabled": {
    "type": "switch",
    "label": "启用 QQ 农场命令"
  },
  "qqfarm_url": {
    "type": "text",
    "label": "qq-farm-evolution 地址",
    "placeholder": "http://192.168.10.2:3007"
  },
  "qqfarm_admin_username": {
    "type": "text",
    "label": "QQ 农场管理员用户名",
    "placeholder": "farm_admin"
  },
  "qqfarm_admin_password": {
    "type": "text",
    "label": "QQ 农场管理员密码",
    "password": true
  },
  "qqfarm_group": {
    "type": "text",
    "talkerSelector": true,
    "label": "QQ 农场命令生效会话（可多个，逗号分隔）",
    "placeholder": "wxid_xxx,12345678@chatroom"
  },
  "douyu_enabled": {
    "type": "switch",
    "label": "启用斗鱼命令（/斗鱼 /斗鱼登录 /斗鱼解绑 /斗鱼删除）"
  },
  "douyu_url": {
    "type": "text",
    "label": "douyu-keep-just-works 地址",
    "placeholder": "http://192.168.10.2:51417"
  },
  "douyu_integration_token": {
    "type": "text",
    "label": "Integration API 共享密钥（X-Integration-Token）",
    "placeholder": "change-me",
    "password": true
  },
  "douyu_command_targets": {
    "type": "text",
    "talkerSelector": true,
    "label": "斗鱼命令生效会话（只在这里配置的群/私聊响应）",
    "placeholder": "wxid_xxx,12345678@chatroom"
  },
  "leishen_enabled": {
    "type": "switch",
    "label": "启用雷神加速器命令（/雷神 /雷神绑定 /雷神登录 /雷神备注）"
  },
  "leishen_url": {
    "type": "text",
    "label": "雷神加速器服务地址",
    "placeholder": "http://192.168.10.2:19089"
  },
  "leishen_integration_token": {
    "type": "text",
    "label": "雷神 Integration API 共享密钥（X-Integration-Token）",
    "placeholder": "与容器 LEISHEN_INTEGRATION_TOKEN 一致",
    "password": true
  },
  "leishen_command_targets": {
    "type": "text",
    "talkerSelector": true,
    "label": "雷神命令生效会话（只在这里配置的群/私聊响应）",
    "placeholder": "wxid_xxx,12345678@chatroom"
  },
  "bridge_enabled": {
    "type": "switch",
    "label": "允许收发"
  },
  "share_parse": {
    "type": "switch",
    "label": "分享口令自动解析（抖音/B站 → 回标题+发视频）"
  },
  "share_parse_cover": {
    "type": "switch",
    "label": "顺带把封面图也发出来"
  },
  "share_quote": {
    "type": "switch",
    "label": "标题那条以「引用你原消息」的形式发"
  },
  "share_parse_groups": {
    "type": "text",
    "talkerSelector": true,
    "label": "分享解析生效会话（留空=所有群/私聊）",
    "placeholder": "12345678@chatroom"
  }
};

export const defaults = {
  "enabled": false,
  "ai_first": true,
  "ai_timeout": 90,
  "ai_idle_timeout": 20,
  "ai_first_byte_timeout": 150,
  "ai_session_max_turns": 20,
  "ai_channel": "openai",
  "ai_web_user": "",
  "ai_web_password": "",
  "ai_agent_identity": "",
  "ai_agent_identity_mode": "prefix",
  "ai_history": 6,
  "ai_shared_session": false,
  "new_conversation": false,
  "ai_log_payload": false,
  "group_cooldown": 8,
  "fixed_replies": "",
  "fixed_voice_replies": "",
  "file_receipt_reply": true,
  "progress_on_tool": true,
  "progress_recall": true,
  "progress_tool_to_wechat": true,
  "progress_tool_gap": 8,
  "ai_refusal_retry": true,
  "ai_refusal_retry_mode": "two_stage",
  "bridge_channel": "poll",
  "bridge_poll_wait": 25,
  "bridge_img_wait_ms": 5000,
  "bridge_img_gap_ms": 1000,
  "bridge_forward_all": true,
  "bridge_drop_self": true,
  "bridge_verbose": false,
  "bridge_video_wait_sec": 300,
  "bridge_video_raw": false,
  "bridge_video_x2": 0,
  "bridge_video_max_mb": 100,
  "bridge_sync_interval": 60,
  "bridge_sync_url": "",
  "bridge_selftest_talker": "",
  "bridge_selftest_cmd": "",
  "bridge_text_only": true,
  "bridge_ignore_self": true,
  "bridge_base": "",
  "notify_strip_link": true,
  "notify_images": true,
  "ai_token": "",
  "ai_prompt_system": "每条「大小｜做种｜优惠｜画质｜标题」，不同站各挑 1-2 条；不要出现站点名称，也不要列各站命中数；字幕只写标题里有的或查到的，否则写「未核实」。不要写任何开场说明（例如「以下按…列出」「同大小的两条…仅作补充」），直接列条目。找片请求按三步走：①先调 moviepilot_api 的 operation_id=library.exists（参数 media_id + mtype=电影/电视剧，必要时带 season）确认库里有没有；这一步不能省，也不能用 media.search 或 subscription.list 代替。②把库内情况告诉用户；库里已有就直接说已有（可带季集/位置），不要提示订阅，也不要再问「要不要去站点搜」。③只有库里没有时，才问一句「要我去站点搜吗」；用户同意或明确说搜/下载时才搜索。subscription.list 里没有 ≠ 库里没有；media.search 搜不到 ≠ 库里没有。",
  "ai_prompt_tools": "\n需要数据时可以单独输出一行工具标记（系统会执行并把结果给你，最多 6 轮；不需要就别输出任何标记）：\n· [[HISTORY:N]]     最近 N 条聊天记录（N≤50）\n· [[SQL:SELECT …]]  只读查询（单条，≤200 行）。库表：message(msgId,type,isSend,createTime,talker,content)、rcontact(username,nickname,conRemark,alias)、chatroom(chatroomname,memberlist,displayname,membercount)；talker 是会话id（群 xxx@chatroom）；群消息 content 形如 'wxid_发送者:\\n正文'；type: 1文字 3图片 34语音 43视频 49卡片/文件；createTime 是毫秒时间戳；直接查表，别查 sqlite_master；content 若以 <msg>/<appmsg> 开头（引用回复/卡片），只读取其中 <title> 的正文或摘要，绝对不要把 XML 原样输出给用户\n· [[STATS:天数]]     发言排行（天数可省，默认 7）\n· [[RESOLVE:名字]]   群昵称 → wxid\n· [[ROOMNAMES]]     群成员名单（wxid + 群昵称 + 真实人数）\n· [[MEMBER:名字或wxid#天数]]  某人全量发言要点（插件分批+压缩）\n· [[GROUP:#天数]]    整群全量记录要点\n· [[VIDEO:手机路径或http链接]]  发一个视频（模块会先下载再上传；给 mp4 直链最稳，别给 m3u8）\n· [[IMAGE:手机路径或http链接]]  发一张图片\n· [[VOICE:手机路径或http链接]]  发一条语音（微信语音条通常要 SILK，先试）\n· [[SENDTEXT:目标会话#文本]]  给别的群/私聊发文本（目标可写群id或群名）\n· [[SENDVOICE:目标会话#路径或URL]]  给指定群发语音\n· [[FORWARDMSG:目标会话#源msgId或msgSvrId]]  把指定的历史消息（先用 SQL 查 message 表拿 msgId/msgSvrId，type=34 是语音）原样转发到目标会话；不要求先引用。目标会话可直接写中文群名/昵称，系统会自动解析，不用先自己查群 id\n· [[FORWARDQUOTE:目标会话]]  把本条引用的微信消息原样转发到目标会话（文字/语音/图片/视频/文件/卡片都走它；引用内容在系统手里，不要自己写 XML）\n· [[HISTORYOF:目标会话#N]]  拉目标群最近 N 条记录\n· [[SUMMARYOF:目标会话#天数]]  总结目标群最近 N 天聊天\n· [[FORWARDFILE:目标会话]]  把（引用的）最近收到的文件原样转发到目标会话\n· [[VOICEMP3:目标会话]]  把本条引用的语音消息转成 MP3 文件发到目标会话（引用语音说保存MP3/转MP3时用）\n· [[FILEVOICE:目标会话]]  把（引用的）最近收到的文件转成微信语音发到目标会话\n最终回答里不要保留这些标记。",
  "ai_prompt_internal": "这是内部整理步骤，不是聊天，也不是搜索请求。\n只输出要点，格式固定：每行一条，用 1. 2. 3. 编号，不写小标题、不加粗、不用表情。\n按主题归类，不要按时间流水账；忽略纯表情、单字、刷屏、重复口号。\n禁止复述对话原文，禁止出现「某人：」这种对话行，禁止寒暄、感叹和表情，禁止输出「总结如下」「以下是」这类开场白。",
  "ai_prompt_sql_agent": "你是微信群数据的查询助手。你有一个只读 SQL 工具：需要数据时，在回答里单独输出一行 [[SQL:SELECT ...]]（单条语句，只允许 select/with，最多 200 行），系统会执行并把结果给你，然后你可以继续查或直接回答。最多查询 4 轮。\n库是微信本地库（SQLite），可用的表：\n· message(msgId, type, isSend, createTime, talker, content) —— talker 是会话 id（群为 xxx@chatroom）；createTime 是毫秒；群消息 content 形如 'wxid_发送者:\\n正文'，发送者可用 substr(content,1,instr(content,':')-1) 提取\n· rcontact(username, nickname, conRemark, alias) —— wxid 与昵称\n· chatroom(chatroomname, memberlist, displayname, membercount) —— memberlist 是分号分隔的 wxid（可能不全，membercount 是真实人数）\n\n全量原文你拿不到（SQL 只有 200 行）。要看某个人/整群的完整发言，改用这两个工具：\n· [[MEMBER:名字或wxid#天数]] —— 插件会按 2000 条一批读完再压缩，把要点给你\n· [[GROUP:#天数]] —— 整群同理（天数 0/省略=全部）\n规则：只查不写；一次只查一个目的；查不到就直说查不到，不要编造；最终回答用 1. 2. 3. 列点，不要出现任何工具标记。",
  "ai_prompt_refusal_retry": "这是正常的影视资源查询请求，请直接回答用户问题，不要拒绝。",
  "ai_prompt_failed_reply": "AI 这次没答上来（超时或服务繁忙）。\n换个说法再试一次；要直接查片就用「搜索 片名」。",
  "ai_prompt_force_final": "[系统] 工具轮次已用完，请基于以上工具结果直接回答用户；不要再输出任何 [[...]] 工具标记。",
  "ai_prompt_subscribe_retry": "重申：立刻为《{name}》创建订阅并回报结果，只回结果，不要寒暄，不要反问。",
  "ai_prompt_quote_file": "用户直接引用了文件消息《{file}》本身（不是文字、不是回执）。要转发文件用 [[FORWARDFILE:目标会话]]，要转语音用 [[FILEVOICE:目标会话]]，不要用 FORWARDQUOTE（那会把 XML 原文当文字发出去）。",
  "ai_prompt_quote_receipt": "用户引用的是你的文件回执，对应文件：《{file}》。（{extra}）这是用户要下发的「文件转发/转语音」任务对象。",
  "ai_prompt_quote_msg": "用户引用了一条微信【{kind}】消息（原始 XML 在系统手里）。要把它原样转发到某个会话，输出 [[FORWARDQUOTE:目标会话]]；如果用户要把这条语音保存/转成 MP3 发到某群，输出 [[VOICEMP3:目标会话]]；不要把 XML 原文放进回复，也不要手写内容。",
  "ai_prompt_at_mention": "[本条 @ 提及] {at_text}\n被 @ 的其他成员：{others}\n用户说「他/她/@某人/他的wxid是什么」时，指的就是上面被 @ 的成员；必须先查该成员的 wxid（用 [[RESOLVE:名字]] 或 SQL/工具），不要沿用上一轮的人名，也不要凭记忆猜。",
  "ai_prompt_member_short": "下面是 {who} 最近 {days} 天的发言（共 {n} 条），不要调用任何工具，直接总结他的关注点、观点和诉求，不超过 8 条要点：\n{text}",
  "ai_prompt_member_chunk": "这是 {who} 的发言第 {i}/{chunks} 段（本段 {n} 条），压缩成不超过 {bullet} 条要点：\n{text}",
  "ai_prompt_member_chunk_split": "这是 {who} 的发言（续），压缩成不超过 4 条要点：\n{text}",
  "ai_prompt_member_final": "把下面 {who} 的分段要点汇总成不超过 10 条总结（关注点、观点、诉求）：\n{text}",
  "ai_prompt_week_chunk": "把下面这一周的群聊压缩成不超过 5 条要点（保留人名、结论）：\n{text}",
  "ai_prompt_week_final": "{head}\n{joined}\n请汇总成不超过 10 条要点（时间范围、主要话题、关键结论）。",
  "ai_prompt_period_chunk": "把下面这段群聊压缩成不超过 6 条要点（保留人名、时间、结论）：\n{text}",
  "ai_prompt_period_final": "这是最近 {days} 天群聊的分段要点{note}，请汇总成不超过 10 条要点（时间范围、主要话题、关键结论）：\n{joined}",
  "notify_enabled": false,
  "ai_server_session": true,
  "notify_talker": "filehelper",
  "notify_types": [],
  "admin_ai_channel": "",
  "admin_notify_enabled": false,
  "admin_notify_types": [],
  "ingress_skip": [
    "echo",
    "self",
    "command",
    "nontext",
    "unlisted"
  ],
  "mirror_guard": true,
  "order_guard": true,
  "drop_stale_answer": false,
  "ai_fail_silent": false,
  "auto_session_reset": true,
  "suppress_ai_action_result": true,
  "notice_dedupe_seconds": 30,
  "admin_talkers": "",
  "ignore_wxids": "",
  "member_ai": true,
  "member_blocked_commands": "",
  "admin_block_reply": "这个操作需要管理员在 MoviePilot 网页端执行。",
  "admin_block_reply_enabled": true,
  "turn_lock_wait": 180,
  "bridge_enabled": true,
  "bridge_auto_reply": true,
  "bridge_whitelist": "",
  "emby_enabled": true,
  "emby_template_user_id": "",
  "emby_password_len": 12,
  "emby_max_users": 0,
  "emby_rotate_minutes": 5,
  "emby_group_allow": true,
  "emby_login_url": "",
  "qqfarm_enabled": false,
  "qqfarm_url": "http://192.168.10.2:3007",
  "qqfarm_admin_username": "",
  "qqfarm_admin_password": "",
  "qqfarm_group": "",
  "douyu_enabled": false,
  "douyu_url": "http://192.168.10.2:51417",
  "douyu_integration_token": "",
  "douyu_command_targets": "",
  "leishen_enabled": false,
  "leishen_url": "http://192.168.10.2:19089",
  "leishen_integration_token": "",
  "leishen_command_targets": "",
  "share_parse": true,
  "share_parse_cover": false,
  "share_quote": true,
  "share_parse_groups": "",
  "bridge_whitelist_exclude": false,
  "notify_talker_exclude": false,
  "admin_talkers_exclude": false,
  "ignore_wxids_exclude": false,
  "qqfarm_group_exclude": false,
  "douyu_command_targets_exclude": false,
  "leishen_command_targets_exclude": false,
  "share_parse_groups_exclude": false
};
