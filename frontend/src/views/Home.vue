<script setup>
import { computed, ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import api from '../api.js'

const router = useRouter()
const me = ref(null)
const stats = ref(null)
const progress = computed(() => stats.value?.progress)
const periods = computed(() => {
  if (!progress.value) return []
  const training = progress.value.training
  return [
    { label: '近 7 天', ...training.recent7 },
    { label: '前 7 天', ...training.previous7 }
  ]
})

function signed(value) {
  return value > 0 ? `+${value}` : String(value)
}

onMounted(async () => {
  try {
    me.value = await api.get('/auth/me')
  } catch (e) {
    // 错误信息已由拦截器 alert；token 失效时 App.vue 会清除并跳转登录页
  }
  try {
    stats.value = await api.get('/stats')
  } catch (e) {
    // 错误信息已由拦截器 alert
  }
})

function goDocuments() {
  router.push('/documents')
}

function goChat() {
  router.push('/chat')
}

function goRecords() {
  router.push('/records')
}

function logout() {
  localStorage.removeItem('token')
  router.replace('/login')
}
</script>

<template>
  <div class="page-center">
    <el-card class="home-card">
      <h2>欢迎，{{ (me && me.username) || '用户' }}</h2>
      <p class="hint" style="margin: 12px 0 16px">
        上传训练资料、记录每日训练，然后向助手提问你的进展
      </p>
      <p v-if="me && me.goal" class="hint" style="margin-bottom: 4px">
        目标：{{ me.goal }}
      </p>
      <p
        v-if="me && me.allergies && me.allergies.length"
        class="hint"
        style="margin-bottom: 12px"
      >
        忌口/过敏：{{ me.allergies.join('、') }}
      </p>
      <div v-if="stats" class="stats-grid">
        <div class="stat">
          <span class="stat-num">{{ stats.docCount }}</span>
          <span class="stat-label">资料数</span>
        </div>
        <div class="stat">
          <span class="stat-num">{{ stats.logDays }}</span>
          <span class="stat-label">训练天数</span>
        </div>
        <div class="stat">
          <span class="stat-num">{{ stats.qaCount }}</span>
          <span class="stat-label">问答次数</span>
        </div>
        <div class="stat">
          <span class="stat-num">
            {{
              stats.positiveRate != null
                ? Math.round(stats.positiveRate * 100) + '%'
                : '—'
            }}
          </span>
          <span class="stat-label">好评率</span>
        </div>
      </div>
      <template v-if="progress">
        <section class="review">
          <h3>周复盘</h3>
          <div class="review-periods">
            <div v-for="period in periods" :key="period.startDate" class="review-period">
              <strong>{{ period.label }}</strong>
              <span class="review-note">{{ period.startDate }} 至 {{ period.endDate }}</span>
              <span>{{ period.sessions }} 次训练</span>
              <span v-if="period.volume != null">
                负重总量 {{ period.volume }} kg
                <small class="review-note">来自 {{ period.sessionsWithVolume }} 次训练记录</small>
              </span>
              <span v-else-if="period.sessions" class="review-note">暂无可统计重量</span>
            </div>
          </div>
          <p v-if="periods.some((period) => period.sessions)" class="review-note review-comparison">
            较前 7 天，训练记录 {{ signed(progress.training.sessionsDelta) }} 次
            <template v-if="progress.training.volumeDelta != null">
              · 已记录负重 {{ signed(progress.training.volumeDelta) }} kg
            </template>
          </p>
        </section>
        <section class="review">
          <h3>体重与恢复</h3>
          <dl class="wellness">
            <dt>最近体重</dt>
            <dd>
              <template v-if="progress.weight.latest">
                {{ progress.weight.latest.value }} kg · {{ progress.weight.latest.date }}
                <small class="review-note">
                  近 30 天记录 {{ progress.weight.recordedDays }} 天
                  <template v-if="progress.weight.delta != null">
                    · {{ progress.weight.firstDate }} 至 {{ progress.weight.lastDate }}
                    首末差 {{ signed(progress.weight.delta) }} kg
                  </template>
                  <template v-else> · 称重样本不足</template>
                </small>
              </template>
              <span v-else class="review-note">暂无称重</span>
            </dd>
            <dt>近 7 天平均睡眠</dt>
            <dd>
              <template v-if="progress.recovery.sleep.recordedDays">
                {{ progress.recovery.sleep.averageHours }} 小时
                <small class="review-note">
                  记录 {{ progress.recovery.sleep.recordedDays }}/7 天 · 最近 {{ progress.recovery.sleep.latestDate }}
                </small>
              </template>
              <span v-else class="review-note">暂无睡眠记录</span>
            </dd>
            <dt>最近酸痛</dt>
            <dd>
              <template v-if="progress.recovery.soreness">
                {{ progress.recovery.soreness.value }}/5 · {{ progress.recovery.soreness.date }}
              </template>
              <span v-else class="review-note">暂无酸痛记录</span>
            </dd>
          </dl>
        </section>
      </template>
      <div class="actions">
        <el-button type="primary" @click="goChat">问答助手</el-button>
        <el-button @click="goDocuments">资料管理</el-button>
        <el-button @click="goRecords">训练记录</el-button>
        <el-button @click="logout">退出登录</el-button>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.home-card {
  width: 100%;
  max-width: 520px;
}

.home-card :deep(.el-card__body) {
  padding: 32px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 20px;
}

.stat {
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 10px 6px;
  text-align: center;
}

.stat-num {
  display: block;
  font-size: 18px;
  font-weight: 600;
  color: #1f2937;
}

.stat-label {
  font-size: 12px;
  color: #6b7280;
}

.review {
  margin-bottom: 20px;
}

.review h3 {
  margin-bottom: 8px;
  font-size: 15px;
}

.review-periods {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.review-period {
  display: grid;
  align-content: start;
  gap: 5px;
  padding: 10px;
  background: #f9fafb;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  font-size: 13px;
}

.review-note {
  display: block;
  color: #6b7280;
  font-size: 12px;
  line-height: 1.5;
}

.review-comparison {
  margin-top: 8px;
}

.wellness {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 8px 12px;
  font-size: 13px;
  line-height: 1.5;
}

.wellness dt {
  color: #4b5563;
}

.actions {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.actions .el-button {
  width: 100%;
  margin-left: 0;
}
</style>
