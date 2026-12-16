<template>
  <Config :api="api" :initial-config="initialConfig" @save="$emit('save', $event)" @close="$emit('close')" />
</template>

<script setup>
import Config from './Config.vue'
defineProps({ api: { type: [Object, Function], default: null }, initialConfig: { type: Object, default: () => ({}) } })
defineEmits(['save', 'close', 'switch'])
</script>
