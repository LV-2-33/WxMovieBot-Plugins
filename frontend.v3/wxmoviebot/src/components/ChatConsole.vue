<template>
  <div class="wxchat" :class="{ 'wxchat--has-room': !!activeRoomId }" @dragenter.prevent="onComposerDragOver" @dragover.prevent="onComposerDragOver" @dragleave="onComposerDragLeave" @drop.prevent="onComposerDrop">
    <div v-if="dragOver" class="wxchat-drop-mask" aria-hidden="true">
      <v-icon size="34" icon="mdi-file-upload-outline" />
      <div>松开鼠标，添加文件到输入框</div>
    </div>
    <transition name="wxchat-toast">
      <div v-if="toast.show" class="wxchat-toast" :class="`wxchat-toast--${toast.type}`" role="status">
        <v-icon size="15" :icon="toast.type === 'error' ? 'mdi-alert-circle-outline' : 'mdi-check-circle-outline'" />
        <span>{{ toast.text }}</span>
      </div>
    </transition>

    <!-- 左侧：会话列表 -->
    <section class="wxchat-rooms" aria-label="会话列表">
      <header class="wxchat-rooms-head">
        <div class="wxchat-brand">
          <span class="wxchat-brand-icon"><v-icon icon="mdi-wechat" size="20" /></span>
          <div class="wxchat-brand-text">
            <div class="wxchat-brand-title">聊天控制台</div>
            <div class="wxchat-brand-sub">微信会话 · 后台收发</div>
          </div>
        </div>
        <div class="wxchat-rooms-actions">
          <button
            type="button"
            class="p115-btn p115-btn--subtle p115-btn--sm"
            title="一键已读：清除所有未读和 @ 提示（不进入会话）"
            :disabled="markingRead"
            @click="markAllRead"
          >
            <v-icon size="15" icon="mdi-check-all" /><span class="d-none d-sm-inline">一键已读</span>
          </button>
          <button
            type="button"
            class="p115-btn p115-btn--subtle p115-btn--sm p115-btn--icon"
            title="刷新会话列表"
            :disabled="roomsLoading"
            @click="refreshAll"
          >
            <v-icon size="16" icon="mdi-refresh" :class="{ 'wxchat-spin': roomsLoading }" />
          </button>
        </div>
      </header>

      <div class="wxchat-search">
        <v-icon size="15" icon="mdi-magnify" class="wxchat-search-icon" />
        <input v-model="roomQuery" type="text" class="wxchat-search-input" placeholder="搜索会话名称 / ID / 最后消息" />
        <button v-if="roomQuery" type="button" class="wxchat-search-clear" title="清空搜索" @click="roomQuery = ''">
          <v-icon size="14" icon="mdi-close-circle" />
        </button>
      </div>

      <div v-if="!hasApiGet" class="wxchat-inline-error">
        <v-icon size="15" icon="mdi-alert-circle-outline" class="wxchat-inline-error-icon" />
        <span>当前环境未注入 api.get，无法读取会话与消息。请从 MoviePilot 插件页面打开。</span>
      </div>
      <div v-else-if="roomsError" class="wxchat-inline-error">
        <v-icon size="15" icon="mdi-alert-circle-outline" class="wxchat-inline-error-icon" />
        <span class="wxchat-inline-error-text">{{ roomsError }}</span>
        <button type="button" class="wxchat-mini-btn" :disabled="roomsLoading" @click="loadRooms()">重试</button>
      </div>

      <div class="wxchat-room-list">
        <div v-if="roomsLoading && !rooms.length" class="wxchat-list-state">
          <v-icon size="22" icon="mdi-loading" class="wxchat-spin" />
          <div>正在读取会话列表…</div>
        </div>
        <div v-else-if="!rooms.length" class="wxchat-list-state">
          <v-icon size="30" icon="mdi-chat-outline" />
          <div class="wxchat-empty-title">暂无会话</div>
          <div v-if="roomsNotice">{{ roomsNotice }}</div>
          <div>会话列表可能暂时不可用，可在下方输入 wxid / 群 ID 直接打开。</div>
        </div>
        <div v-else-if="!filteredRooms.length" class="wxchat-list-state">
          <v-icon size="26" icon="mdi-magnify" />
          <div>没有匹配「{{ roomQuery.trim() }}」的会话</div>
        </div>
        <button
          v-for="room in filteredRooms"
          :key="room.id"
          type="button"
          class="wxchat-room"
          :class="{ 'wxchat-room--active': room.id === activeRoomId }"
          :title="room.id"
          @click="selectRoom(room)"
        >
          <span class="wxchat-avatar" :style="avatarStyle(room.name, room.id)">
            <img v-if="room.avatar && !failedAvatars.has('room:' + room.id)" :src="room.avatar" alt="" class="wxchat-avatar-img" @error="markAvatarFailed('room:' + room.id)" />
            <template v-else>{{ initialOf(room.name || room.id) }}</template>
          </span>
          <span class="wxchat-room-main">
            <span class="wxchat-room-top">
              <span class="wxchat-room-name">{{ room.name || room.id }}</span>
              <span v-if="room.isGroup" class="wxchat-tag">群</span>
              <span class="wxchat-room-time">{{ room.lastTimeLabel }}</span>
            </span>
            <span class="wxchat-room-bottom">
              <span class="wxchat-room-preview">{{ room.lastPreview || '暂无消息' }}</span>
            </span>
          </span>
        </button>
      </div>

      <footer class="wxchat-open">
        <div class="wxchat-open-label">输入会话 ID 打开</div>
        <div class="wxchat-open-row">
          <input
            v-model="talkerInput"
            type="text"
            placeholder="wxid_xxx 或 123@chatroom"
            aria-label="输入会话 ID"
            @keydown.enter.prevent="openTalkerById"
          />
          <button
            type="button"
            class="p115-btn p115-btn--primary p115-btn--sm"
            :disabled="!talkerInput.trim()"
            @click="openTalkerById"
          >打开</button>
        </div>
      </footer>
    </section>

    <!-- 右侧：聊天区 -->
    <section class="wxchat-chat" aria-label="聊天窗口">
      <template v-if="activeRoom">
        <header class="wxchat-chat-head">
          <button
            type="button"
            class="p115-btn p115-btn--ghost p115-btn--sm p115-btn--icon wxchat-back-btn"
            title="返回会话列表"
            aria-label="返回会话列表"
            @click="backToRooms"
          >
            <v-icon size="18" icon="mdi-arrow-left" />
          </button>
          <span class="wxchat-avatar wxchat-avatar--sm" :style="avatarStyle(activeRoom.name, activeRoom.id)">
            <img v-if="activeRoom.avatar && !failedAvatars.has('room:' + activeRoom.id)" :src="activeRoom.avatar" alt="" class="wxchat-avatar-img" @error="markAvatarFailed('room:' + activeRoom.id)" />
            <template v-else>{{ initialOf(activeRoom.name || activeRoom.id) }}</template>
          </span>
          <div class="wxchat-chat-title-wrap">
            <div class="wxchat-chat-title">
              <span class="wxchat-chat-name">{{ activeRoom.name || activeRoom.id }}</span>
              <span class="wxchat-tag" :class="{ 'wxchat-tag--group': isGroupRoom(activeRoom) }">{{ isGroupRoom(activeRoom) ? '群聊' : '私聊' }}</span>
            </div>
            <div class="wxchat-chat-sub">{{ activeRoom.id }} · {{ messages.length }} 条消息</div>
          </div>
          <div class="wxchat-chat-actions">
            <button
              type="button"
              class="p115-btn p115-btn--subtle p115-btn--sm"
              title="刷新当前会话消息"
              :disabled="messagesLoading"
              @click="loadMessages()"
            >
              <v-icon size="15" icon="mdi-refresh" :class="{ 'wxchat-spin': messagesLoading }" />
              <span class="wxchat-btn-label">刷新</span>
            </button>
          </div>
        </header>

        <div ref="messageListRef" class="wxchat-messages" @scroll.passive="onMessagesScroll">
          <div v-if="messagesLoading && !messages.length" class="wxchat-list-state wxchat-list-state--messages">
            <v-icon size="24" icon="mdi-loading" class="wxchat-spin" />
            <div>正在读取聊天记录…</div>
          </div>
          <div v-else-if="messagesError && !messages.length" class="wxchat-messages-empty">
            <div class="wxchat-inline-error wxchat-inline-error--wide">
              <v-icon size="16" icon="mdi-alert-circle-outline" class="wxchat-inline-error-icon" />
              <span class="wxchat-inline-error-text">{{ messagesError }}</span>
              <button type="button" class="wxchat-mini-btn" @click="loadMessages()">重试</button>
            </div>
          </div>
          <div v-else-if="!messages.length" class="wxchat-messages-empty">
            <v-icon size="34" icon="mdi-message-text-outline" />
            <div class="wxchat-empty-title">还没有聊天记录</div>
            <div>在下方选择消息类型并输入内容即可发送；也可以点击右上角刷新。</div>
          </div>
          <template v-else>
            <div v-if="messagesError" class="wxchat-inline-error wxchat-inline-error--wide wxchat-refresh-error">
              <v-icon size="15" icon="mdi-alert-circle-outline" class="wxchat-inline-error-icon" />
              <span class="wxchat-inline-error-text">{{ messagesError }}</span>
              <button type="button" class="wxchat-mini-btn" @click="loadMessages()">重试</button>
            </div>
            <div v-if="messages.length" class="wxchat-load-older">
              <span v-if="loadingOlder"><v-icon size="14" icon="mdi-loading" class="wxchat-spin" /> 正在加载更早消息…</span>
              <button v-else-if="hasMoreMessages" type="button" class="wxchat-load-older-btn" @click="loadOlderMessages">加载更早消息</button>
              <span v-else class="wxchat-load-older-end">已到最早消息</span>
            </div>
            <template v-for="item in renderedMessages" :key="item.uid">
              <div v-if="item.showDivider" class="wxchat-time-divider"><span>{{ item.dividerLabel }}</span></div>

              <div v-if="item.kind === 'system'" class="wxchat-system">
                <span class="wxchat-type-badge wxchat-type-badge--system">系统</span>
                <span class="wxchat-system-text">{{ item.readable || '[系统消息]' }}</span>
              </div>

              <div v-else class="wxchat-msg" :class="item.isSend ? 'wxchat-msg--self' : 'wxchat-msg--other'">
                <button
                  type="button"
                  class="wxchat-avatar wxchat-avatar--sm wxchat-avatar-btn"
                  :style="avatarStyle(item.senderLabel, item.sender)"
                  :title="`查看 ${item.senderLabel} 资料（长按 @TA）`"
                  @click.stop="onAvatarClick(item)"
                  @touchstart.passive="onAvatarTouchStart(item, $event)"
                  @touchend="onAvatarTouchEnd"
                  @touchmove="onAvatarTouchEnd"
                  @contextmenu.prevent="mentionSender(item)"
                >
                  <img v-if="item.avatar && !failedAvatars.has('msg:' + item.uid)" :src="item.avatar" alt="" class="wxchat-avatar-img" @error="markAvatarFailed('msg:' + item.uid)" />
                  <template v-else>{{ initialOf(item.senderLabel) }}</template>
                </button>
                <div class="wxchat-msg-main">
                  <div class="wxchat-msg-meta">
                    <span class="wxchat-sender">{{ item.senderLabel }}</span>
                    <span v-if="item.kind !== 'quote'" class="wxchat-type-badge">{{ item.typeLabel }}</span>
                    <span v-if="item.timeLabel" class="wxchat-msg-time">{{ item.timeLabel }}</span>
                    <button
                      v-if="canRecallMessage(item)"
                      type="button"
                      class="wxchat-recall"
                      :disabled="recallingUid === item.uid"
                      :title="`撤回消息 ${item.msgId}`"
                      @click="recallMessage(item)"
                    >
                      <v-icon size="12" :icon="recallingUid === item.uid ? 'mdi-loading' : 'mdi-undo-variant'" :class="{ 'wxchat-spin': recallingUid === item.uid }" />
                      <span>撤回</span>
                    </button>
                    <button
                      type="button"
                      class="wxchat-more-btn"
                      title="消息操作（长按消息也可打开）"
                      aria-label="消息操作"
                      @click.stop="openMessageMenu(item, $event)"
                    >
                      <v-icon size="15" icon="mdi-dots-horizontal" />
                    </button>
                  </div>

                  <div
                    class="wxchat-bubble"
                    :class="[`wxchat-bubble--${item.kind}`, { 'wxchat-bubble--own': item.isSend }]"
                    @contextmenu.prevent="openMessageMenu(item, $event)"
                    @touchstart.passive="onMessageTouchStart(item, $event)"
                    @touchend="onMessageTouchEnd"
                    @touchmove="onMessageTouchEnd"
                  >
                    <!-- 自定义表情（type=47 emoji） -->
                    <template v-if="item.kind === 'emoji' && item.previewUrl && !failedImages.has(item.uid)">
                      <button
                        type="button"
                        class="wxchat-emoji-wrap"
                        title="点击查看大图"
                        @click="openLightbox(item.previewUrl)"
                      >
                        <img
                          :src="mediaSrcWithRetry(item.previewUrl, item.uid)"
                          :alt="item.typeLabel || '表情'"
                          class="wxchat-emoji-img"
                          @error="markImageFailed(item)"
                        />
                      </button>
                    </template>
                    <!-- 图片 / 视频预览 -->
                    <template v-else-if="(item.kind === 'image' || item.kind === 'video') && item.previewUrl && !failedImages.has(item.uid)">
                      <button
                        type="button"
                        class="wxchat-img-wrap"
                        :title="item.kind === 'video' ? '播放视频' : '点击查看大图'"
                        @click="item.kind === 'video' ? openVideoPlayback(item) : openLightbox(item.previewUrl)"
                      >
                        <img
                          :src="mediaSrcWithRetry(item.previewUrl, item.uid)"
                          :alt="item.typeLabel"
                          class="wxchat-img"
                          @load="onMediaLoad"
                          @error="markImageFailed(item)"
                        />
                        <span v-if="item.kind === 'video'" class="wxchat-video-badge">
                          <v-icon size="16" icon="mdi-play-circle" /> 播放视频
                        </span>
                      </button>
                    </template>
                    <div v-else-if="item.kind === 'image' || item.kind === 'video'" class="wxchat-media-placeholder">
                      <v-icon size="22" :icon="item.mediaLoading ? 'mdi-loading' : (item.kind === 'video' ? 'mdi-video-outline' : 'mdi-image-outline')" class="wxchat-media-placeholder-icon" :class="{ 'wxchat-spin': item.mediaLoading }" />
                      <div class="wxchat-media-placeholder-text">
                        <div class="wxchat-media-placeholder-title">{{ item.typeLabel }}（{{ item.mediaLoading ? '正在从手机加载…' : '暂无可用预览' }}）</div>
                        <div class="wxchat-media-path">{{ item.mediaLoading ? '手机模块正在下载/解密，请稍候' : (item.mediaText || '消息里没有可显示的地址或路径') }}</div>
                      </div>
                    </div>

                    <!-- 语音 -->
                    <div v-else-if="item.kind === 'voice'" class="wxchat-voice" role="button" tabindex="0"
                         title="点击播放语音" @click="playVoice(item)" @keydown.enter="playVoice(item)">
                      <span class="wxchat-voice-icon"><v-icon size="17" icon="mdi-volume-high" /></span>
                      <span class="wxchat-voice-dur">{{ item.duration ? item.duration + '″' : '语音' }}</span>
                      <span v-if="item.readable" class="wxchat-voice-text">{{ item.readable }}</span>
                    </div>

                    <!-- 文件 -->
                    <div
                      v-else-if="item.kind === 'file'"
                      class="wxchat-file wxchat-file--downloadable"
                      role="button"
                      tabindex="0"
                      :title="`点击下载 ${item.title || item.readable || '文件'}`"
                      @click="downloadFile(item)"
                      @keydown.enter="downloadFile(item)"
                    >
                      <span class="wxchat-file-icon"><v-icon size="20" icon="mdi-file-outline" /></span>
                      <div class="wxchat-file-body">
                        <div class="wxchat-file-title">{{ item.title || item.readable || '文件' }}</div>
                        <div v-if="item.subtitle" class="wxchat-file-sub">{{ item.subtitle }}</div>
                        <div v-if="item.mediaText && item.mediaText !== item.title" class="wxchat-media-path">{{ item.mediaText }}</div>
                      </div>
                      <span class="wxchat-file-download">
                        <v-icon size="16" :icon="item.fileLoading ? 'mdi-loading' : 'mdi-download'" :class="{ 'wxchat-spin': item.fileLoading }" />
                        <span>{{ item.fileLoading ? '下载中' : '下载' }}</span>
                      </span>
                    </div>

                    <!-- 引用 / 链接 / 卡片 -->
                    <div v-else-if="item.kind === 'quote' || item.kind === 'link' || item.kind === 'card'" class="wxchat-card">
                      <template v-if="item.kind === 'quote'">
                        <div class="wxchat-card-title">{{ item.title || item.readable || '[引用消息]' }}</div>
                      </template>
                      <template v-else>
                        <div class="wxchat-card-title">{{ item.title || item.typeLabel }}</div>
                        <div v-if="item.quoted" class="wxchat-quote-ref">
                          <span class="wxchat-quote-mark">引用</span>
                          <span class="wxchat-quote-text">{{ item.quoted }}</span>
                        </div>
                        <div v-if="item.subtitle" class="wxchat-card-sub">{{ item.subtitle }}</div>
                        <div v-if="item.mediaText" class="wxchat-card-url">{{ item.mediaText }}</div>
                      </template>
                    </div>

                    <!-- 文本 / 表情 / 其他 -->
                    <div v-else class="wxchat-text">{{ item.readable || '[空消息]' }}</div>
                  </div>
                  <div
                    v-if="item.quoted || item.quotedImageUrl"
                    class="wxchat-quote-below"
                    :class="{ 'wxchat-quote-below--own': item.isSend }"
                  >
                    <img v-if="item.quotedImageUrl" :src="item.quotedImageUrl" class="wxchat-quote-img" alt="引用图片" />
                    <span v-else class="wxchat-quote-below-text">{{ item.quoted }}</span>
                  </div>
                </div>
              </div>
            </template>
          </template>

          <button
            v-if="!atBottom && messages.length"
            type="button"
            class="wxchat-to-bottom"
            title="回到最新消息"
            @click="scrollToBottom(true)"
          >
            <v-icon size="14" icon="mdi-arrow-down" /><span>回到底部</span>
          </button>
        </div>

        <footer class="wxchat-composer">
          <div v-if="!hasApiPost" class="wxchat-composer-error">
            <v-icon size="14" icon="mdi-alert-circle-outline" />当前环境未注入 api.post，无法发送或撤回消息。
          </div>
          <div v-else-if="sendError" class="wxchat-composer-error">
            <v-icon size="14" icon="mdi-alert-circle-outline" /><span>{{ sendError }}</span>
          </div>
          <input ref="fileInputRef" type="file" class="wxchat-hidden-file" @change="onFileSelected" />
          <div v-if="replyQuote" class="wxchat-quote-bar">
            <div class="wxchat-quote-bar-main">
              <span class="wxchat-quote-bar-name">{{ replyQuote.name }}：</span>
              <span class="wxchat-quote-bar-text">{{ replyQuote.content }}</span>
            </div>
            <button type="button" class="wxchat-quote-bar-close" title="取消引用" aria-label="取消引用" @click="clearQuote">
              <v-icon size="16" icon="mdi-close" />
            </button>
          </div>
          <div v-if="attachment" class="wxchat-attachment">
            <img v-if="attachment.preview" :src="attachment.preview" alt="" class="wxchat-attachment-thumb" />
            <span v-else class="wxchat-attachment-icon"><v-icon size="18" icon="mdi-paperclip" /></span>
            <span class="wxchat-attachment-main">
              <span class="wxchat-attachment-name">{{ attachment.name }}</span>
              <span class="wxchat-attachment-sub">{{ attachment.kindLabel }} · {{ formatBytes(attachment.size) }} · 本地文件</span>
            </span>
            <button type="button" class="wxchat-attachment-remove" title="移除文件" :disabled="sending || uploading" @click="clearAttachment">
              <v-icon size="16" icon="mdi-close" />
            </button>
          </div>
          <div class="wxchat-composer-row">
            <textarea
              ref="composerInputRef"
              v-model="sendContent"
              class="wxchat-composer-input"
              :placeholder="composerPlaceholder"
              :disabled="sending || uploading"
              rows="2"
              spellcheck="false"
              @keydown="onComposerKeydown"
              @paste="onComposerPaste"
            />
            <button
              type="button"
              class="wxchat-upload-btn"
              :disabled="sending || uploading"
              title="上传文件（图片自动发图；音频自动转语音；视频/其他文件直接发送）"
              aria-label="上传文件"
              @click="pickFile"
            >
              <v-icon size="19" :icon="uploading ? 'mdi-loading' : 'mdi-paperclip'" :class="{ 'wxchat-spin': uploading }" />
            </button>
            <button
              type="button"
              class="p115-btn p115-btn--primary wxchat-send-btn"
              :disabled="!canSend"
              :title="sendButtonTitle"
              @click="sendMessage"
            >
              <v-icon v-if="!sending && !uploading" size="14" icon="mdi-send" />
              <v-icon v-else size="14" icon="mdi-loading" class="wxchat-spin" />
              <span>{{ uploading ? '上传中…' : (sending ? '发送中…' : '发送') }}</span>
            </button>
          </div>
          <div class="wxchat-composer-hint">
            <span>{{ composerHint }}</span>
            <span class="wxchat-composer-key">Enter 发送 · Shift+Enter 换行</span>
          </div>
        </footer>
      </template>

      <div v-else class="wxchat-placeholder">
        <div class="wxchat-placeholder-icon"><v-icon size="32" icon="mdi-chat-processing-outline" /></div>
        <div class="wxchat-empty-title">选择一个会话开始聊天</div>
        <div>在左侧会话列表选择会话，或输入 wxid / 群 ID 打开。发送与撤回操作会经由微信模块真实执行。</div>
      </div>
    </section>

    <!-- 消息右键/长按操作菜单 -->
    <div v-if="actionMenu.show" class="wxchat-menu-mask" @click="closeMessageMenu" @contextmenu.prevent="closeMessageMenu"></div>
    <div
      v-if="actionMenu.show"
      class="wxchat-context-menu"
      :style="{ left: actionMenu.x + 'px', top: actionMenu.y + 'px' }"
      @click.stop
    >
      <button v-if="isVoiceMessage(actionMenu.item)" type="button" class="wxchat-context-item" @click="voiceToMp3(actionMenu.item)">
        <v-icon size="16" icon="mdi-download" /><span>语音转 MP3（下载）</span>
      </button>
      <button type="button" class="wxchat-context-item" @click="setQuote(actionMenu.item)">
        <v-icon size="16" icon="mdi-format-quote-open-outline" /><span>引用</span>
      </button>
      <button type="button" class="wxchat-context-item" @click="openForwardDialog('forwardmsg', actionMenu.item)">
        <v-icon size="16" icon="mdi-forward" /><span>转发</span>
      </button>
      <button type="button" class="wxchat-context-item" @click="copyMessage(actionMenu.item)">
        <v-icon size="16" icon="mdi-content-copy" /><span>复制文本</span>
      </button>
      <button type="button" class="wxchat-context-item" @click="copyMsgId(actionMenu.item)">
        <v-icon size="16" icon="mdi-identifier" /><span>复制 msgId</span>
      </button>
    </div>

    <!-- 发送者资料 -->
    <div v-if="profile.show" class="wxchat-modal-mask" @click="profile.show = false">
      <div class="wxchat-profile-card" @click.stop>
        <div class="wxchat-profile-head">
          <span class="wxchat-avatar wxchat-avatar--lg" :style="avatarStyle(profile.name, profile.sender)">
            <img v-if="profile.avatar && !failedAvatars.has('profile:' + profile.sender)" :src="profile.avatar" alt="" class="wxchat-avatar-img" @error="markAvatarFailed('profile:' + profile.sender)" />
            <template v-else>{{ initialOf(profile.name) }}</template>
          </span>
          <div class="wxchat-profile-title">
            <div class="wxchat-profile-name">{{ profile.name || '未知用户' }}</div>
            <div class="wxchat-profile-sub">{{ profile.isSelf ? '我（bot 账号）' : (profile.isGroup ? '群成员' : '聊天对象') }}</div>
          </div>
          <button type="button" class="wxchat-modal-close" title="关闭" @click="profile.show = false"><v-icon size="18" icon="mdi-close" /></button>
        </div>
        <div class="wxchat-profile-rows">
          <div class="wxchat-profile-row"><span>wxid</span><code>{{ profile.sender || '（微信未返回）' }}</code></div>
          <div class="wxchat-profile-row"><span>{{ profile.isGroup ? '群昵称' : '显示昵称' }}</span><span>{{ profile.isGroup ? (profile.groupNickname || profile.name || '-') : (profile.remark || profile.wechatNickname || profile.name || '-') }}</span></div>
          <div class="wxchat-profile-row"><span>微信昵称</span><span>{{ profile.loading ? '读取中…' : (profile.wechatNickname || '-') }}</span></div>
          <div class="wxchat-profile-row"><span>备注</span><span>{{ profile.loading ? '读取中…' : (profile.remark || '-') }}</span></div>
          <div class="wxchat-profile-row"><span>微信号</span><span>{{ profile.loading ? '读取中…' : (profile.alias || '-') }}</span></div>
          <div class="wxchat-profile-row"><span>来源</span><span>{{ profile.loading ? '读取中…' : (profile.source || '-') }}</span></div>
          <div v-if="profile.domainList" class="wxchat-profile-row"><span>域名</span><span>{{ profile.domainList }}</span></div>
          <div v-if="profile.email" class="wxchat-profile-row"><span>邮箱</span><span>{{ profile.email }}</span></div>
          <div v-if="profile.mobile" class="wxchat-profile-row"><span>手机</span><span>{{ profile.mobile }}</span></div>
          <div class="wxchat-profile-row"><span>所在会话</span><span>{{ profile.roomName || profile.roomId }}</span></div>
          <div class="wxchat-profile-row"><span>会话类型</span><span>{{ profile.isGroup ? '群聊' : '私聊' }}</span></div>
        </div>
        <div class="wxchat-profile-actions">
          <button v-if="profile.isGroup && !profile.isSelf" type="button" class="p115-btn p115-btn--primary p115-btn--sm" @click="mentionProfile">@TA</button>
          <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" :disabled="!profile.sender" @click="copyText(profile.sender)">复制 wxid</button>
          <button type="button" class="p115-btn p115-btn--primary p115-btn--sm" @click="profile.show = false">关闭</button>
        </div>
      </div>
    </div>

    <!-- 选择转发目标 -->
    <div v-if="forwardDialog.show" class="wxchat-modal-mask" @click="closeForwardDialog">
      <div class="wxchat-forward-card" @click.stop>
        <div class="wxchat-profile-head">
          <span class="wxchat-avatar wxchat-avatar--sm" :style="avatarStyle(forwardDialog.kind === 'forwardquote' ? '引用转发' : '转发', '')">{{ forwardDialog.kind === 'forwardquote' ? '引' : '转' }}</span>
          <div class="wxchat-profile-title">
            <div class="wxchat-profile-name">{{ forwardDialog.kind === 'forwardquote' ? '引用转发到…' : '转发消息到…' }}</div>
            <div class="wxchat-profile-sub">选择会话，或直接输入 wxid / 群 ID</div>
          </div>
          <button type="button" class="wxchat-modal-close" title="关闭" @click="closeForwardDialog"><v-icon size="18" icon="mdi-close" /></button>
        </div>
        <input v-model="forwardDialog.query" type="text" class="wxchat-search-input wxchat-forward-search" placeholder="搜索会话名称 / ID" />
        <div class="wxchat-forward-list">
          <button
            v-for="room in filteredForwardRooms"
            :key="room.id"
            type="button"
            class="wxchat-forward-room"
            :class="{ 'wxchat-forward-room--active': forwardDialog.target === room.id }"
            @click="forwardDialog.target = room.id"
          >
            <span class="wxchat-avatar wxchat-avatar--sm" :style="avatarStyle(room.name, room.id)">{{ initialOf(room.name || room.id) }}</span>
            <span class="wxchat-forward-room-text">
              <span class="wxchat-forward-room-name">{{ room.name || room.id }}</span>
              <span class="wxchat-forward-room-id">{{ room.id }}</span>
            </span>
          </button>
          <div v-if="!filteredForwardRooms.length" class="wxchat-list-state">没有匹配会话，可直接在下方输入目标 id</div>
        </div>
        <input v-model="forwardDialog.target" type="text" class="wxchat-search-input wxchat-forward-target" placeholder="目标会话 id（wxid_xxx / xxx@chatroom / filehelper）" />
        <div class="wxchat-profile-actions">
          <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" @click="closeForwardDialog">取消</button>
          <button type="button" class="p115-btn p115-btn--primary p115-btn--sm" :disabled="!forwardDialog.target.trim() || forwardDialog._sending" @click="submitForward">
            <v-icon v-if="forwardDialog._sending" size="14" icon="mdi-loading" class="wxchat-spin" /><span>确认转发</span>
          </button>
        </div>
      </div>
    </div>

    <!-- 视频播放 -->
    <div v-if="videoModal.show" class="wxchat-video-mask" @click="closeVideoPlayback">
      <div class="wxchat-video-box" @click.stop>
        <div class="wxchat-video-head">
          <span class="wxchat-video-title">{{ videoModal.title || '视频' }}</span>
          <button type="button" class="wxchat-modal-close" title="关闭" @click="closeVideoPlayback"><v-icon size="18" icon="mdi-close" /></button>
        </div>
        <div v-if="videoModal.error" class="wxchat-video-error">
          <v-icon size="22" icon="mdi-alert-circle-outline" /><span>{{ videoModal.error }}</span>
        </div>
        <div v-else-if="!videoModal.url" class="wxchat-video-loading">
          <v-icon size="26" icon="mdi-loading" class="wxchat-spin" />
          <span>正在从手机获取视频文件，请稍候…</span>
        </div>
        <video
          v-else
          :src="videoModal.url"
          class="wxchat-video-player"
          controls
          autoplay
          playsinline
          @error="onVideoError"
        ></video>
      </div>
    </div>

    <!-- 图片大图预览 -->
    <div v-if="lightboxUrl" class="wxchat-lightbox" title="点击关闭" @click="lightboxUrl = ''">
      <button type="button" class="wxchat-lightbox-close" title="关闭预览" @click.stop="lightboxUrl = ''">
        <v-icon size="20" icon="mdi-close" />
      </button>
      <img :src="lightboxUrl" alt="图片预览" class="wxchat-lightbox-img" @click.stop />
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'

const props = defineProps({
  api: { type: [Object, Function], default: null },
  pluginId: { type: String, default: 'WxMovieBot' },
})
const emit = defineEmits(['send', 'recall'])

const PLUGIN_ID = computed(() => props.pluginId || 'WxMovieBot')
const hasApiGet = computed(() => !!(props.api && typeof props.api.get === 'function'))
const hasApiPost = computed(() => !!(props.api && typeof props.api.post === 'function'))

/* ------------------------------------------------------------------ */
/* 基础状态                                                             */
/* ------------------------------------------------------------------ */
const rooms = ref([])
const roomsLoading = ref(false)
const markingRead = ref(false)
const roomsError = ref('')
const roomsNotice = ref('')
const roomQuery = ref('')

const activeRoomId = ref('')
const activeRoomSnapshot = ref(null)
const talkerInput = ref('')

const messages = ref([])
const messagesLoading = ref(false)
const messagesError = ref('')
const hasMoreMessages = ref(true)
const loadingOlder = ref(false)
const olderError = ref('')
const roomMessageCache = new Map()
const ROOMS_STORAGE_KEY = 'wxchat_rooms_v1'
const ACTIVE_ROOM_STORAGE_KEY = 'wxchat_active_room_v1'
const MSG_STORAGE_PREFIX = 'wxchat_msgs_v1:'
function readStoredJson(key) {
  try {
    const raw = window.localStorage.getItem(key)
    return raw ? JSON.parse(raw) : null
  } catch (e) { return null }
}
function writeStoredJson(key, value) {
  try { window.localStorage.setItem(key, JSON.stringify(value)) } catch (e) { /* ignore quota */ }
}
function rememberRoomMessages(roomId, list, hasMore) {
  if (!roomId) return
  const messagesCopy = Array.isArray(list) ? [...list] : []
  roomMessageCache.set(roomId, { messages: messagesCopy, hasMore: Boolean(hasMore), ts: Date.now() })
  writeStoredJson(MSG_STORAGE_PREFIX + roomId, { messages: messagesCopy.slice(-100), hasMore: Boolean(hasMore), ts: Date.now() })
}
function readStoredRoomMessages(roomId) {
  if (!roomId) return null
  const data = readStoredJson(MSG_STORAGE_PREFIX + roomId)
  if (!data || !Array.isArray(data.messages) || !data.messages.length) return null
  return data
}
const dragOver = ref(false)
const MESSAGE_PAGE_SIZE = 100
const failedImages = reactive(new Set())
const imageRetries = reactive({})
const failedAvatars = reactive(new Set())
const avatarUrls = reactive({})
const mediaUrls = reactive({})
const mediaLoading = reactive(new Set())
const mediaFailed = reactive(new Set())
const fileLoading = reactive(new Set())
let pollTimer = null
let pollBusy = false
let roomsTimer = null
let roomsPollBusy = false
const recallingUid = ref('')
let msgSeq = 0

const messageListRef = ref(null)
const atBottom = ref(true)

const sendKind = ref('text')
const sendContent = ref('')
const sending = ref(false)
const sendError = ref('')

const lightboxUrl = ref('')
const videoModal = reactive({ show: false, room: '', msgId: '', url: '', loading: false, error: '', title: '' })
let videoSeq = 0
const fileInputRef = ref(null)
const composerInputRef = ref(null)
const replyQuote = ref(null)
const attachment = ref(null)
const uploading = ref(false)

const actionMenu = reactive({ show: false, x: 0, y: 0, item: null })
const profile = reactive({ show: false, name: '', sender: '', senderName: '', wechatNickname: '', remark: '', alias: '', groupNickname: '', roomName: '', roomId: '', isGroup: false, isSelf: false, avatar: '', loading: false, source: '', verifyFlag: 0, domainList: '', labels: '', email: '', mobile: '', uin: '' })
const forwardDialog = reactive({ show: false, kind: '', item: null, target: '', query: '', _sending: false })
let longPressTimer = null
let avatarPressTimer = null
let avatarLongPressed = false

const toast = reactive({ show: false, text: '', type: 'info' })
let toastTimer = null

const SEND_KINDS = [
  {
    value: 'text', label: '文本',
    placeholder: '输入要发送的文本，支持多行…',
    hint: '文本会原样通过微信发送到当前会话。',
  },
  {
    value: 'image', label: '图片',
    placeholder: '图片 URL 或手机本地路径，例如 https://…/a.jpg 或 /sdcard/DCIM/a.jpg',
    hint: '服务端入队 kind=image，模块读取/下载后发送图片。',
  },
  {
    value: 'voice', label: '语音',
    placeholder: '语音音频 URL 或手机本地路径（服务端会先转码为微信语音）',
    hint: '服务端先转码为 SILK 语音条再发送。',
  },
  {
    value: 'video', label: '视频',
    placeholder: '视频 URL 或手机本地路径（建议 mp4 直链）',
    hint: '服务端入队 kind=video，模块读取/下载后发送视频。',
  },
  {
    value: 'file', label: '文件',
    placeholder: '文件本地路径 / http(s) URL，或微信文件卡片 XML（如 /sdcard/Download/a.pdf）',
    hint: '服务端入队 kind=file：本地路径/URL 由模块构造文件消息发送；也兼容旧文件卡片 XML。',
  },
  {
    value: 'filevoice', label: '文件转语音',
    placeholder: '文件卡片 XML、音频本地路径/URL，或源文件消息 msgId',
    hint: '服务端入队 kind=filevoice：把文件/音频转为微信语音发送到当前会话。',
  },
]

const composerMeta = computed(() => SEND_KINDS.find((k) => k.value === sendKind.value) || SEND_KINDS[0])

/* ------------------------------------------------------------------ */
/* 工具函数                                                             */
/* ------------------------------------------------------------------ */
function errMessage(e) {
  if (!e) return '未知错误'
  if (typeof e === 'string') return e
  return e.message || e.msg || e.response?.data?.message || String(e)
}

function showToast(text, type = 'info') {
  if (toastTimer) clearTimeout(toastTimer)
  toast.text = text
  toast.type = type
  toast.show = true
  toastTimer = setTimeout(() => { toast.show = false }, type === 'error' ? 4200 : 2600)
}

function checkStatus(res) {
  if (res && typeof res === 'object' && !Array.isArray(res)) {
    if (res.success === false) throw new Error(res.message || res.msg || '操作失败')
    if (res.code !== undefined && res.code !== null && res.code !== 0 && res.code !== 200) {
      throw new Error(res.msg || res.message || `请求失败（code ${res.code}）`)
    }
  }
  return res
}

function unwrapData(res) {
  const checked = checkStatus(res)
  if (checked && typeof checked === 'object' && !Array.isArray(checked)) {
    if ('data' in checked && checked.data !== null && checked.data !== undefined
      && !('rooms' in checked) && !('messages' in checked)) {
      return checked.data
    }
  }
  return checked
}

async function apiGet(path) {
  if (!hasApiGet.value) throw new Error('当前环境未注入 api.get')
  return await props.api.get(path)
}

async function apiPost(path, body) {
  if (!hasApiPost.value) throw new Error('当前环境未注入 api.post')
  return await props.api.post(path, body)
}

function clipText(s, max = 400) {
  const str = String(s ?? '')
  return str.length > max ? str.slice(0, max) + '…' : str
}

function pad2(n) {
  return n < 10 ? '0' + n : String(n)
}

function parseTimestamp(v) {
  if (v === null || v === undefined || v === '') return 0
  let n
  if (typeof v === 'number') {
    n = v
  } else {
    const s = String(v).trim()
    if (!s) return 0
    if (/^\d+(\.\d+)?$/.test(s)) n = Number(s)
    else {
      const t = Date.parse(s)
      return Number.isNaN(t) ? 0 : t
    }
  }
  if (!Number.isFinite(n) || n <= 0) return 0
  // 秒级时间戳转毫秒
  if (n < 1e11) n = n * 1000
  return Math.round(n)
}

function startOfDay(d) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
}

function formatDateTime(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const diffDays = Math.round((startOfDay(now) - startOfDay(d)) / 86400000)
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  if (diffDays === 0) return `今天 ${hm}`
  if (diffDays === 1) return `昨天 ${hm}`
  if (d.getFullYear() === now.getFullYear()) return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
}

function formatClock(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  if (startOfDay(now) === startOfDay(d)) return hm
  if (d.getFullYear() === now.getFullYear()) return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
function formatRoomTime(raw, ts) {
  if (ts) {
    const d = new Date(ts)
    const now = new Date()
    const diffDays = Math.round((startOfDay(now) - startOfDay(d)) / 86400000)
    if (diffDays === 0) return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
    if (diffDays === 1) return '昨天'
    if (diffDays > 1 && diffDays < 7) return WEEKDAYS[d.getDay()]
    if (d.getFullYear() === now.getFullYear()) return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
  }
  const s = String(raw ?? '').trim()
  if (!s) return ''
  return s.length > 16 ? s.slice(0, 16) : s
}

function lookXml(s) {
  return /^\s*</.test(String(s || '')) && /<(msg|appmsg|sysmsg|img|voicemsg|videomsg|emoji)\b/i.test(String(s || ''))
}

function decodeXml(raw) {
  return String(raw ?? '')
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
}

function cleanXmlText(raw) {
  let s = decodeXml(raw)
  s = s
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<[^>]+>/g, ' ')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/[ \t]{2,}/g, ' ')
    .trim()
  return s
}

function matchTag(content, tag) {
  const re = new RegExp(`<${tag}(?:\\s[^>]*)?>([\\s\\S]*?)<\\/${tag}>`, 'i')
  const m = String(content || '').match(re)
  return m ? m[1] : ''
}

function attrValue(content, attr) {
  const re = new RegExp(`\\b${attr}\\s*=\\s*"([^"]*)"`, 'i')
  const m = String(content || '').match(re)
  return m ? decodeXml(m[1]).trim() : ''
}

function firstAttr(content, attrs) {
  for (const a of attrs) {
    const v = attrValue(content, a)
    if (v) return v
  }
  return ''
}

function isPreviewableImageUrl(u) {
  if (!u) return false
  if (/^(https?:\/\/|data:image\/|blob:|\/\/)/i.test(u)) return true
  if (u.startsWith('/') && !/^\/(storage|sdcard|data|mnt|var\/mobile)\b/i.test(u)) return true
  return false
}

function summarizeReferContent(raw) {
  const s = String(raw || '').trim()
  if (!s) return ''
  if (!lookXml(s)) return cleanXmlText(s)
  if (/<img[\s>]/i.test(s)) return '[图片]'
  if (/<voicemsg[\s>]/i.test(s)) return '[语音]'
  if (/<videomsg[\s>]/i.test(s)) return '[视频]'
  if (/<emoji[\s>]/i.test(s)) return '[表情]'
  if (/<appmsg[\s>]/i.test(s)) {
    const t = Number(cleanXmlText(matchTag(s, 'type')) || 0)
    const ti = cleanXmlText(matchTag(s, 'title'))
    if (t === 6) return ti ? `[文件] ${ti}` : '[文件]'
    if (ti) return ti
    if (t === 57) return '[引用]'
    if (t === 5) return '[链接]'
    return '[卡片消息]'
  }
  return cleanXmlText(matchTag(s, 'content') || matchTag(s, 'title') || matchTag(s, 'replacemsg') || s)
}

/* ------------------------------------------------------------------ */
/* 消息类型判定 / 可读内容构建                                           */
/* ------------------------------------------------------------------ */
const KIND_LABELS = {
  text: '文本',
  image: '图片',
  voice: '语音',
  video: '视频',
  file: '文件',
  quote: '引用',
  link: '链接',
  card: '卡片',
  emoji: '表情',
  system: '系统',
}

const KIND_ALIASES = {
  text: 'text', string: 'text', txt: 'text', '1': 'text', '文本': 'text', '文字': 'text',
  image: 'image', img: 'image', picture: 'image', pic: 'image', '3': 'image', '图片': 'image',
  voice: 'voice', audio: 'voice', '34': 'voice', '语音': 'voice',
  video: 'video', '43': 'video', '视频': 'video',
  file: 'file', '6': 'file', '文件': 'file',
  quote: 'quote', refer: 'quote', reply: 'quote', '57': 'quote', '引用': 'quote',
  link: 'link', url: 'link', '5': 'link', '链接': 'link',
  card: 'card', appmsg: 'card', share: 'card', '卡片': 'card',
  emoji: 'emoji', sticker: 'emoji', '47': 'emoji', '表情': 'emoji',
  system: 'system', sys: 'system', '10000': 'system', '10002': 'system', '系统': 'system',
  mini: 'card', miniprogram: 'card', '小程序': 'card', music: 'link', '音乐': 'link',
  videochannel: 'card', '视频号': 'card', '聊天记录': 'card', '转发': 'card',
  forward: 'card', forwardmsg: 'card', chatrecord: 'card', redpacket: 'card',
  transfer: 'card', location: 'card', contact: 'card', '位置': 'card', '名片': 'card',
  '红包': 'card', '转账': 'card',
}

function normalizeKindHint(v) {
  if (v === null || v === undefined) return ''
  const s = String(v).trim().toLowerCase()
  if (!s) return ''
  if (KIND_ALIASES[s]) return KIND_ALIASES[s]
  if (s.includes('voice') || s.includes('audio')) return 'voice'
  if (s.includes('video')) return 'video'
  if (s.includes('image') || s.includes('img') || s.includes('pic')) return 'image'
  if (s.includes('file')) return 'file'
  if (s.includes('quote') || s.includes('refer')) return 'quote'
  if (s.includes('link')) return 'link'
  if (s.includes('sys')) return 'system'
  if (s.includes('emoji') || s.includes('sticker')) return 'emoji'
  if (s.includes('text')) return 'text'
  if (s.includes('card') || s.includes('appmsg')) return 'card'
  return ''
}

function detectAppmsgKind(content, typeNameHint = '') {
  const t = Number(cleanXmlText(matchTag(content, 'type')) || 0)
  if (t === 57) return ['quote', '引用']
  if (t === 6) return ['file', '文件']
  if (t === 5) return ['link', '链接']
  if (t === 3) return ['link', '音乐']
  if (t === 19) return ['card', '聊天记录']
  if (t === 33 || t === 36) return ['card', '小程序']
  if (t === 51 || t === 40 || t === 63) return ['card', '视频号']
  if (t === 2000) return ['card', '转账']
  if (t === 2001) return ['card', '红包']
  return ['card', typeNameHint || '卡片/分享']
}

function detectKind(m) {
  const hint = normalizeKindHint(m.kindHint)
  if (hint) {
    if (hint === 'card' && /<appmsg[\s>]/i.test(m.content || '')) {
      return detectAppmsgKind(m.content, m.typeNameHint || '卡片/分享')
    }
    return [hint, m.typeNameHint || KIND_LABELS[hint] || hint]
  }

  const t = String(m.type ?? '').trim().toLowerCase()
  if (t) {
    if (/^\d+$/.test(t)) {
      const n = Number(t)
      if (n === 1) return ['text', '文本']
      if (n === 3) return ['image', '图片']
      if (n === 34) return ['voice', '语音']
      if (n === 43) return ['video', '视频']
      if (n === 47) return ['emoji', '表情']
      if (n === 48) return ['card', '位置']
      if (n === 42) return ['card', '名片']
      if (n === 49) return detectAppmsgKind(m.content, m.typeNameHint)
      if (n === 10000 || n === 10002) return ['system', '系统']
    } else {
      const h = normalizeKindHint(t)
      if (h) return [h, m.typeNameHint || KIND_LABELS[h] || h]
    }
  }

  const content = m.content || ''
  if (/<appmsg[\s>]/i.test(content)) return detectAppmsgKind(content, m.typeNameHint)
  if (/<sysmsg[\s>]/i.test(content)) return ['system', '系统']
  if (/<img[\s>]/i.test(content)) return ['image', '图片']
  if (/<voicemsg[\s>]/i.test(content)) return ['voice', '语音']
  if (/<videomsg[\s>]/i.test(content)) return ['video', '视频']
  if (/<emoji[\s>]/i.test(content)) return ['emoji', '表情']
  if (m.typeNameHint) return ['other', m.typeNameHint]
  return ['text', '文本']
}

const WECHAT_EMOJI = {
  '微笑': '😊', '撇嘴': '😒', '色': '😍', '发呆': '😳', '得意': '😎', '流泪': '😭', '害羞': '😳',
  '闭嘴': '😶', '睡': '😴', '大哭': '😭', '尴尬': '😅', '发怒': '😡', '调皮': '😜', '呲牙': '😁',
  '惊讶': '😲', '难过': '😞', '酷': '😎', '冷汗': '😰', '抓狂': '😱', '吐': '🤮', '偷笑': '🤭',
  '愉快': '😄', '白眼': '🙄', '傲慢': '😤', '饥饿': '😋', '困': '😪', '惊恐': '😨', '流汗': '😓',
  '憨笑': '😄', '悠闲': '😌', '奋斗': '😤', '咒骂': '🤬', '疑问': '❓', '嘘': '🤫', '晕': '😵',
  '折磨': '😖', '衰': '😩', '骷髅': '☠️', '敲打': '👊', '再见': '👋', '擦汗': '😓', '抠鼻': '👃',
  '鼓掌': '👏', '糗大了': '😅', '坏笑': '😏', '左哼哼': '😤', '右哼哼': '😤', '哈欠': '🥱',
  '鄙视': '😒', '委屈': '🥺', '快哭了': '😢', '阴险': '😈', '亲亲': '😘', '吓': '😱', '可怜': '🥺',
  '菜刀': '🔪', '西瓜': '🍉', '啤酒': '🍺', '篮球': '🏀', '乒乓': '🏓', '咖啡': '☕', '饭': '🍚',
  '猪头': '🐷', '玫瑰': '🌹', '凋谢': '🥀', '嘴唇': '👄', '爱心': '❤️', '心碎': '💔', '蛋糕': '🎂',
  '闪电': '⚡', '炸弹': '💣', '刀': '🔪', '足球': '⚽', '瓢虫': '🐞', '便便': '💩', '月亮': '🌙',
  '太阳': '☀️', '礼物': '🎁', '拥抱': '🤗', '强': '👍', '弱': '👎', '握手': '🤝', '胜利': '✌️',
  '抱拳': '🙏', '勾引': '👉', '拳头': '👊', '差劲': '👎', '爱你': '😘', 'NO': '🙅', 'OK': '👌',
  '爱情': '💑', '飞吻': '😘', '跳跳': '🕺', '发抖': '🥶', '怄火': '😤', '转圈': '💫', '磕头': '🙇',
  '回头': '🔙', '投降': '🏳️', '激动': '🤩', '乱舞': '💃', '献吻': '😘', '左太极': '☯️', '右太极': '☯️',
  '嘿哈': '😄', '旺财': '🐶', '捂脸': '🤦', '奸笑': '😏', '机智': '🧐', '皱眉': '😣', '耶': '✌️', '吃瓜': '🍉',
  '加油': '💪', '汗': '😓', '天啊': '😱', 'Emm': '🤔', '社会社会': '😎', '旺柴': '🐶', '好的': '👌',
  '打脸': '🤕', '哇': '😮', '666': '👍', '让我看看': '👀', '叹气': '😮‍💨', '苦涩': '😭', '裂开': '🤯',
}

function replaceWechatEmoji(text) {
  const raw = String(text || '')
  if (!raw || raw.indexOf('[') < 0) return raw
  return raw.replace(/\[([^\[\]\n]{1,16})\]/g, (whole, name) => WECHAT_EMOJI[name] || whole)
}

function describeMessage(m) {
  const [kind, typeLabel] = detectKind(m)
  const content = m.content || ''
  const backendText = (m.backendText || '').trim()
  const xml = lookXml(content)
  const plain = !xml ? content.trim() : ''
  const xmlTitle = xml ? cleanXmlText(matchTag(content, 'title')) : ''
  const xmlDes = xml ? cleanXmlText(matchTag(content, 'des')) : ''
  let xmlUrl = xml ? cleanXmlText(matchTag(content, 'url')) : ''
  if (!xmlUrl && xml) xmlUrl = firstAttr(content, ['url', 'cdnurl'])

  let readable = ''
  let title = ''
  let subtitle = ''
  let quoted = String(m.quotedFromBackend || '').trim()
  let mediaText = ''
  let previewUrl = ''
  let duration = ''

  // 引用内容（appmsg/refermsg）
  if (xml) {
    const referRaw = matchTag(content, 'refermsg')
    if (referRaw) {
      const refName = cleanXmlText(matchTag(referRaw, 'displayname')) || cleanXmlText(matchTag(referRaw, 'fromusr'))
      const refBody = summarizeReferContent(matchTag(referRaw, 'content')) || cleanXmlText(matchTag(referRaw, 'title'))
      if (refName && refBody) quoted = clipText(`${refName}：${refBody}`, 360)
      else if (refBody || refName) quoted = clipText(refBody || refName, 360)
    }
  }

  if (kind === 'system') {
    readable = backendText
      || (xml ? cleanXmlText(matchTag(content, 'replacemsg') || matchTag(content, 'content')) : '')
      || (xml ? cleanXmlText(content) : content)
      || '[系统消息]'
  } else if (kind === 'image') {
    const attrSrc = xml
      ? firstAttr(content, ['cdnbigimgurl', 'url', 'cdnmidimgurl', 'src', 'cdnthumburl', 'thumburl'])
      : ''
    const candidates = [
      m.image,
      m.url && isPreviewableImageUrl(m.url) ? m.url : '',
      attrSrc,
      isPreviewableImageUrl(plain) ? plain : '',
      isPreviewableImageUrl(backendText) ? backendText : '',
    ]
    const preview = candidates.find((u) => isPreviewableImageUrl(u)) || ''
    previewUrl = preview
    mediaText = clipText(m.image || attrSrc || (m.url && isPreviewableImageUrl(m.url) ? m.url : '') || plain || backendText || '')
    readable = clipText(plain || backendText || attrSrc || m.image || '')
  } else if (kind === 'video') {
    const attrSrc = xml
      ? firstAttr(content, ['cdnthumburl', 'thumburl', 'cdnbigimgurl', 'url', 'cdnmidimgurl', 'src'])
      : ''
    const candidates = [
      m.image,
      m.url && isPreviewableImageUrl(m.url) ? m.url : '',
      attrSrc,
      isPreviewableImageUrl(plain) ? plain : '',
      isPreviewableImageUrl(backendText) ? backendText : '',
    ]
    previewUrl = candidates.find((u) => isPreviewableImageUrl(u)) || ''
    mediaText = clipText(m.image || attrSrc || (m.url && isPreviewableImageUrl(m.url) ? m.url : '') || plain || backendText || '')
    readable = clipText(plain || backendText || xmlTitle || mediaText)
  } else if (kind === 'voice') {
    const lenRaw = xml
      ? (attrValue(content, 'voicelength') || cleanXmlText(matchTag(content, 'voicelength')) || attrValue(content, 'length') || cleanXmlText(matchTag(content, 'length')))
      : ''
    const lenNum = Number(lenRaw)
    if (Number.isFinite(lenNum) && lenNum > 0) {
      duration = lenNum >= 1000 ? Math.max(1, Math.round(lenNum / 1000)) : Math.max(1, Math.round(lenNum))
    }
    const attrSrc = xml ? firstAttr(content, ['url', 'cdnurl', 'src']) : ''
    mediaText = clipText(m.url || attrSrc || plain || '')
    readable = clipText(backendText || mediaText || xmlTitle || xmlDes || '')
  } else if (kind === 'file') {
    title = clipText(xmlTitle || backendText || (xml ? '' : plain) || '文件', 180)
    subtitle = clipText(xmlDes || '', 180)
    mediaText = clipText(xmlUrl || m.url || '')
    readable = title
  } else if (kind === 'quote') {
    title = clipText(xmlTitle || backendText || '', 400)
    subtitle = clipText(xmlDes || '', 200)
    mediaText = clipText(xmlUrl || m.url || '', 300)
    readable = title || '[引用消息]'
  } else if (kind === 'link') {
    title = clipText(xmlTitle || backendText || '链接', 200)
    subtitle = clipText(xmlDes || '', 200)
    mediaText = clipText(xmlUrl || m.url || '', 300)
    readable = title
  } else if (kind === 'card') {
    title = clipText(xmlTitle || backendText || typeLabel, 200)
    subtitle = clipText(xmlDes || '', 200)
    mediaText = clipText(xmlUrl || m.url || '', 300)
    readable = title
  } else if (kind === 'emoji') {
    const emojiSrc = String(m.emojiUrl || m.emoji_url || '').trim()
    if (emojiSrc) previewUrl = emojiSrc
    readable = backendText || plain || xmlTitle || (xml ? cleanXmlText(content) : '') || '[表情]'
  } else if (kind === 'text' || kind === 'other') {
    readable = backendText || plain || (xml ? (xmlTitle || xmlDes || cleanXmlText(content)) : '') || (kind === 'other' ? `[${typeLabel}]` : '')
  } else {
    readable = backendText || plain || (xml ? (xmlTitle || xmlDes || cleanXmlText(content)) : '')
  }

  return {
    kind,
    typeLabel,
    readable: replaceWechatEmoji(clipText(readable, 4000)),
    title: replaceWechatEmoji(title),
    subtitle: replaceWechatEmoji(subtitle),
    quoted: replaceWechatEmoji(quoted),
    mediaText: replaceWechatEmoji(mediaText),
    previewUrl,
    duration,
  }
}

/* ------------------------------------------------------------------ */
/* 会话归一化                                                           */
/* ------------------------------------------------------------------ */
function previewText(raw) {
  if (raw === null || raw === undefined) return ''
  let s = String(raw).trim()
  if (!s) return ''
  if (lookXml(s)) {
    const [kind] = detectKind({ type: '', kindHint: '', typeNameHint: '', content: s })
    const title = cleanXmlText(matchTag(s, 'title') || matchTag(s, 'des') || matchTag(s, 'replacemsg') || matchTag(s, 'content'))
    if (title) return clipText(title, 140)
    if (kind === 'image') return '[图片]'
    if (kind === 'voice') return '[语音]'
    if (kind === 'video') return '[视频]'
    if (kind === 'emoji') return '[表情]'
    if (kind === 'file') return '[文件]'
    if (kind === 'quote') return '[引用]'
    if (kind === 'link') return '[链接]'
    if (kind === 'system') return '[系统消息]'
    return '[卡片消息]'
  }
  return clipText(replaceWechatEmoji(s.replace(/\s+/g, ' ').trim()), 140)
}

function isGroupRoom(room) {
  if (!room) return false
  const t = String(room.type ?? '').trim().toLowerCase()
  return t === '2' || t === 'group' || t === 'chatroom' || room.isGroup === true || /@chatroom$/i.test(String(room.id || ''))
}

function normalizeRoom(raw, idx) {
  if (!raw || typeof raw !== 'object') return null
  const id = String(raw.id ?? raw.username ?? raw.talker ?? raw.wxid ?? raw.roomId ?? raw.chatroom ?? '').trim()
  if (!id) return null
  const name = String(raw.name ?? raw.nickname ?? raw.remark ?? raw.displayName ?? raw.title ?? id).trim() || id
  const rawType = raw.type ?? raw.roomType ?? ''
  const lastTimeRaw = raw.lastTime ?? raw.last_time ?? raw.time ?? raw.timestamp ?? raw.lastMsgTime ?? ''
  const lastTs = parseTimestamp(lastTimeRaw)
  const rawPreview = raw.lastPreview ?? raw.last_preview ?? raw.preview ?? raw.lastMessage ?? raw.summary ?? raw.content ?? ''
  const avatar = String(raw.avatar ?? raw.avatarUrl ?? raw.headimgurl ?? raw.headImgUrl ?? '').trim()
  return {
    id,
    name,
    type: rawType === '' ? (isGroupRoom({ id, type: '' }) ? '2' : '1') : rawType,
    isGroup: isGroupRoom({ id, type: rawType }),
    lastTime: lastTimeRaw,
    lastTs,
    lastTimeLabel: formatRoomTime(lastTimeRaw, lastTs),
    lastPreview: previewText(rawPreview),
    avatar,
    _idx: idx,
  }
}

function normalizeMessage(raw, idx) {
  const m = (raw && typeof raw === 'object') ? raw : { content: raw === null || raw === undefined ? '' : String(raw) }
  const rawMsgId = m.msgId ?? m.msgid ?? m.msg_id ?? m.msgSvrId ?? m.svrId ?? m.id ?? m.localId ?? ''
  const msgId = rawMsgId === null || rawMsgId === undefined ? '' : rawMsgId
  const isSendRaw = m.isSend ?? m.is_send ?? m.send ?? 0
  const isSend = isSendRaw === true || isSendRaw === 1 || isSendRaw === '1' || isSendRaw === 'true'
  const ts = parseTimestamp(m.createTime ?? m.create_time ?? m.time ?? m.timestamp ?? m.createTimeMs ?? 0)

  let content = m.content !== null && m.content !== undefined
    ? String(m.content)
    : (m.text !== null && m.text !== undefined ? String(m.text) : '')
  let sender = m.sender !== null && m.sender !== undefined
    ? String(m.sender)
    : (m.from !== null && m.from !== undefined ? String(m.from) : (m.senderId !== null && m.senderId !== undefined ? String(m.senderId) : ''))
  let senderName = m.senderName !== null && m.senderName !== undefined
    ? String(m.senderName)
    : (m.sender_name !== null && m.sender_name !== undefined
      ? String(m.sender_name)
      : (m.nickname !== null && m.nickname !== undefined ? String(m.nickname) : (m.name !== null && m.name !== undefined ? String(m.name) : '')))

  // 兼容群聊 content 形如 "wxid_xxx:\n正文" 的情况
  if (content) {
    const prefix = /^(wxid_[A-Za-z0-9_.-]+):\r?\n/.exec(content)
    if (prefix && (!sender || sender === prefix[1])) {
      sender = prefix[1]
      content = content.slice(prefix[0].length)
    }
  }

  const avatar = String(m.avatar ?? m.avatarUrl ?? m.headimgurl ?? '').trim()
  const imageRaw = m.image ?? m.imageUrl ?? m.img ?? m.thumb ?? ''
  const image = typeof imageRaw === 'string' ? imageRaw.trim() : ''
  const urlRaw = m.url ?? ''
  const url = typeof urlRaw === 'string' ? urlRaw.trim() : ''
  const backendText = m.text !== null && m.text !== undefined ? String(m.text) : ''
  const quotedFromBackend = m.quoted !== null && m.quoted !== undefined ? String(m.quoted) : ''
  const quotedKind = String(m.quoted_kind || m.quotedKind || '').trim()
  const quotedMsgId = m.quoted_msg_id ?? m.quotedMsgId ?? ''
  const quotedRoom = String(m.quoted_room || m.quotedRoom || '')

  return {
    uid: `wxchat-msg-${idx}-${String(msgId || 'x')}`,
    _order: idx,
    msgId,
    hasMsgId: msgId !== '' && msgId !== null && msgId !== undefined,
    type: (m.type !== undefined && m.type !== null && m.type !== '') ? m.type : (m.baseType ?? m.msgType ?? ''),
    baseType: m.baseType ?? '',
    kindHint: m.kind ?? '',
    typeNameHint: m.typeName ?? '',
    isSend,
    ts,
    content,
    backendText,
    quotedFromBackend,
    quotedKind,
    quotedMsgId,
    quotedRoom,
    sender,
    senderName,
    image,
    url,
    avatar,
    emojiUrl: String(m.emoji_url ?? m.emojiUrl ?? '').trim(),
    emojiWidth: Number(m.emoji_width ?? m.emojiWidth ?? 0) || 0,
    emojiHeight: Number(m.emoji_height ?? m.emojiHeight ?? 0) || 0,
  }
}

/* ------------------------------------------------------------------ */
/* 计算属性                                                             */
/* ------------------------------------------------------------------ */
const activeRoom = computed(() => {
  if (!activeRoomId.value) return null
  const found = rooms.value.find((r) => r.id === activeRoomId.value)
  if (found) return found
  if (activeRoomSnapshot.value && activeRoomSnapshot.value.id === activeRoomId.value) return activeRoomSnapshot.value
  return {
    id: activeRoomId.value,
    name: activeRoomId.value,
    type: isGroupRoom({ id: activeRoomId.value, type: '' }) ? '2' : '1',
    isGroup: isGroupRoom({ id: activeRoomId.value, type: '' }),
    lastPreview: '',
    lastTimeLabel: '',
  }
})

const filteredRooms = computed(() => {
  const q = roomQuery.value.trim().toLowerCase()
  if (!q) return rooms.value
  return rooms.value.filter((r) => {
    const hay = `${r.name} ${r.id} ${r.lastPreview}`.toLowerCase()
    return hay.includes(q)
  })
})

const renderedMessages = computed(() => {
  let prevTs = 0
  let prevDay = ''
  return messages.value.map((m, idx) => {
    const view = describeMessage(m)
    const ts = m.ts
    const day = ts ? new Date(ts).toDateString() : ''
    let showDivider = false
    let dividerLabel = ''
    if (idx === 0) {
      showDivider = true
      dividerLabel = ts ? formatDateTime(ts) : '时间未知'
    } else if (ts && (!prevTs || ts - prevTs >= 5 * 60 * 1000 || day !== prevDay)) {
      showDivider = true
      dividerLabel = formatDateTime(ts)
    }
    if (ts) {
      prevTs = ts
      prevDay = day
    }
    const rawSenderName = String(m.senderName || '').trim()
    const senderNameBad = !rawSenderName || /^wxid_/i.test(rawSenderName) || rawSenderName === String(m.sender || '')
    const senderLabel = m.isSend
      ? (rawSenderName || '我')
      : (senderNameBad
        ? (activeRoom.value?.isGroup ? (m.sender || '群成员') : (activeRoom.value?.name || m.sender || '对方'))
        : rawSenderName)
    const senderWxid = String(m.sender || '')
    const avatar = (senderWxid ? avatarUrls[senderWxid] : '') || m.avatar || (!m.isSend && activeRoom.value && !activeRoom.value.isGroup ? activeRoom.value.avatar : '')
    const mediaKey = m.hasMsgId && activeRoomId.value ? `${activeRoomId.value}|${m.msgId}` : ''
    const loadedMedia = mediaKey ? (mediaUrls[mediaKey] || '') : ''
    const mediaIsLoading = Boolean(mediaKey && mediaLoading.has(mediaKey))
    const previewUrl = loadedMedia && (view.kind === 'image' || view.kind === 'video') ? loadedMedia : view.previewUrl
    const qRoom = m.quotedRoom || activeRoomId.value || ''
    const qKey = m.quotedMsgId && qRoom ? `q:${qRoom}|${m.quotedMsgId}` : ''
    const quotedImageUrl = (m.quotedKind === 'image' || m.quotedKind === 'video') && qKey
      ? (mediaUrls[qKey] || '')
      : ''
    const fileKey = m.hasMsgId && activeRoomId.value ? `${activeRoomId.value}|${m.msgId}` : ''
    return {
      ...m,
      ...view,
      previewUrl,
      quotedImageUrl,
      mediaLoading: mediaIsLoading,
      fileLoading: Boolean(fileKey && fileLoading.has(fileKey)),
      senderLabel,
      avatar,
      timeLabel: ts ? formatClock(ts) : '',
      showDivider,
      dividerLabel,
    }
  })
})

const filteredForwardRooms = computed(() => {
  const q = String(forwardDialog.query || '').trim().toLowerCase()
  if (!q) return rooms.value.slice(0, 50)
  return rooms.value.filter((r) => `${r.name || ''} ${r.id || ''}`.toLowerCase().includes(q)).slice(0, 50)
})

const canSend = computed(() => {
  if (!activeRoomId.value || sending.value || uploading.value || !hasApiPost.value) return false
  return Boolean(attachment.value) || sendContent.value.trim().length > 0
})

const composerPlaceholder = computed(() => replyQuote.value
  ? `回复 ${replyQuote.value.name}：输入文字…（引用会随这条消息一起发送）`
  : '输入文字，或粘贴图片/语音/视频/文件 URL（自动识别发送）')

const composerHint = '本地文件点回形针按钮：图片发图、音频自动转语音、视频/文件直接发；URL 直接粘贴到输入框'

const sendButtonTitle = computed(() => {
  if (!hasApiPost.value) return '当前环境未注入 api.post'
  if (!activeRoomId.value) return '请先选择会话'
  if (!attachment.value && !sendContent.value.trim()) return '请输入内容或选择文件'
  if (attachment.value) return `上传并发送本地${attachment.value.kindLabel}`
  if (replyQuote.value) return `引用 ${replyQuote.value.name} 并回复`
  return `发送到当前会话（${inferUrlKind(sendContent.value.trim())}）`
})

/* ------------------------------------------------------------------ */
/* 头像                                                                 */
/* ------------------------------------------------------------------ */
const AVATAR_PALETTE = [
  ['#5bcffa', '#2eb8f0'],
  ['#f5abb9', '#ec849c'],
  ['#34c759', '#1f9d47'],
  ['#ff9f0a', '#e08600'],
  ['#8e8cf2', '#6a67e5'],
  ['#14b8a6', '#0d9488'],
  ['#f472b6', '#db2777'],
  ['#60a5fa', '#2563eb'],
]

function hashString(s) {
  let h = 0
  const str = String(s || '')
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0
  return h
}

function avatarStyle(name, id) {
  const c = AVATAR_PALETTE[hashString(String(name || id || 'wx')) % AVATAR_PALETTE.length]
  return { background: `linear-gradient(135deg, ${c[0]} 0%, ${c[1]} 100%)` }
}

function initialOf(name) {
  const s = String(name || '').trim()
  if (!s) return '?'
  if (/^wxid_/i.test(s)) return '微'
  if (/@chatroom$/i.test(s)) return '群'
  return Array.from(s)[0].toUpperCase()
}

/* ------------------------------------------------------------------ */
/* 会话 / 消息加载                                                      */
/* ------------------------------------------------------------------ */
async function loadRooms(silent = false) {
  if (!hasApiGet.value) {
    roomsError.value = '当前环境未注入 api.get，无法读取会话列表'
    return
  }
  if (!silent && !rooms.value.length) {
    const cachedRooms = readStoredJson(ROOMS_STORAGE_KEY)
    if (Array.isArray(cachedRooms) && cachedRooms.length) rooms.value = cachedRooms
  }
  if (!silent) roomsLoading.value = true
  roomsError.value = ''
  roomsNotice.value = ''
  try {
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_rooms`)
    const payload = unwrapData(res)
    let list = []
    if (Array.isArray(payload)) list = payload
    else if (payload && Array.isArray(payload.rooms)) list = payload.rooms
    else if (payload && Array.isArray(payload.data)) list = payload.data
    else if (payload && payload.data && Array.isArray(payload.data.rooms)) list = payload.data.rooms
    else if (res && Array.isArray(res.rooms)) list = res.rooms
    const normalized = list.map((r, i) => normalizeRoom(r, i)).filter(Boolean)
    normalized.sort((a, b) => (b.lastTs || 0) - (a.lastTs || 0) || a._idx - b._idx)
    rooms.value = normalized
    // 房间头像接口重新给了 URL 时清掉旧失败标记，避免一次失败永久只显示首字。
    for (const r of normalized) {
      if (r.avatar) failedAvatars.delete('room:' + r.id)
    }
    writeStoredJson(ROOMS_STORAGE_KEY, normalized.slice(0, 80))
    if (!activeRoomId.value) {
      const savedActive = String(readStoredJson(ACTIVE_ROOM_STORAGE_KEY) || '')
      const foundRoom = normalized.find((r) => r.id === savedActive)
      if (foundRoom) selectRoom(foundRoom)
    }
    if (!normalized.length) {
      const notice = payload?.message || res?.message || ''
      roomsNotice.value = notice ? String(notice) : ''
    }
  } catch (e) {
    roomsError.value = `会话列表加载失败：${errMessage(e)}`
  } finally {
    if (!silent) roomsLoading.value = false
  }
}

async function loadMessages(options = {}) {
  const { silent = false, forceBottom = false } = options
  const roomId = activeRoomId.value
  if (!roomId) return
  if (!hasApiGet.value) {
    messagesError.value = '当前环境未注入 api.get，无法读取聊天记录'
    messages.value = []
    return
  }
  const seq = ++msgSeq
  if (!silent || !messages.value.length) messagesLoading.value = true
  messagesError.value = ''
  if (forceBottom) atBottom.value = true
  try {
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_messages?room=${encodeURIComponent(roomId)}&limit=${MESSAGE_PAGE_SIZE}`)
    if (seq !== msgSeq || activeRoomId.value !== roomId) return
    const payload = unwrapData(res)
    let list = []
    if (Array.isArray(payload)) list = payload
    else if (payload && Array.isArray(payload.messages)) list = payload.messages
    else if (payload && Array.isArray(payload.data)) list = payload.data
    else if (payload && payload.data && Array.isArray(payload.data.messages)) list = payload.data.messages
    else if (res && Array.isArray(res.messages)) list = res.messages

    const normalized = list.map((raw, i) => normalizeMessage(raw, i))
    // 后端按 createTime 倒序返回（最新在前）；UI 按时间升序展示（旧 → 新）
    normalized.sort((a, b) => {
      if (a.ts && b.ts && a.ts !== b.ts) return a.ts - b.ts
      if (a.ts && !b.ts) return -1
      if (!a.ts && b.ts) return 1
      return a._order - b._order
    })
    const cachedPrev = roomMessageCache.get(roomId)
    const prevLen = cachedPrev && Array.isArray(cachedPrev.messages) ? cachedPrev.messages.length : 0
    if (normalized.length <= 1 && prevLen > normalized.length) {
      // 历史刷新与 3 秒新消息轮询并发时，避免把“只收到 1 条新消息”的回报覆盖整页缓存
      messages.value = cachedPrev.messages
      hasMoreMessages.value = Boolean(cachedPrev.hasMore)
      return
    }
    messages.value = normalized
    hasMoreMessages.value = normalized.length >= MESSAGE_PAGE_SIZE
    rememberRoomMessages(roomId, normalized, hasMoreMessages.value)
    failedImages.clear()
    for (const key of Array.from(failedAvatars)) {
      if (key.startsWith('av:')) failedAvatars.delete(key)
    }
    for (const key of Array.from(mediaFailed)) {
      if (key.startsWith(roomId + '|') || key.startsWith('q:')) mediaFailed.delete(key)
    }
    await nextTick()
    if (seq === msgSeq && activeRoomId.value === roomId && (forceBottom || atBottom.value)) {
      await scrollToBottom(false)
    }
    hydrateMedia(roomId, normalized)
    hydrateAvatars(roomId, normalized)
    hydrateQuotedMedia(roomId, normalized)
  } catch (e) {
    if (seq !== msgSeq) return
    messagesError.value = `聊天记录加载失败：${errMessage(e)}`
  } finally {
    if (seq === msgSeq) messagesLoading.value = false
  }
}

async function loadOlderMessages() {
  if (loadingOlder.value || messagesLoading.value || !hasMoreMessages.value) return
  const roomId = activeRoomId.value
  if (!roomId || !hasApiGet.value) return
  loadingOlder.value = true
  olderError.value = ''
  const el = messageListRef.value
  const oldHeight = el ? el.scrollHeight : 0
  const oldTop = el ? el.scrollTop : 0
  try {
    const offset = messages.value.length
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_messages?room=${encodeURIComponent(roomId)}&limit=${MESSAGE_PAGE_SIZE}&offset=${offset}`)
    if (activeRoomId.value !== roomId) return
    const payload = unwrapData(res)
    let list = []
    if (Array.isArray(payload)) list = payload
    else if (payload && Array.isArray(payload.messages)) list = payload.messages
    const normalized = list.map((raw, i) => normalizeMessage(raw, i))
    const seen = new Set(messages.value.map((m) => m.msgId ? String(m.msgId) : `${m.ts}|${m.content}`))
    const older = normalized.filter((m) => !seen.has(m.msgId ? String(m.msgId) : `${m.ts}|${m.content}`))
    if (!list.length || !older.length) {
      hasMoreMessages.value = false
      return
    }
    const merged = [...older, ...messages.value].sort((a, b) => {
      if (a.ts && b.ts && a.ts !== b.ts) return a.ts - b.ts
      if (a.ts && !b.ts) return -1
      if (!a.ts && b.ts) return 1
      return (a._order || 0) - (b._order || 0)
    })
    messages.value = merged
    if (list.length < MESSAGE_PAGE_SIZE) hasMoreMessages.value = false
    rememberRoomMessages(roomId, merged, hasMoreMessages.value)
    await nextTick()
    if (messageListRef.value) {
      messageListRef.value.scrollTop = oldTop + (messageListRef.value.scrollHeight - oldHeight)
    }
    hydrateMedia(roomId, older)
    hydrateAvatars(roomId, older)
    hydrateQuotedMedia(roomId, older)
  } catch (e) {
    olderError.value = `加载更早消息失败：${errMessage(e)}`
  } finally {
    loadingOlder.value = false
  }
}

async function hydrateQuotedMedia(roomId, list) {
  if (!hasApiGet.value || !roomId) return
  const targets = (list || []).filter((m) => {
    return (m.quotedKind === 'image' || m.quotedKind === 'video') && m.quotedMsgId
  })
  for (const m of targets) {
    const qRoom = m.quotedRoom || roomId
    const qKey = `q:${qRoom}|${m.quotedMsgId}`
    if (mediaUrls[qKey] || mediaLoading.has(qKey) || mediaFailed.has(qKey)) continue
    const kind = m.quotedKind === 'video' ? 'video' : 'image'
    mediaLoading.add(qKey)
    try {
      const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_media?room=${encodeURIComponent(qRoom)}&msgId=${encodeURIComponent(m.quotedMsgId)}&kind=${kind}&wait=18`)
      const data = unwrapData(res)
      const url = data?.url || res?.url || ''
      if (url) mediaUrls[qKey] = url
      else mediaFailed.add(qKey)
    } catch (e) {
      mediaFailed.add(qKey)
    } finally {
      mediaLoading.delete(qKey)
    }
  }
}

async function downloadFile(item) {
  if (!item || !item.hasMsgId) { showToast('文件消息缺少 msgId，无法下载', 'error'); return }
  const roomId = activeRoomId.value
  if (!roomId || !hasApiGet.value) return
  const key = `${roomId}|${item.msgId}`
  if (fileLoading.has(key)) return
  fileLoading.add(key)
  try {
    let url = ''
    for (let i = 0; i < 80; i++) {
      const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_file?room=${encodeURIComponent(roomId)}&msgId=${encodeURIComponent(item.msgId)}&wait=2`)
      const data = unwrapData(res)
      url = data?.url || res?.url || ''
      if (url) break
      await new Promise((resolve) => setTimeout(resolve, 1500))
    }
    if (!url) throw new Error('手机没有返回文件（可能文件已过期或本地不存在）')
    const a = document.createElement('a')
    const downloadName = (item.title || item.readable || `file_${item.msgId}`).trim()
    const downloadUrl = url + (url.includes('?') ? '&' : '?') + 'download_name=' + encodeURIComponent(downloadName)
    a.href = downloadUrl
    a.download = downloadName
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    a.remove()
    showToast(`开始下载：${item.title || item.readable || ''}`, 'success')
  } catch (e) {
    showToast(`文件下载失败：${errMessage(e)}`, 'error')
  } finally {
    fileLoading.delete(key)
  }
}

async function pollNewMessages() {
  if (pollBusy || messagesLoading.value || loadingOlder.value || sending.value || uploading.value) return
  if (typeof document !== 'undefined' && document.hidden) return
  const roomId = activeRoomId.value
  if (!roomId || !hasApiGet.value) return
  pollBusy = true
  try {
    const lastTs = messages.value.reduce((mx, m) => Math.max(mx, Number(m.ts) || 0), 0)
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_messages?room=${encodeURIComponent(roomId)}&limit=50&since=${lastTs || 0}`)
    if (activeRoomId.value !== roomId) return
    const payload = unwrapData(res)
    let list = []
    if (Array.isArray(payload)) list = payload
    else if (payload && Array.isArray(payload.messages)) list = payload.messages
    if (!Array.isArray(list) || !list.length) return
    const normalized = list.map((raw, i) => normalizeMessage(raw, i))
    const seen = new Set(messages.value.map((m) => m.msgId ? String(m.msgId) : `${m.ts}|${m.content}`))
    const fresh = normalized.filter((m) => !seen.has(m.msgId ? String(m.msgId) : `${m.ts}|${m.content}`))
    if (!fresh.length) return
    const merged = [...messages.value, ...fresh].sort((a, b) => {
      if (a.ts && b.ts && a.ts !== b.ts) return a.ts - b.ts
      if (a.ts && !b.ts) return -1
      if (!a.ts && b.ts) return 1
      return (a._order || 0) - (b._order || 0)
    })
    messages.value = merged
    rememberRoomMessages(roomId, merged, hasMoreMessages.value)
    await nextTick()
    if (atBottom.value) await scrollToBottom(false)
    hydrateMedia(roomId, fresh)
    hydrateAvatars(roomId, fresh)
    hydrateQuotedMedia(roomId, fresh)
    pollRooms()
  } catch (e) {
    console.warn('poll new messages failed', e)
  } finally {
    pollBusy = false
  }
}

function startMessagePolling() {
  if (pollTimer) return
  pollTimer = setInterval(pollNewMessages, 5000)
}

async function pollRooms() {
  if (roomsPollBusy || roomsLoading.value) return
  if (typeof document !== 'undefined' && document.hidden) return
  roomsPollBusy = true
  try {
    await loadRooms(true)
  } catch (e) {
    console.warn('poll rooms failed', e)
  } finally {
    roomsPollBusy = false
  }
}

function startRoomsPolling() {
  if (roomsTimer) return
  roomsTimer = setInterval(pollRooms, 15000)
}

async function hydrateAvatars(roomId, list) {
  if (!hasApiGet.value || !roomId) return
  const missing = []
  for (const m of list || []) {
    if (m.isSend) continue
    let wxid = String(m.sender || '')
    if (!wxid.startsWith('wxid_') && !activeRoom.value?.isGroup && String(roomId).startsWith('wxid_')) {
      wxid = String(roomId)
    }
    if (!wxid.startsWith('wxid_')) continue
    if (m.avatar && !avatarUrls[wxid]) avatarUrls[wxid] = m.avatar
    if (!m.avatar && !avatarUrls[wxid] && !failedAvatars.has('av:' + wxid) && !missing.includes(wxid)) {
      missing.push(wxid)
    }
    if (missing.length >= 16) break
  }
  for (const wxid of missing) {
    if (activeRoomId.value !== roomId) return
    try {
      const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_avatar?wxid=${encodeURIComponent(wxid)}&wait=8`)
      const data = unwrapData(res)
      const url = data?.url || res?.url || ''
      if (url) {
        avatarUrls[wxid] = url
        failedAvatars.delete('av:' + wxid)
      } else if (data?.pending || res?.pending) {
        // 手机模块暂时没返回头像，不要永久拉黑；稍后重试。
        setTimeout(() => { hydrateAvatars(roomId, list) }, 1500)
      } else {
        failedAvatars.add('av:' + wxid)
      }
    } catch (e) {
      failedAvatars.add('av:' + wxid)
    }
  }
}

async function hydrateMedia(roomId, list) {
  if (!hasApiGet.value || !roomId) return
  const targets = (list || []).filter((m) => {
    const kind = String(m.kindHint || '').toLowerCase()
    const base = Number(m.type) & 0xffff
    const isMedia = kind === 'image' || kind === 'video' || base === 3 || base === 43
    return isMedia && m.hasMsgId && m.msgId !== ''
  })
  const pending = targets.filter((m) => {
    const key = `${roomId}|${m.msgId}`
    return !mediaUrls[key] && !mediaLoading.has(key) && !mediaFailed.has(key)
  })
  if (!pending.length) return
  let next = 0
  async function worker() {
    while (next < pending.length) {
      if (activeRoomId.value !== roomId) return
      const m = pending[next++]
      const key = `${roomId}|${m.msgId}`
      if (mediaUrls[key] || mediaLoading.has(key) || mediaFailed.has(key)) continue
      const kind = (String(m.kindHint || '').toLowerCase() === 'video' || (Number(m.type) & 0xffff) === 43) ? 'video' : 'image'
      mediaLoading.add(key)
      try {
        const urlPath = `plugin/${PLUGIN_ID.value}/chat_media?room=${encodeURIComponent(roomId)}&msgId=${encodeURIComponent(m.msgId)}&kind=${kind}&wait=12`
        let res = await apiGet(urlPath)
        let payload = unwrapData(res)
        let url = payload?.url || res?.url || ''
        for (let attempt = 0; !url && (payload?.pending || res?.pending) && attempt < 3; attempt++) {
          await new Promise((resolve) => setTimeout(resolve, 1500))
          if (activeRoomId.value !== roomId) return
          res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_media?room=${encodeURIComponent(roomId)}&msgId=${encodeURIComponent(m.msgId)}&kind=${kind}&wait=8`)
          payload = unwrapData(res)
          url = payload?.url || res?.url || ''
        }
        if (url) {
          mediaUrls[key] = url
          failedImages.delete(key)
        } else {
          mediaFailed.add(key)
        }
      } catch (e) {
        mediaFailed.add(key)
        console.warn('load message media failed', roomId, m.msgId, e)
      } finally {
        mediaLoading.delete(key)
      }
    }
  }
  const workers = Math.min(4, pending.length)
  await Promise.all(Array.from({ length: workers }, () => worker()))
}

async function markAllRead() {
  if (markingRead.value) return
  if (!hasApiPost.value) { showToast('当前环境未注入 api.post，无法一键已读', 'error'); return }
  markingRead.value = true
  try {
    const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_mark_read`, {})
    checkStatus(res)
    showToast('已提交一键已读，正在清除所有未读和 @ 提示', 'success')
    setTimeout(() => {
      loadRooms(true)
      if (activeRoomId.value) loadMessages({ silent: true })
    }, 700)
  } catch (e) {
    showToast(`一键已读失败：${errMessage(e)}`, 'error')
  } finally {
    markingRead.value = false
  }
}

async function refreshAll() {
  await loadRooms()
  if (activeRoomId.value) await loadMessages({ silent: false })
}

/* ------------------------------------------------------------------ */
/* 会话选择                                                             */
/* ------------------------------------------------------------------ */
watch(activeRoomId, (id) => {
  msgSeq++
  writeStoredJson(ACTIVE_ROOM_STORAGE_KEY, id || '')
  failedImages.clear()
  messagesError.value = ''
  olderError.value = ''
  messagesLoading.value = false
  sendError.value = ''
  lightboxUrl.value = ''
  atBottom.value = true
  if (!id) {
    messages.value = []
    hasMoreMessages.value = true
    return
  }
  let cached = roomMessageCache.get(id)
  if (!cached || !Array.isArray(cached.messages) || !cached.messages.length) {
    const stored = readStoredRoomMessages(id)
    if (stored) {
      cached = stored
      roomMessageCache.set(id, stored)
    }
  }
  if (cached && Array.isArray(cached.messages) && cached.messages.length) {
    // 先秒开已缓存会话，再静默刷新最新一页
    messages.value = cached.messages
    hasMoreMessages.value = Boolean(cached.hasMore)
    nextTick(() => scrollToBottom(false))
    hydrateMedia(id, cached.messages)
    hydrateAvatars(id, cached.messages)
    hydrateQuotedMedia(id, cached.messages)
    loadMessages({ silent: true, forceBottom: false })
  } else {
    messages.value = []
    hasMoreMessages.value = true
    loadMessages({ forceBottom: true })
  }
})

function selectRoom(room) {
  if (!room || !room.id) return
  activeRoomSnapshot.value = room
  writeStoredJson(ACTIVE_ROOM_STORAGE_KEY, room.id)
  if (activeRoomId.value === room.id) {
    loadMessages({ silent: false })
  } else {
    activeRoomId.value = room.id
  }
}

function openTalkerById() {
  const id = talkerInput.value.trim()
  if (!id) return
  talkerInput.value = ''
  const existing = rooms.value.find((r) => r.id === id)
  const snapshot = existing || {
    id,
    name: id,
    type: isGroupRoom({ id, type: '' }) ? '2' : '1',
    isGroup: isGroupRoom({ id, type: '' }),
  }
  activeRoomSnapshot.value = snapshot
  if (activeRoomId.value === id) {
    loadMessages({ silent: false })
  } else {
    activeRoomId.value = id
  }
}

function backToRooms() {
  activeRoomId.value = ''
  activeRoomSnapshot.value = null
}

/* ------------------------------------------------------------------ */
/* 滚动                                                                 */
/* ------------------------------------------------------------------ */
function onMessagesScroll() {
  const el = messageListRef.value
  if (!el) return
  atBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 48
  if (el.scrollTop < 70 && hasMoreMessages.value && !loadingOlder.value && messages.value.length) {
    loadOlderMessages()
  }
}

async function scrollToBottom(smooth = false) {
  await nextTick()
  const el = messageListRef.value
  if (!el) return
  if (smooth && typeof el.scrollTo === 'function') {
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
  } else {
    el.scrollTop = el.scrollHeight
  }
  atBottom.value = true
}

function onMediaLoad() {
  if (atBottom.value) scrollToBottom(false)
}

function mediaSrcWithRetry(url, uid) {
  const n = Number(imageRetries[uid] || 0)
  if (!n) return url
  return String(url || '') + (String(url || '').includes('?') ? '&' : '?') + 'retry=' + n
}

function markImageFailed(item) {
  const uid = typeof item === 'string' ? item : String(item?.uid || '')
  if (!uid) return
  const n = Number(imageRetries[uid] || 0)
  if (n < 2) {
    imageRetries[uid] = n + 1
    failedImages.delete(uid)
    setTimeout(() => { failedImages.delete(uid) }, 800)
    return
  }
  failedImages.add(uid)
}

function openLightbox(url) {
  if (url) lightboxUrl.value = url
}

function closeVideoPlayback() {
  videoSeq++
  videoModal.show = false
  videoModal.url = ''
  videoModal.loading = false
  videoModal.error = ''
}

async function pollVideoPlayback(seq, attempt = 0) {
  if (!videoModal.show || seq !== videoSeq) return
  const room = videoModal.room
  const msgId = videoModal.msgId
  if (!room || !msgId) return
  try {
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_video?room=${encodeURIComponent(room)}&msgId=${encodeURIComponent(msgId)}&wait=2`)
    if (!videoModal.show || seq !== videoSeq) return
    const data = unwrapData(res)
    const url = data?.url || res?.url || ''
    if (url) {
      videoModal.url = url
      videoModal.loading = false
      return
    }
    if (attempt < 90) {
      setTimeout(() => pollVideoPlayback(seq, attempt + 1), 1500)
    } else {
      videoModal.loading = false
      videoModal.error = '视频获取超时：手机本地可能没有完整视频文件'
    }
  } catch (e) {
    if (!videoModal.show || seq !== videoSeq) return
    if (attempt < 90) {
      setTimeout(() => pollVideoPlayback(seq, attempt + 1), 1800)
    } else {
      videoModal.loading = false
      videoModal.error = `视频获取失败：${errMessage(e)}`
    }
  }
}

function openVideoPlayback(item) {
  if (!item || !item.hasMsgId) return
  const seq = ++videoSeq
  videoModal.show = true
  videoModal.room = activeRoomId.value
  videoModal.msgId = item.msgId
  videoModal.url = ''
  videoModal.loading = true
  videoModal.error = ''
  videoModal.title = `视频 ${item.msgId}`
  pollVideoPlayback(seq, 0)
}

function onVideoError() {
  if (videoModal.url) {
    videoModal.loading = false
    videoModal.error = '视频无法播放：可能是编码不支持（如 HEVC）或文件尚未完整上传'
  }
}

/* ------------------------------------------------------------------ */
/* 发送                                                                 */
/* ------------------------------------------------------------------ */
function normalizeMsgIdValue(raw) {
  const s = String(raw ?? '').trim()
  if (/^\d+$/.test(s)) {
    if (s.length <= 15) {
      const n = Number(s)
      if (Number.isSafeInteger(n)) return n
    }
    return s
  }
  return s
}

function formatBytes(bytes) {
  const n = Number(bytes || 0)
  if (!Number.isFinite(n) || n <= 0) return '0 B'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function extOf(name) {
  const s = String(name || '').split(/[?#]/)[0].toLowerCase()
  const m = /\.([a-z0-9]{2,8})$/.exec(s)
  return m ? m[1] : ''
}

function inferAttachmentKind(file) {
  const mime = String(file?.type || '').toLowerCase()
  const ext = extOf(file?.name || '')
  if (mime.startsWith('image/') || ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp'].includes(ext)) return ['image', '图片']
  if (mime.startsWith('audio/') || ['mp3', 'wav', 'm4a', 'ogg', 'flac', 'amr', 'silk', 'aac'].includes(ext)) return ['voice', '语音']
  if (mime.startsWith('video/') || ['mp4', 'mov', 'm4v', 'webm', 'avi', 'mkv'].includes(ext)) return ['video', '视频']
  return ['file', '文件']
}

function inferUrlKind(url) {
  const val = String(url || '').trim()
  if (!/^https?:\/\//i.test(val)) return 'text'
  const ext = extOf(val)
  if (['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp'].includes(ext)) return 'image'
  if (['mp3', 'wav', 'm4a', 'ogg', 'flac', 'amr', 'silk', 'aac'].includes(ext)) return 'voice'
  if (['mp4', 'mov', 'm4v', 'webm', 'avi', 'mkv'].includes(ext)) return 'video'
  if (ext && !['html', 'htm', 'php', 'asp', 'aspx', 'jsp'].includes(ext)) return 'file'
  return 'text'
}

function pickFile() {
  if (sending.value || uploading.value) return
  if (fileInputRef.value) {
    fileInputRef.value.value = ''
    fileInputRef.value.click()
  }
}

function clearAttachment() {
  if (attachment.value?.preview) {
    try { URL.revokeObjectURL(attachment.value.preview) } catch (e) { /* ignore */ }
  }
  attachment.value = null
}

function acceptFile(file) {
  if (!file) return false
  if (file.size > 40 * 1024 * 1024) {
    sendError.value = '本地文件超过 40MB，请改用 URL 粘贴到输入框'
    return false
  }
  clearAttachment()
  replyQuote.value = null
  const [kind, kindLabel] = inferAttachmentKind(file)
  const preview = kind === 'image' ? URL.createObjectURL(file) : ''
  const fallbackName = kind === 'image' ? `pasted-image-${Date.now()}.${(file.type || 'image/png').split('/')[1] || 'png'}` : 'file.bin'
  attachment.value = { file, name: file.name || fallbackName, size: file.size || 0, kind, kindLabel, preview }
  sendError.value = ''
  return true
}

function hasDraggedFiles(e) {
  const dt = e?.dataTransfer
  if (!dt) return false
  if (dt.files && dt.files.length) return true
  return Array.from(dt.types || []).includes('Files')
}

function onComposerDragOver(e) {
  if (!hasDraggedFiles(e)) return
  dragOver.value = true
  try { e.dataTransfer.dropEffect = 'copy' } catch (ignored) { /* noop */ }
}

function onComposerDragLeave(e) {
  if (e?.currentTarget && e.currentTarget.contains(e.relatedTarget)) return
  dragOver.value = false
}

function onComposerDrop(e) {
  dragOver.value = false
  const files = Array.from(e?.dataTransfer?.files || [])
  const file = files[0]
  if (!file) return
  if (acceptFile(file)) {
    showToast('已添加文件，点发送即可发送', 'success')
  }
}

function onFileSelected(e) {
  const file = e?.target?.files?.[0]
  if (!file) return
  acceptFile(file)
  if (e.target) e.target.value = ''
}

function onComposerPaste(e) {
  const items = Array.from(e?.clipboardData?.items || [])
  const imageItem = items.find((item) => String(item.type || '').startsWith('image/'))
  if (!imageItem) return
  const file = typeof imageItem.getAsFile === 'function' ? imageItem.getAsFile() : null
  if (!file) return
  e.preventDefault()
  if (acceptFile(file)) {
    showToast('已粘贴图片，点发送即可发送', 'success')
  }
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('读取本地文件失败'))
    reader.onload = () => {
      const s = String(reader.result || '')
      resolve(s.includes(',') ? s.slice(s.indexOf(',') + 1) : s)
    }
    reader.readAsDataURL(file)
  })
}

async function uploadAttachment(file, name) {
  const contentBase64 = await readFileBase64(file)
  const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_upload`, { name, content_base64: contentBase64 })
  checkStatus(res)
  const data = unwrapData(res)
  const url = data?.url || res?.url || ''
  if (!url) throw new Error('上传接口未返回文件 URL')
  return url
}

async function sendMessage() {
  if (sending.value || uploading.value) return
  const roomId = activeRoomId.value
  if (!roomId) { sendError.value = '请先选择或打开一个会话'; return }
  if (!hasApiPost.value) { sendError.value = '当前环境未注入 api.post，无法发送消息'; return }
  const att = attachment.value
  const val = sendContent.value.trim()
  if (!att && !val) { sendError.value = '请输入内容或选择文件'; return }
  sending.value = true
  uploading.value = Boolean(att)
  sendError.value = ''
  try {
    if (att) {
      // 先发附件；如果输入框同时有文字，附件成功后再单独发一条文字
      const url = await uploadAttachment(att.file, att.name)
      const payload = { talker: roomId, kind: att.kind, content: url, name: att.name, fileName: att.name }
      if (att.kind === 'image') payload.image = url
      const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_send`, payload)
      checkStatus(res)
      emit('send', payload)
      clearAttachment()

      if (val) {
        const textPayload = { talker: roomId, kind: 'text', content: val }
        let textOk = false
        let textErr = ''
        try {
          const textRes = await apiPost(`plugin/${PLUGIN_ID.value}/chat_send`, textPayload)
          checkStatus(textRes)
          emit('send', textPayload)
          textOk = true
        } catch (e) {
          textErr = errMessage(e)
        }
        if (textOk) {
          sendContent.value = ''
          showToast('图片/文件和文字已发送', 'success')
        } else {
          // 附件已经发出，保留文字让用户重试
          sendError.value = `图片/文件已发送，文字发送失败：${textErr}`
          showToast(sendError.value, 'error')
          await loadMessages({ silent: true })
          loadRooms(true)
          return
        }
      } else {
        sendContent.value = ''
        showToast('文件已提交发送', 'success')
      }
    } else if (replyQuote.value) {
      const q = replyQuote.value
      const payload = {
        talker: roomId,
        kind: 'text',
        content: val,
        quote: { msgId: q.msgId, sender: q.sender, name: q.name, content: q.content },
      }
      const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_send`, payload)
      checkStatus(res)
      emit('send', payload)
      sendContent.value = ''
      replyQuote.value = null
      showToast('引用回复已发送', 'success')
    } else {
      const kind = inferUrlKind(val)
      const payload = { talker: roomId, kind, content: val }
      if (kind === 'image') payload.image = val
      if (kind !== 'text') payload.url = val
      const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_send`, payload)
      checkStatus(res)
      emit('send', payload)
      sendContent.value = ''
      showToast(payload.kind === 'text' ? '消息已发送' : `已按 ${payload.kind} 发送 URL`, 'success')
    }
    await loadMessages({ silent: true })
    loadRooms(true)
  } catch (e) {
    sendError.value = `发送失败：${errMessage(e)}`
    showToast(sendError.value, 'error')
  } finally {
    uploading.value = false
    sending.value = false
  }
}

function onComposerKeydown(e) {
  if (e.key !== 'Enter' || e.isComposing) return
  if (e.ctrlKey || e.metaKey) {
    e.preventDefault()
    if (canSend.value) sendMessage()
    return
  }
  if (!e.shiftKey && !e.altKey) {
    e.preventDefault()
    if (canSend.value) sendMessage()
  }
}

/* ------------------------------------------------------------------ */
/* 撤回                                                                 */
/* ------------------------------------------------------------------ */
function canRecallMessage(item) {
  if (!item || !item.hasMsgId || !item.isSend) return false
  // 微信仅允许撤回本人 2 分钟内消息；超时/对方消息不给无意义按钮
  if (item.ts && Date.now() - Number(item.ts) > 115000) return false
  return true
}

async function recallMessage(item) {
  if (!item || !canRecallMessage(item) || recallingUid.value) return
  const roomId = activeRoomId.value
  if (!roomId) return
  if (!hasApiPost.value) {
    showToast('当前环境未注入 api.post，无法撤回消息', 'error')
    return
  }
  recallingUid.value = item.uid
  try {
    const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_recall`, {
      talker: roomId,
      msgId: item.msgId,
    })
    checkStatus(res)
    emit('recall', { talker: roomId, msgId: item.msgId })
    showToast('撤回指令已提交（仅本人 2 分钟内消息可撤回）', 'success')
    await loadMessages({ silent: true })
    loadRooms(true)
  } catch (e) {
    showToast(`撤回失败：${errMessage(e)}`, 'error')
  } finally {
    recallingUid.value = ''
  }
}

/* ------------------------------------------------------------------ */
/* 消息操作 / 资料 / 转发                                               */
/* ------------------------------------------------------------------ */
function isVoiceMessage(item) {
  return Boolean(item && (item.kind === 'voice' || Number(item.baseType) === 34 || Number(item.type) === 34))
}

function openMessageMenu(item, event) {
  if (!item) return
  clearTimeout(longPressTimer)
  longPressTimer = null
  const vw = window.innerWidth || 1200
  const vh = window.innerHeight || 800
  const ev = event || {}
  const point = ev.touches?.[0] || ev.changedTouches?.[0] || {}
  const x = Math.min(Math.max(8, Number(ev.clientX ?? point.clientX ?? vw / 2)), vw - 190)
  const y = Math.min(Math.max(8, Number(ev.clientY ?? point.clientY ?? vh / 2)), vh - 210)
  actionMenu.item = item
  actionMenu.x = x
  actionMenu.y = y
  actionMenu.show = true
}

function closeMessageMenu() {
  actionMenu.show = false
  actionMenu.item = null
}

function onMessageTouchStart(item, event) {
  clearTimeout(longPressTimer)
  const point = event?.touches?.[0] || {}
  longPressTimer = setTimeout(() => openMessageMenu(item, { clientX: point.clientX, clientY: point.clientY }), 480)
}

function onMessageTouchEnd() {
  clearTimeout(longPressTimer)
  longPressTimer = null
}

function mentionName(name) {
  const nm = String(name || '').trim()
  if (!nm) return
  const mention = `@${nm} `
  const cur = sendContent.value
  if (!cur.includes(mention)) {
    const sep = cur && !/[\s\n]$/.test(cur) && !cur.endsWith('@') ? ' ' : ''
    sendContent.value = cur + sep + mention
  }
  nextTick(() => composerInputRef.value?.focus())
  showToast(`已 @${nm}`, 'success')
}

function mentionSender(item) {
  clearTimeout(avatarPressTimer)
  avatarPressTimer = null
  if (!item || item.isSend) return
  if (!activeRoom.value?.isGroup) {
    showToast('私聊无需 @', 'info')
    return
  }
  mentionName(item.senderName || item.senderLabel || '')
}

function mentionProfile() {
  mentionName(profile.groupNickname || profile.name || '')
  profile.show = false
}

function onAvatarTouchStart(item, event) {
  avatarLongPressed = false
  clearTimeout(avatarPressTimer)
  avatarPressTimer = setTimeout(() => {
    avatarLongPressed = true
    mentionSender(item)
  }, 500)
}

function onAvatarTouchEnd() {
  clearTimeout(avatarPressTimer)
  avatarPressTimer = null
}

function onAvatarClick(item) {
  if (avatarLongPressed) {
    avatarLongPressed = false
    return
  }
  openSenderProfile(item)
}

async function openSenderProfile(item) {
  if (!item) return
  const sender = String(item.sender || '')
  profile.show = true
  profile.name = item.senderLabel || item.senderName || ''
  profile.sender = sender
  profile.senderName = String(item.senderName || '')
  profile.wechatNickname = ''
  profile.remark = ''
  profile.alias = ''
  profile.groupNickname = item.isSend ? '我' : (activeRoom.value?.isGroup ? String(item.senderName || item.senderLabel || '') : '')
  profile.roomName = activeRoom.value?.name || ''
  profile.roomId = activeRoomId.value
  profile.isGroup = Boolean(activeRoom.value?.isGroup)
  profile.isSelf = Boolean(item.isSend)
  profile.avatar = String(item.avatar || avatarUrls[sender] || '')
  profile.source = ''
  profile.verifyFlag = 0
  profile.domainList = ''
  profile.labels = ''
  profile.email = ''
  profile.mobile = ''
  profile.uin = ''
  profile.loading = false
  if (item.isSend || !sender.startsWith('wxid_') || !hasApiGet.value) return
  profile.loading = true
  try {
    const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_contact?wxid=${encodeURIComponent(sender)}&room=${encodeURIComponent(activeRoomId.value || '')}`)
    const data = unwrapData(res)
    const c = data?.contact || data || {}
    if (profile.sender !== sender) return
    profile.wechatNickname = String(c.nickname || '')
    profile.remark = String(c.remark || '')
    profile.alias = String(c.alias || '')
    profile.source = String(c.source || '')
    profile.verifyFlag = Number(c.verifyFlag || 0)
    profile.domainList = String(c.domainList || '')
    profile.labels = String(c.labels || '')
    profile.email = String(c.email || '')
    profile.mobile = String(c.mobile || '')
    profile.uin = String(c.uin || '')
    profile.groupNickname = String(c.groupNickname || profile.groupNickname || '')
    if (!profile.isGroup && (c.remark || c.nickname)) {
      profile.name = String(c.remark || c.nickname)
    }
    if (c.avatar) {
      profile.avatar = String(c.avatar)
      avatarUrls[sender] = String(c.avatar)
      failedAvatars.delete('av:' + sender)
    }
  } catch (e) {
    console.warn('load contact failed', sender, e)
  } finally {
    if (profile.sender === sender) profile.loading = false
  }
}

function markAvatarFailed(key) {
  failedAvatars.add(key)
}

async function copyText(text) {
  const value = String(text || '').trim()
  if (!value) return
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(value)
    else throw new Error('no clipboard')
    showToast('已复制', 'success')
  } catch (e) {
    showToast('复制失败：浏览器不允许访问剪贴板', 'error')
  }
}

function copyMessage(item) {
  const value = item?.readable || item?.backendText || item?.content || ''
  closeMessageMenu()
  copyText(value)
}

function copyMsgId(item) {
  const value = String(item?.msgId ?? '').trim()
  closeMessageMenu()
  if (!value) {
    showToast('该消息没有 msgId', 'error')
    return
  }
  copyText(value)
}

let voiceAudio = null

async function voiceMp3Url(item) {
  if (!item?.hasMsgId || !hasApiGet.value) throw new Error('当前消息不支持语音转换')
  const roomId = activeRoomId.value
  if (!roomId) throw new Error('未选择会话')
  const res = await apiGet(`plugin/${PLUGIN_ID.value}/chat_voice_mp3?room=${encodeURIComponent(roomId)}&msgId=${encodeURIComponent(item.msgId)}&wait=20`)
  const payload = unwrapData(res)
  const url = payload?.url || res?.url || ''
  if (!url) throw new Error(payload?.message || res?.message || '手机模块暂未返回 MP3')
  return url
}

async function playVoice(item) {
  try {
    const url = await voiceMp3Url(item)
    if (voiceAudio) {
      try { voiceAudio.pause() } catch (e) { /* ignore */ }
    }
    voiceAudio = new Audio(url)
    await voiceAudio.play()
  } catch (e) {
    showToast(`语音播放失败：${errMessage(e)}`, 'error')
  }
}

async function downloadVoiceMp3(item) {
  try {
    const url = await voiceMp3Url(item)
    const a = document.createElement('a')
    a.href = url
    a.download = `voice_${item.msgId}.mp3`
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    a.remove()
    showToast('已开始下载语音 MP3', 'success')
  } catch (e) {
    showToast(`语音转 MP3 失败：${errMessage(e)}`, 'error')
  }
}

async function voiceToMp3(item) {
  closeMessageMenu()
  await downloadVoiceMp3(item)
}

function setQuote(item) {
  closeMessageMenu()
  if (!item?.hasMsgId) { showToast('该消息没有 msgId，无法引用', 'error'); return }
  const text = String(item.readable || item.backendText || item.content || '').replace(/\s+/g, ' ').trim().slice(0, 120)
  replyQuote.value = {
    msgId: item.msgId,
    sender: item.isSend ? '' : String(item.sender || ''),
    name: item.isSend ? '我' : String(item.senderLabel || item.senderName || '对方'),
    content: text || '[消息]',
  }
  clearAttachment()
  nextTick(() => composerInputRef.value?.focus())
}

function clearQuote() {
  replyQuote.value = null
}

function openForwardDialog(kind, item) {
  closeMessageMenu()
  if (!item?.hasMsgId) { showToast('该消息没有 msgId，无法转发', 'error'); return }
  forwardDialog.show = true
  forwardDialog.kind = kind
  forwardDialog.item = item
  forwardDialog.target = ''
  forwardDialog.query = ''
  forwardDialog._sending = false
}

function closeForwardDialog() {
  if (forwardDialog._sending) return
  forwardDialog.show = false
  forwardDialog.item = null
  forwardDialog.target = ''
  forwardDialog.query = ''
}

async function submitForward() {
  const target = String(forwardDialog.target || '').trim()
  const item = forwardDialog.item
  if (!target || !item || !hasApiPost.value) return
  forwardDialog._sending = true
  try {
    const res = await apiPost(`plugin/${PLUGIN_ID.value}/chat_send`, {
      talker: target,
      kind: forwardDialog.kind,
      msgId: item.msgId,
    })
    checkStatus(res)
    showToast(`已提交${forwardDialog.kind === 'forwardquote' ? '引用转发' : '转发'}到 ${target}`, 'success')
    const wasCurrent = target === activeRoomId.value
    forwardDialog._sending = false
    forwardDialog.show = false
    forwardDialog.item = null
    if (wasCurrent) loadMessages({ silent: true })
    else setTimeout(() => loadRooms(true), 2000)
  } catch (e) {
    showToast(`转发失败：${errMessage(e)}`, 'error')
  } finally {
    forwardDialog._sending = false
  }
}

/* ------------------------------------------------------------------ */
/* 生命周期                                                             */
/* ------------------------------------------------------------------ */
onMounted(() => {
  loadRooms()
  startMessagePolling()
  startRoomsPolling()
})

onBeforeUnmount(() => {
  clearTimeout(longPressTimer)
  longPressTimer = null
  clearTimeout(avatarPressTimer)
  avatarPressTimer = null
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (roomsTimer) {
    clearInterval(roomsTimer)
    roomsTimer = null
  }
  if (toastTimer) clearTimeout(toastTimer)
  msgSeq++
})

defineExpose({ refreshAll, loadRooms, loadMessages })
</script>

<style scoped>
.wxchat {
  position: relative;
  display: flex;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  flex: 1 1 auto;
  border-radius: var(--p115-r-card, 14px);
  background: var(--p115-bg-card);
  border: 1px solid var(--p115-border-hairline);
  box-shadow: var(--p115-shadow-card);
  overflow: hidden;
  font-family: var(--p115-font-sans);
  color: var(--p115-text-primary);
  box-sizing: border-box;
}

.wxchat *,
.wxchat *::before,
.wxchat *::after {
  box-sizing: border-box;
}

/* ---------------- Toast ---------------- */
.wxchat-toast {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 40;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: min(86%, 460px);
  padding: 8px 14px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 560;
  line-height: 1.35;
  color: var(--p115-text-primary);
  background: var(--p115-bg-card);
  border: 1px solid var(--p115-border-accent);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.18);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
}

.wxchat-toast--success {
  border-color: rgba(52, 199, 89, 0.45);
  color: var(--p115-green-ink, #15803d);
}

.wxchat-toast--error {
  border-color: rgba(255, 59, 48, 0.42);
  color: var(--p115-red-ink, #dc2626);
}

.wxchat-toast-enter-active,
.wxchat-toast-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}

.wxchat-toast-enter-from,
.wxchat-toast-leave-to {
  opacity: 0;
  transform: translate(-50%, -8px);
}

/* ---------------- 左侧会话栏 ---------------- */
.wxchat-rooms {
  width: 292px;
  flex: 0 0 292px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  background: var(--p115-bg-sidebar);
  border-right: 1px solid var(--p115-border-hairline);
}

.wxchat-rooms-head {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 12px 8px;
}

.wxchat-brand {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.wxchat-brand-icon {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  background: linear-gradient(135deg, #34c759 0%, #7fe36a 100%);
  box-shadow: 0 4px 12px rgba(52, 199, 89, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.4);
}

.wxchat-brand-text {
  min-width: 0;
}

.wxchat-brand-title {
  font-size: 0.88rem;
  font-weight: 650;
  line-height: 1.2;
  letter-spacing: -0.01em;
}

.wxchat-brand-sub {
  font-size: 0.67rem;
  color: var(--p115-text-tertiary);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wxchat-search {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  height: 34px;
  margin: 0 10px 8px;
  padding: 0 8px 0 9px;
  border-radius: 10px;
  background: var(--p115-bg-inset);
  border: 1px solid var(--p115-border-hairline);
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.wxchat-search:focus-within {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.2);
}

.wxchat-search-icon {
  color: var(--p115-text-tertiary);
  margin-right: 6px;
  flex-shrink: 0;
}

.wxchat-search-input {
  flex: 1 1 auto;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  font-size: 0.78rem;
}

.wxchat-search-input::placeholder {
  color: var(--p115-text-tertiary);
}

.wxchat-search-clear {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--p115-text-tertiary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  padding: 2px;
}

.wxchat-inline-error {
  flex-shrink: 0;
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0 10px 8px;
  padding: 7px 9px;
  border-radius: 9px;
  font-size: 0.72rem;
  line-height: 1.45;
  color: var(--p115-red-ink, #dc2626);
  background: rgba(255, 59, 48, 0.08);
  border: 1px solid rgba(255, 59, 48, 0.24);
}

.wxchat-inline-error--wide {
  margin: 10px 14px;
}

.wxchat-refresh-error {
  flex-shrink: 0;
}

.wxchat-inline-error-icon {
  flex-shrink: 0;
  margin-top: 1px;
}

.wxchat-inline-error-text {
  flex: 1 1 auto;
  min-width: 0;
  word-break: break-word;
}

.wxchat-mini-btn {
  appearance: none;
  flex-shrink: 0;
  border: 1px solid currentColor;
  background: transparent;
  color: inherit;
  border-radius: 999px;
  padding: 1px 8px;
  font-family: var(--p115-font-sans);
  font-size: 0.68rem;
  font-weight: 600;
  cursor: pointer;
  line-height: 1.5;
}

.wxchat-mini-btn:hover:not(:disabled) {
  background: rgba(255, 59, 48, 0.1);
}

.wxchat-mini-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.wxchat-room-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 2px 7px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  scrollbar-width: thin;
}

.wxchat-list-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 34px 16px;
  text-align: center;
  font-size: 0.75rem;
  line-height: 1.6;
  color: var(--p115-text-secondary);
}

.wxchat-empty-title {
  font-size: 0.85rem;
  font-weight: 650;
  color: var(--p115-text-primary);
}

.wxchat-room {
  appearance: none;
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px;
  border-radius: 11px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  text-align: left;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, transform 0.1s var(--p115-press, ease);
}

.wxchat-room:hover {
  background: var(--p115-bg-hover);
}

.wxchat-room:active {
  transform: scale(0.985);
}

.wxchat-room--active {
  background: rgba(52, 199, 89, 0.14);
  border-color: rgba(52, 199, 89, 0.32);
}

.wxchat-room--active:hover {
  background: rgba(52, 199, 89, 0.18);
}

.wxchat-avatar {
  width: 40px;
  height: 40px;
  flex-shrink: 0;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  font-size: 0.9rem;
  font-weight: 650;
  letter-spacing: -0.02em;
  line-height: 1;
  user-select: none;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32), 0 2px 6px rgba(15, 23, 42, 0.12);
}

.wxchat-avatar--sm {
  width: 32px;
  height: 32px;
  font-size: 0.78rem;
}

.wxchat-room-main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.wxchat-room-top {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.wxchat-room-name {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 0.82rem;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wxchat-room-time {
  flex-shrink: 0;
  font-size: 0.65rem;
  color: var(--p115-text-tertiary);
  font-variant-numeric: tabular-nums;
}

.wxchat-room-bottom {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.wxchat-room-preview {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 0.73rem;
  color: var(--p115-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wxchat-tag {
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  height: 16px;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 0.62rem;
  font-weight: 600;
  line-height: 1;
  background: rgba(91, 207, 250, 0.16);
  color: var(--p115-blue-ink, #0369a1);
}

.wxchat-tag--group {
  background: rgba(52, 199, 89, 0.16);
  color: var(--p115-green-ink, #15803d);
}

.wxchat-open {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 10px 10px;
  border-top: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-floating);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
}

.wxchat-open-label {
  font-size: 0.67rem;
  color: var(--p115-text-tertiary);
  padding-left: 2px;
}

.wxchat-open-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.wxchat-open-row input {
  flex: 1 1 auto;
  min-width: 0;
  height: 32px;
  border-radius: 9px;
  border: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-inset);
  color: var(--p115-text-primary);
  font-family: var(--p115-font-mono);
  font-size: 0.74rem;
  padding: 0 9px;
  outline: none;
}

.wxchat-open-row input:focus {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.2);
}

.wxchat-open-row input::placeholder {
  color: var(--p115-text-tertiary);
}

/* ---------------- 右侧聊天区 ---------------- */
.wxchat-chat {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--p115-bg-sheet, var(--p115-bg-card));
}

.wxchat-chat-head {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 9px 14px;
  min-width: 0;
  border-bottom: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-floating);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
}

.wxchat-back-btn {
  flex-shrink: 0;
}

.wxchat-chat-title-wrap {
  flex: 1 1 auto;
  min-width: 0;
}

.wxchat-chat-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 0.9rem;
  font-weight: 650;
  letter-spacing: -0.01em;
  line-height: 1.25;
}

.wxchat-chat-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wxchat-chat-sub {
  margin-top: 1px;
  font-size: 0.67rem;
  color: var(--p115-text-tertiary);
  font-family: var(--p115-font-mono);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wxchat-chat-actions {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 6px;
}

.wxchat-messages {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 8px 16px 18px;
  background:
    radial-gradient(1200px 400px at 20% 0%, rgba(91, 207, 250, 0.06), transparent 70%),
    radial-gradient(900px 360px at 100% 100%, rgba(52, 199, 89, 0.05), transparent 70%);
  scrollbar-width: thin;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
}

.wxchat-messages-empty {
  height: 100%;
  min-height: 180px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 28px 22px;
  text-align: center;
  font-size: 0.77rem;
  line-height: 1.65;
  color: var(--p115-text-secondary);
}

.wxchat-list-state--messages {
  min-height: 180px;
}

.wxchat-time-divider {
  display: flex;
  justify-content: center;
  margin: 14px 0 6px;
}

.wxchat-time-divider span {
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 0.68rem;
  color: var(--p115-text-tertiary);
  background: var(--p115-bg-card);
  border: 1px solid var(--p115-border-hairline);
  font-variant-numeric: tabular-nums;
}

.wxchat-system {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 90%;
  margin: 10px auto;
  text-align: center;
}

.wxchat-system-text {
  padding: 4px 11px;
  border-radius: 999px;
  font-size: 0.72rem;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--p115-text-secondary);
  background: var(--p115-bg-inset);
  border: 1px solid var(--p115-border-hairline);
}

.wxchat-msg {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 10px 0;
  min-width: 0;
}

.wxchat-msg--self {
  flex-direction: row-reverse;
}

.wxchat-msg-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  max-width: min(76%, 640px);
}

.wxchat-msg--other .wxchat-msg-main {
  align-items: flex-start;
}

.wxchat-msg--self .wxchat-msg-main {
  align-items: flex-end;
}

.wxchat-msg-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  margin-bottom: 4px;
  font-size: 0.68rem;
  color: var(--p115-text-tertiary);
  line-height: 1.3;
}

.wxchat-msg--self .wxchat-msg-meta {
  flex-direction: row-reverse;
}

.wxchat-sender {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 560;
  color: var(--p115-text-secondary);
}

.wxchat-type-badge {
  display: inline-flex;
  align-items: center;
  height: 17px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 0.62rem;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  background: rgba(91, 207, 250, 0.15);
  color: var(--p115-blue-ink, #0369a1);
}

.wxchat-type-badge--system {
  background: rgba(255, 159, 10, 0.16);
  color: var(--p115-amber-ink, #b45309);
}

.wxchat-msg-time {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.wxchat-recall {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 19px;
  padding: 0 7px;
  border-radius: 999px;
  border: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-card);
  color: var(--p115-red-ink, #dc2626);
  font-family: var(--p115-font-sans);
  font-size: 0.64rem;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.16s ease, background-color 0.16s ease, border-color 0.16s ease;
}

.wxchat-msg:hover .wxchat-recall,
.wxchat-msg:focus-within .wxchat-recall,
.wxchat-recall:focus-visible {
  opacity: 1;
}

.wxchat-recall:hover:not(:disabled) {
  background: rgba(255, 59, 48, 0.1);
  border-color: rgba(255, 59, 48, 0.3);
}

.wxchat-recall:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

@media (hover: none) {
  .wxchat-recall {
    opacity: 0.82;
  }
}

.wxchat-bubble {
  position: relative;
  max-width: 100%;
  min-width: 0;
  padding: 8px 12px;
  border-radius: 14px;
  font-size: 0.84rem;
  line-height: 1.55;
  color: var(--p115-text-primary);
  background: var(--p115-bg-card);
  border: 1px solid var(--p115-border-hairline);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05), inset 0 1px 0 rgba(255, 255, 255, 0.35);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.wxchat-msg--other .wxchat-bubble {
  border-top-left-radius: 4px;
}

.wxchat-msg--self .wxchat-bubble {
  border-top-right-radius: 4px;
}

.wxchat-bubble--own {
  background: linear-gradient(180deg, #99eb70 0%, #88dd5f 100%);
  border-color: rgba(52, 140, 36, 0.22);
  color: #0b2f12;
  box-shadow: 0 2px 8px rgba(52, 199, 89, 0.16), inset 0 1px 0 rgba(255, 255, 255, 0.35);
}

.wxchat-bubble--image,
.wxchat-bubble--video {
  padding: 5px;
}

.wxchat-text {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.55;
}

.wxchat-img-wrap {
  position: relative;
  display: block;
  margin: 0;
  padding: 0;
  border: none;
  background: transparent;
  border-radius: 10px;
  overflow: hidden;
  line-height: 0;
  cursor: zoom-in;
  max-width: 100%;
}

.wxchat-img {
  display: block;
  max-width: min(260px, 100%);
  max-height: 260px;
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: 10px;
  background: var(--p115-bg-inset);
}

.wxchat-video-badge {
  position: absolute;
  left: 8px;
  bottom: 8px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.62);
  color: #ffffff;
  font-size: 0.66rem;
  font-weight: 600;
  line-height: 1.5;
}

.wxchat-media-placeholder {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 4px 3px;
  max-width: 340px;
  min-width: 0;
}

.wxchat-media-placeholder-icon {
  flex-shrink: 0;
  color: var(--p115-text-secondary);
  margin-top: 2px;
}

.wxchat-media-placeholder-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.wxchat-media-placeholder-title {
  font-size: 0.78rem;
  font-weight: 600;
  line-height: 1.4;
}

.wxchat-media-path {
  font-family: var(--p115-font-mono);
  font-size: 0.7rem;
  line-height: 1.5;
  color: var(--p115-text-secondary);
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 96px;
  overflow: auto;
}

.wxchat-bubble--own .wxchat-media-path,
.wxchat-bubble--own .wxchat-file-sub,
.wxchat-bubble--own .wxchat-card-sub,
.wxchat-bubble--own .wxchat-card-url,
.wxchat-bubble--own .wxchat-voice-text,
.wxchat-bubble--own .wxchat-media-placeholder-icon,
.wxchat-bubble--own .wxchat-media-placeholder-title {
  color: rgba(11, 47, 18, 0.74);
}

.wxchat-voice {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.wxchat-voice-icon {
  width: 24px;
  height: 24px;
  flex-shrink: 0;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(91, 207, 250, 0.18);
  color: var(--p115-blue-ink, #0369a1);
}

.wxchat-bubble--own .wxchat-voice-icon {
  background: rgba(11, 47, 18, 0.12);
  color: #0b2f12;
}

.wxchat-voice-dur {
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.wxchat-voice-text {
  font-size: 0.75rem;
  line-height: 1.45;
  color: var(--p115-text-secondary);
  word-break: break-all;
}

.wxchat-file {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  min-width: 0;
  max-width: 340px;
}

.wxchat-file-icon {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  border-radius: 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: rgba(91, 207, 250, 0.16);
  color: var(--p115-blue-ink, #0369a1);
}

.wxchat-bubble--own .wxchat-file-icon {
  background: rgba(11, 47, 18, 0.1);
  color: #123f1e;
}

.wxchat-file-body {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.wxchat-file-title {
  font-weight: 620;
  line-height: 1.45;
  word-break: break-word;
}

.wxchat-file-sub {
  font-size: 0.72rem;
  line-height: 1.45;
  color: var(--p115-text-secondary);
  white-space: pre-wrap;
  word-break: break-word;
}

.wxchat-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  max-width: 360px;
}

.wxchat-card-title {
  font-weight: 620;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}

.wxchat-card-sub {
  font-size: 0.74rem;
  line-height: 1.45;
  color: var(--p115-text-secondary);
  white-space: pre-wrap;
  word-break: break-word;
}

.wxchat-card-url {
  font-family: var(--p115-font-mono);
  font-size: 0.7rem;
  line-height: 1.45;
  color: var(--p115-text-secondary);
  word-break: break-all;
  max-height: 64px;
  overflow: auto;
}

.wxchat-quote-ref {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 8px;
  background: var(--p115-bg-inset);
  border: 1px solid var(--p115-border-hairline);
  font-size: 0.74rem;
  line-height: 1.5;
  max-height: 110px;
  overflow: auto;
}

.wxchat-bubble--own .wxchat-quote-ref {
  background: rgba(11, 47, 18, 0.09);
  border-color: rgba(11, 47, 18, 0.12);
}

.wxchat-quote-mark {
  flex-shrink: 0;
  padding: 0 5px;
  height: 16px;
  display: inline-flex;
  align-items: center;
  border-radius: 4px;
  font-size: 0.62rem;
  font-weight: 600;
  background: rgba(255, 159, 10, 0.18);
  color: var(--p115-amber-ink, #b45309);
}

.wxchat-quote-text {
  min-width: 0;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--p115-text-secondary);
}

.wxchat-bubble--own .wxchat-quote-text,
.wxchat-bubble--own .wxchat-quote-ref {
  color: rgba(11, 47, 18, 0.76);
}

.wxchat-to-bottom {
  position: sticky;
  bottom: 4px;
  left: 50%;
  transform: translateX(-50%);
  margin-top: 6px;
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid var(--p115-border-accent);
  background: var(--p115-bg-card);
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  font-size: 0.7rem;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 4px 14px rgba(15, 23, 42, 0.14);
}

.wxchat-to-bottom:hover {
  background: var(--p115-bg-hover);
}

/* ---------------- 输入区 ---------------- */
.wxchat-composer {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 12px calc(9px + env(safe-area-inset-bottom, 0px));
  border-top: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-floating);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
}

.wxchat-composer-error {
  display: flex;
  align-items: flex-start;
  gap: 5px;
  padding: 5px 9px;
  border-radius: 8px;
  font-size: 0.72rem;
  line-height: 1.45;
  color: var(--p115-red-ink, #dc2626);
  background: rgba(255, 59, 48, 0.08);
  border: 1px solid rgba(255, 59, 48, 0.22);
  word-break: break-word;
}

.wxchat-composer-row {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  min-width: 0;
}

.wxchat-select {
  flex: 0 0 auto;
  width: 116px;
  height: 38px;
  padding: 0 8px;
  border-radius: 10px;
  border: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-inset);
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  font-size: 0.78rem;
  outline: none;
  cursor: pointer;
}

.wxchat-select option {
  background: var(--p115-bg-card);
  color: var(--p115-text-primary);
}

.wxchat-composer-input {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 38px;
  max-height: 130px;
  resize: vertical;
  padding: 8px 11px;
  border-radius: 11px;
  border: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-inset);
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  font-size: 0.83rem;
  line-height: 1.5;
  outline: none;
}

.wxchat-composer-input:focus,
.wxchat-select:focus {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.2);
}

.wxchat-composer-input::placeholder {
  color: var(--p115-text-tertiary);
}

.wxchat-composer-input:disabled,
.wxchat-select:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.wxchat-send-btn {
  flex-shrink: 0;
  min-width: 88px;
  height: 38px;
  min-height: 38px;
}

.wxchat-composer-hint {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 0.66rem;
  line-height: 1.45;
  color: var(--p115-text-tertiary);
}

.wxchat-composer-key {
  flex-shrink: 0;
  white-space: nowrap;
  opacity: 0.85;
}

/* ---------------- 未选择会话占位 ---------------- */
.wxchat-placeholder {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding: 32px;
  text-align: center;
  font-size: 0.79rem;
  line-height: 1.65;
  color: var(--p115-text-secondary);
}

.wxchat-placeholder-icon {
  width: 64px;
  height: 64px;
  margin-bottom: 6px;
  border-radius: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--p115-green-ink, #15803d);
  background: linear-gradient(135deg, rgba(52, 199, 89, 0.16), rgba(91, 207, 250, 0.16));
  border: 1px solid var(--p115-border-hairline);
}

/* ---------------- 大图预览 ---------------- */
.wxchat-lightbox {
  position: absolute;
  inset: 0;
  z-index: 50;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 26px;
  background: rgba(8, 12, 20, 0.72);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  cursor: zoom-out;
}

.wxchat-lightbox-close {
  position: absolute;
  top: 12px;
  right: 12px;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid rgba(255, 255, 255, 0.24);
  background: rgba(15, 23, 42, 0.55);
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.wxchat-lightbox-img {
  max-width: 100%;
  max-height: 100%;
  border-radius: 12px;
  box-shadow: 0 18px 60px rgba(0, 0, 0, 0.45);
  object-fit: contain;
}

/* ---------------- 动画 ---------------- */
@keyframes wxchat-spin-kf {
  to { transform: rotate(360deg); }
}

.wxchat-spin {
  animation: wxchat-spin-kf 0.9s linear infinite;
}

@media (prefers-reduced-motion: reduce) {
  .wxchat-spin {
    animation-duration: 2.4s;
  }
  .wxchat-room,
  .wxchat-recall,
  .wxchat-toast-enter-active,
  .wxchat-toast-leave-active {
    transition: none;
  }
}

/* ---------------- 响应式 ---------------- */
@media (max-width: 960px) {
  .wxchat-rooms {
    width: 250px;
    flex-basis: 250px;
  }
  .wxchat-messages {
    padding: 8px 12px 16px;
  }
}

@media (max-width: 760px) {
  .wxchat-rooms {
    width: 100%;
    flex: 1 1 auto;
    border-right: none;
  }

  .wxchat--has-room .wxchat-rooms {
    display: none;
  }

  .wxchat:not(.wxchat--has-room) .wxchat-chat {
    display: none;
  }

  .wxchat-chat-head {
    padding: 8px 10px;
    gap: 7px;
  }

  .wxchat-back-btn {
    width: 32px;
    height: 32px;
  }

  .wxchat-msg-main {
    max-width: 82%;
  }

  .wxchat-messages {
    padding: 6px 10px 14px;
  }

  .wxchat-composer {
    padding: 8px 9px calc(8px + env(safe-area-inset-bottom, 0px));
  }

  .wxchat-composer-row {
    flex-wrap: wrap;
  }

  .wxchat-select {
    width: 100%;
    height: 34px;
    order: 1;
  }

  .wxchat-composer-input {
    order: 2;
    flex: 1 1 140px;
  }

  .wxchat-send-btn {
    order: 3;
    min-width: 78px;
    height: 36px;
    min-height: 36px;
  }

  .wxchat-composer-key {
    display: none;
  }

  .wxchat-btn-label {
    display: none;
  }
}

@media (max-width: 420px) {
  .wxchat-sender {
    max-width: 110px;
  }
  .wxchat-msg-main {
    max-width: 84%;
  }
  .wxchat-bubble {
    font-size: 0.82rem;
    padding: 7px 10px;
  }
  .wxchat-avatar--sm {
    width: 30px;
    height: 30px;
    font-size: 0.74rem;
  }
}

/* ---------------- 消息操作 / 资料 / 转发 ---------------- */
.wxchat-avatar-btn {
  border: none;
  cursor: pointer;
  padding: 0;
  font: inherit;
}
.wxchat-avatar-btn:hover { filter: brightness(1.08); box-shadow: 0 0 0 2px rgba(91, 207, 250, 0.35); }
.wxchat-more-btn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--p115-text-tertiary);
  width: 24px;
  height: 22px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.wxchat-more-btn:hover { background: var(--p115-bg-hover); color: var(--p115-text-primary); }
.wxchat-menu-mask {
  position: fixed;
  inset: 0;
  z-index: 50;
  background: transparent;
}
.wxchat-context-menu {
  position: fixed;
  z-index: 51;
  min-width: 176px;
  padding: 5px;
  border-radius: 11px;
  background: var(--p115-bg-card, #fff);
  border: 1px solid var(--p115-border-hairline);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.2);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.wxchat-context-item {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--p115-text-primary);
  font: inherit;
  font-size: 0.8rem;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 7px;
  cursor: pointer;
}
.wxchat-context-item:hover { background: var(--p115-bg-hover); }
.wxchat-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 60;
  background: rgba(15, 23, 42, 0.36);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  box-sizing: border-box;
}
.wxchat-profile-card,
.wxchat-forward-card {
  width: min(420px, 100%);
  max-height: min(78vh, 620px);
  overflow: auto;
  border-radius: 16px;
  padding: 16px;
  background: var(--p115-bg-card, #fff);
  border: 1px solid var(--p115-border-hairline);
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.26);
  box-sizing: border-box;
  color: var(--p115-text-primary);
}
.wxchat-profile-head { display: flex; align-items: center; gap: 12px; margin-bottom: 12px; }
.wxchat-avatar--lg { width: 52px; height: 52px; min-width: 52px; font-size: 1.1rem; }
.wxchat-profile-title { flex: 1; min-width: 0; }
.wxchat-profile-name { font-size: 0.96rem; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wxchat-profile-sub { margin-top: 2px; font-size: 0.74rem; color: var(--p115-text-secondary); }
.wxchat-modal-close {
  appearance: none; border: none; background: transparent; color: var(--p115-text-secondary);
  cursor: pointer; width: 30px; height: 30px; border-radius: 8px; display: inline-flex; align-items: center; justify-content: center;
}
.wxchat-modal-close:hover { background: var(--p115-bg-hover); color: var(--p115-text-primary); }
.wxchat-profile-rows { display: flex; flex-direction: column; gap: 7px; padding: 10px 0; }
.wxchat-profile-row { display: flex; align-items: flex-start; gap: 10px; font-size: 0.78rem; line-height: 1.5; }
.wxchat-profile-row > span:first-child { width: 68px; flex-shrink: 0; color: var(--p115-text-tertiary); }
.wxchat-profile-row code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; word-break: break-all; }
.wxchat-profile-actions { display: flex; justify-content: flex-end; gap: 8px; padding-top: 10px; border-top: 1px solid var(--p115-border-hairline); }
.wxchat-forward-search { width: 100%; height: 34px; margin: 4px 0 8px; border: 1px solid var(--p115-border-hairline); border-radius: 9px; background: var(--p115-bg-inset); padding: 0 10px; color: var(--p115-text-primary); outline: none; box-sizing: border-box; }
.wxchat-forward-target { width: 100%; height: 34px; margin: 8px 0; border: 1px solid var(--p115-border-hairline); border-radius: 9px; background: var(--p115-bg-inset); padding: 0 10px; color: var(--p115-text-primary); outline: none; box-sizing: border-box; }
.wxchat-forward-list { max-height: 280px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; }
.wxchat-forward-room { appearance: none; border: 1px solid transparent; background: transparent; border-radius: 9px; padding: 6px 7px; display: flex; align-items: center; gap: 9px; cursor: pointer; text-align: left; width: 100%; color: var(--p115-text-primary); }
.wxchat-forward-room:hover { background: var(--p115-bg-hover); }
.wxchat-forward-room--active { background: var(--p115-bg-seg-pill, rgba(91,207,250,.16)); border-color: var(--p115-border-accent); }
.wxchat-forward-room-text { min-width: 0; display: flex; flex-direction: column; }
.wxchat-forward-room-name { font-size: 0.8rem; font-weight: 560; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wxchat-forward-room-id { font-size: 0.68rem; color: var(--p115-text-tertiary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* ---------------- 文件上传 / 头像图片 ---------------- */
.wxchat-avatar-img { width: 100%; height: 100%; object-fit: cover; border-radius: inherit; display: block; }
.wxchat-hidden-file { display: none; }
.wxchat-upload-btn { flex: 0 0 auto; height: 40px; white-space: nowrap; gap: 6px; }
.wxchat-attachment {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-bottom: 8px;
  padding: 7px 9px;
  border: 1px solid var(--p115-border-hairline);
  border-radius: 10px;
  background: var(--p115-bg-inset);
}
.wxchat-attachment-thumb {
  width: 42px; height: 42px; object-fit: cover; border-radius: 8px; flex-shrink: 0; background: var(--p115-bg-hover);
}
.wxchat-attachment-icon {
  width: 42px; height: 42px; border-radius: 8px; flex-shrink: 0; display: inline-flex; align-items: center; justify-content: center;
  background: var(--p115-bg-hover); color: var(--p115-text-secondary);
}
.wxchat-attachment-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.wxchat-attachment-name { font-size: 0.8rem; font-weight: 560; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wxchat-attachment-sub { font-size: 0.68rem; color: var(--p115-text-tertiary); }
.wxchat-attachment-remove { appearance: none; border: none; background: transparent; color: var(--p115-text-tertiary); cursor: pointer; width: 28px; height: 28px; border-radius: 7px; display: inline-flex; align-items: center; justify-content: center; }
.wxchat-attachment-remove:hover { background: var(--p115-bg-hover); color: var(--p115-text-primary); }

/* ---------------- 微信风格输入区 / 引用回复 ---------------- */
.wxchat-composer-row { align-items: flex-end; gap: 7px; }
.wxchat-upload-btn {
  appearance: none;
  flex: 0 0 36px;
  width: 36px;
  height: 36px;
  min-width: 36px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid var(--p115-border-hairline);
  background: var(--p115-bg-inset);
  color: var(--p115-text-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  align-self: flex-end;
  margin-bottom: 1px;
}
.wxchat-upload-btn:hover:not(:disabled) { background: var(--p115-bg-hover); color: var(--p115-text-primary); }
.wxchat-upload-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.wxchat-send-btn {
  flex: 0 0 auto;
  min-width: 58px;
  height: 36px;
  min-height: 36px;
  padding: 0 12px;
  border-radius: 18px;
  font-size: 0.78rem;
  gap: 4px;
  align-self: flex-end;
  margin-bottom: 1px;
}
.wxchat-quote-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 7px;
  padding: 6px 8px 6px 10px;
  border-left: 3px solid var(--p115-blue, #5bcffa);
  border-radius: 6px;
  background: var(--p115-bg-inset);
  color: var(--p115-text-secondary);
}
.wxchat-quote-bar-main { flex: 1; min-width: 0; font-size: 0.75rem; line-height: 1.45; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wxchat-quote-bar-name { font-weight: 600; color: var(--p115-text-primary); }
.wxchat-quote-bar-text { color: var(--p115-text-secondary); }
.wxchat-quote-bar-close {
  appearance: none; border: none; background: transparent; color: var(--p115-text-tertiary);
  width: 24px; height: 24px; border-radius: 50%; flex: 0 0 24px; display: inline-flex; align-items: center; justify-content: center; cursor: pointer;
}
.wxchat-quote-bar-close:hover { background: var(--p115-bg-hover); color: var(--p115-text-primary); }

/* ---------------- 微信式引用块（气泡下方） ---------------- */
.wxchat-quote-below {
  max-width: 100%;
  margin-top: 4px;
  padding: 5px 9px;
  border-radius: 8px;
  background: var(--p115-bg-inset);
  border: 1px solid var(--p115-border-hairline);
  color: var(--p115-text-secondary);
  font-size: 0.72rem;
  line-height: 1.45;
  overflow-wrap: anywhere;
  text-align: left;
}
.wxchat-quote-below--own {
  background: rgba(11, 47, 18, 0.08);
  border-color: rgba(11, 47, 18, 0.12);
  color: rgba(11, 47, 18, 0.75);
}
.wxchat-quote-below-text { display: block; }

.wxchat-quote-img {
  display: block;
  max-width: 220px;
  max-height: 160px;
  border-radius: 6px;
  object-fit: cover;
}

/* ---------------- 视频播放 ---------------- */
.wxchat-video-mask {
  position: fixed;
  inset: 0;
  z-index: 70;
  background: rgba(0, 0, 0, 0.72);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  box-sizing: border-box;
}
.wxchat-video-box {
  width: min(880px, 100%);
  max-height: 90vh;
  background: #0f1115;
  color: #fff;
  border-radius: 14px;
  overflow: hidden;
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.55);
  display: flex;
  flex-direction: column;
}
.wxchat-video-head {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 9px 12px; font-size: 0.8rem; color: #e5e7eb; border-bottom: 1px solid rgba(255,255,255,0.08);
}
.wxchat-video-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wxchat-video-box .wxchat-modal-close { color: #9ca3af; }
.wxchat-video-player { display: block; width: 100%; max-height: calc(90vh - 48px); background: #000; outline: none; }
.wxchat-video-loading, .wxchat-video-error {
  min-height: 220px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
  padding: 20px; color: #cbd5e1; font-size: 0.82rem; text-align: center;
}
.wxchat-video-error { color: #fca5a5; }

.wxchat-file--downloadable { cursor: pointer; }
.wxchat-file--downloadable:hover { background: var(--p115-bg-hover); }
.wxchat-file-download {
  flex-shrink: 0; display: inline-flex; align-items: center; gap: 4px; padding: 4px 7px; border-radius: 7px;
  font-size: 0.7rem; color: var(--p115-blue, #3b82f6); background: rgba(59, 130, 246, 0.1);
}
.wxchat-bubble--own .wxchat-file-download { color: #0b3b1c; background: rgba(11, 47, 18, 0.1); }

.wxchat-card-title { white-space: pre-wrap; word-break: break-word; }
.wxchat-quote-below-text { white-space: pre-wrap; word-break: break-word; }

/* 图片/视频消息：气泡按图片实际尺寸收缩，避免竖图/小图右侧底部出现留白 */
.wxchat-bubble--image,
.wxchat-bubble--video {
  padding: 0;
  width: fit-content;
  max-width: min(270px, 100%);
  background: transparent;
  border: none;
  box-shadow: none;
  border-radius: 10px;
}
.wxchat-bubble--image .wxchat-img-wrap,
.wxchat-bubble--video .wxchat-img-wrap {
  display: block;
  width: fit-content;
  max-width: 100%;
  margin: 0;
  padding: 0;
}
.wxchat-bubble--image .wxchat-img,
.wxchat-bubble--video .wxchat-img {
  max-width: min(260px, 100%);
  max-height: 260px;
  width: auto;
  height: auto;
}

.wxchat-load-older { display: flex; justify-content: center; padding: 4px 0 8px; font-size: 0.7rem; color: var(--p115-text-tertiary); }
.wxchat-load-older-btn { appearance: none; border: 1px solid var(--p115-border-hairline); background: var(--p115-bg-inset); color: var(--p115-text-secondary); border-radius: 999px; padding: 3px 10px; font: inherit; cursor: pointer; }
.wxchat-load-older-btn:hover { background: var(--p115-bg-hover); color: var(--p115-text-primary); }
.wxchat-load-older-end { opacity: 0.7; }

.wxchat-drop-mask { position: absolute; inset: 0; z-index: 60; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; pointer-events: none; border: 2px dashed rgba(74, 222, 128, 0.8); border-radius: 14px; background: rgba(15, 23, 42, 0.72); color: #e5f8e9; font-size: 0.9rem; font-weight: 600; }

.wxchat-bubble--emoji { padding: 0; border: none; background: transparent; box-shadow: none; }
.wxchat-emoji-wrap { display: block; margin: 0; padding: 0; border: none; background: transparent; cursor: zoom-in; }
.wxchat-emoji-img { display: block; width: auto; height: auto; max-width: min(160px, 100%); max-height: 160px; object-fit: contain; border-radius: 6px; }

.wxchat-rooms-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
</style>
