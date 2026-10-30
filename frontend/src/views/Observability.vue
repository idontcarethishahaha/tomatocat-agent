<template>
  <div>
    <h1 class="page-title">📈 可观测性</h1>

    <!-- 概览统计 -->
    <div class="card-grid">
      <div class="stat-card">
        <el-icon class="stat-icon"><ChatDotRound /></el-icon>
        <div class="stat-label">对话轮次</div>
        <div class="stat-value">{{ summary.turns ?? 0 }}</div>
        <div class="stat-sub">24h 内 {{ summary.turns_24h ?? 0 }}</div>
      </div>
      <div class="stat-card">
        <el-icon class="stat-icon"><Search /></el-icon>
        <div class="stat-label">RAG 检索</div>
        <div class="stat-value">{{ summary.rag_queries ?? 0 }}</div>
        <div class="stat-sub">共 {{ summary.sessions ?? 0 }} 个会话</div>
      </div>
      <div class="stat-card">
        <el-icon class="stat-icon"><Coin /></el-icon>
        <div class="stat-label">记忆写入</div>
        <div class="stat-value">{{ summary.memory_writes ?? 0 }}</div>
        <div class="stat-sub">最近: {{ fmtTs(summary.last_turn_ts) }}</div>
      </div>
      <div class="stat-card">
        <el-icon class="stat-icon"><WarningFilled /></el-icon>
        <div class="stat-label">全局错误</div>
        <div class="stat-value" :class="{ 'stat-error': (summary.global_errors ?? 0) > 0 }">
          {{ summary.global_errors ?? 0 }}
        </div>
        <div class="stat-sub">累计输入 {{ fmtTokens(summary.total_tokens) }} tokens</div>
      </div>
    </div>

    <!-- 公共筛选 -->
    <div class="section-card filter-bar">
      <el-input
        v-model="sessionFilter"
        placeholder="按 session_key 精确筛选"
        clearable
        style="width: 260px"
        @keyup.enter="reloadActive"
        @clear="reloadActive"
      />
      <el-input
        v-model="keyword"
        placeholder="关键词搜索（内容/摘要）"
        clearable
        style="width: 260px"
        @keyup.enter="reloadActive"
        @clear="reloadActive"
      />
      <el-button type="primary" @click="reloadActive">查询</el-button>
      <el-button @click="refreshAll">刷新全部</el-button>
    </div>

    <div class="section-card">
      <el-tabs v-model="activeTab" @tab-change="reloadActive">
        <!-- ============ 对话轮次 ============ -->
        <el-tab-pane label="对话轮次" name="turns">
          <el-table :data="turns" v-loading="loading" style="width: 100%">
            <el-table-column prop="ts" label="时间" width="160" :formatter="tsFormatter" />
            <el-table-column prop="session_key" label="会话" width="150" show-overflow-tooltip />
            <el-table-column prop="user_msg_preview" label="用户消息" min-width="200" show-overflow-tooltip />
            <el-table-column prop="react_iteration_count" label="迭代" width="60" align="center" />
            <el-table-column prop="tool_call_count" label="工具" width="60" align="center" />
            <el-table-column label="缓存命中" width="90" align="center">
              <template #default="{ row }">
                <span v-if="row.cache_hit_rate !== null" :class="row.cache_hit_rate >= 50 ? 'ok-text' : 'warn-text'">
                  {{ row.cache_hit_rate }}%
                </span>
                <span v-else>-</span>
              </template>
            </el-table-column>
            <el-table-column label="输入tokens" width="100" align="center">
              <template #default="{ row }">{{ fmtTokens(row.react_input_sum_tokens) }}</template>
            </el-table-column>
            <el-table-column label="状态" width="80" align="center">
              <template #default="{ row }">
                <el-tag :type="row.error ? 'danger' : 'success'" size="small">
                  {{ row.error ? '异常' : '正常' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="80" align="center">
              <template #default="{ row }">
                <el-button type="primary" size="small" link @click="showTurn(row)">详情</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- ============ RAG 检索 ============ -->
        <el-tab-pane label="RAG 检索" name="rag">
          <el-table :data="ragRows" v-loading="loading" style="width: 100%">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="expand-block">
                  <p v-if="row.orig_query"><b>原始查询：</b>{{ row.orig_query }}</p>
                  <p v-if="row.aux_queries && row.aux_queries.length">
                    <b>辅助查询：</b>{{ row.aux_queries.join(' / ') }}
                  </p>
                  <el-table :data="row.hits" size="small" border>
                    <el-table-column prop="memory_type" label="类型" width="100" />
                    <el-table-column prop="score" label="相似度" width="90">
                      <template #default="{ row: h }">{{ h.score?.toFixed?.(3) ?? h.score }}</template>
                    </el-table-column>
                    <el-table-column prop="summary" label="命中摘要" min-width="300" show-overflow-tooltip />
                    <el-table-column prop="item_id" label="item_id" width="200" show-overflow-tooltip />
                  </el-table>
                  <p v-if="!row.hits || !row.hits.length" class="muted">无命中</p>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="ts" label="时间" width="160" :formatter="tsFormatter" />
            <el-table-column prop="caller" label="来源" width="90" align="center">
              <template #default="{ row }">
                <el-tag :type="row.caller === 'tool' ? 'warning' : 'info'" size="small">{{ row.caller }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="query" label="查询" min-width="220" show-overflow-tooltip />
            <el-table-column prop="injected_count" label="注入" width="60" align="center" />
            <el-table-column prop="route_decision" label="路由" width="100" show-overflow-tooltip />
            <el-table-column label="状态" width="80" align="center">
              <template #default="{ row }">
                <el-tag :type="row.error ? 'danger' : 'success'" size="small">
                  {{ row.error ? '异常' : '正常' }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- ============ 记忆写入 ============ -->
        <el-tab-pane label="记忆写入" name="memory">
          <el-table :data="memoryRows" v-loading="loading" style="width: 100%">
            <el-table-column prop="ts" label="时间" width="160" :formatter="tsFormatter" />
            <el-table-column prop="action" label="动作" width="100" align="center">
              <template #default="{ row }">
                <el-tag :type="actionTag(row.action)" size="small">{{ row.action }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="memory_type" label="类型" width="110" />
            <el-table-column prop="summary_preview" label="摘要" min-width="280" show-overflow-tooltip />
            <el-table-column prop="item_id" label="item_id" width="200" show-overflow-tooltip />
            <el-table-column label="状态" width="80" align="center">
              <template #default="{ row }">
                <el-tag :type="row.error ? 'danger' : 'success'" size="small">
                  {{ row.error ? '失败' : '成功' }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- ============ 全局错误 ============ -->
        <el-tab-pane label="全局错误" name="errors">
          <el-table :data="errorRows" v-loading="loading" style="width: 100%">
            <el-table-column prop="last_ts" label="最近发生" width="160" :formatter="tsFormatter" />
            <el-table-column prop="level" label="级别" width="90" align="center">
              <template #default="{ row }">
                <el-tag :type="row.level === 'ERROR' ? 'danger' : 'warning'" size="small">{{ row.level }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="error_type" label="错误类型" width="180" show-overflow-tooltip />
            <el-table-column prop="message" label="消息" min-width="260" show-overflow-tooltip />
            <el-table-column prop="count" label="次数" width="70" align="center" />
            <el-table-column label="操作" width="80" align="center">
              <template #default="{ row }">
                <el-button type="primary" size="small" link @click="showError(row)">详情</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>

      <!-- 分页 -->
      <el-pagination
        layout="total, prev, pager, next, sizes"
        :total="total"
        :current-page="page"
        :page-size="pageSize"
        :page-sizes="[20, 50, 100]"
        @current-change="p => { page = p; reloadActive() }"
        @size-change="s => { pageSize = s; page = 1; reloadActive() }"
        style="margin-top: 16px; justify-content: flex-end"
      />
    </div>

    <!-- Turn 详情弹窗 -->
    <el-dialog v-model="turnVisible" title="对话轮次详情" width="820px" top="6vh">
      <div v-if="currentTurn" class="detail-body">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="时间">{{ fmtTs(currentTurn.ts) }}</el-descriptions-item>
          <el-descriptions-item label="会话">{{ currentTurn.session_key }}</el-descriptions-item>
          <el-descriptions-item label="turn_id" :span="2">{{ currentTurn.turn_id }}</el-descriptions-item>
          <el-descriptions-item label="迭代次数">{{ currentTurn.react_iteration_count }}</el-descriptions-item>
          <el-descriptions-item label="历史消息数">{{ currentTurn.history_messages }}</el-descriptions-item>
        </el-descriptions>

        <h4 class="detail-title">Token 统计</h4>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="输入累计">{{ fmtTokens(currentTurn.react_input_sum_tokens) }}</el-descriptions-item>
          <el-descriptions-item label="输入峰值">{{ fmtTokens(currentTurn.react_input_peak_tokens) }}</el-descriptions-item>
          <el-descriptions-item label="最终输入">{{ fmtTokens(currentTurn.react_final_input_tokens) }}</el-descriptions-item>
          <el-descriptions-item label="缓存提示">{{ fmtTokens(currentTurn.react_cache_prompt_tokens) }}</el-descriptions-item>
          <el-descriptions-item label="缓存命中">{{ fmtTokens(currentTurn.react_cache_hit_tokens) }}</el-descriptions-item>
          <el-descriptions-item label="用户 prompt">{{ fmtTokens(currentTurn.prompt_tokens) }}</el-descriptions-item>
        </el-descriptions>

        <h4 class="detail-title">用户消息</h4>
        <pre class="msg-block">{{ currentTurn.user_msg }}</pre>

        <h4 class="detail-title">助手回复</h4>
        <pre class="msg-block">{{ currentTurn.llm_output }}</pre>

        <template v-if="currentTurn.error">
          <h4 class="detail-title detail-error">错误信息</h4>
          <pre class="msg-block error-block">{{ currentTurn.error }}</pre>
        </template>

        <h4 class="detail-title">工具调用 ({{ currentTurn.tool_calls?.length ?? 0 }})</h4>
        <el-collapse v-if="currentTurn.tool_calls && currentTurn.tool_calls.length">
          <el-collapse-item
            v-for="(call, idx) in currentTurn.tool_calls"
            :key="idx"
            :title="`#${idx + 1}  ${call.name || call.tool || 'unknown'}`"
          >
            <p class="muted">参数：</p>
            <pre class="msg-block small">{{ call.args || call.arguments || '{}' }}</pre>
            <p class="muted">结果：</p>
            <pre class="msg-block small">{{ resultText(call.result) }}</pre>
          </el-collapse-item>
        </el-collapse>
        <p v-else class="muted">本轮无工具调用</p>
      </div>
    </el-dialog>

    <!-- 错误详情弹窗 -->
    <el-dialog v-model="errorVisible" :title="currentError?.error_type" width="780px" top="6vh">
      <div v-if="currentError" class="detail-body">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="级别">{{ currentError.level }}</el-descriptions-item>
          <el-descriptions-item label="次数">{{ currentError.count }}</el-descriptions-item>
          <el-descriptions-item label="首次">{{ fmtTs(currentError.first_ts) }}</el-descriptions-item>
          <el-descriptions-item label="最近">{{ fmtTs(currentError.last_ts) }}</el-descriptions-item>
          <el-descriptions-item label="来源" :span="2">{{ currentError.logger_name }} ({{ currentError.source }})</el-descriptions-item>
        </el-descriptions>
        <h4 class="detail-title">消息</h4>
        <pre class="msg-block">{{ currentError.message }}</pre>
        <h4 class="detail-title">堆栈</h4>
        <pre class="msg-block small">{{ currentError.traceback_text || '无' }}</pre>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { observeApi } from '../api'

const summary = ref({})
const activeTab = ref('turns')

const sessionFilter = ref('')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const loading = ref(false)

const turns = ref([])
const ragRows = ref([])
const memoryRows = ref([])
const errorRows = ref([])

const turnVisible = ref(false)
const currentTurn = ref(null)
const errorVisible = ref(false)
const currentError = ref(null)

const fmtTokens = (n) => {
  if (n === null || n === undefined) return '-'
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M'
  if (n >= 1000) return (n / 1000).toFixed(1) + 'k'
  return String(n)
}

// 库里存的是 UTC ISO 字符串，展示时转本地时间
const fmtTs = (ts) => {
  if (!ts) return '-'
  const d = new Date(ts)
  if (isNaN(d.getTime())) return ts
  const p = (x) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}
const tsFormatter = (row, _col, val) => fmtTs(val)

const actionTag = (action) => {
  const map = { add: 'success', update: 'primary', supersede: 'warning', delete: 'danger' }
  return map[action] || 'info'
}

const resultText = (result) => {
  if (result === null || result === undefined) return '(无)'
  return typeof result === 'string' ? result : JSON.stringify(result, null, 2)
}

const fetchSummary = async () => {
  try {
    summary.value = await observeApi.summary()
  } catch (e) {
    ElMessage.error('获取概览失败')
  }
}

const reloadActive = async () => {
  loading.value = true
  try {
    const base = {
      q: keyword.value || undefined,
      session: sessionFilter.value || undefined,
      page: page.value,
      page_size: pageSize.value,
    }
    if (activeTab.value === 'turns') {
      const { items, total: t } = await observeApi.turns(base)
      turns.value = items
      total.value = t
    } else if (activeTab.value === 'rag') {
      const { items, total: t } = await observeApi.rag(base)
      ragRows.value = items
      total.value = t
    } else if (activeTab.value === 'memory') {
      const { items, total: t } = await observeApi.memory(base)
      memoryRows.value = items
      total.value = t
    } else if (activeTab.value === 'errors') {
      const { items, total: t } = await observeApi.errors({
        page: page.value, page_size: pageSize.value,
      })
      errorRows.value = items
      total.value = t
    }
  } catch (e) {
    ElMessage.error('获取观测数据失败')
  } finally {
    loading.value = false
  }
}

const refreshAll = () => {
  fetchSummary()
  reloadActive()
}

const showTurn = async (row) => {
  turnVisible.value = true
  currentTurn.value = row
  try {
    currentTurn.value = await observeApi.turnDetail(row.turn_id ?? row.id)
  } catch (e) {
    // 列表行数据兜底展示
  }
}

const showError = (row) => {
  currentError.value = row
  errorVisible.value = true
}

onMounted(refreshAll)
</script>

<style scoped>
.filter-bar {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}
.stat-sub {
  color: #909399;
  font-size: 12px;
  margin-top: 4px;
}
.stat-error {
  color: #f56c6c;
}
.ok-text {
  color: #67c23a;
}
.warn-text {
  color: #e6a23c;
}
.detail-body {
  max-height: 70vh;
  overflow-y: auto;
}
.detail-title {
  margin: 16px 0 8px;
}
.detail-error {
  color: #f56c6c;
}
.msg-block {
  white-space: pre-wrap;
  word-break: break-word;
  background: #f5f7fa;
  padding: 12px;
  border-radius: 8px;
  max-height: 300px;
  overflow-y: auto;
  font-family: monospace;
  font-size: 13px;
}
.msg-block.small {
  max-height: 200px;
}
.msg-block.error-block {
  background: #fef0f0;
}
.expand-block {
  padding: 8px 24px;
}
.muted {
  color: #909399;
  font-size: 13px;
  margin: 8px 0 4px;
}
</style>
