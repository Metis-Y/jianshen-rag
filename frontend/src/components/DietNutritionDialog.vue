<script setup>
import { ref } from 'vue'
import DietNutritionForm from './DietNutritionForm.vue'

defineProps({
  modelValue: Boolean,
  draft: { type: Object, default: null }
})
const emit = defineEmits(['update:modelValue', 'saved'])
const busy = ref(false)

function close() {
  if (!busy.value) emit('update:modelValue', false)
}

function saved(result) {
  busy.value = false
  emit('saved', result)
  close()
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="确认饮食记录"
    width="min(680px, 94vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @update:model-value="close"
  >
    <DietNutritionForm v-if="modelValue" :draft="draft" @busy-change="busy = $event" @saved="saved" />
  </el-dialog>
</template>
