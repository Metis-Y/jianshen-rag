<script setup>
import { ref, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox, genFileId } from 'element-plus'
import api from '../api.js'

const PAGE_SIZE = 20

const uploadRef = ref(null)
const uploadVisible = ref(false)
const selectedFile = ref(null)
const category = ref('')
const uploading = ref(false)

const list = ref([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)

const categoryMap = { plan: '训练计划', diet: '营养资料', other: '其他' }
const statusMap = { READY: '就绪', FAILED: '失败', PROCESSING: '处理中' }

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))

function statusTagType(status) {
  if (status === 'READY') return 'success'
  if (status === 'FAILED') return 'danger'
  if (status === 'PROCESSING') return 'warning'
  return 'info'
}

async function fetchList() {
  loading.value = true
  try {
    const data = await api.get('/documents', {
      params: { page: page.value, size: PAGE_SIZE }
    })
    total.value = data.total || 0
    list.value = data.list || []
    // 删空最后一页最后一条后回退一页重新加载
    if (!list.value.length && page.value > 1 && total.value > 0) {
      page.value -= 1
      await fetchList()
    }
  } catch (e) {
    // 错误信息已由拦截器统一 alert
  } finally {
    loading.value = false
  }
}

function handlePageChange(next) {
  if (next === page.value) return
  page.value = next
  fetchList()
}

function handleFileChange(uploadFile) {
  selectedFile.value = uploadFile.raw || null
}

// 手动模式；超过 1 个文件时用新选择的文件替换旧的
function handleFileExceed(files) {
  uploadRef.value.clearFiles()
  const file = files[0]
  file.uid = genFileId()
  uploadRef.value.handleStart(file)
}

function handleFileRemove() {
  selectedFile.value = null
}

function resetUpload() {
  selectedFile.value = null
  category.value = ''
}

async function upload() {
  if (uploading.value) return
  if (!selectedFile.value) {
    ElMessage.warning('请先选择文件')
    return
  }
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', selectedFile.value)
    if (category.value) {
      fd.append('category', category.value)
    }
    const data = await api.post('/documents', fd, { timeout: 300000 })
    if (data && data.status === 'FAILED') {
      ElMessage.error(data.failReason || '处理失败，请在列表中重试')
    } else if (data && data.dedup) {
      ElMessage.success('该文件已存在，秒传成功')
    } else if (data && data.status === 'PROCESSING') {
      ElMessage.success('文件已提交处理')
    } else {
      ElMessage.success('上传成功')
    }
    uploadVisible.value = false
    page.value = 1
    await fetchList()
  } catch (e) {
    // 错误信息已由拦截器统一 alert，不重复提示
  } finally {
    uploading.value = false
  }
}

async function retry(doc) {
  try {
    const data = await api.post(`/documents/${doc.docId}/retry`, null, { timeout: 300000 })
    if (data && data.status === 'FAILED') {
      ElMessage.error(data.failReason || '重试后仍失败')
    } else {
      ElMessage.success('已重新提交处理')
    }
    await fetchList()
  } catch (e) {
    // 错误信息已由拦截器统一 alert，不重复提示
  }
}

async function remove(doc) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${doc.filename}」吗？删除后不可恢复。`,
      '删除确认',
      {
        type: 'warning',
        confirmButtonText: '删除',
        cancelButtonText: '取消'
      }
    )
  } catch (e) {
    return // 用户取消
  }
  try {
    await api.delete(`/documents/${doc.docId}`)
    ElMessage.success('删除成功')
    await fetchList()
  } catch (e) {
    // 错误信息已由拦截器统一 alert，不重复提示
  }
}

// ---------- 详情 ----------
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)

// 字节转可读大小
function fmtSize(bytes) {
  if (bytes == null) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

// createdAt 为 ISO 字符串，展示成 YYYY-MM-DD HH:mm:ss
function fmtTime(iso) {
  return iso ? iso.replace('T', ' ').slice(0, 19) : '—'
}

async function showDetail(doc) {
  detailVisible.value = true
  detailLoading.value = true
  detail.value = null
  try {
    detail.value = await api.get(`/documents/${doc.docId}`)
  } catch (e) {
    detailVisible.value = false // 拉取失败已由拦截器统一 alert，弹窗随之关闭
  } finally {
    detailLoading.value = false
  }
}

onMounted(fetchList)
</script>

<template>
  <main class="page">
    <el-card class="doc-card">
      <div class="documents-header">
        <h1>资料管理</h1>
        <el-button type="primary" @click="uploadVisible = true">上传资料</el-button>
      </div>

      <el-table
        v-loading="loading"
        :data="list"
        class="doc-table"
        empty-text="暂无资料，请先上传文件"
      >
        <el-table-column
          prop="filename"
          label="文件名"
          min-width="170"
          show-overflow-tooltip
        />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)">
              {{ statusMap[row.status] || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="分类" width="110">
          <template #default="{ row }">
            {{ categoryMap[row.category] || '未分类' }}
          </template>
        </el-table-column>
        <el-table-column label="分块数" width="90">
          <template #default="{ row }">
            {{ row.chunkCount != null ? row.chunkCount : '—' }}
          </template>
        </el-table-column>
        <el-table-column label="失败原因" min-width="200">
          <template #default="{ row }">
            <span v-if="row.status === 'FAILED' && row.failReason" class="fail-reason">
              {{ row.failReason }}
            </span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="170">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="showDetail(row)">
              详情
            </el-button>
            <el-button
              v-if="row.status === 'FAILED'"
              link
              type="primary"
              size="small"
              @click="retry(row)"
            >
              重试
            </el-button>
            <el-button link type="danger" size="small" @click="remove(row)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-if="total > 0"
        class="doc-pager"
        background
        layout="prev, pager, next, total"
        :total="total"
        :page-size="PAGE_SIZE"
        :current-page="page"
        @current-change="handlePageChange"
      />
    </el-card>

    <el-dialog
      v-model="uploadVisible"
      title="上传资料"
      width="min(480px, 94vw)"
      destroy-on-close
      :close-on-click-modal="false"
      :close-on-press-escape="!uploading"
      :show-close="!uploading"
      @close="resetUpload"
    >
      <el-form label-position="top" :disabled="uploading" @submit.prevent>
        <el-form-item label="资料文件" required>
          <el-upload
            ref="uploadRef"
            :auto-upload="false"
            :limit="1"
            :on-change="handleFileChange"
            :on-remove="handleFileRemove"
            :on-exceed="handleFileExceed"
            :disabled="uploading"
          >
            <el-button>选择文件</el-button>
          </el-upload>
        </el-form-item>
        <el-form-item label="分类（可选）">
          <el-select v-model="category" placeholder="选择分类" clearable>
            <el-option v-for="(label, value) in categoryMap" :key="value" :label="label" :value="value" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="uploading" @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :disabled="!selectedFile" :loading="uploading" @click="upload">
          {{ uploading ? '上传并处理…' : '开始上传' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="detailVisible" title="文档详情" width="min(480px, 94vw)">
      <div v-loading="detailLoading" style="min-height: 80px">
        <el-descriptions v-if="detail" :column="1" border>
          <el-descriptions-item label="文件名">
            {{ detail.filename }}
          </el-descriptions-item>
          <el-descriptions-item label="分类">
            {{ categoryMap[detail.category] || '未分类' }}
          </el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag :type="statusTagType(detail.status)">
              {{ statusMap[detail.status] || detail.status }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="分块数">
            {{ detail.chunkCount != null ? detail.chunkCount : '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="文件大小">
            {{ fmtSize(detail.sizeBytes) }}
          </el-descriptions-item>
          <el-descriptions-item label="上传时间">
            {{ fmtTime(detail.createdAt) }}
          </el-descriptions-item>
          <el-descriptions-item
            v-if="detail.status === 'FAILED' && detail.failReason"
            label="失败原因"
          >
            {{ detail.failReason }}
          </el-descriptions-item>
        </el-descriptions>
      </div>
    </el-dialog>
  </main>
</template>

<style scoped>
.page {
  padding: 24px var(--app-gutter);
}

.doc-card {
  --el-card-padding: clamp(12px, 2vw, 20px);
}

.documents-header h1 {
  font-size: 22px;
}

.documents-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.doc-table {
  margin-top: 16px;
}

.fail-reason {
  color: #dc2626;
  font-size: 13px;
}

.doc-pager {
  margin-top: 16px;
  justify-content: center;
  flex-wrap: wrap;
}
</style>
