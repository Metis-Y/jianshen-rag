<script setup>
import { onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api.js'

const rows = ref([])
const includeArchived = ref(false)
const loading = ref(false)
const saving = ref(false)
const editing = ref(null)

const statusLabel = {
  active: '进行中',
  achieved: '已达标',
  needs_direction: '待补充方向',
  archived: '已归档'
}
const directionLabel = { at_most: '≤ ', at_least: '≥ ' }
const kindLabel = { weight: '体重', strength: '力量' }

async function load() {
  loading.value = true
  try {
    const { goals } = await api.get('/goals', { params: { includeArchived: includeArchived.value } })
    rows.value = goals
  } catch {
    // 请求错误由接口拦截器提示。
  } finally {
    loading.value = false
  }
}

function open(goal = null) {
  editing.value = goal ? { ...goal } : { kind: 'weight', target: null, direction: null, exerciseName: '' }
}

async function save() {
  if (saving.value) return
  const { id, kind, target, direction, exerciseName } = editing.value
  if (!(target > 0) || (kind === 'weight' ? !direction : !exerciseName?.trim())) {
    ElMessage.warning(kind === 'weight' ? '请填写目标体重并选择方向' : '请填写动作名和目标重量')
    return
  }
  const body = kind === 'weight' ? { target, direction } : { target, exerciseName: exerciseName.trim() }
  saving.value = true
  try {
    if (id) await api.patch(`/goals/${id}`, body)
    else await api.post('/goals', { kind, ...body })
    editing.value = null
    ElMessage.success('目标已保存')
    await load()
  } catch {
    // 请求错误由接口拦截器提示。
  } finally {
    saving.value = false
  }
}

async function archive(row) {
  try {
    await ElMessageBox.confirm('归档后可以设置同类型的新目标，历史目标可在这里查看。', '归档目标', {
      confirmButtonText: '归档', cancelButtonText: '取消'
    })
    await api.delete(`/goals/${row.id}`)
    if (editing.value?.id === row.id) editing.value = null
    await load()
  } catch {
    // 用户取消或请求错误已提示。
  }
}

onMounted(load)
watch(includeArchived, load)
</script>

<template>
  <section v-loading="loading" class="fitness-goals">
    <div class="goals-heading">
      <h2>体重和力量目标</h2>
      <el-checkbox v-model="includeArchived" :disabled="loading">显示已归档</el-checkbox>
      <el-button type="primary" :disabled="saving" @click="open()">新增目标</el-button>
    </div>
    <el-form v-if="editing" label-width="90px" @submit.prevent="save">
      <el-form-item label="类型">
        <el-select v-model="editing.kind" :disabled="editing.id != null || saving">
          <el-option label="体重" value="weight" />
          <el-option label="力量" value="strength" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="editing.kind === 'strength'" label="动作" required>
        <el-input v-model="editing.exerciseName" maxlength="100" placeholder="如卧推" />
      </el-form-item>
      <el-form-item v-else label="达标条件" required>
        <el-select v-model="editing.direction" placeholder="选择体重达标方向">
          <el-option label="达到或低于" value="at_most" />
          <el-option label="达到或高于" value="at_least" />
        </el-select>
      </el-form-item>
      <el-form-item label="目标 kg" required>
        <el-input-number v-model="editing.target" :min="0.01" :step="0.5" />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" native-type="submit" :loading="saving">保存目标</el-button>
        <el-button :disabled="saving" @click="editing = null">取消</el-button>
      </el-form-item>
    </el-form>
    <el-table :data="rows" empty-text="暂无目标">
      <el-table-column label="类型与动作" min-width="130">
        <template #default="{ row }">{{ row.exerciseName || kindLabel[row.kind] }}</template>
      </el-table-column>
      <el-table-column label="目标" min-width="105">
        <template #default="{ row }">{{ directionLabel[row.direction] || '' }}{{ row.target }} kg</template>
      </el-table-column>
      <el-table-column label="进度" min-width="170">
        <template #default="{ row }">
          {{ statusLabel[row.status] }}
          <span v-if="row.current != null"> · {{ row.current }} kg</span>
          <span v-if="row.remaining > 0"> · 差 {{ row.remaining }} kg</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="140">
        <template #default="{ row }">
          <template v-if="row.status !== 'archived'">
            <el-button link type="primary" :disabled="saving" @click="open(row)">
              {{ row.status === 'needs_direction' ? '补充方向' : '编辑' }}
            </el-button>
            <el-button link :disabled="saving" @click="archive(row)">归档</el-button>
          </template>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>

<style scoped>
.fitness-goals {
  border-top: 1px solid var(--el-border-color-lighter);
  margin-top: 24px;
  padding-top: 16px;
}

.goals-heading {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}

.goals-heading h2 {
  flex: 1;
  font-size: 18px;
  margin: 0;
}
</style>
