<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api.js'
import { MEAL_OPTIONS, mealLabel, selectableMeal } from '../meal.js'

const props = defineProps({
  draft: { type: Object, default: null },
  defaultDate: { type: String, default: '' }
})
const emit = defineEmits(['saved', 'cancel', 'date-change', 'busy-change'])

const form = ref({ date: '', meal: '', content: '' })
const foods = ref([])
const items = ref([])
const requestId = ref(null)
const busy = ref(false)
const mealSelected = computed(() => MEAL_OPTIONS.includes(form.value.meal))
let rowId = 0

function makeRow(item = {}) {
  return {
    key: ++rowId,
    name: item.name === '待确认食物' ? '' : (item.name || ''),
    portion: item.portion || '',
    rawWeight: item.rawWeight || false,
    foodId: item.foodId ?? null,
    grams: item.grams ?? null,
    overrides: {},
    original: item.itemId != null ? item : null,
    candidates: item.candidates || [],
    query: ''
  }
}

function loadDraft(draft, date) {
  form.value = {
    date: draft?.date || date,
    meal: selectableMeal(draft?.meal),
    content: draft?.content || ''
  }
  requestId.value = draft?.requestId || globalThis.crypto?.randomUUID?.() || null
  items.value = (draft?.items || []).map(makeRow)
}

watch(() => props.draft, (draft) => loadDraft(draft, props.defaultDate), { immediate: true })
watch(busy, (value) => emit('busy-change', value))

onMounted(async () => {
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
  const original = item.original
  if (original?.foodId && !options.some((food) => food.id === original.foodId)) {
    options.unshift({ id: original.foodId, name: original.name + '（原记录）' })
  }
  const query = item.query.trim().toLowerCase()
  return query ? options.filter((food) =>
    [food.name, ...(food.aliases || [])].some((name) => name.toLowerCase().includes(query))
  ) : options
}

function selectedFood(item) {
  return item.candidates.find((food) => food.id === item.foodId) || foods.value.find((food) => food.id === item.foodId)
}

const ready = computed(() => items.value.length > 0 && items.value.every((item) =>
  (item.foodId || item.name.trim()) && Number.isFinite(item.grams) && item.grams > 0 && item.grams <= 10000
))
const canSave = computed(() => mealSelected.value && form.value.date &&
  (items.value.length ? ready.value : form.value.content.trim()))

function nutritionValue(item, field, catalogField) {
  const old = item.original
  if (field in item.overrides) return item.overrides[field]
  if (old && item.foodId === old.foodId && item.grams === old.grams &&
    (item.foodId || item.name.trim() === old.name)) return old[field]
  const per100g = selectedFood(item)?.[catalogField]
  return per100g == null ? null : item.grams * per100g / 100
}

function sumKnown(values) {
  const known = values.filter((value) => value != null)
  return known.length ? known.reduce((sum, value) => sum + value, 0) : null
}

const totals = computed(() => {
  if (!ready.value) return null
  const kcal = items.value.map((item) => nutritionValue(item, 'kcal', 'kcalPer100g'))
  const protein = items.value.map((item) => nutritionValue(item, 'proteinG', 'proteinPer100g'))
  return {
    kcal: sumKnown(kcal),
    proteinG: sumKnown(protein),
    incomplete: items.value.some((_, i) => kcal[i] == null || protein[i] == null)
  }
})

function mealPayload() {
  return { date: form.value.date, meal: form.value.meal.trim() || null, content: form.value.content.trim() }
}

async function recognize() {
  if (busy.value) return
  const payload = mealPayload()
  if (!payload.date || !payload.content) {
    ElMessage.warning('请填写日期和饮食描述')
    return
  }
  busy.value = true
  try {
    const draft = await api.post('/diets/preview', payload, { timeout: 75000 })
    if (!draft.items.length) {
      ElMessage.info('没有识别到食物，可以在明细中手动添加')
      return
    }
    // 文字识别和手动添加用同一份明细，重新识别时让用户决定是否替换。
    if (items.value.some((item) => item.foodId || item.name.trim() || item.grams != null)) {
      const replace = await ElMessageBox.confirm('这次识别结果会替换当前的食物明细。', '替换食物明细', {
        confirmButtonText: '替换明细',
        cancelButtonText: '保留当前明细'
      }).then(() => true, () => false)
      if (!replace) return
    }
    requestId.value = draft.requestId
    // 用户已经选择的餐次优先，模型仅在餐次为空时补全。
    if (!form.value.meal) form.value.meal = selectableMeal(draft.meal)
    items.value = draft.items.map(makeRow)
  } catch {
    // 保留输入，用户仍可手动选择食物或保存文字。
  } finally {
    busy.value = false
  }
}

async function save(textOnly = false) {
  if (busy.value || (!textOnly && !canSave.value)) return
  const payload = mealPayload()
  if (textOnly && (!payload.date || !payload.content || !mealSelected.value || props.draft?.id)) return
  payload.items = textOnly ? [] : items.value.map((item) => {
    const row = { foodId: item.foodId || null, name: item.name.trim() || null, grams: item.grams }
    if (item.original) row.itemId = item.original.itemId
    // 只传用户改过的营养字段，显式清空也要保留。
    if (props.draft?.id) Object.assign(row, item.overrides)
    return row
  })
  if (requestId.value) payload.requestId = requestId.value
  busy.value = true
  try {
    // 给服务端估算超时后的保存和响应留出余量。
    const options = { timeout: 25000 }
    const result = props.draft?.id
      ? await api.put(`/diets/${props.draft.id}`, payload, options)
      : await api.post('/diets', payload, options)
    ElMessage.success('饮食已保存')
    // 内嵌的新建表单保存后继续可用，换一份草稿和请求 ID，保留所选日期。
    if (!props.draft?.id) loadDraft(null, payload.date)
    emit('saved', { ...result, date: payload.date })
  } catch {
    // 保留原请求 ID，应用可安全重试同一个保存操作。
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-form label-position="top" :disabled="busy" novalidate @submit.prevent="save()">
    <div class="meal-meta">
      <el-form-item label="日期" required>
        <el-date-picker v-model="form.date" type="date" value-format="YYYY-MM-DD" :clearable="false"
          @change="emit('date-change', $event)" />
      </el-form-item>
      <el-form-item label="餐次" required>
        <el-radio-group v-model="form.meal" aria-label="餐次" aria-required="true">
          <el-radio-button v-for="meal in MEAL_OPTIONS" :key="meal" :value="meal">{{ meal }}</el-radio-button>
        </el-radio-group>
        <div v-if="draft?.id && draft.meal && !mealSelected" class="food-original">
          原餐次为「{{ mealLabel(draft.meal) }}」，请选择餐次后保存。
        </div>
      </el-form-item>
    </div>
    <el-form-item label="饮食描述（可选）">
      <el-input v-model="form.content" type="textarea" :rows="2" maxlength="2000"
        placeholder="例如：午饭吃了 150 克熟鸡胸肉和 100 克米饭" />
    </el-form-item>
    <el-button :loading="busy" :disabled="!form.content.trim() || !form.date" @click="recognize">
      识别并填入明细
    </el-button>
    <div class="food-heading">
      <h3>食物明细</h3>
      <el-button :disabled="items.length >= 20" @click="items.push(makeRow())">手动添加食物</el-button>
    </div>
    <p class="food-original">可直接添加食物，也可从上方的描述识别后修改。请填写食用时的可食重量，烹调过的食物填写熟重。</p>
    <div v-for="(item, index) in items" :key="item.key" class="food-row">
      <div v-if="item.portion" class="food-original">原文份量 {{ item.portion }}</div>
      <div v-if="item.rawWeight" class="food-original">原文提到生重。请填写实际吃下的可食重量，也可以只保存文字。</div>
      <div class="food-fields">
        <div class="food-choice">
          <el-input v-if="!item.foodId" v-model="item.name" maxlength="100" placeholder="填写食物名称" aria-label="食物名称" />
          <el-select v-model="item.foodId" filterable clearable placeholder="从食物库选择（可选）"
            :filter-method="(query) => item.query = query" aria-label="食物库条目">
            <el-option v-for="food in optionsFor(item)" :key="food.id" :label="food.name" :value="food.id" />
          </el-select>
        </div>
        <el-input-number v-model="item.grams" :min="0.01" :max="10000" :controls="false"
          placeholder="克数" aria-label="食物可食重量（克）" />
        <el-button link type="danger" @click="items.splice(index, 1)">移除</el-button>
      </div>
      <div v-if="draft?.id" class="portion-nutrition">
        <el-form-item label="本次热量（千卡）">
          <el-input-number :model-value="nutritionValue(item, 'kcal', 'kcalPer100g')" :min="0"
            :controls="false" placeholder="可留空" @change="(value) => item.overrides.kcal = value ?? null" />
        </el-form-item>
        <el-form-item label="本次蛋白质（克）">
          <el-input-number :model-value="nutritionValue(item, 'proteinG', 'proteinPer100g')" :min="0"
            :controls="false" placeholder="可留空" @change="(value) => item.overrides.proteinG = value ?? null" />
        </el-form-item>
      </div>
      <a v-if="selectedFood(item)?.source" :href="selectedFood(item).source" target="_blank" rel="noopener noreferrer">食物成分来源</a>
    </div>
    <p v-if="totals" class="meal-total">
      已知热量 <strong>{{ totals.kcal?.toFixed(2) ?? '—' }}</strong> 千卡
      · 蛋白质 <strong>{{ totals.proteinG?.toFixed(2) ?? '—' }}</strong> 克
      <span v-if="totals.incomplete">（有营养值待补，仍可保存）</span>
    </p>
    <p v-else-if="items.length" class="food-original">每项填写食物名和克数即可保存。</p>
    <p v-else-if="form.content.trim()" class="food-original">明细为空时，仅保存饮食描述。</p>
    <div class="meal-submit">
      <el-button v-if="draft?.id" :disabled="busy" @click="emit('cancel')">取消编辑</el-button>
      <el-button v-if="!draft?.id && items.length && form.content.trim()" :disabled="busy || !mealSelected"
        @click="save(true)">仅保存文字</el-button>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!canSave">保存饮食</el-button>
    </div>
  </el-form>
</template>

<style scoped>
.meal-meta { display: flex; flex-wrap: wrap; gap: 12px; }
.food-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-top: 16px; }
.food-heading h3 { margin: 0; font-size: 16px; }
.food-row { display: grid; gap: 6px; padding: 12px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.food-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(68px, 110px) auto; gap: 8px; }
.food-fields :deep(.el-input-number) { width: 100%; }
.food-choice { display: grid; gap: 6px; }
.portion-nutrition { display: flex; flex-wrap: wrap; gap: 12px; }
.portion-nutrition :deep(.el-form-item) { margin-bottom: 0; }
.food-original { color: var(--el-text-color-secondary); }
.food-row a { color: var(--el-color-primary); font-size: 12px; }
.meal-total { margin-bottom: 0; }
.meal-submit { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; margin-top: 16px; }
.meal-submit :deep(.el-button + .el-button) { margin-left: 0; }
</style>
