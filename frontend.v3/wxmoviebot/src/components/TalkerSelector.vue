<template>
  <div class="talker-selector">
    <div class="talker-selected">
      <span v-if="!selectedItems.length" class="talker-empty">未选择（留空）</span>
      <span v-for="item in selectedItems" :key="item.id" class="talker-chip" :class="{ 'talker-chip--missing': item.missing }">
        <span class="talker-chip-main">{{ item.name }}</span>
        <code class="talker-chip-id">{{ item.id }}</code>
        <span class="talker-chip-type">{{ item.typeLabel }}</span>
        <button type="button" class="talker-chip-remove" title="移除" @click="removeToken(item.id)">×</button>
      </span>
    </div>

    <div class="talker-tools">
      <div class="talker-search-wrap">
        <v-icon size="15" icon="mdi-magnify" class="talker-search-icon" />
        <input v-model="query" type="text" class="talker-input" :placeholder="single ? '搜索群名 / 昵称 / ID' : '搜索群名 / 昵称 / ID（可多选）'" @focus="expanded = true" />
        <button v-if="query" type="button" class="talker-clear" title="清空搜索" @click="query = ''">×</button>
      </div>
      <button type="button" class="talker-refresh" :disabled="loading" title="重新读取会话列表" @click="$emit('refresh')">
        <v-icon size="14" icon="mdi-refresh" />
      </button>
      <button type="button" class="talker-toggle" :aria-expanded="expanded" title="展开或收起会话列表" @click="expanded = !expanded">
        <v-icon size="14" :icon="expanded ? 'mdi-chevron-up' : 'mdi-chevron-down'" />
        <span>{{ expanded ? '收起' : '展开' }}</span>
      </button>
    </div>

    <div v-if="showList" class="talker-list">
      <div v-if="loading" class="talker-list-hint">正在读取会话列表…</div>
      <template v-else>
        <div v-if="!filteredRooms.length" class="talker-list-hint">没有匹配的会话；可在下方手动粘贴 ID。</div>
        <button v-for="room in filteredRooms" :key="room.id" type="button" class="talker-option"
                :class="{ 'talker-option--active': isSelected(room.id) }" @click="toggleRoom(room)">
          <span class="talker-option-check">{{ isSelected(room.id) ? '✓' : '' }}</span>
          <span class="talker-option-name">{{ room.name }}</span>
          <code class="talker-option-id">{{ room.id }}</code>
          <span class="talker-option-type">{{ room.typeLabel }}</span>
        </button>
      </template>
    </div>

    <div class="talker-manual">
      <input v-model="manual" type="text" class="talker-input talker-manual-input"
             :placeholder="single ? '手动粘贴 wxid / 群 ID（兜底）' : '手动粘贴 wxid / 群 ID，多个用逗号或空格分隔（兜底）'"
             @keydown.enter.prevent="addManual" />
      <button type="button" class="talker-add-btn" @click="addManual">添加 ID</button>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  rooms: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  single: { type: Boolean, default: false },
  allowFilehelper: { type: Boolean, default: true },
})
const emit = defineEmits(['update:modelValue', 'refresh'])

const query = ref('')
const manual = ref('')
const expanded = ref(false)

const SEP = /[\s,，;；]+/

const tokens = computed(() => {
  const out = []
  for (const raw of String(props.modelValue || '').split(SEP)) {
    const id = raw.trim()
    if (id && !out.includes(id)) out.push(id)
  }
  return out
})

function typeLabel(type) {
  const value = String(type || '').toLowerCase()
  if (value === 'group') return '群聊'
  if (value === 'private') return '私聊'
  return value || '会话'
}

const roomMap = computed(() => {
  const map = new Map()
  for (const room of props.rooms || []) {
    if (!room || typeof room !== 'object') continue
    const id = String(room.id || room.username || room.talker || '').trim()
    if (!id) continue
    const type = String(room.type || (id.endsWith('@chatroom') ? 'group' : 'private')).toLowerCase()
    map.set(id, {
      id,
      name: String(room.name || room.nickname || room.conRemark || room.display_name || id),
      type,
      typeLabel: typeLabel(type),
    })
  }
  if (props.allowFilehelper && !map.has('filehelper')) {
    map.set('filehelper', {
      id: 'filehelper',
      name: '文件传输助手',
      type: 'private',
      typeLabel: '私聊',
    })
  }
  return map
})

const selectedItems = computed(() => tokens.value.map((id) => {
  const room = roomMap.value.get(id)
  if (room) return { ...room, missing: false }
  return {
    id,
    name: '已保存的 ID（不在当前会话列表）',
    type: id.endsWith('@chatroom') ? 'group' : 'private',
    typeLabel: id.endsWith('@chatroom') ? '群聊' : '私聊',
    missing: true,
  }
}))

const filteredRooms = computed(() => {
  const q = query.value.trim().toLowerCase()
  const all = Array.from(roomMap.value.values())
  if (!q) return all.slice(0, 80)
  return all.filter((room) => (
    room.name.toLowerCase().includes(q)
    || room.id.toLowerCase().includes(q)
    || room.typeLabel.toLowerCase().includes(q)
  )).slice(0, 80)
})

const showList = computed(() => expanded.value)

function isSelected(id) {
  return tokens.value.includes(id)
}

function commit(list) {
  const clean = []
  for (const raw of list) {
    const id = String(raw || '').trim()
    if (id && !clean.includes(id)) clean.push(id)
  }
  if (props.single) {
    emit('update:modelValue', clean.length ? clean[0] : '')
    return
  }
  emit('update:modelValue', clean.join(', '))
}

function toggleRoom(room) {
  if (!room || !room.id) return
  if (props.single) {
    commit([room.id])
    return
  }
  const list = [...tokens.value]
  const idx = list.indexOf(room.id)
  if (idx >= 0) list.splice(idx, 1)
  else list.push(room.id)
  commit(list)
}

function removeToken(id) {
  commit(tokens.value.filter((token) => token !== id))
}

function addManual() {
  const raw = manual.value.trim()
  if (!raw) return
  const parts = raw.split(SEP).map((x) => x.trim()).filter(Boolean)
  if (!parts.length) return
  if (props.single) {
    commit([parts[0]])
  } else {
    commit([...tokens.value, ...parts])
  }
  manual.value = ''
}
</script>

<style scoped>
.talker-selector {
  width: 100%;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.talker-selected {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 26px;
  align-items: center;
}

.talker-empty {
  font-size: 0.76rem;
  color: var(--p115-text-tertiary);
}

.talker-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 6px 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--p115-border-accent);
  background: var(--p115-bg-inset);
  font-size: 0.76rem;
  color: var(--p115-text-primary);
}

.talker-chip--missing {
  border-style: dashed;
}

.talker-chip-main {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 560;
}

.talker-chip-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.68rem;
  color: var(--p115-text-secondary);
}

.talker-chip-type {
  font-size: 0.66rem;
  color: var(--p115-text-tertiary);
  white-space: nowrap;
}

.talker-chip-remove {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--p115-text-tertiary);
  cursor: pointer;
  font-size: 0.9rem;
  line-height: 1;
  padding: 1px 3px;
  border-radius: 999px;
}

.talker-chip-remove:hover {
  color: #d34a4a;
  background: var(--p115-bg-hover);
}

.talker-tools,
.talker-manual {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.talker-search-wrap {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 5px;
  height: 34px;
  padding: 0 8px;
  border: 1px solid var(--p115-border-hairline);
  border-radius: 9px;
  background: var(--p115-bg-inset);
}

.talker-search-wrap:focus-within {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.18);
}

.talker-search-icon {
  color: var(--p115-text-tertiary);
  flex-shrink: 0;
}

.talker-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 32px;
  padding: 0 9px;
  border: 1px solid var(--p115-border-hairline);
  border-radius: 9px;
  background: var(--p115-bg-inset);
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans, inherit);
  font-size: 0.78rem;
  outline: none;
}

.talker-search-wrap .talker-input {
  border: none;
  background: transparent;
  height: 30px;
  padding: 0;
}

.talker-input:focus {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.18);
}

.talker-clear {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--p115-text-tertiary);
  cursor: pointer;
  font-size: 0.95rem;
  padding: 0 2px;
}

.talker-refresh,
.talker-toggle,
.talker-add-btn {
  appearance: none;
  border: 1px solid var(--p115-border-hairline);
  border-radius: 9px;
  background: var(--p115-bg-card);
  color: var(--p115-text-secondary);
  cursor: pointer;
  height: 34px;
  padding: 0 9px;
  font-size: 0.76rem;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.talker-refresh:hover,
.talker-toggle:hover,
.talker-add-btn:hover {
  border-color: var(--p115-border-accent);
  color: var(--p115-text-primary);
}

.talker-add-btn {
  height: 32px;
}

.talker-list {
  max-height: 196px;
  overflow-y: auto;
  border: 1px solid var(--p115-border-hairline);
  border-radius: 10px;
  background: var(--p115-bg-inset);
  padding: 4px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.talker-list-hint {
  padding: 9px 10px;
  font-size: 0.75rem;
  color: var(--p115-text-secondary);
}

.talker-option {
  appearance: none;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--p115-text-primary);
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6px 8px;
  text-align: left;
  font-family: var(--p115-font-sans, inherit);
  font-size: 0.78rem;
  min-width: 0;
}

.talker-option:hover {
  background: var(--p115-bg-hover);
}

.talker-option--active {
  border-color: var(--p115-border-accent);
  background: rgba(91, 207, 250, 0.12);
}

.talker-option-check {
  width: 15px;
  flex-shrink: 0;
  color: var(--p115-blue-ink, #0284c7);
  font-weight: 700;
}

.talker-option-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.talker-option-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.68rem;
  color: var(--p115-text-secondary);
  max-width: 44%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.talker-option-type {
  flex-shrink: 0;
  font-size: 0.66rem;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--p115-bg-card);
  color: var(--p115-text-secondary);
}
</style>
