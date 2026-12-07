<template>
  <section class="page" data-module="handover">
    <header class="page-head">
      <div>
        <h2>出库交接台</h2>
        <p class="page-desc">
          交接编号是唯一继续凭据：仓库与消毒班组按同一编号继续办理，一张交接单只有一条办结路径；
          原物资、消毒表单与状态接口不变，本台只收拢共用事务生命周期。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="reload-handovers" type="button" @click="reload">刷新台账</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">交接单数</span>
        <strong class="stat-value">{{ rows.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待验入</span>
        <strong class="stat-value">{{ countOf('待验入') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已办结</span>
        <strong class="stat-value">{{ rows.length - countOf('待验入') }}</strong>
      </article>
    </div>

    <p v-if="message" class="page-foot" :class="messageOk ? '' : 'error-text'" data-testid="handover-message">
      {{ message }}
    </p>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th>交接编号</th>
          <th>箱数</th>
          <th>当前状态</th>
          <th>物资登记</th>
          <th>消毒工单</th>
          <th>办结方/席位</th>
          <th>回复中断</th>
          <th>办理历程</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.handover_no" :data-testid="`handover-${row.handover_no}`" :data-status="row.status">
          <td>{{ row.handover_no }}</td>
          <td>{{ row.box_count }}</td>
          <td>{{ row.status }}</td>
          <td>{{ row.supply_module }}#{{ row.supply_id }}</td>
          <td>{{ row.work_order_id ?? '—' }}</td>
          <td>{{ row.decided_side ?? '—' }}<template v-if="row.operator_seat"> / {{ row.operator_seat }}</template></td>
          <td>{{ row.interrupted ? '是（已提交）' : '否' }}</td>
          <td>
            <ol class="event-list">
              <li v-for="(event, index) in row.events" :key="index">
                {{ event.side }}·{{ event.action }}<template v-if="event.seat">（{{ event.seat }}）</template>
              </li>
            </ol>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="8" class="empty-state">暂无交接单，先在下方提交出库交接。</td>
        </tr>
      </tbody>
    </table></div>

    <div class="handover-grid">
      <!-- 仓库席位 -->
      <form class="modal handover-panel" data-testid="warehouse-panel" @submit.prevent="submitOpen">
        <h3>仓库席位 · 提交出库交接</h3>
        <p class="page-desc">先在应急物资表单登记（备注写明交接编号），再在此提交；可模拟提交成功后浏览器断开。</p>
        <label class="create-field"><span>交接编号（本次凭据）</span>
          <input v-model="openForm.handover_no" data-testid="open-no" required placeholder="例如 J1" />
        </label>
        <label class="create-field"><span>箱数</span>
          <input v-model.number="openForm.box_count" data-testid="open-boxes" type="number" min="0" required />
        </label>
        <label class="create-field"><span>物资登记 id（原表单）</span>
          <input v-model.number="openForm.supply_id" data-testid="open-supply-id" type="number" required />
        </label>
        <label class="create-field"><span>经办席位</span>
          <input v-model="openForm.operator_seat" data-testid="open-seat" placeholder="例如 仓库一号席" />
        </label>
        <label class="create-field checkbox">
          <input v-model="openForm.interrupt_reply" data-testid="open-interrupt" type="checkbox" />
          <span>写入成功后断开浏览器（回复中断、提交不撤销）</span>
        </label>
        <button class="btn primary" data-testid="submit-open" type="submit" :disabled="busy">提交出库交接</button>
      </form>

      <!-- 消毒班组席位 -->
      <form class="modal handover-panel" data-testid="workorder-panel" @submit.prevent="submitAttach">
        <h3>消毒班组席位 · 工单验入</h3>
        <p class="page-desc">领班打开消毒工单，按所获交接编号点验挂接，不改工单原表单与状态。</p>
        <label class="create-field"><span>交接编号</span>
          <input v-model="attachForm.handover_no" data-testid="attach-no" required placeholder="例如 J1" />
        </label>
        <label class="create-field"><span>消毒工单 id（原表单）</span>
          <input v-model.number="attachForm.work_order_id" data-testid="attach-work-id" type="number" required />
        </label>
        <button class="btn primary" data-testid="submit-attach" type="submit" :disabled="busy">打开工单验入</button>
      </form>

      <!-- 两侧继续办理 -->
      <form class="modal handover-panel" data-testid="decide-panel" @submit.prevent="submitDecide">
        <h3>按原交接号继续办理（唯一办结路径）</h3>
        <p class="page-desc">仓库可“收回换领”（验入前收箱重发）；班组可“领用确认”或“退回换领”，退回与领用不能都确认。</p>
        <label class="create-field"><span>交接编号</span>
          <input v-model="decideForm.handover_no" data-testid="decide-no" required placeholder="例如 J1" />
        </label>
        <label class="create-field"><span>办理方</span>
          <select v-model="decideForm.side" data-testid="decide-side">
            <option value="仓库">仓库</option>
            <option value="消毒班组">消毒班组</option>
          </select>
        </label>
        <label class="create-field"><span>动作</span>
          <select v-model="decideForm.action" data-testid="decide-action">
            <option value="领用确认">领用确认（班组）</option>
            <option value="退回换领">退回换领（班组）</option>
            <option value="收回换领">收回换领（仓库，验入前）</option>
          </select>
        </label>
        <label class="create-field"><span>经办席位</span>
          <input v-model="decideForm.operator_seat" data-testid="decide-seat" placeholder="例如 消毒领班席" />
        </label>
        <button class="btn primary" data-testid="submit-decide" type="submit" :disabled="busy">提交办理</button>
      </form>

      <!-- 凭据核验 / 查回 -->
      <form class="modal handover-panel" data-testid="trace-panel" @submit.prevent="submitTrace">
        <h3>凭据核验与查回</h3>
        <p class="page-desc">严格按交接编号匹配；同箱数的另一笔（如 J2）会被拒绝。回执丢失也能查回原件与席位。</p>
        <label class="create-field"><span>交接编号</span>
          <input v-model="traceForm.handover_no" data-testid="trace-no" required placeholder="例如 J1" />
        </label>
        <label class="create-field"><span>提交箱数（可选，核验用）</span>
          <input v-model.number="traceForm.box_count" data-testid="trace-boxes" type="number" min="0" />
        </label>
        <div class="row-actions">
          <button class="btn" data-testid="submit-resolve" type="submit" :disabled="busy">工单凭据核验</button>
          <button class="btn" data-testid="submit-trace" type="button" :disabled="busy" @click="submitTraceOnly">按编号查回原件</button>
        </div>
        <pre v-if="traceResult" class="trace-output" data-testid="trace-output">{{ traceResult }}</pre>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  attachWorkOrder,
  decideHandover,
  listHandovers,
  openHandover,
  resolveHandover,
  traceHandover,
  type HandoverRow,
} from '@/api/backend-service'

const rows = ref<HandoverRow[]>([])
const busy = ref(false)
const message = ref('')
const messageOk = ref(true)
const traceResult = ref('')

const openForm = ref({ handover_no: 'J1', box_count: 20, supply_id: 4, operator_seat: '仓库一号席', interrupt_reply: true })
const attachForm = ref({ handover_no: 'J1', work_order_id: 4 })
const decideForm = ref({ handover_no: 'J1', side: '消毒班组', action: '退回换领', operator_seat: '消毒领班席' })
const traceForm = ref({ handover_no: 'J1', box_count: 20 })

function notify(ok: boolean, text: string) {
  messageOk.value = ok
  message.value = text
}

async function reload() {
  try {
    const payload = await listHandovers()
    rows.value = payload.items
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '交接台账读取失败')
  }
}

async function submitOpen() {
  busy.value = true
  try {
    const result = await openHandover({ ...openForm.value })
    // 回复中断时 ok=false 但 committed=true：登记已生效，提示凭编号查回。
    notify(result.ok || Boolean(result.committed), result.message)
    await reload()
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '出库交接提交失败')
  } finally {
    busy.value = false
  }
}

async function submitAttach() {
  busy.value = true
  try {
    const result = await attachWorkOrder({ ...attachForm.value })
    notify(result.ok, result.message)
    await reload()
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '工单验入失败')
  } finally {
    busy.value = false
  }
}

async function submitDecide() {
  busy.value = true
  try {
    const result = await decideHandover({ ...decideForm.value })
    notify(result.ok, result.message)
    await reload()
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '继续办理失败')
  } finally {
    busy.value = false
  }
}

async function submitTrace() {
  busy.value = true
  try {
    const result = await resolveHandover({
      handover_no: traceForm.value.handover_no,
      box_count: traceForm.value.box_count || null,
    })
    traceResult.value = JSON.stringify(result, null, 2)
    notify(Boolean(result.ok), String(result.message ?? '凭据核验完成'))
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '凭据核验失败')
  } finally {
    busy.value = false
  }
}

async function submitTraceOnly() {
  busy.value = true
  try {
    const result = await traceHandover(traceForm.value.handover_no)
    traceResult.value = JSON.stringify(result, null, 2)
    notify(Boolean(result.ok), String(result.message ?? '查回完成'))
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '查回失败')
  } finally {
    busy.value = false
  }
}

function countOf(status: string): number {
  return rows.value.filter((row) => row.status === status).length
}

onMounted(reload)
</script>

<style scoped>
.handover-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 14px;
  margin-top: 18px;
}
.handover-panel {
  width: 100%;
  max-height: none;
  position: static;
  inset: auto;
  transform: none;
}
.handover-panel h3 {
  margin: 0 0 6px;
  font-size: 16px;
}
.create-field.checkbox {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 8px;
}
.create-field.checkbox input {
  width: auto;
}
.event-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--muted);
}
.trace-output {
  background: #10231c;
  color: #d7e7dc;
  border-radius: 8px;
  padding: 10px;
  font-size: 12px;
  max-height: 240px;
  overflow: auto;
}
</style>
