<template>
  <v-app>
    <Config :api="api" :initial-config="initialConfig" @save="saveConfig" />
  </v-app>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'
import Config from './components/Config.vue'
const api = ref(null)
const initialConfig = ref({})
const onMessage = (event) => {
  if (event.data?.type === 'api') api.value = event.data.data
  if (event.data?.type === 'config') initialConfig.value = event.data.data || {}
}
const saveConfig = (cfg) => {
  if (window.parent?.postMessage) window.parent.postMessage({ type: 'save', data: cfg }, '*')
}
onMounted(() => {
  window.addEventListener('message', onMessage)
  window.parent?.postMessage?.({ type: 'ready' }, '*')
})
onBeforeUnmount(() => window.removeEventListener('message', onMessage))
</script>
