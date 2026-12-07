import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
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

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ── 出库交接：交接编号驱动的两侧办理，独立于原模块表单接口 ──

export type HandoverRow = {
  handover_no: string
  box_count: number
  status: string
  supply_module: string
  supply_id: number
  work_order_id: number | null
  decided_side: string | null
  operator_seat: string
  interrupted: boolean
  created_at: string
  updated_at: string
  events: { at: string; side: string; action: string; seat: string; note: string }[]
  replayed?: boolean
}

export type HandoverResult = {
  ok: boolean
  message: string
  item?: HandoverRow
  replayed?: boolean
  interrupted?: boolean
  committed?: boolean
  handover_no?: string
}

async function postHandover(path: string, body: Record<string, unknown>): Promise<HandoverResult> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return await response.json()
}

export async function listHandovers(): Promise<{ ok: boolean; items: HandoverRow[] }> {
  const response = await request('/api/handovers')
  if (!response.ok) throw new Error('交接台账读取失败')
  return await response.json()
}

export function openHandover(body: {
  handover_no: string
  box_count: number
  supply_id: number
  operator_seat?: string
  interrupt_reply?: boolean
}): Promise<HandoverResult> {
  return postHandover('/api/handovers/open', body)
}

export function attachWorkOrder(body: {
  handover_no: string
  work_order_id: number
}): Promise<HandoverResult> {
  return postHandover('/api/handovers/work-order', body)
}

export function decideHandover(body: {
  handover_no: string
  action: string
  side?: string
  operator_seat?: string
  work_order_id?: number | null
}): Promise<HandoverResult> {
  return postHandover('/api/handovers/decide', body)
}

export function resolveHandover(body: {
  handover_no: string
  box_count?: number | null
}): Promise<Record<string, unknown>> {
  return postHandover('/api/handovers/resolve', body)
}

export async function traceHandover(handoverNo: string): Promise<Record<string, unknown>> {
  const response = await request(`/api/handovers/trace/${encodeURIComponent(handoverNo)}`)
  return await response.json()
}
