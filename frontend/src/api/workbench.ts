/**
 * 工作台统一请求层：列表、导出、登记、动作和办理回执都从这里出。
 *
 * 关键约束：
 * - 每个页面（模块）拥有自己的会话令牌，迟到的列表/动作回包只回填本模块；
 * - 办理动作按“模块 + 记录 + 动作”保存 request_id，重进原页可以找回回执；
 * - 待办请求只在本模块内复用，绝不把队伍调度同号单的 request_id 补提成物资审批；
 * - 导出使用提交那一刻的筛选快照，之后改筛选不影响已经发起的 CSV。
 */
import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, PageResult } from '@/data/types'

export { moduleMeta }

export interface ActionReceipt {
  receipt_id: number
  module: string
  entry_id: number | null
  action: string
  ok: boolean
  message: string
  entry?: EntryRow | null
  details?: Record<string, unknown>
  request_id?: string | null
  created_at: string
  replayed?: boolean
}

export interface ActionResultWithReceipt extends ActionResult {
  entry?: EntryRow | null
  receipt?: ActionReceipt | null
  recovered?: boolean
}

export interface ActionOptions {
  context?: Record<string, unknown>
  session?: WorkbenchSession
  requestId?: string
}

/** 页面会话：切换模块或重新刷新时换令牌，旧请求的回包不会覆盖新页面。 */
export class WorkbenchSession {
  private generation = 0

  constructor(readonly moduleKey: string) {}

  begin(): number {
    this.generation += 1
    return this.generation
  }

  isCurrent(token: number): boolean {
    return token === this.generation
  }
}

type PendingRequest = {
  module: string
  entryId: number
  action: string
  requestId: string
  createdAt: string
  filters: Record<string, string>
  context: Record<string, unknown>
}

const PENDING_STORAGE_KEY = 'workbench.pending-actions.v1'
const inflightActions = new Map<string, Promise<ActionResultWithReceipt>>()

function canUseStorage(): boolean {
  return typeof window !== 'undefined' && typeof window.sessionStorage !== 'undefined'
}

function readPendingTable(): Record<string, PendingRequest> {
  if (!canUseStorage()) return {}
  try {
    const raw = window.sessionStorage.getItem(PENDING_STORAGE_KEY)
    return raw ? (JSON.parse(raw) as Record<string, PendingRequest>) : {}
  } catch {
    return {}
  }
}

function writePendingTable(table: Record<string, PendingRequest>): void {
  if (!canUseStorage()) return
  try {
    window.sessionStorage.setItem(PENDING_STORAGE_KEY, JSON.stringify(table))
  } catch {
    /* 存储不可用时只影响恢复能力，不影响本次办理 */
  }
}

export function pendingActionKey(module: string, entryId: number, action: string): string {
  return `${module}::${entryId}::${action}`
}

function makeRequestId(module: string): string {
  const suffix =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`
  return `${module}-${suffix}`
}

export function listPendingActions(module?: string): PendingRequest[] {
  return Object.values(readPendingTable()).filter(
    (item) => item && (module === undefined || item.module === module),
  )
}

export function clearPendingAction(module: string, entryId: number, action: string): void {
  const table = readPendingTable()
  const key = pendingActionKey(module, entryId, action)
  if (key in table) {
    delete table[key]
    writePendingTable(table)
  }
}

function savePendingAction(item: PendingRequest): void {
  const table = readPendingTable()
  table[pendingActionKey(item.module, item.entryId, item.action)] = item
  writePendingTable(table)
}

/**
 * 拉取本模块列表。回包是否回填由调用方用会话令牌判断：
 * 迟到回包只回到发起它的页面，不能覆盖另一张页面已经录入或办理的结果。
 */
export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
  _options: { session?: WorkbenchSession; token?: number } = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return (await response.json()) as PageResult
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
  _options: { session?: WorkbenchSession; token?: number } = {},
): Promise<ActionResultWithReceipt> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return (await response.json()) as ActionResultWithReceipt
}

export async function loadReceipts(
  key: string,
  options: { entryId?: number; action?: string; limit?: number } = {},
): Promise<ActionReceipt[]> {
  const query = new URLSearchParams()
  if (options.entryId !== undefined) query.set('entry_id', String(options.entryId))
  if (options.action) query.set('action', options.action)
  query.set('limit', String(options.limit ?? 50))
  const response = await request(`/api/${key}/receipts?${query.toString()}`)
  if (!response.ok) throw new Error('办理回执读取失败')
  return (await response.json()) as ActionReceipt[]
}

function isSameReceiptWindow(receipt: ActionReceipt, pending: PendingRequest): boolean {
  if (receipt.module !== pending.module) return false
  if (receipt.action !== pending.action) return false
  if (receipt.entry_id !== pending.entryId) return false
  if (receipt.request_id) return receipt.request_id === pending.requestId
  // 旧回执没有请求编号时，只接受发起待办之后产生、且数值上重合的时间。
  const receiptTime = Date.parse(receipt.created_at)
  const pendingTime = Date.parse(pending.createdAt)
  if (Number.isNaN(receiptTime) || Number.isNaN(pendingTime)) return false
  return receiptTime >= pendingTime
}

async function findPendingReceipt(pending: PendingRequest): Promise<ActionReceipt | null> {
  try {
    const receipts = await loadReceipts(pending.module, {
      entryId: pending.entryId,
      action: pending.action,
      limit: 20,
    })
    return receipts.find((item) => isSameReceiptWindow(item, pending)) ?? null
  } catch {
    return null
  }
}

async function lookupApprovalEvidence(materialAllocId: number): Promise<Record<string, unknown>> {
  const response = await request(
    `/api/cross-module/material-approval?alloc_id=${encodeURIComponent(String(materialAllocId))}`,
  )
  if (!response.ok) return { 可用: false, 原因: '审批依据读取失败' }
  return (await response.json()) as Record<string, unknown>
}

export async function getMaterialApprovalEvidence(
  materialAllocId: number,
): Promise<Record<string, unknown>> {
  return lookupApprovalEvidence(materialAllocId)
}

export function runAction(
  key: string,
  id: number,
  action: string,
  options: ActionOptions = {},
): Promise<ActionResultWithReceipt> {
  const dedupeKey = pendingActionKey(key, id, action)
  const inflight = inflightActions.get(dedupeKey)
  if (inflight) return inflight

  const promise = performAction(key, id, action, options).finally(() => {
    inflightActions.delete(dedupeKey)
  })
  inflightActions.set(dedupeKey, promise)
  return promise
}

async function performAction(
  module: string,
  entryId: number,
  action: string,
  options: ActionOptions,
): Promise<ActionResultWithReceipt> {
  const key = pendingActionKey(module, entryId, action)
  const existing = readPendingTable()[key]

  // 上一次已经发出但回执没回来：先按本模块 + 本记录找已发出的办理结果，
  // 找到就直接恢复，不再重复提交（换页面回来也一样）。
  if (existing) {
    const recovered = await findPendingReceipt(existing)
    if (recovered) {
      clearPendingAction(module, entryId, action)
      return {
        ok: recovered.ok,
        message: recovered.message,
        entry: recovered.entry ?? null,
        receipt: { ...recovered, replayed: true },
        recovered: true,
      }
    }
  }

  const pending: PendingRequest = {
    module,
    entryId,
    action,
    requestId: existing?.requestId ?? options.requestId ?? makeRequestId(module),
    createdAt: existing?.createdAt ?? new Date().toISOString(),
    filters: existing?.filters ?? {},
    context: options.context ?? existing?.context ?? {},
  }
  savePendingAction(pending)

  try {
    const response = await request(`/api/${module}/${entryId}/actions`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        request_id: pending.requestId,
        context: pending.context,
      }),
    })
    if (!response.ok) {
      // 回包异常时无法确认后端是否已受理，保留待办，下次按回执对账。
      throw new Error(`办理请求返回 ${response.status}，结果待核对`)
    }
    const result = (await response.json()) as ActionResultWithReceipt
    // 后端已经受理并写了回执（无论业务成功与否），待办即可结束。
    clearPendingAction(module, entryId, action)
    return { ...result, recovered: false }
  } catch (error) {
    // 回执中断：保留待办，重新进入本页时可以按模块找回。
    throw error
  }
}

/**
 * 重新进入页面时恢复本模块已发出的办理动作；只查本模块回执，
 * 不会拿队伍调度的同号单去补提物资审批。
 */
export async function recoverPendingActions(module: string): Promise<ActionReceipt[]> {
  const recovered: ActionReceipt[] = []
  for (const pending of listPendingActions(module)) {
    const receipt = await findPendingReceipt(pending)
    if (receipt) {
      clearPendingAction(pending.module, pending.entryId, pending.action)
      recovered.push({ ...receipt, replayed: true })
    }
  }
  return recovered
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  // 导出按提交这一瞬间的筛选生成，调用后即使页面改条件也不影响这份 CSV。
  const snapshot = { ...filters }
  const query = new URLSearchParams(snapshot).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
