<script setup>
import { computed, ref, onMounted } from 'vue'
import api from '../api.js'

const props = defineProps({
  account: { type: Object, default: null }
})

const stats = ref(null)
const accountDetails = computed(() => {
  const account = props.account
  const rows = [
    { label: '账号', value: account?.username ?? '—' },
    { label: '目标', value: account?.goal || '—' },
    { label: '忌口／过敏', value: account?.allergies?.join('、') || '—' }
  ]
  if (stats.value) {
    const { docCount, logDays, qaCount, positiveRate } = stats.value
    rows.push(
      { label: '资料数', value: docCount },
      { label: '训练天数', value: logDays },
      { label: '问答次数', value: qaCount },
      { label: '好评率', value: positiveRate == null ? '—' : `${Math.round(positiveRate * 100)}%` }
    )
  }
  return rows
})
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
    stats.value = await api.get('/stats')
  } catch {
    // 请求错误由接口拦截器提示。
  }
})
</script>

<template>
  <main class="home-dashboard">
    <h1>健身管家</h1>

    <div class="home-board">
      <div v-if="progress" class="progress-stack">
        <section class="home-panel" aria-labelledby="training-heading">
          <h2 id="training-heading">周复盘</h2>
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

        <section class="home-panel" aria-labelledby="recovery-heading">
          <h2 id="recovery-heading">体重与恢复</h2>
          <dl class="details">
            <div class="detail-row">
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
            </div>
            <div class="detail-row">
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
            </div>
            <div class="detail-row">
              <dt>最近酸痛</dt>
              <dd>
                <template v-if="progress.recovery.soreness">
                  {{ progress.recovery.soreness.value }}/5 · {{ progress.recovery.soreness.date }}
                </template>
                <span v-else class="review-note">暂无酸痛记录</span>
              </dd>
            </div>
          </dl>
        </section>
      </div>

      <section class="home-panel account-panel" aria-labelledby="account-heading">
        <h2 id="account-heading">账号概览</h2>
        <dl class="details">
          <div v-for="detail in accountDetails" :key="detail.label" class="detail-row">
            <dt>{{ detail.label }}</dt>
            <dd>{{ detail.value }}</dd>
          </div>
        </dl>
      </section>
    </div>
  </main>
</template>

<style scoped>
.home-dashboard {
  --panel-border: #e0e6ef;
  --muted-text: #52627a;
  width: 100%;
  flex: 1;
  display: grid;
  align-content: start;
  gap: 16px;
  padding: 24px var(--app-gutter) 32px;
}

.home-dashboard h1 {
  color: #14243a;
  font-size: clamp(25px, 2.8vw, 34px);
  line-height: 1.25;
}

.home-board {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr);
  align-items: start;
  gap: 16px;
}

.progress-stack {
  display: grid;
  min-width: 0;
  gap: 16px;
}

.account-panel {
  grid-column: 2;
}

.home-panel {
  min-width: 0;
  padding: 16px clamp(14px, 2vw, 22px);
  border: 1px solid var(--panel-border);
  border-radius: 12px;
  background: #fff;
}

.home-panel h2 {
  margin-bottom: 12px;
  font-size: 18px;
}

.review-periods {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.review-period {
  display: grid;
  align-content: start;
  gap: 5px;
  padding: 12px 14px;
  background: #f7f9fc;
  border: 1px solid var(--panel-border);
  border-radius: 8px;
  font-size: 13px;
}

.review-note {
  display: block;
  color: var(--muted-text);
  font-size: 12px;
  line-height: 1.5;
}

.review-comparison {
  margin-top: 8px;
}

.detail-row {
  display: grid;
  grid-template-columns: clamp(110px, 18vw, 210px) minmax(0, 1fr);
  gap: 4px 14px;
  align-items: baseline;
  padding: 8px 0;
  font-size: 14px;
  line-height: 1.5;
}

.detail-row + .detail-row {
  border-top: 1px solid var(--panel-border);
}

.detail-row dt {
  color: var(--muted-text);
}

.detail-row dd {
  overflow-wrap: anywhere;
}

.account-panel .detail-row {
  grid-template-columns: minmax(96px, .7fr) minmax(0, 1fr);
}

@media (max-width: 760px) {
  .home-board {
    grid-template-columns: minmax(0, 1fr);
  }
  .account-panel {
    grid-column: auto;
  }
}

@media (max-width: 560px) {
  .review-periods {
    grid-template-columns: 1fr;
  }
}
</style>
