'use strict';

// 凭证仅保存在当前页面内存；从地址栏移除密钥，不写入浏览器持久存储。
const entryUrl = new URL(window.location.href);
const access = {appId: entryUrl.searchParams.get('app_id') || '', apiKey: entryUrl.searchParams.get('api_key') || ''};
entryUrl.searchParams.delete('api_key');
window.history.replaceState(null, '', entryUrl.pathname + entryUrl.search + entryUrl.hash);

const $ = (id) => document.getElementById(id);
const names = {seller_sprite: '卖家精灵', keepa: 'Keepa', xiyou: '西柚'};
const tools = {seller_sprite_run: '常规查询', seller_sprite_listing_analysis_submit: 'Listing 分析', keepa_run: '数据查询', ext_xydc_openapi_call: '数据查询'};
const actionNames = {grant: '今日临时加额', refill: '补发今日基础额度', set_bonus: '设置长期日加额', set_base: '设置每日基础额度'};
const views = {
  quotas: ['用户额度明细', '基础额度 + 长期日加额 + 今日临时加额 = 今日上限。已用包含运行中预占次数，失败或缓存命中会退回。'],
  policies: ['每日基础规则', '基础规则调整影响所有普通用户。同一服务共享计数，各工具按自己的基础上限检查。关闭限额表示放行。'],
  actions: ['额度调整流水', '临时加额只在发放当天有效；补发基础额度同样作为当日临时加额记录。记录时间按北京时间展示。'],
};
let me, policies = [], view = 'quotas', offset = 0, total = 0, selected, pending = null, busy = false, loadVersion = 0;
const pageSize = 30;
const n = (value) => Number(value).toLocaleString('zh-CN');
const serviceName = (value) => names[value] || value;
const toolName = (value) => tools[value] || value;

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function api(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const headers = body ? {'Content-Type': 'application/json', 'X-Quota-Admin': '1'} : {};
    headers['X-Quota-App-Id'] = access.appId;
    headers['X-Quota-Api-Key'] = access.apiKey;
    const response = await fetch(`api/v1/${path}`, {method: body ? 'POST' : 'GET', headers, credentials: 'same-origin', body: body ? JSON.stringify(body) : undefined, signal: controller.signal});
    const data = await response.json();
    if (!response.ok) throw new ApiError(data.error?.message || '请求失败，请稍后重试', response.status);
    return data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError('连接中断或响应超时。写入结果可能已生效，请重试原操作确认。', 0);
  } finally { clearTimeout(timer); }
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function message(text, failure = false) {
  $('message').textContent = text;
  $('message').className = failure ? 'failure' : '';
  $('message').hidden = !text;
}

function connectionError(error) {
  me = null;
  $('role').textContent = error.status === 401 ? '未授权' : '未连接';
  message(error.message, true);
  $('table-wrap').replaceChildren(node('p', '连接失败，恢复后点击刷新数据重试。', 'empty'));
}

function pendingKey() { return `quota-admin-intent:${me.username}`; }
function savePending() {
  // 只保存调整意图，接入密钥保留在页面内存，不进入浏览器存储。
  try {
    if (pending) sessionStorage.setItem(pendingKey(), JSON.stringify({request: pending, selected}));
    else sessionStorage.removeItem(pendingKey());
  } catch (_) { /* 禁用浏览器存储时仍可在当前页面内重试。 */ }
  $('pending-banner').hidden = !pending;
}

async function enter() {
  const identity = await api('me');
  policies = (await api('policies')).items;
  me = identity;
  $('account').textContent = me.username;
  $('role').textContent = {viewer: '只读账号', operator: '运营账号', admin: '管理员'}[me.role];
  $('service').replaceChildren(new Option('全部服务', ''));
  [...new Set(policies.map((p) => p.service))].forEach((s) => $('service').add(new Option(serviceName(s), s)));
  $('feature-note').hidden = me.daily_grants_enabled;
  try {
    const saved = JSON.parse(sessionStorage.getItem(pendingKey()) || 'null');
    pending = saved?.request || null;
    selected = saved?.selected;
  } catch (_) { pending = null; }
  $('pending-banner').hidden = !pending;
  message('');
  await load();
}

document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => {
  view = button.dataset.view;
  offset = 0;
  document.querySelectorAll('[data-view]').forEach((item) => {
    item.setAttribute('aria-selected', String(item === button));
    item.tabIndex = item === button ? 0 : -1;
  });
  $('content').setAttribute('aria-labelledby', button.id);
  const [tableTitle, note] = views[view];
  $('table-title').textContent = tableTitle;
  $('scope-note').textContent = note;
  $('email').disabled = view === 'policies';
  $('extra-filter').hidden = view !== 'quotas';
  load();
}));
// Tab 采用手动激活：方向键移动焦点，Enter / Space 切换，避免导航时反复请求。
document.querySelector('.tabs').addEventListener('keydown', (event) => {
  const tabs = [...document.querySelectorAll('[data-view]')];
  const index = tabs.indexOf(document.activeElement);
  if (index < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  event.preventDefault();
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
    : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
  tabs.forEach((tab, i) => { tab.tabIndex = i === target ? 0 : -1; });
  tabs[target].focus();
});
$('filters').addEventListener('submit', (event) => { event.preventDefault(); offset = 0; load(); });
$('extra-only').addEventListener('change', () => { offset = 0; load(); });
$('clear').addEventListener('click', () => { $('filters').reset(); offset = 0; load(); });
$('refresh').addEventListener('click', () => enter().catch(connectionError));
$('previous').addEventListener('click', () => { offset = Math.max(0, offset - pageSize); load(); });
$('next').addEventListener('click', () => { offset += pageSize; load(); });

async function load() {
  if (!me) return enter().catch(connectionError);
  const version = ++loadVersion;
  $('table-wrap').setAttribute('aria-busy', 'true');
  $('table-wrap').replaceChildren(node('p', '正在读取最新额度…', 'empty'));
  $('previous').disabled = $('next').disabled = true;
  try {
    const filters = new URLSearchParams({email: $('email').value.trim().toLowerCase(), service: $('service').value, limit: pageSize, offset});
    if (view === 'quotas' && $('extra-only').value) filters.set('extra_only', 'true');
    let data;
    if (view === 'policies') {
      policies = (await api('policies')).items;
      const rows = policies.filter((p) => !$('service').value || p.service === $('service').value);
      data = {items: rows.slice(offset, offset + pageSize), total: rows.length};
    } else data = await api(`${view}?${filters}`);
    if (version !== loadVersion) return;
    total = data.total;
    if (offset >= total && offset > 0) { offset = Math.max(0, Math.ceil(total / pageSize) * pageSize - pageSize); return load(); }
    render(data.items);
    $('record-count').textContent = `共 ${n(total)} 条${data.quota_day ? ` · ${data.quota_day}` : ''}`;
    $('page-number').textContent = `${Math.floor(offset / pageSize) + 1} / ${Math.max(1, Math.ceil(total / pageSize))}`;
    $('previous').disabled = offset === 0;
    $('next').disabled = offset + pageSize >= total;
  } catch (error) {
    if (version !== loadVersion) return;
    $('table-wrap').replaceChildren(node('p', error.message, 'empty'));
    $('record-count').textContent = '读取失败，可点击刷新重试';
    if (error.status === 401) connectionError(error);
    else message(error.message, true);
  } finally { if (version === loadVersion) $('table-wrap').removeAttribute('aria-busy'); }
}

function render(rows) {
  if (!rows.length) {
    const empty = node('div', undefined, 'empty');
    const hint = view === 'quotas' && $('extra-only').value
      ? '没有符合条件的额外额度设置。仅显示长期日加额或今日临时加额大于 0 的记录；历史设置请查看调整记录。'
      : view === 'quotas' ? '输入完整用户邮箱，可以查看并配置尚未产生调用的用户。' : '尝试更换筛选条件。';
    empty.append(node('strong', view === 'actions' ? '还没有调整记录' : '暂无匹配数据'), node('p', hint));
    $('table-wrap').replaceChildren(empty); return;
  }
  const columns = view === 'quotas' ? ['用户 / 工具', '服务', '基础', '长期加额', '今日加额', '今日上限', '共享已用', '剩余', '操作']
    : view === 'policies' ? ['服务 / 工具', '每日基础额度', '限额状态', '计数范围', '操作']
    : ['时间 / 操作人', '用户 / 服务', '调整方式', '前值 → 后值', '调整原因'];
  const table = node('table'), head = node('thead'), tr = node('tr'), body = node('tbody');
  columns.forEach((label) => tr.append(node('th', label)));
  head.append(tr); table.append(head, body);
  rows.forEach((row) => {
    const line = node('tr');
    const cell = (text, cls) => { const c = node('td', text, cls); line.append(c); return c; };
    const detail = (primary, secondary) => { const c = cell(primary); c.append(node('small', secondary)); return c; };
    const edit = (label) => {
      const b = node('button', label, 'row-action');
      b.disabled = me.role === 'viewer' || !row.enabled || (view === 'policies' && me.role !== 'admin');
      b.addEventListener('click', () => openAdjust(row)); cell().append(b);
    };
    if (view === 'quotas') {
      detail(row.email, toolName(row.tool_name)); cell(serviceName(row.service));
      [row.daily_limit, row.bonus].forEach((v) => cell(n(v), 'number'));
      const temporary = cell(n(row.temporary), 'number');
      if (!me.daily_grants_enabled && row.temporary > 0) temporary.append(node('small', '尚未启用'));
      [row.total, row.used].forEach((v) => cell(n(v), 'number'));
      cell(row.enabled ? n(row.remaining) : '不限制', 'number remaining'); edit('调整额度');
    } else if (view === 'policies') {
      detail(serviceName(row.service), toolName(row.tool_name)); cell(`${n(row.daily_limit)} 次 / 天`, 'number');
      cell().append(node('span', row.enabled ? '限额已启用' : '限额已关闭', row.enabled ? 'badge' : 'badge warning'));
      cell('按用户 + 服务共享'); edit('调整基础规则');
    } else {
      detail(new Date(row.created_at).toLocaleString('zh-CN', {timeZone: 'Asia/Shanghai', hour12: false}), row.actor);
      detail(row.email || '全部普通用户', `${serviceName(row.service)} / ${toolName(row.tool_name)}`);
      detail(actionNames[row.action] || row.action, ['grant', 'refill'].includes(row.action) ? `仅 ${row.result.quota_day} 有效` : '长期每日生效');
      cell(`${n(row.result.before)} → ${n(row.result.after)}`, 'number');
      cell(row.reason, 'reason-cell');
    }
    body.append(line);
  });
  $('table-wrap').replaceChildren(table);
}

function lockForm(locked) {
  ['action', 'amount', 'reason'].forEach((id) => $(id).disabled = locked);
  $('submit-adjust').textContent = locked ? '重试同一操作' : '确认调整';
}

function openAdjust(row, resume = false) {
  if (pending && !resume) { message('请先处理结果未确认的操作，再发起新的调整。', true); return; }
  selected = row;
  $('dialog-title').textContent = row.email ? '调整用户额度' : '调整每日基础规则';
  $('target').textContent = `${row.email || '全部普通用户'} · ${serviceName(row.service)} · ${toolName(row.tool_name)}`;
  const options = row.email ? (me.daily_grants_enabled ? ['grant', 'refill', 'set_bonus'] : ['set_bonus']) : ['set_base'];
  if (resume && !options.includes(pending.action)) options.push(pending.action);
  $('action').replaceChildren(...options.map((a) => new Option(actionNames[a], a)));
  $('action').value = resume ? pending.action : options[0];
  $('reason').value = resume ? pending.reason : '';
  $('amount').value = resume ? (pending.amount ?? '') : $('action').value === 'set_base' ? row.daily_limit : $('action').value === 'set_bonus' ? row.bonus : '';
  $('adjust-error').textContent = '';
  lockForm(resume); preview();
  if (!$('adjust-dialog').open) $('adjust-dialog').showModal();
}

function preview() {
  if (!selected) return;
  const action = $('action').value, amount = Number($('amount').value || 0);
  $('amount-field').hidden = action === 'refill';
  $('amount').required = action !== 'refill';
  $('amount').min = action === 'set_bonus' ? '0' : '1';
  $('amount-label').textContent = action === 'set_bonus' ? '设置额外次数 / 天' : action === 'set_base' ? '设置基础次数 / 天' : '今日增加次数';
  let text;
  if (action === 'set_base') text = `所有普通用户：该工具每日基础额度从 ${n(selected.daily_limit)} 调整为 ${n(amount)} 次。今日已用记录保留，下一次调用按新规则检查。`;
  else if (action === 'set_bonus') text = `长期日加额从 ${n(selected.bonus)} 设置为 ${n(amount)} 次 / 天；同服务所有工具共享，每天持续生效。`;
  else {
    const grant = action === 'refill' ? Number(selected.daily_limit) : amount;
    text = `今日增加 ${n(grant)} 次；当前剩余 ${n(selected.remaining)} 次，预计变为 ${n(Math.max(0, Number(selected.total) + grant - Number(selected.used)))} 次。次日北京时间 00:00 失效，保留真实已用记录。同服务所有工具共享此次加额。${action === 'refill' ? '实际补发数量以提交时的基础规则为准。' : ''}`;
  }
  $('preview').textContent = text;
}
$('action').addEventListener('change', () => {
  const action = $('action').value;
  $('amount').value = action === 'set_bonus' ? selected.bonus : action === 'set_base' ? selected.daily_limit : '';
  preview();
});
$('amount').addEventListener('input', preview);
$('close-dialog').addEventListener('click', () => { if (!busy) $('adjust-dialog').close(); });
$('adjust-dialog').addEventListener('cancel', (event) => { if (busy) event.preventDefault(); });
$('resume').addEventListener('click', () => { if (pending && selected) openAdjust(selected, true); });

$('adjust-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy) return;
  if (!pending) {
    const action = $('action').value;
    pending = {request_id: crypto.randomUUID(), action, tool_name: selected.tool_name, email: selected.email || '', reason: $('reason').value.trim()};
    if (action !== 'refill') pending.amount = Number($('amount').value);
    if (action === 'set_base') pending.expected_amount = Number(selected.daily_limit);
    if (action === 'set_bonus') pending.expected_amount = Number(selected.bonus);
    savePending();
  }
  busy = true; lockForm(true); $('submit-adjust').disabled = true; $('close-dialog').disabled = true;
  $('adjust-error').textContent = '';
  try {
    const result = await api('adjustments', pending);
    pending = null; savePending(); $('adjust-dialog').close();
    message(`调整已生效：${actionNames[result.action]}，${n(result.before)} → ${n(result.after)} 次。`);
    await load();
  } catch (error) {
    $('adjust-error').textContent = error.message;
    if (error.status >= 400 && error.status < 500) {
      if (error.status !== 401) { pending = null; savePending(); lockForm(false); }
      if (error.status === 401) { $('adjust-dialog').close(); connectionError(error); }
    }
  } finally { busy = false; $('submit-adjust').disabled = false; $('close-dialog').disabled = false; }
});

enter().catch(connectionError);
