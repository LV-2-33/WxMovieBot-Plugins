<template>
  <div
    class="p115-page-host p115-scope wxpage"
    :data-p115-theme="themeMode"
    :data-p115-transparent="isTransparent ? 'true' : 'false'"
  >
    <div class="p115-window wxpage-window">
      <div class="p115-aurora" />
      <header class="p115-window-header wxpage-header">
        <div class="p115-header-brand">
          <div class="p115-squircle-icon"><v-icon icon="mdi-wechat" size="21" /></div>
          <div class="p115-header-titles">
            <div class="p115-header-title">
              <span>微信影视助手</span>
              <span class="p115-badge p115-badge--blue"><span class="p115-badge-dot" />聊天控制台</span>
            </div>
            <div class="p115-header-subtitle">
              读取聊天记录 · 全类型发送 · 长按消息操作 · 点击头像查看 wxid
            </div>
          </div>
        </div>
        <div class="wxpage-actions">
          <button type="button" class="p115-btn p115-btn--primary p115-btn--sm" title="打开配置" @click="$emit('switch')">
            <v-icon size="15" icon="mdi-cog-outline" /><span>设置</span>
          </button>
          <button type="button" class="p115-btn p115-btn--ghost p115-btn--icon p115-btn--sm" title="关闭" aria-label="关闭" @click="$emit('close')">
            <v-icon size="17" icon="mdi-close" />
          </button>
        </div>
      </header>
      <div class="p115-window-body wxpage-body">
        <ChatConsole :api="api" />
      </div>
    </div>
  </div>
</template>

<script setup>
import ChatConsole from './ChatConsole.vue'
import { useThemeAdapter } from './composables/useThemeAdapter.js'
import '../styles/apple-theme.css'

defineProps({
  api: { type: [Object, Function], default: null },
  initialConfig: { type: Object, default: () => ({}) },
})
defineEmits(['save', 'close', 'switch'])
const { isTransparent, themeMode } = useThemeAdapter()
</script>

<style scoped>
.wxpage-window {
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.wxpage-header { flex: 0 0 auto; }
.wxpage-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.p115-window-body.wxpage-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 0;
  overflow: hidden;
  display: flex;
}
@media (max-width: 720px) {
  .wxpage-header { padding: 10px 12px; }
  .wxpage-header .p115-header-subtitle { display: none; }
  .p115-window-body.wxpage-body { padding: 0; }
}
</style>
