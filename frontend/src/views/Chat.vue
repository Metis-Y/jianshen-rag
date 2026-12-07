<script setup>
import { ref, computed, reactive, onMounted, nextTick, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api.js'
import DietNutritionDialog from '../components/DietNutritionDialog.vue'

const router = useRouter()

// ---- 状态 ----
const convs = ref([])
// 会话列表分页：滚动到底部自动追加下一页（后端按 id 倒序，向下滚 = 翻更早的会话）
const CONV_PAGE_SIZE = 50
const convsPage = ref(1)
const convsTotal = ref(0)
const convsLoading = ref(false)
const convList = ref(null)
const historyExpanded = ref(false)
const hasMoreConvs = computed(() => convs.value.length < convsTotal.value)
// 会话键 → 消息数组（'new' 表示尚未落库的新对话）：
// 切会话不依赖服务器重载，进行中的问答在流结束前也能在原会话看到
const cache = reactive(new Map())
const activeKey = ref('new')       // 当前显示的会话键：'new' 或会话 id
// 各会话进行中的流式状态（键 → { active, text, citations, error }）：
// 每条会话独立一份，互不阻塞，可多会话同时生成
const streams = reactive(new Map())

const input = ref('')
const scope = ref([])             // 限定资料范围（docId 列表）
const scopeOptions = ref([])      // READY 文档选项
const docsTotal = ref(0)          // 用户全部文档数（含非 READY），用于空态引导

const chatBody = ref(null)
const dietDialog = ref(false)
const selectedDietMessage = ref(null)

const noDocs = computed(() => docsTotal.value === 0)
const viewMsgs = computed(() => {
  if (!cache.has(activeKey.value)) cache.set(activeKey.value, [])
  return cache.get(activeKey.value)
})
// 当前会话的进行中流（无则为 null）；流式气泡只在"发起提问的那条会话"显示
const curStream = computed(() => streams.get(activeKey.value) || null)
const streamVisible = computed(() => !!curStream.value)

function mapMessage(m) {
  return {
    id: m.id,
    role: m.role,
    content: m.content,
    citations: m.citations || [],
    feedback: m.feedback === true ? 'up' : m.feedback === false ? 'down' : null,
    isError: false
  }
}

// 模型输出常以空行开头，pre-wrap 下会在气泡顶部渲染出空白——展示前剪掉前导空行
function trimLead(s) {
  return (s || '').replace(/^(?:\s*\n)+/, '')
}

// ---- 会话 ----
// reset 默认从第 1 页整体刷新；传 false 则追加下一页。
// 追加并发时以页码守卫去重：目标页不再是"当前页+1"说明已有更新的刷新落地，丢弃本次结果
async function loadConversations(reset = true) {
  const targetPage = reset ? 1 : convsPage.value + 1
  convsLoading.value = true
  try {
    const data = await api.get('/conversations', {
      params: { page: targetPage, size: CONV_PAGE_SIZE }
    })
    const rows = (data && data.list) || []
    if (reset || targetPage === convsPage.value + 1) {
      convs.value = reset ? rows : convs.value.concat(rows)
      convsPage.value = targetPage
      convsTotal.value = (data && data.total) || 0
    }
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  } finally {
    convsLoading.value = false
  }
}

// 滚动到底部（留 40px 余量）且还有更多时，追加下一页
function onConvScroll() {
  const el = convList.value
  if (!el || convsLoading.value || !hasMoreConvs.value) return
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 40) {
    loadConversations(false)
  }
}

async function openConversation(conv) {
  historyExpanded.value = false
  activeKey.value = conv.id
  if (cache.has(conv.id)) {
    scrollToBottom()
    return
  }
  cache.set(conv.id, [])
  try {
    const data = await api.get(`/conversations/${conv.id}/messages`)
    cache.set(conv.id, ((data && data.list) || []).map(mapMessage))
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  }
  scrollToBottom()
}

function newChat() {
  historyExpanded.value = false
  activeKey.value = 'new'
  if (!cache.has('new')) cache.set('new', [])
}

async function removeConversation(conv) {
  try {
    await ElMessageBox.confirm('删除该会话及其全部消息？', '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消'
    })
  } catch (e) {
    return
  }
  try {
    await api.delete(`/conversations/${conv.id}`)
    ElMessage.success('已删除')
    cache.delete(conv.id)
    if (activeKey.value === conv.id) {
      newChat()
    }
    await loadConversations()
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  }
}

// ---- 资料范围与空态 ----
async function loadScopeOptions() {
  try {
    const data = await api.get('/documents', { params: { page: 1, size: 200 } })
    docsTotal.value = (data && data.total) || 0
    const rows = ((data && data.list) || []).filter((r) => r.status === 'READY')
    scopeOptions.value = rows.map((r) => ({ value: r.docId, label: r.filename }))
    // 已选范围中的文档若已删除，自动清理（删除一致性）
    scope.value = scope.value.filter((id) => scopeOptions.value.some((o) => o.value === id))
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  }
}

// ---- SSE 流式问答（fetch 直连，绕过 axios 拦截器）----
function parseBlock(block) {
  let event = 'message'
  const dataLines = []
  for (const raw of block.split('\n')) {
    const line = raw.replace(/\r$/, '')
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trim())
    }
  }
  let data = null
  try {
    data = JSON.parse(dataLines.join('\n'))
  } catch (e) {
    data = null
  }
  return { event, data }
}

function handleSseEvent(st, event, data) {
  if (event === 'citations') {
    st.citations = Array.isArray(data) ? data : []
  } else if (event === 'diet_preview' && data?.requestId) {
    st.dietPreview = data
  } else if (event === 'message') {
    if (data && data.delta) {
      st.text += data.delta
    }
  } else if (event === 'guard') {
    // 输出护盾：judge 确认有问题 → 立即清空已流式显示的内容，改出告警
    if (data && data.flagged) {
      st.text = ''
      st.flagged = true
      st.guardReason = data.reason || ''
    }
  } else if (event === 'error') {
    st.error = (data && data.message) || '请求失败'
  }
}

async function send() {
  // 单流保护只针对"同一会话"：本会话生成中禁止重复发送；其他会话互不影响，可并发问答
  const key = activeKey.value
  if (streams.has(key)) return
  const question = input.value.trim()
  if (!question) {
    ElMessage.warning('请输入问题')
    return
  }

  const viewArr = viewMsgs.value
  viewArr.push({ role: 'user', content: question })

  input.value = ''
  const st = reactive({ active: true, text: '', citations: [], error: '', guardReason: '', flagged: false })
  streams.set(key, st)
  scrollToBottom()

  const body = { question }
  if (typeof key === 'number') body.conversationId = key
  if (scope.value.length) body.documentIds = scope.value

  let resp
  try {
    resp = await fetch('/api/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${localStorage.getItem('token')}`
      },
      body: JSON.stringify(body)
    })
  } catch (e) {
    ElMessage.error('网络错误，请重试')
    streams.delete(key)
    return
  }

  if (!resp.ok) {
    let msg = `请求失败（${resp.status}）`
    try {
      const j = await resp.json()
      msg = j.message || msg
    } catch (e) {
      /* 非 JSON 响应体 */
    }
    ElMessage.error(msg)
    if (resp.status === 401) {
      localStorage.removeItem('token')
      router.replace('/login')
    }
    streams.delete(key)
    return
  }

  let doneInfo = null
  try {
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      let idx
      while ((idx = buf.indexOf('\n\n')) !== -1) {
        const block = buf.slice(0, idx)
        buf = buf.slice(idx + 2)
        if (block.trim()) {
          const { event, data } = parseBlock(block)
          if (event === 'done') {
            doneInfo = data
          } else {
            handleSseEvent(st, event, data)
          }
        }
      }
    }
    if (buf.trim()) {
      const { event, data } = parseBlock(buf)
      if (event === 'done') {
        doneInfo = data
      } else {
        handleSseEvent(st, event, data)
      }
    }
  } catch (e) {
    st.error = '连接中断，请重试'
  } finally {
    const msg = {
      id: doneInfo ? doneInfo.messageId : null,
      role: 'assistant',
      content: st.flagged
        ? (st.guardReason ? `该回答可能存在风险，已隐藏（${st.guardReason}）` : '该回答可能存在风险，已隐藏')
        : (st.text || st.error || '（无回复内容）'),
      citations: st.flagged ? [] : st.citations,
      dietPreview: st.flagged ? null : st.dietPreview,
      feedback: null,
      isError: !!(st.error || st.flagged)
    }
    // 新对话落库后拿到真实会话 id：把 'new' 缓存迁移到该 id，后续回看仍可见
    let targetKey = key
    if (key === 'new' && doneInfo && doneInfo.conversationId) {
      const arr = cache.get('new') || []
      cache.delete('new')
      targetKey = doneInfo.conversationId
      cache.set(targetKey, arr)
      if (activeKey.value === 'new') {
        activeKey.value = targetKey
      }
    }
    const target = cache.get(targetKey) || (cache.set(targetKey, []), cache.get(targetKey))
    target.push(msg)
    streams.delete(key)
    await loadConversations()
    scrollToBottom()
  }
}

function reviewDiet(message) {
  selectedDietMessage.value = message
  dietDialog.value = true
}

function dietSaved() {
  if (selectedDietMessage.value) {
    selectedDietMessage.value.dietPreview = null
    selectedDietMessage.value.content = '饮食已保存，可以在记录页查看。'
  }
}

// ---- 反馈 ----
async function feedback(msg, positive) {
  if (!msg.id) return
  // 再点已高亮的选项 → 取消；点另一项 → 切换
  const clear = (positive && msg.feedback === 'up') || (!positive && msg.feedback === 'down')
  try {
    await api.post(`/messages/${msg.id}/feedback`, { positive: clear ? null : positive })
    msg.feedback = clear ? null : positive ? 'up' : 'down'
    ElMessage.success(clear ? '已取消反馈' : '感谢反馈')
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  }
}

// ---- 滚动 ----
function scrollToBottom() {
  nextTick(() => {
    if (chatBody.value) {
      chatBody.value.scrollTop = chatBody.value.scrollHeight
    }
  })
}

watch(() => curStream.value?.text, scrollToBottom)

onMounted(async () => {
  if (!cache.has('new')) cache.set('new', [])
  await Promise.all([loadConversations(), loadScopeOptions()])
})
</script>

<template>
  <div class="chat-page">
    <div class="chat-layout">
      <!-- 左侧：历史会话（可滚动） + 底部固定新对话入口 -->
      <aside class="conv-side" :class="{ 'history-expanded': historyExpanded }" aria-label="历史对话">
        <div class="conv-header">历史对话</div>
        <button
          class="history-toggle"
          type="button"
          :aria-expanded="historyExpanded"
          aria-controls="chat-history"
          @click="historyExpanded = !historyExpanded"
        >
          {{ historyExpanded ? '收起历史' : '历史对话' }}
        </button>
        <div id="chat-history" ref="convList" class="conv-list" @scroll="onConvScroll">
          <div v-if="!convs.length" class="conv-empty">暂无历史会话</div>
          <div
            v-for="conv in convs"
            :key="conv.id"
            class="conv-item"
            :class="{ active: conv.id === activeKey }"
          >
            <button
              class="conv-title"
              type="button"
              :aria-current="conv.id === activeKey ? 'true' : undefined"
              @click="openConversation(conv)"
            >
              {{ conv.title }}
            </button>
            <el-button
              link
              type="danger"
              size="small"
              class="conv-del"
              @click="removeConversation(conv)"
            >
              删除
            </el-button>
          </div>
          <div v-if="convsLoading && convs.length" class="conv-more">加载中…</div>
        </div>
        <el-button type="primary" class="new-chat-btn" @click="newChat">
          开启新对话
        </el-button>
      </aside>

      <!-- 右侧：对话主体 -->
      <main class="chat-main">
        <div ref="chatBody" class="chat-body">
          <div v-if="!viewMsgs.length && !streamVisible" class="chat-welcome">
            <h2>向健身助手提问</h2>
            <p class="hint">
              资料类问题会引用你上传的文档；关于“进步 / 趋势 / 体重”的问题，
              会基于你的真实训练与体征记录回答
            </p>
          </div>

          <el-alert
            v-if="noDocs"
            class="kb-empty"
            type="info"
            :closable="false"
            show-icon
            title="个人知识库是空的"
          >
            <template #default>
              <span>当前将基于公共知识库回答；上传自己的训练计划或营养资料后，回答会更贴合你的记录。</span>
              <el-button link type="primary" @click="router.push('/documents')">
                去资料页
              </el-button>
            </template>
          </el-alert>

          <div v-for="(msg, i) in viewMsgs" :key="i" class="msg-row" :class="msg.role">
            <div class="bubble" :class="{ 'error-bubble': msg.isError }">
              <div v-if="msg.role === 'user'" class="bubble-text">{{ msg.content }}</div>
              <div v-else class="bubble-text bubble-pre">{{ trimLead(msg.content) }}</div>
              <el-button v-if="msg.dietPreview" type="primary" plain size="small" @click="reviewDiet(msg)">
                查看并确认营养记录
              </el-button>
              <div v-if="msg.role === 'assistant' && msg.citations && msg.citations.length" class="citations">
                <span class="cite-label">引用来源</span>
                <el-tag
                  v-for="c in msg.citations"
                  :key="c.idx"
                  size="small"
                  type="info"
                  class="cite-tag"
                >
                  [{{ c.idx }}]《{{ c.docTitle }}》{{ c.source ? ' · ' + c.source : '' }}
                </el-tag>
              </div>
              <div v-if="msg.role === 'assistant' && msg.id" class="feedback-row">
                <el-button
                  link
                  size="small"
                  :type="msg.feedback === 'up' ? 'primary' : ''"
                  @click="feedback(msg, true)"
                >
                  有帮助
                </el-button>
                <el-button
                  link
                  size="small"
                  :type="msg.feedback === 'down' ? 'danger' : ''"
                  @click="feedback(msg, false)"
                >
                  没帮助
                </el-button>
              </div>
            </div>
          </div>

          <!-- 流式输出中的 assistant 气泡：只在发起提问的那条会话显示 -->
          <div v-if="streamVisible" class="msg-row assistant">
            <div class="bubble">
              <div class="bubble-text bubble-pre">
                {{ trimLead(curStream.text) || '思考中…' }}<span class="cursor">▍</span>
              </div>
              <div v-if="curStream.text && curStream.citations.length" class="citations">
                <span class="cite-label">引用来源</span>
                <el-tag
                  v-for="c in curStream.citations"
                  :key="c.idx"
                  size="small"
                  type="info"
                  class="cite-tag"
                >
                  [{{ c.idx }}]《{{ c.docTitle }}》{{ c.source ? ' · ' + c.source : '' }}
                </el-tag>
              </div>
            </div>
          </div>
        </div>

        <!-- 底部输入区 -->
        <div class="chat-input">
          <div class="input-toolbar">
            <el-select
              v-model="scope"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              clearable
              :disabled="!scopeOptions.length"
              placeholder="限定资料范围（可选）"
              class="scope-select"
            >
              <el-option
                v-for="opt in scopeOptions"
                :key="opt.value"
                :value="opt.value"
                :label="opt.label"
              />
            </el-select>
            <span v-if="scope.length" class="scope-hint">
              仅基于所选 {{ scope.length }} 份资料回答
            </span>
          </div>
          <div class="input-row">
            <el-input
              v-model="input"
              type="textarea"
              :rows="2"
              resize="none"
              placeholder="输入你的问题，如：深蹲日怎么安排？我最近一周训练进步了吗？"
              @keydown.enter.exact.prevent="send"
              @focus="loadScopeOptions"
            />
            <el-button
              type="primary"
              class="send-btn"
              :disabled="streamVisible"
              @click="send"
            >
              {{ streamVisible ? '回答中…' : '发送' }}
            </el-button>
          </div>
        </div>
      </main>
    </div>
    <DietNutritionDialog v-model="dietDialog" :draft="selectedDietMessage?.dietPreview" @saved="dietSaved" />
  </div>
</template>

<style scoped>
.chat-page {
  --chat-padding-block: 16px;
  padding: var(--chat-padding-block) var(--app-gutter);
}

.chat-layout {
  display: grid;
  grid-template-columns: clamp(190px, 22vw, 272px) minmax(0, 1fr);
  gap: 16px;
  min-height: 460px;
  height: calc(100vh - 56px - 2 * var(--chat-padding-block));
  height: calc(100dvh - 56px - 2 * var(--chat-padding-block));
}

/* 左侧会话列表 */
.conv-side {
  min-width: 0;
  min-height: 0;
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
}

.history-toggle {
  display: none;
}

.conv-header {
  font-size: 14px;
  font-weight: 600;
  color: #374151;
  padding: 4px 8px 8px;
  flex-shrink: 0;
}

.conv-list {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
}

.conv-empty {
  color: #9ca3af;
  font-size: 13px;
  text-align: center;
  margin-top: 24px;
}

.conv-more {
  color: #9ca3af;
  font-size: 12px;
  text-align: center;
  padding: 8px 0;
}

.conv-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 8px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 14px;
  color: #374151;
}

.conv-item:hover {
  background: #f3f4f6;
}

.conv-item.active {
  background: #eff6ff;
  color: #1d4ed8;
}

.conv-title {
  flex: 1;
  min-width: 0;
  border: 0;
  padding: 10px 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: start;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conv-del {
  opacity: 0;
}

.conv-item:hover .conv-del,
.conv-item:focus-within .conv-del {
  opacity: 1;
}

/* 底部固定的新对话入口 */
.new-chat-btn {
  width: 100%;
  margin-top: 12px;
  margin-left: 0;
  flex-shrink: 0;
}

/* 右侧对话主体 */
.chat-main {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  overflow: hidden;
}

.chat-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 20px;
}

.chat-welcome {
  text-align: center;
  color: #6b7280;
  margin-top: 60px;
}

.chat-welcome h2 {
  color: #1f2937;
  font-size: 20px;
  margin-bottom: 8px;
}

.kb-empty {
  margin-bottom: 16px;
}

.msg-row {
  display: flex;
  margin-bottom: 14px;
}

.msg-row.user {
  justify-content: flex-end;
}

.msg-row.assistant {
  justify-content: flex-start;
}

.bubble {
  max-width: 78%;
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 14px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.msg-row.user .bubble {
  background: #409eff;
  color: #fff;
}

.msg-row.assistant .bubble {
  background: #f3f4f6;
  color: #1f2937;
}

.error-bubble {
  background: #fef2f2 !important;
  color: #b91c1c !important;
}

.bubble-pre {
  white-space: pre-wrap;
  word-break: break-word;
}

.cursor {
  animation: blink 1s step-start infinite;
}

@keyframes blink {
  50% {
    opacity: 0;
  }
}

.citations {
  margin-top: 8px;
  border-top: 1px dashed #d1d5db;
  padding-top: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.cite-label {
  font-size: 12px;
  color: #6b7280;
  align-self: center;
}

.cite-tag {
  cursor: default;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.feedback-row {
  margin-top: 6px;
  display: flex;
  gap: 4px;
}

/* 底部输入区 */
.chat-input {
  border-top: 1px solid #e5e7eb;
  padding: 12px 16px;
  background: #fafafa;
}

.input-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}

.scope-select {
  width: min(260px, 100%);
}

.scope-hint {
  font-size: 12px;
  color: #6b7280;
}

.input-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}

.send-btn {
  height: 54px;
  min-width: 96px;
  padding: 0 14px;
}

.hint {
  font-size: 13px;
  color: #9ca3af;
}

@media (max-width: 720px) {
  .chat-page {
    --chat-padding-block: 10px;
  }

  .chat-layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
    gap: 10px;
  }

  .conv-side {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
    gap: 8px;
    padding: 8px;
  }

  .conv-header,
  .conv-list {
    display: none;
  }

  .history-toggle {
    display: block;
    justify-self: start;
    min-height: 32px;
    border: 0;
    border-radius: 6px;
    padding: 4px 8px;
    background: #edf3fa;
    color: #194b81;
    font: inherit;
    font-size: 14px;
    cursor: pointer;
  }

  .history-expanded .conv-list {
    display: block;
    grid-column: 1 / -1;
    grid-row: 2;
    max-height: min(26dvh, 220px);
  }

  .new-chat-btn {
    width: auto;
    margin: 0;
  }

  .conv-del {
    opacity: 1;
  }

  .chat-body,
  .chat-input {
    padding: 12px;
  }

  .chat-welcome {
    margin-top: 18px;
  }

  .send-btn {
    min-width: 0;
    padding-inline: 10px;
  }

  .bubble {
    max-width: 92%;
  }
}
</style>
