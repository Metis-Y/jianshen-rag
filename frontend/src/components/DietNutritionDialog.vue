<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api.js'

const props = defineProps({
  modelValue: Boolean,
  draft: { type: Object, default: null },
  defaultDate: { type: String, default: '' }
})
const emit = defineEmits(['update:modelValue', 'saved'])

const form = ref({ date: '', meal: '', content: '' })
const foods = ref([])
const items = ref([])
const requestId = ref(null)
const busy = ref(false)
let rowId = 0

function makeRow(item = {}) {
  return {
    key: ++rowId,
    name: item.name || '',
    portion: item.portion || '',
    foodId: item.foodId ?? null,
    grams: item.grams ?? null,
    candidates: item.candidates || [],
    query: ''
  }
}

watch(() => props.modelValue, async (open) => {
  if (!open) return
  form.value = {
    date: props.draft?.date || props.defaultDate,
    meal: props.draft?.meal || '',
    content: props.draft?.content || ''
  }
  requestId.value = props.draft?.requestId || globalThis.crypto?.randomUUID?.() || null
  items.value = (props.draft?.items || []).map(makeRow)
  try {
    const data = await api.get('/diets/foods')
    foods.value = data.foods
  } catch {
    // 请求错误由接口拦截器提示。
  }
})

function optionsFor(item) {
  const ids = new Set(item.candidates.map((food) => food.id))
  const options = [...item.candidates, ...foods.value.filter((food) => !ids.has(food.id))]
  const query = item.query.trim().toLowerCase()
  return query ? options.filter((food) =>
    [food.name, ...(food.aliases || [])].some((name) => name.toLowerCase().includes(query))
  ) : options
}

function selectedFood(item) {
  return item.candidates.find((food) => food.id === item.foodId) || foods.value.find((food) => food.id === item.foodId)
}

const ready = computed(() => items.value.length > 0 && items.value.every((item) =>
  selectedFood(item) && Number.isFinite(item.grams) && item.grams > 0 && item.grams <= 10000
))
const totals = computed(() => {
  if (!ready.value) return null
  const original = props.draft?.items || []
  if (original.length === items.value.length && items.value.every((item, i) =>
    item.foodId === original[i].foodId && item.grams === original[i].grams
  ) && props.draft.nutrition) return props.draft.nutrition
  return items.value.reduce((total, item) => {
    const food = selectedFood(item)
    total.kcal += item.grams * food.kcalPer100g / 100
    total.proteinG += item.grams * food.proteinPer100g / 100
    return total
  }, { kcal: 0, proteinG: 0 })
})

function mealPayload() {
  return { date: form.value.date, meal: form.value.meal.trim() || null, content: form.value.content.trim() }
}

async function recognize() {
  const payload = mealPayload()
  if (!payload.date || !payload.content) {
    ElMessage.warning('请填写日期和饮食描述')
    return
  }
  busy.value = true
  try {
    const draft = await api.post('/diets/preview', payload, { timeout: 75000 })
    requestId.value = draft.requestId
    form.value.meal = draft.meal || ''
    items.value = draft.items.length ? draft.items.map(makeRow) : [makeRow()]
    if (!draft.items.length) ElMessage.info('请从食物库选择配料并填写份量')
  } catch {
    // 保留输入，用户仍可手动选择食物或保存文字。
  } finally {
    busy.value = false
  }
}

async function save(withNutrition) {
  const payload = mealPayload()
  if (!payload.date || !payload.content || (withNutrition && !ready.value)) return
  payload.items = withNutrition ? items.value.map(({ foodId, grams }) => ({ foodId, grams })) : []
  if (requestId.value) payload.requestId = requestId.value
  busy.value = true
  try {
    const result = props.draft?.id
      ? await api.put(`/diets/${props.draft.id}`, payload)
      : await api.post('/diets', payload)
    ElMessage.success(result.nutrition ? '营养记录已保存' : '饮食文字已保存')
    emit('saved', result)
    emit('update:modelValue', false)
  } catch {
    // 保留原请求 ID，应用可安全重试同一个保存操作。
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="draft?.id ? '编辑饮食营养' : '记录饮食营养'"
    width="min(680px, 94vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-form label-position="top" :disabled="busy" @submit.prevent>
      <div class="meal-meta">
        <el-form-item label="日期" required>
          <el-date-picker v-model="form.date" type="date" value-format="YYYY-MM-DD" :clearable="false" />
        </el-form-item>
        <el-form-item label="餐次">
          <el-input v-model="form.meal" maxlength="16" placeholder="如：午餐" />
        </el-form-item>
      </div>
      <el-form-item label="吃了什么" required>
        <el-input v-model="form.content" type="textarea" :rows="2" maxlength="2000"
          placeholder="例如：午饭吃了 150 克熟鸡胸肉和 100 克米饭" />
      </el-form-item>
      <div class="actions">
        <el-button :loading="busy" :disabled="!form.content.trim() || !form.date" @click="recognize">识别食物</el-button>
        <el-button :disabled="items.length >= 20" @click="items.push(makeRow())">手动添加食物</el-button>
      </div>
      <div v-for="(item, index) in items" :key="item.key" class="food-row">
        <div v-if="item.name" class="food-original">识别到 {{ item.name }} {{ item.portion }}</div>
        <div class="food-fields">
          <el-select v-model="item.foodId" filterable clearable placeholder="选择食物和生熟状态"
            :filter-method="(query) => item.query = query" aria-label="食物">
            <el-option v-for="food in optionsFor(item)" :key="food.id" :label="food.name" :value="food.id" />
          </el-select>
          <el-input-number v-model="item.grams" :min="0.01" :max="10000" :controls="false"
            placeholder="克数" aria-label="食物克数" />
          <el-button link type="danger" @click="items.splice(index, 1)">移除</el-button>
        </div>
        <a v-if="selectedFood(item)?.source" :href="selectedFood(item).source" target="_blank" rel="noopener noreferrer">食物成分来源</a>
      </div>
      <p v-if="totals" class="meal-total">
        估算热量 <strong>{{ totals.kcal.toFixed(2) }} 千卡</strong>
        · 蛋白质 <strong>{{ totals.proteinG.toFixed(2) }} 克</strong>
      </p>
      <p v-else-if="items.length" class="food-original">为每项选定食物并填写克数，即可计算全餐。</p>
    </el-form>
    <template #footer>
      <el-button :disabled="busy || !form.date || !form.content.trim()" @click="save(false)">只保存文字</el-button>
      <el-button type="primary" :loading="busy" :disabled="!ready || !form.date || !form.content.trim()"
        @click="save(true)">确认保存营养记录</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.meal-meta { display: flex; flex-wrap: wrap; gap: 12px; }
.actions { display: flex; flex-wrap: wrap; margin-bottom: 10px; }
.food-row { display: grid; gap: 6px; padding: 12px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.food-fields { display: grid; grid-template-columns: minmax(150px, 1fr) minmax(68px, 110px) auto; gap: 8px; }
.food-fields :deep(.el-input-number) { width: 100%; }
.food-original { color: var(--el-text-color-secondary); }
.food-row a { color: var(--el-color-primary); font-size: 12px; }
.meal-total { margin-bottom: 0; }
</style>
