<template>
  <div class="p115-page-host p115-scope" :data-p115-theme="themeMode" :data-p115-transparent="isTransparent ? 'true' : 'false'">
    <div class="p115-window">
      <div class="p115-aurora" />
      <header class="p115-window-header">
        <div class="p115-header-brand">
          <div class="p115-squircle-icon"><v-icon icon="mdi-wechat" size="21" /></div>
          <div class="p115-header-titles">
            <div class="p115-header-title">
              <span>微信影视助手配置</span>
              <span v-if="isDirty" class="p115-badge p115-badge--amber"><span class="p115-badge-dot" />有未保存修改</span>
              <span v-else-if="!loading" class="p115-badge p115-badge--blue"><span class="p115-badge-dot" />已同步</span>
            </div>
            <div class="p115-header-subtitle">WxMovieBot · 支持搜索全部配置项 · 保存后生效 · 手机模块参数可在「手机模块」分类调整</div>
          </div>
        </div>
        <div class="d-flex align-center gap-2 flex-shrink-0">
          <button v-if="isDirty" type="button" class="p115-btn p115-btn--subtle p115-btn--sm" @click="resetToLoaded">
            <v-icon size="15" icon="mdi-restore" /><span>还原更改</span>
          </button>
          <button type="button" class="p115-btn p115-btn--subtle p115-btn--sm" :disabled="loading" @click="loadConfig">
            <v-icon size="15" icon="mdi-refresh" /><span>刷新</span>
          </button>
        </div>
      </header>

      <div class="p115-config-shell">
        <aside class="p115-config-sidebar">
          <div class="p115-search-wrap">
            <v-icon size="16" icon="mdi-magnify" class="p115-search-icon" />
            <input v-model="searchQuery" type="text" class="p115-search-input" placeholder="搜索配置项（名称/字段）" />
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
              <span class="p115-nav-icon-box" :style="{ background: hexToRgba(cat.color, 0.16), color: cat.color }">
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
                  <AppleSettingsRow :title="field.label" :description="field.desc" :vertical="field.type === 'textarea'" :wide-control="field.type === 'select' || field.type === 'textarea'">
                    <v-switch v-if="field.type === 'switch'" v-model="config[field.key]" color="success" density="compact" hide-details inset />
                    <v-select v-else-if="field.type === 'select'" v-model="config[field.key]" :items="field.items" :multiple="field.multiple" :chips="field.chips" :clearable="field.chips" density="compact" variant="outlined" hide-details />
                    <v-textarea v-else-if="field.type === 'textarea'" v-model="config[field.key]" :rows="field.rows || 3" :placeholder="field.placeholder || ''" auto-grow clearable variant="outlined" hide-details />
                    <v-text-field v-else v-model="config[field.key]" :type="field.password ? 'password' : 'text'" :placeholder="field.placeholder || ''" density="compact" variant="outlined" hide-details clearable />
                  </AppleSettingsRow>
                </template>
              </AppleSettingsGroup>
            </div>
          </div>
        </main>
      </div>

      <footer class="p115-window-footer p115-config-footer">
        <div class="d-flex align-center gap-2 text-caption">
          <span v-if="isDirty" class="p115-badge p115-badge--amber"><span class="p115-badge-dot" />{{ dirtyCount }} 项已修改</span>
          <span v-else class="p115-badge p115-badge--blue"><span class="p115-badge-dot" />配置已同步</span>
          <span class="p115-config-footer-hint">保存后插件会重载并把手机模块参数下发到 WxBridge</span>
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
import { ref, reactive, computed, onMounted, nextTick } from 'vue'
import { categories, fields, defaults } from '../data/configSchema.js'
import { useThemeAdapter } from './composables/useThemeAdapter.js'
import AppleSettingsGroup from './ui/AppleSettingsGroup.vue'
import AppleSettingsRow from './ui/AppleSettingsRow.vue'
import AppleSegmentedControl from './ui/AppleSegmentedControl.vue'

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
const config = reactive({})
const loaded = ref({})
const message = reactive({ text: '', type: 'info' })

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
function hexToRgba(hex, alpha) {
  const h = String(hex || '#5bcffa').replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map((x) => x + x).join('') : h, 16)
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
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

onMounted(() => loadConfig())
</script>

<style scoped>
.p115-config-footer-hint { color: var(--p115-text-tertiary); }
.p115-search-results { max-height: 50vh; overflow: auto; }
.p115-search-hit { width: 100%; }
.p115-settings-section .p115-bezel-core { overflow: visible; }
</style>
