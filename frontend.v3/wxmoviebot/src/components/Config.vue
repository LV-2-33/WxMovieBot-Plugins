<template>
  <div class="p115-page-host p115-scope" :data-p115-theme="themeMode" :data-p115-transparent="isTransparent ? 'true' : 'false'" @wheel="handleWheel">
    <div class="p115-window">
      <div class="p115-aurora" />
      <header class="p115-window-header">
        <div class="p115-header-brand">
          <div class="p115-squircle-icon"><v-icon icon="mdi-cog-outline" size="21" /></div>
          <div class="p115-header-titles">
            <div class="p115-header-title">
              <span>微信影视助手配置</span>
              <span v-if="isDirty" class="p115-badge p115-badge--amber"><span class="p115-badge-dot" />有未保存修改</span>
              <span v-else-if="!loading" class="p115-badge p115-badge--blue"><span class="p115-badge-dot" />已同步</span>
            </div>
            <div class="p115-header-subtitle">支持 ⌘K / Ctrl+K 检索配置项 · ⌘S / Ctrl+S 一键保存 · 自动保护未保存变更</div>
          </div>
        </div>
        <div class="d-flex align-center gap-2 flex-shrink-0">
          <button type="button" class="p115-btn p115-btn--primary p115-btn--sm" title="返回聊天控制台" @click="$emit('switch')">
            <v-icon size="15" icon="mdi-arrow-left" /><span class="d-none d-sm-inline">返回聊天</span>
          </button>
          <button v-if="isDirty" type="button" class="p115-btn p115-btn--subtle p115-btn--sm" title="放弃当前修改并恢复至上次加载状态" @click="resetToLoaded">
            <v-icon size="15" icon="mdi-restore" /><span class="d-none d-sm-inline">还原更改</span>
          </button>
          <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" :disabled="loading" title="重新读取 MoviePilot 配置" @click="loadConfig">
            <v-icon size="15" icon="mdi-refresh" /><span class="d-none d-sm-inline">重新加载</span>
          </button>
          <button type="button" class="p115-btn p115-btn--ghost p115-btn--icon p115-btn--sm" title="关闭窗口" aria-label="关闭窗口" @click="$emit('close')">
            <v-icon size="17" icon="mdi-close" />
          </button>
        </div>
      </header>

      <div class="p115-config-shell">
        <aside class="p115-config-sidebar">
          <div class="p115-search-wrap">
            <v-icon size="16" icon="mdi-magnify" class="p115-search-icon" />
            <input ref="searchInputRef" v-model="searchQuery" type="text" class="p115-search-input" placeholder="搜索配置项（⌘K / Ctrl+K）" />
            <button v-if="searchQuery" type="button" class="p115-search-clear" @click="searchQuery = ''">
              <v-icon size="14" icon="mdi-close-circle" />
            </button>
          </div>
          <div v-if="searchQuery.trim()" class="p115-search-results">
            <div v-if="searchResults.length === 0" class="p115-search-empty">没有匹配的配置项</div>
            <button v-for="hit in searchResults.slice(0, 30)" :key="hit.key" type="button" class="p115-search-hit" @click="jumpToField(hit)">
              <div class="d-flex align-center gap-1.5 mb-0.5">
                <span class="p115-badge p115-badge--blue">{{ hit.categoryLabel }}</span>
                <span class="text-caption font-weight-bold">{{ hit.group }}</span>
              </div>
              <div class="p115-search-hit-title">{{ hit.label }}</div>
            </button>
          </div>
          <nav v-else class="p115-sidebar-nav">
            <button v-for="cat in categories" :key="cat.key" type="button" class="p115-nav-item"
                    :class="{ 'p115-nav-item--active': mainCategory === cat.key }" @click="mainCategory = cat.key">
              <span class="p115-nav-icon-box" :style="{ background: 'linear-gradient(135deg, ' + cat.color + ' 0%, ' + cat.color + 'cc 100%)', color: '#ffffff' }">
                <v-icon size="16" :icon="cat.icon" />
              </span>
              <span class="p115-nav-label">{{ cat.label }}</span>
              <span class="p115-nav-badge p115-tabular">{{ countCategory(cat) }}</span>
            </button>
          </nav>
          <div class="p115-mobile-catbar">
            <AppleSegmentedControl v-model="mainCategory" :items="categories.map(c => ({ label: c.label, value: c.key }))" />
          </div>
        </aside>

        <main ref="contentPaneRef" class="p115-config-stage">
          <div v-if="message.text" class="p115-callout mb-4" :class="`p115-callout--${message.type === 'success' ? 'success' : message.type === 'error' ? 'error' : message.type === 'warning' ? 'warn' : 'info'}`">
            <v-icon size="18" :color="message.type === 'error' ? 'error' : message.type === 'success' ? 'success' : 'info'"
                    :icon="message.type === 'success' ? 'mdi-check-circle-outline' : 'mdi-information-outline'" class="mt-0.5 flex-shrink-0" />
            <span class="flex-grow-1">{{ message.text }}</span>
            <button type="button" class="p115-btn p115-btn--ghost p115-btn--icon" @click="message.text = ''"><v-icon size="16" icon="mdi-close" /></button>
          </div>
          <v-skeleton-loader v-if="loading" type="article, actions" class="bg-transparent" />
          <div v-else class="p115-stage-inner">
            <div v-if="visibleGroups.length === 0" class="p115-settings-section">
              <div class="p115-bezel"><div class="p115-bezel-core p115-settings-padded">没有匹配的配置项</div></div>
            </div>
            <div v-for="group in visibleGroups" :key="group.id" :id="'group-' + group.id" class="p115-section-stack">
              <AppleSettingsGroup :title="group.title" :subtitle="group.subtitle" :icon="group.icon">
                <template v-for="field in group.fields" :key="field.key">
                  <AppleSettingsRow :title="field.label" :vertical="field.type === 'textarea' || field.type === 'text' || !!field.talkerSelector" :wide-control="field.type === 'select'">
                    <v-switch v-if="field.type === 'switch'" v-model="config[field.key]" color="success" density="compact" hide-details inset />
                    <v-select v-else-if="field.type === 'select'" v-model="config[field.key]" :items="field.items" :multiple="field.multiple" :chips="field.chips" :clearable="field.chips" density="compact" variant="outlined" hide-details />
                    <v-textarea v-else-if="field.type === 'textarea'" v-model="config[field.key]" :rows="field.rows || 3" :placeholder="field.placeholder || ''" auto-grow clearable variant="outlined" hide-details />
                    <div v-else-if="field.talkerSelector" class="p115-talker-wrap">
                      <TalkerSelector :model-value="config[field.key] == null ? '' : String(config[field.key])" :rooms="talkerRooms" :loading="talkerRoomsLoading" :single="!!field.singleTalker" @update:model-value="updateTalkerField(field.key, $event)" @refresh="loadTalkerRooms(true)" />
                      <div v-if="!field.singleTalker" class="p115-talker-mode">
                        <span class="p115-talker-exclude-label">所选会话不生效（反选）</span>
                        <v-switch v-model="config[field.key + '_exclude']" color="success" density="compact" hide-details inset class="p115-talker-exclude-switch" aria-label="所选会话不生效（反选）" />
                      </div>
                    </div>
                    <v-text-field v-else v-model="config[field.key]" :type="field.password ? 'password' : 'text'" :placeholder="field.placeholder || ''" density="compact" variant="outlined" hide-details clearable />
                  </AppleSettingsRow>
                </template>
              </AppleSettingsGroup>
            </div>
            <div v-if="mainCategory === 'permission' && !searchQuery.trim()" class="p115-section-stack mt-4">
              <AppleSettingsGroup title="已忽略的发送者" subtitle="配置项与 /忽略 命令加入的 wxid；移除会同时清理配置项和运行时名单" icon="mdi-account-cancel-outline">
                <template #action>
                  <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" :disabled="ignoreLoading" @click="loadIgnoreList">
                    <v-icon size="14" icon="mdi-refresh" /><span>刷新</span>
                  </button>
                </template>
                <div class="p115-ignore-wrap">
                  <div v-if="ignoreLoading" class="p115-ignore-empty">正在读取忽略名单…</div>
                  <div v-else-if="!ignoreList.length" class="p115-ignore-empty">还没有忽略任何发送者。可在上方「忽略发送者 wxid」填写后保存，或在微信里发 /忽略 昵称 / wxid。</div>
                  <div v-else class="p115-ignore-table-wrap">
                    <table class="p115-ignore-table">
                      <thead>
                        <tr><th>wxid</th><th>备注 / 昵称</th><th>来源</th><th class="p115-ignore-actions-col">操作</th></tr>
                      </thead>
                      <tbody>
                        <tr v-for="item in ignoreList" :key="item.wxid">
                          <td><code class="p115-ignore-wxid">{{ item.wxid }}</code></td>
                          <td>{{ item.name || '—' }}</td>
                          <td><span class="p115-badge p115-badge--blue">{{ item.source || '忽略名单' }}</span></td>
                          <td class="p115-ignore-actions-col">
                            <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm p115-ignore-remove" @click="removeIgnored(item.wxid)">移除</button>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </AppleSettingsGroup>
            </div>
            <div v-if="mainCategory === 'chat' && !searchQuery.trim()" class="p115-section-stack mt-4">
              <AppleSettingsGroup title="固定问答" subtitle="不调用 AI 的确定性回复 / 自定义 fixed_replies 规则" icon="mdi-comment-question-outline">
                <template #action>
                  <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" :disabled="fixedQaLoading" @click="loadFixedQa">
                    <v-icon size="14" icon="mdi-refresh" /><span>刷新</span>
                  </button>
                </template>
                <div class="p115-qa-wrap">
                  <div v-if="fixedQaLoading" class="p115-qa-empty">正在读取固定问答…</div>
                  <template v-else>
                    <div class="p115-qa-subtitle">自定义固定回复（fixed_replies）</div>
                    <div v-if="!fixedQa.custom.length" class="p115-qa-empty">还没有自定义规则。可在上方「固定回复」按「关键词 => 回复」或「re:正则 => 回复」添加。</div>
                    <div v-else class="p115-qa-table-wrap">
                      <table class="p115-qa-table">
                        <thead><tr><th>匹配方式</th><th>关键词 / 正则</th><th>回复</th></tr></thead>
                        <tbody>
                          <tr v-for="(rule, idx) in fixedQa.custom" :key="idx">
                            <td><span class="p115-badge" :class="rule.type === 'regex' ? 'p115-badge--amber' : 'p115-badge--blue'">{{ rule.type === 'regex' ? '正则' : '包含' }}</span></td>
                            <td><code class="p115-qa-code">{{ rule.keyword }}</code></td>
                            <td><pre class="p115-qa-pre">{{ rule.reply }}</pre></td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                    <div class="p115-qa-subtitle">关键词语音自动回复（fixed_voice_replies）</div>
                    <div v-if="!fixedQa.voiceCustom.length" class="p115-qa-empty">还没有语音规则。可在上方「关键词语音自动回复」按「关键词 => 语音路径/URL」或「re:正则 => …」添加。</div>
                    <div v-else class="p115-qa-table-wrap">
                      <table class="p115-qa-table">
                        <thead><tr><th>匹配方式</th><th>关键词 / 正则</th><th>语音路径 / URL</th></tr></thead>
                        <tbody>
                          <tr v-for="(rule, idx) in fixedQa.voiceCustom" :key="idx">
                            <td><span class="p115-badge" :class="rule.type === 'regex' ? 'p115-badge--amber' : 'p115-badge--blue'">{{ rule.type === 'regex' ? '正则' : '包含' }}</span></td>
                            <td><code class="p115-qa-code">{{ rule.keyword }}</code></td>
                            <td><pre class="p115-qa-pre">{{ rule.reply }}</pre></td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                    <div class="p115-qa-subtitle">内置固定问答 / 确定性命令</div>
                    <div class="p115-qa-table-wrap">
                      <table class="p115-qa-table">
                        <thead><tr><th>场景</th><th>触发</th><th>回复 / 行为</th></tr></thead>
                        <tbody>
                          <tr v-for="item in fixedQa.builtin" :key="item.name">
                            <td class="p115-qa-name">{{ item.name }}</td>
                            <td><pre class="p115-qa-pre">{{ item.trigger }}</pre></td>
                            <td><pre class="p115-qa-pre">{{ item.reply }}</pre></td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </template>
                </div>
              </AppleSettingsGroup>
            </div>
          </div>
        </main>
      </div>

      <footer class="p115-window-footer p115-config-footer">
        <div class="d-flex align-center gap-2 text-caption p115-config-footer-info">
          <span v-if="isDirty" class="p115-badge p115-badge--amber"><span class="p115-badge-dot" />{{ dirtyCount }} 项已修改</span>
          <span v-else class="p115-badge p115-badge--blue"><span class="p115-badge-dot" />配置已同步</span>
        </div>
        <div class="p115-config-actions">
          <button type="button" class="p115-btn p115-btn--subtle" :disabled="!isDirty || saveLoading" @click="resetToLoaded">
            <v-icon size="16" icon="mdi-restore" /><span>还原更改</span>
          </button>
          <button type="button" class="p115-btn p115-btn--primary" :disabled="saveLoading || loading" @click="saveConfig">
            <v-progress-circular v-if="saveLoading" indeterminate size="14" width="2" />
            <v-icon v-else size="16" icon="mdi-content-save-outline" /><span>保存配置</span>
          </button>
        </div>
      </footer>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { categories, fields, defaults } from '../data/configSchema.js'
import { useThemeAdapter } from './composables/useThemeAdapter.js'
import AppleSettingsGroup from './ui/AppleSettingsGroup.vue'
import AppleSettingsRow from './ui/AppleSettingsRow.vue'
import AppleSegmentedControl from './ui/AppleSegmentedControl.vue'
import TalkerSelector from './TalkerSelector.vue'
import '../styles/apple-theme.css'

const props = defineProps({
  api: { type: [Object, Function], default: null },
  initialConfig: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['save', 'close', 'switch'])
const { isTransparent, themeMode } = useThemeAdapter()

const PLUGIN_ID = 'WxMovieBot'
const loading = ref(true)
const saveLoading = ref(false)
const mainCategory = ref('basic')
const searchQuery = ref('')
const contentPaneRef = ref(null)
const searchInputRef = ref(null)
const config = reactive({})
const loaded = ref({})
const message = reactive({ text: '', type: 'info' })
const ignoreList = ref([])
const ignoreLoading = ref(false)
const fixedQa = ref({ custom: [], voiceCustom: [], builtin: [] })
const fixedQaLoading = ref(false)
const talkerRooms = ref([])
const talkerRoomsLoading = ref(false)

const fieldGroups = computed(() => {
  const out = []
  for (const cat of categories) {
    for (const g of cat.groups) {
      const fs = (g.fields || []).filter((k) => fields[k]).map((k) => ({ key: k, ...fields[k] }))
      if (!fs.length) continue
      out.push({ id: `${cat.key}:${g.key}`, catKey: cat.key, catLabel: cat.label, title: g.key, subtitle: cat.label, icon: cat.icon, fields: fs })
    }
  }
  return out
})

const visibleGroups = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (q) {
    const fg = []
    for (const g of fieldGroups.value) {
      const fs = g.fields.filter((f) => {
        const k = f.key
        return k.toLowerCase().includes(q) || String(f.label || '').toLowerCase().includes(q)
      })
      if (fs.length) fg.push({ ...g, fields: fs, subtitle: `${g.catLabel} · ${g.title}` })
    }
    return fg
  }
  return fieldGroups.value.filter((g) => g.catKey === mainCategory.value)
})

const searchResults = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return []
  const hits = []
  for (const g of fieldGroups.value) {
    for (const f of g.fields) {
      const k = f.key
      if (k.toLowerCase().includes(q) || String(f.label || '').toLowerCase().includes(q)) {
        hits.push({ key: k, label: f.label, group: g.title, categoryLabel: g.catLabel, catKey: g.catKey })
      }
    }
  }
  return hits
})

const snapshot = () => JSON.stringify(config)
const isDirty = computed(() => !loading.value && snapshot() !== JSON.stringify(loaded.value))
const dirtyCount = computed(() => {
  let n = 0
  for (const k of Object.keys(config)) if (String(config[k]) !== String(loaded.value[k])) n++
  return n
})

function countCategory(cat) {
  return cat.groups.reduce((n, g) => n + (g.fields || []).filter((k) => fields[k]).length, 0)
}
function jumpToField(hit) {
  searchQuery.value = ''
  mainCategory.value = hit.catKey
  nextTick(() => {
    const el = document.getElementById('group-' + hit.catKey + ':' + hit.group)
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}
function resetToLoaded() {
  for (const k of Object.keys(config)) delete config[k]
  Object.assign(config, JSON.parse(JSON.stringify(loaded.value)))
}
async function loadIgnoreList() {
  if (!props.api || typeof props.api.get !== 'function') { ignoreList.value = []; return }
  ignoreLoading.value = true
  try {
    const data = await props.api.get(`plugin/${PLUGIN_ID}/ignore_list`)
    const items = Array.isArray(data) ? data : (data?.items || [])
    ignoreList.value = Array.isArray(items) ? items : []
  } catch (e) {
    console.warn('load ignore list failed', e)
    ignoreList.value = []
  } finally {
    ignoreLoading.value = false
  }
}
async function loadFixedQa() {
  if (!props.api || typeof props.api.get !== 'function') { fixedQa.value = { custom: [], voiceCustom: [], builtin: [] }; return }
  fixedQaLoading.value = true
  try {
    const data = await props.api.get(`plugin/${PLUGIN_ID}/fixed_qa`)
    fixedQa.value = {
      custom: Array.isArray(data?.custom) ? data.custom : [],
      voiceCustom: Array.isArray(data?.voice_custom) ? data.voice_custom : [],
      builtin: Array.isArray(data?.builtin) ? data.builtin : [],
    }
  } catch (e) {
    console.warn('load fixed qa failed', e)
    fixedQa.value = { custom: [], voiceCustom: [], builtin: [] }
  } finally {
    fixedQaLoading.value = false
  }
}
async function loadTalkerRooms(showLoading = false) {
  if (!props.api || typeof props.api.get !== 'function') {
    talkerRooms.value = []
    return
  }
  talkerRoomsLoading.value = true
  try {
    const data = await props.api.get(`plugin/${PLUGIN_ID}/chat_rooms`)
    const payload = (data && data.data && !data.rooms) ? data.data : data
    const list = Array.isArray(payload) ? payload : (payload?.rooms || data?.rooms || [])
    talkerRooms.value = Array.isArray(list) ? list : []
  } catch (e) {
    console.warn('load talker rooms failed', e)
    talkerRooms.value = []
  } finally {
    talkerRoomsLoading.value = false
  }
}
function updateTalkerField(key, value) {
  // 只有管理员主动选择/添加/移除某个会话时才写回该字段
  config[key] = value
}
async function removeIgnored(wxid) {
  if (!wxid) return
  if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
    if (!window.confirm(`确认移除已忽略发送者 ${wxid}？`)) return
  }
  try {
    if (!props.api || typeof props.api.post !== 'function') throw new Error('保存接口不可用')
    const res = await props.api.post(`plugin/${PLUGIN_ID}/ignore_remove`, { wxid })
    if (res && res.code !== undefined && res.code !== 0) throw new Error(res.msg || '移除失败')
    // 同步上方 ignore_wxids 字段与已保存快照，避免出现未保存提示
    const remain = String(config.ignore_wxids || '').split(/[\s,，;；]+/).filter((x) => x && x !== wxid)
    config.ignore_wxids = remain.join(', ')
    loaded.value.ignore_wxids = config.ignore_wxids
    await loadIgnoreList()
    message.text = `已移除忽略发送者：${wxid}`
    message.type = 'success'
    setTimeout(() => { if (message.text === `已移除忽略发送者：${wxid}`) message.text = '' }, 4000)
  } catch (e) {
    message.text = `移除失败：${e?.message || e}`
    message.type = 'error'
  }
}
async function loadConfig() {
  loading.value = true
  let data = null
  try {
    if (props.api && typeof props.api.get === 'function') {
      data = await props.api.get(`plugin/${PLUGIN_ID}/get_config`)
    }
  } catch (e) {
    console.warn('load config via api failed', e)
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    data = props.initialConfig && Object.keys(props.initialConfig).length ? props.initialConfig : {}
  }
  const merged = JSON.parse(JSON.stringify(defaults))
  for (const k of Object.keys(defaults)) {
    if (data[k] !== undefined && data[k] !== null) merged[k] = data[k]
  }
  for (const k of Object.keys(config)) delete config[k]
  Object.assign(config, merged)
  loaded.value = JSON.parse(JSON.stringify(merged))
  loading.value = false
  loadIgnoreList()
  loadFixedQa()
}
async function saveConfig() {
  saveLoading.value = true
  message.text = ''
  try {
    const payload = JSON.parse(JSON.stringify(config))
    let saved = false
    if (props.api && typeof props.api.post === 'function') {
      const res = await props.api.post(`plugin/${PLUGIN_ID}/save_config`, payload)
      if (res && res.code !== undefined && res.code !== 0) throw new Error(res.msg || '保存失败')
      saved = true
    }
    if (!saved) emit('save', payload)
    else emit('save', payload)
    loaded.value = JSON.parse(JSON.stringify(payload))
    loadIgnoreList()
  loadFixedQa()
    message.text = '配置已保存，插件正在重载（手机模块参数会在下次轮询生效）。'
    message.type = 'success'
    setTimeout(() => { if (message.text) message.text = '' }, 5000)
  } catch (e) {
    message.text = `保存失败：${e?.message || e}`
    message.type = 'error'
  } finally {
    saveLoading.value = false
  }
}

function handleWheel(e) {
  const stage = contentPaneRef.value
  if (!stage || e.ctrlKey) return
  const target = e.target
  // 多行文本框和下拉浮层保留自己的滚动，不被内容区抢走
  if (target && target.closest && target.closest('textarea, .v-overlay-container, .v-menu__content')) return
  if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return
  const unit = e.deltaMode === 1 ? 28 : e.deltaMode === 2 ? stage.clientHeight : 1
  const maxTop = Math.max(0, stage.scrollHeight - stage.clientHeight)
  const before = stage.scrollTop
  stage.scrollTop = Math.max(0, Math.min(maxTop, before + e.deltaY * unit))
  if (stage.scrollTop !== before) e.preventDefault()
}
function handleKeydown(e) {
  const key = String(e.key || '').toLowerCase()
  if ((e.metaKey || e.ctrlKey) && key === 'k') {
    e.preventDefault()
    searchInputRef.value?.focus()
  } else if ((e.metaKey || e.ctrlKey) && key === 's') {
    e.preventDefault()
    if (!saveLoading.value && !loading.value) saveConfig()
  } else if (key === 'escape' && searchQuery.value) {
    searchQuery.value = ''
  }
}
onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  loadConfig()
  loadTalkerRooms()
})
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown))
</script>

<style scoped>
.p115-config-shell {
  position: relative;
  z-index: 2;
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: 236px minmax(0, 1fr);
  overflow: hidden;
}

/* macOS Sequoia Vibrancy Sidebar */
.p115-config-sidebar {
  position: relative;
  background: var(--p115-bg-sidebar);
  border-right: 1px solid var(--p115-border-hairline);
  padding: 14px 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow-y: auto;
}

.p115-search-wrap {
  position: relative;
  display: flex;
  align-items: center;
  background: var(--p115-bg-inset);
  border: 1px solid var(--p115-border-hairline);
  border-radius: 10px;
  padding: 0 8px 0 10px;
  height: 35px;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.p115-search-wrap:focus-within {
  border-color: var(--p115-blue);
  box-shadow: 0 0 0 3px rgba(91, 207, 250, 0.2);
}

.p115-search-icon {
  color: var(--p115-text-tertiary);
  margin-right: 6px;
  flex-shrink: 0;
}

.p115-search-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--p115-text-primary);
  font-family: var(--p115-font-sans);
  font-size: 0.8rem;
}

.p115-search-input::placeholder {
  color: var(--p115-text-tertiary);
}

.p115-search-clear {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--p115-text-tertiary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  padding: 2px;
}

.p115-search-results {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 290px;
  overflow-y: auto;
  padding: 6px;
  border-radius: 12px;
  background: var(--p115-bg-card);
  border: 1px solid var(--p115-border-accent);
  box-shadow: var(--p115-shadow-card);
}

.p115-search-empty {
  font-size: 0.76rem;
  color: var(--p115-text-secondary);
  padding: 8px;
  text-align: center;
}

.p115-search-hit {
  appearance: none;
  text-align: left;
  border: 1px solid transparent;
  border-radius: 9px;
  background: var(--p115-bg-inset);
  padding: 8px 10px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.p115-search-hit:hover {
  border-color: var(--p115-border-accent);
  background: var(--p115-bg-hover);
}

.p115-search-hit-title {
  font-size: 0.76rem;
  color: var(--p115-text-secondary);
  line-height: 1.35;
}

/* Desktop Sidebar Navigation Items */
.p115-sidebar-nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.p115-nav-item {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 11px;
  padding: 8px 10px;
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  color: var(--p115-text-secondary);
  font-family: var(--p115-font-sans);
  font-size: 0.86rem;
  font-weight: 540;
  text-align: left;
  transition:
    background-color 0.18s ease,
    color 0.18s ease,
    transform 0.1s var(--p115-press);
}

.p115-nav-item:hover:not(.p115-nav-item--active) {
  background: var(--p115-bg-hover);
  color: var(--p115-text-primary);
}

.p115-nav-item:active {
  transform: scale(0.98);
}

.p115-nav-item--active {
  background: var(--p115-bg-seg-pill);
  color: var(--p115-text-primary);
  font-weight: 640;
  box-shadow: var(--p115-shadow-pill);
  border-color: var(--p115-border-hairline);
}

.p115-nav-icon-box {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  flex-shrink: 0;
}





.p115-nav-label {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.p115-nav-badge {
  font-size: 0.7rem;
  font-weight: 620;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(91, 207, 250, 0.16);
  color: var(--p115-blue-ink);
}

.p115-nav-badge--live {
  background: rgba(52, 199, 89, 0.16);
  color: var(--p115-green-ink, #15803d);
}

.p115-mobile-catbar {
  display: none;
}

/* Right Content Stage */
.p115-config-stage {
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
  transform: translateZ(0);
  padding: 18px 22px 28px;
}

.p115-stage-inner {
  width: 100%;
  min-width: 0;
  max-width: 100%;
}

.p115-config-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}

/* Tablet & Mobile Responsive Layout (< 960px) */
@media (max-width: 960px) {
  .p115-config-shell {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
  }

  .p115-config-sidebar {
    min-width: 0;
    max-width: 100%;
    border-right: none;
    border-bottom: 1px solid var(--p115-border-hairline);
    padding: 8px 10px;
    gap: 8px;
    overflow: hidden;
  }

  .p115-sidebar-nav {
    display: none;
  }

  .p115-mobile-catbar {
    display: block;
    width: 100%;
    min-width: 0;
    max-width: 100%;
    overflow: hidden;
  }

  .p115-config-stage {
    min-width: 0;
    max-width: 100%;
    padding: 12px 10px 20px;
  }
}

@media (max-width: 599px) {
  .p115-config-footer {
    flex-wrap: nowrap;
    align-items: center;
    gap: 6px;
  }

  .p115-config-footer-info {
    flex: 1 1 auto;
    width: auto;
    min-width: 0;
    flex-wrap: nowrap;
  }

  .p115-config-footer > .p115-btn,
  .p115-config-actions > .p115-btn {
    padding: 7px 9px;
    font-size: 0.76rem;
  }

  .p115-config-actions {
    flex: 0 0 auto;
    width: auto;
    justify-content: flex-end;
    flex-wrap: nowrap;
    gap: 6px;
  }
}

.p115-section-stack {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
  max-width: 100%;
}

.p115-config-footer-info { min-width: 0; }
.p115-talker-wrap { width: 100%; min-width: 0; }
.p115-talker-mode {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  margin-top: 2px;
  padding: 0 2px;
  min-height: 34px;
}
.p115-talker-exclude-switch {
  flex: 0 0 auto;
  width: auto;
  min-width: 0;
  margin: 0;
}
.p115-talker-exclude-switch .v-input__control,
.p115-talker-exclude-switch .v-selection-control {
  width: auto;
  min-width: 0;
}
.p115-talker-exclude-switch .v-selection-control__wrapper {
  margin-left: 0;
}
.p115-talker-exclude-label {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--p115-text-secondary);
  font-size: 0.8rem;
  line-height: 1.2;
  white-space: nowrap;
  text-align: left;
}
.p115-search-results { max-height: 50vh; overflow: auto; }
.p115-search-hit { width: 100%; }
.p115-settings-section .p115-bezel-core { overflow: visible; }

/* 已忽略发送者表格 */
.p115-ignore-wrap { padding: 2px 12px 12px; min-width: 0; }
.p115-ignore-empty { padding: 18px 8px; font-size: 0.8rem; color: var(--p115-text-secondary); line-height: 1.6; }
.p115-ignore-table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--p115-border-hairline); border-radius: 11px; }
.p115-ignore-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
.p115-ignore-table th { text-align: left; font-size: 0.72rem; font-weight: 620; color: var(--p115-text-tertiary); padding: 9px 12px; border-bottom: 1px solid var(--p115-border-hairline); background: var(--p115-bg-inset); white-space: nowrap; }
.p115-ignore-table td { padding: 9px 12px; border-bottom: 1px solid var(--p115-border-hairline); vertical-align: middle; color: var(--p115-text-primary); }
.p115-ignore-table tbody tr:last-child td { border-bottom: none; }
.p115-ignore-table tbody tr:hover { background: var(--p115-bg-hover); }
.p115-ignore-wxid { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.76rem; color: var(--p115-text-primary); white-space: nowrap; }
.p115-ignore-actions-col { text-align: right !important; white-space: nowrap; }
.p115-ignore-remove { color: #d34a4a !important; }

/* 固定问答表格 */
.p115-qa-wrap { padding: 2px 12px 12px; min-width: 0; }
.p115-qa-empty { padding: 6px 4px 14px; font-size: 0.8rem; color: var(--p115-text-secondary); line-height: 1.6; }
.p115-qa-subtitle { margin: 12px 4px 8px; font-size: 0.78rem; font-weight: 620; color: var(--p115-text-secondary); }
.p115-qa-table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--p115-border-hairline); border-radius: 11px; margin-bottom: 8px; }
.p115-qa-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
.p115-qa-table th { text-align: left; font-size: 0.72rem; font-weight: 620; color: var(--p115-text-tertiary); padding: 9px 12px; border-bottom: 1px solid var(--p115-border-hairline); background: var(--p115-bg-inset); white-space: nowrap; }
.p115-qa-table td { padding: 9px 12px; border-bottom: 1px solid var(--p115-border-hairline); vertical-align: top; color: var(--p115-text-primary); }
.p115-qa-table tbody tr:last-child td { border-bottom: none; }
.p115-qa-table tbody tr:hover { background: var(--p115-bg-hover); }
.p115-qa-name { white-space: nowrap; font-weight: 560; }
.p115-qa-code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.76rem; white-space: pre-wrap; word-break: break-word; }
.p115-qa-pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-family: var(--p115-font-sans); font-size: 0.78rem; line-height: 1.55; color: var(--p115-text-primary); }

/* 聊天控制台：填满右侧内容区，由组件内部自行滚动 */
.p115-config-stage.p115-config-stage--chat {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding: 14px 18px 16px;
}

.p115-stage-inner.p115-stage-inner--chat {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
}

@media (max-width: 960px) {
  .p115-config-stage.p115-config-stage--chat {
    padding: 8px 10px 12px;
  }
}
</style>
