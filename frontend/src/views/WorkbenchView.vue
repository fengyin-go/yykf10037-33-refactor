<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in rowActions(row)"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              :disabled="busyActions.has(actionKey(Number(row.id), action))"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <section v-if="kitEnabled" class="receipt-panel" data-testid="equipment-panel">
      <h3>配套装备</h3>
      <p class="page-desc">选用物资调配单的配套装备后，确认出动只认本调度单的办理回执。</p>
      <form class="filter-bar" @submit.prevent="attachEquipment">
        <label class="filter-item">
          <span>调度单编号</span>
          <input v-model="kitForm.entryId" data-testid="kit-entry" placeholder="如 2" />
        </label>
        <label class="filter-item">
          <span>物资调配单编号</span>
          <input v-model="kitForm.allocId" data-testid="kit-alloc" placeholder="如 1" />
        </label>
        <button class="btn" data-testid="kit-attach" type="submit">选用配套装备</button>
        <button class="btn ghost" data-testid="kit-withdraw" type="button" @click="withdrawEquipment">
          撤回配套装备
        </button>
      </form>
      <p v-if="kitNotice" class="page-foot" data-testid="kit-notice">{{ kitNotice }}</p>
    </section>

    <section class="receipt-panel" data-testid="receipt-panel">
      <h3>办理回执</h3>
      <p class="page-desc">只显示{{ meta.name }}模块自己的回执，重新进入本页也会找回。</p>
      <ul v-if="receipts.length" class="receipt-list">
        <li
          v-for="receipt in receipts"
          :key="receipt.receipt_id"
          class="receipt-item"
          :data-testid="`receipt-${receipt.receipt_id}`"
          :data-module="receipt.module"
          :data-entry-id="String(receipt.entry_id)"
          :data-ok="String(receipt.ok)"
        >
          <strong>{{ receipt.module }}#{{ receipt.entry_id }} · {{ receipt.action }}</strong>
          <span>{{ receipt.ok ? '已办理' : '未办理' }}：{{ receipt.message }}</span>
          <span class="receipt-meta">{{ receipt.created_at }} · 回执 {{ receipt.receipt_id }}</span>
          <span v-if="receipt.details && Object.keys(receipt.details).length" class="receipt-meta">
            依据：{{ JSON.stringify(receipt.details) }}
          </span>
        </li>
      </ul>
      <p v-else class="empty-state">暂无{{ meta.name }}办理回执</p>
    </section>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  WorkbenchSession,
  createEntry,
  downloadEntries,
  listEntries,
  loadReceipts,
  moduleMeta,
  recoverPendingActions,
  runAction as applyAction,
} from '@/api/backend-service'
import type { ActionReceipt } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()

// 两张页面共用同一个路由组件，筛选条件按模块各存一份，切回来还是自己的条件。
const filterCache = new Map<string, Record<string, string>>()

const meta = computed(() => moduleMeta(props.moduleKey))
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({ ...(filterCache.get(props.moduleKey) ?? {}) })
const filterFields = computed(() => meta.value.fields.slice(0, 3))
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const receipts = ref<ActionReceipt[]>([])
const busyActions = ref(new Set<string>())

// 每张页面自己有会话令牌：迟到的列表/动作回包只回填发起它的这一页。
let session = new WorkbenchSession(props.moduleKey)
let listToken = 0

const kitEnabled = computed(() => meta.value.key === 'team_deploy')
const kitForm = ref({ entryId: '', allocId: '' })
const kitNotice = ref('')

const stats = computed(() => [
  { label: meta.value.metrics[0], value: total.value },
  {
    label: meta.value.metrics[1],
    value: rows.value.filter((row) => row.status === meta.value.statuses[1]).length,
  },
  {
    label: meta.value.metrics[2],
    value: rows.value.filter(
      (row) => row.status === meta.value.statuses[meta.value.statuses.length - 1],
    ).length,
  },
])
const statusSummary = computed(() =>
  meta.value.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function actionKey(entryId: number, action: string): string {
  return `${entryId}:${action}`
}

function rowActions(_row: EntryRow): string[] {
  return meta.value.actions
}

function rememberFilters() {
  filterCache.set(props.moduleKey, { ...filters.value })
}

function resetFilters() {
  filters.value = {}
  filterCache.delete(props.moduleKey)
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    // 导出按点击时的筛选生成，之后页面改条件也不影响这份 CSV。
    await downloadEntries(props.moduleKey, { ...filters.value })
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.value.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  const moduleKey = props.moduleKey
  creating.value = true
  errorMessage.value = ''
  const token = session.begin()
  try {
    const result = await createEntry(moduleKey, createValues.value, { session, token })
    if (!result.ok) throw new Error(result.message)
    if (moduleKey !== props.moduleKey || !session.isCurrent(token)) return
    showCreate.value = false
    await reload()
  } catch (error) {
    if (moduleKey === props.moduleKey && session.isCurrent(token)) {
      errorMessage.value = error instanceof Error ? error.message : '登记失败'
    }
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  const moduleKey = props.moduleKey
  const entryId = Number(row.id)
  const key = actionKey(entryId, action)
  busyActions.value = new Set(busyActions.value).add(key)
  const token = session.begin()
  try {
    const result = await applyAction(moduleKey, entryId, action, { session })
    if (!result.ok) throw new Error(result.message)
    // 迟到的办理回执属于发起它的页面，不能顺手刷新另一张页面。
    if (moduleKey !== props.moduleKey || !session.isCurrent(token)) return
    if (result.receipt) upsertReceipt(result.receipt)
    await reload()
  } catch (error) {
    if (moduleKey === props.moduleKey && session.isCurrent(token)) {
      errorMessage.value = error instanceof Error ? error.message : '操作失败'
    }
  } finally {
    const next = new Set(busyActions.value)
    next.delete(key)
    busyActions.value = next
  }
}

async function attachEquipment() {
  kitNotice.value = ''
  const moduleKey = props.moduleKey
  const entryId = Number(kitForm.value.entryId)
  const allocId = Number(kitForm.value.allocId)
  if (!entryId || !allocId) {
    errorMessage.value = '请填写调度单编号和物资调配单编号'
    return
  }
  const token = session.begin()
  try {
    const result = await applyAction(moduleKey, entryId, '选用配套装备', {
      session,
      context: { material_alloc_id: allocId },
    })
    if (!result.ok) throw new Error(result.message)
    if (moduleKey !== props.moduleKey || !session.isCurrent(token)) return
    if (result.receipt) upsertReceipt(result.receipt)
    const evidence = (result.receipt?.details as Record<string, unknown> | undefined)?.['审批核对']
    const available = (evidence as Record<string, unknown> | undefined)?.['可用']
    kitNotice.value = available
      ? '配套装备已选用，物资审批回执已就绪'
      : '配套装备已选用，等待物资调配审批回执'
    await reload()
  } catch (error) {
    if (moduleKey === props.moduleKey && session.isCurrent(token)) {
      errorMessage.value = error instanceof Error ? error.message : '配套装备选用失败'
    }
  }
}

async function withdrawEquipment() {
  kitNotice.value = ''
  const moduleKey = props.moduleKey
  const entryId = Number(kitForm.value.entryId)
  if (!entryId) {
    errorMessage.value = '请填写要撤回配套装备的调度单编号'
    return
  }
  const token = session.begin()
  const context: Record<string, unknown> = {}
  if (kitForm.value.allocId) context.material_alloc_id = Number(kitForm.value.allocId)
  try {
    const result = await applyAction(moduleKey, entryId, '撤回配套装备', { session, context })
    if (!result.ok) throw new Error(result.message)
    if (moduleKey !== props.moduleKey || !session.isCurrent(token)) return
    if (result.receipt) upsertReceipt(result.receipt)
    kitNotice.value = '已撤回配套装备，原物资调配审批仍可查看'
    await reload()
  } catch (error) {
    if (moduleKey === props.moduleKey && session.isCurrent(token)) {
      errorMessage.value = error instanceof Error ? error.message : '撤回配套装备失败'
    }
  }
}

function upsertReceipt(receipt: ActionReceipt) {
  if (receipt.module !== props.moduleKey) return
  const others = receipts.value.filter((item) => item.receipt_id !== receipt.receipt_id)
  receipts.value = [receipt, ...others].slice(0, 20)
}

async function loadModuleReceipts() {
  const moduleKey = props.moduleKey
  try {
    const items = await loadReceipts(moduleKey, { limit: 20 })
    if (moduleKey === props.moduleKey) receipts.value = items
  } catch {
    /* 回执读取失败不影响列表 */
  }
}

async function reload() {
  const moduleKey = props.moduleKey
  rememberFilters()
  const token = session.begin()
  listToken = token
  errorMessage.value = ''
  try {
    const payload = await listEntries(moduleKey, filters.value, { session, token })
    // 列表刷新只回填发起它的页面，不覆盖另一页面的录入和操作结果。
    if (moduleKey !== props.moduleKey || !session.isCurrent(token) || listToken !== token) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (moduleKey === props.moduleKey && session.isCurrent(token)) {
      errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
    }
  }
}

async function initialise() {
  await loadModuleReceipts()
  const recovered = await recoverPendingActions(props.moduleKey)
  for (const receipt of recovered) upsertReceipt(receipt)
  await reload()
}

// 同一路由组件换模块时重置本模块会话和回执，不带上另一张页面的结果。
function resetForModule() {
  session = new WorkbenchSession(props.moduleKey)
  listToken = 0
  rows.value = []
  total.value = 0
  receipts.value = []
  filters.value = { ...(filterCache.get(props.moduleKey) ?? {}) }
  busyActions.value = new Set()
  kitForm.value = { entryId: '', allocId: '' }
  kitNotice.value = ''
  void initialise()
}

watch(
  () => props.moduleKey,
  (next, previous) => {
    if (next !== previous) resetForModule()
  },
)

onMounted(initialise)

onBeforeUnmount(() => {
  listToken = 0
})
</script>

<style scoped>
.receipt-panel {
  margin-top: 18px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
}
.receipt-panel h3 {
  margin: 0 0 4px;
  font-size: 15px;
}
.receipt-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.receipt-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  border-top: 1px dashed var(--border);
  padding-top: 8px;
  font-size: 13px;
}
.receipt-meta {
  color: var(--muted);
  font-size: 12px;
}
</style>
