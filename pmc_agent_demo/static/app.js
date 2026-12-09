/* 智联 PMC Pro · Ant Design Pro 风格前端逻辑（零 innerHTML，纯 DOM / SVG 安全构造） */

const state = {
  role: 'planner_assistant',
  inspection: null,
  approvals: [],
  health: null,
  excelRows: [],
  filter: 'ALL',
  feedTab: 'charts',
  rightTab: 'chat',
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  if (text !== null && text !== undefined) {
    node.textContent = String(text);
  }
  return node;
}

function getRole() {
  const sel = document.getElementById('role-select');
  return sel ? sel.value : state.role;
}

async function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('X-PMC-Role', getRole());
  if (!(options.body instanceof FormData) && options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const resp = await fetch(url, { ...options, headers });
  const contentType = resp.headers.get('content-type') || '';
  const data = contentType.includes('application/json') ? await resp.json() : await resp.text();
  if (!resp.ok) {
    const msg = typeof data === 'object' && data !== null && data.detail ? data.detail : `请求失败 (${resp.status})`;
    const err = new Error(msg);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

function anyModalOpen() {
  return Boolean(document.querySelector('dialog[open]'));
}

function appendFormattedText(parent, text) {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIndex = 0;
  const str = String(text || '');
  for (const match of str.matchAll(tokenRe)) {
    const idx = match.index ?? 0;
    if (idx > lastIndex) {
      parent.appendChild(document.createTextNode(str.slice(lastIndex, idx)));
    }
    const raw = match[0];
    if (raw.startsWith('**') && raw.endsWith('**')) {
      parent.appendChild(el('strong', null, raw.slice(2, -2)));
    } else if (raw.startsWith('`') && raw.endsWith('`')) {
      parent.appendChild(el('code', null, raw.slice(1, -1)));
    }
    lastIndex = idx + raw.length;
  }
  if (lastIndex < str.length) {
    parent.appendChild(document.createTextNode(str.slice(lastIndex)));
  }
}

function showToast(message, kind = 'info', actionsAvailable = false) {
  const live = document.getElementById('status-live');
  if (live) live.textContent = message;
  if (typeof document.ariaNotify === 'function') {
    try {
      document.ariaNotify(actionsAvailable ? `${message}。Actions available` : message);
    } catch (_) {
      /* 忽略旧宿主环境 */
    }
  }
  if (anyModalOpen()) return;

  const region = document.getElementById('toast-region');
  if (!region) return;
  const toast = el('div', `toast-item is-${kind}`);
  const textEl = el('span', 'toast-text', message);
  const closeBtn = el('button', 'antd-btn antd-btn-text antd-btn-sm', '关闭');
  closeBtn.type = 'button';

  const dismiss = () => {
    toast.remove();
    if (!region.children.length && typeof region.hidePopover === 'function') {
      try {
        if (region.matches(':popover-open')) region.hidePopover();
      } catch (_) {
        /* fallback */
      }
    }
  };
  closeBtn.addEventListener('click', dismiss);

  toast.append(textEl, closeBtn);
  region.appendChild(toast);
  if (typeof region.showPopover === 'function') {
    try {
      if (!region.matches(':popover-open')) region.showPopover();
    } catch (_) {
      /* fallback */
    }
  }

  let timer = setTimeout(() => {
    if (!toast.contains(document.activeElement)) dismiss();
  }, 5500);
  toast.addEventListener('focusout', () => {
    clearTimeout(timer);
    timer = setTimeout(dismiss, 2500);
  });
}

function renderHealth() {
  const h = state.health;
  if (!h) return;
  const bd = document.getElementById('base-date-label');
  if (bd) bd.textContent = h.base_date || '2026-12-07';

  const setProbe = (id, ok, title) => {
    const node = document.getElementById(id);
    if (!node) return;
    node.classList.toggle('is-down', !ok);
    if (title) node.title = title;
  };
  setProbe('probe-erp', h.silos?.erp_sqlite?.ok, `ERP 工单 ${h.silos?.erp_sqlite?.orders || 0} 批`);
  setProbe('probe-excel', h.silos?.warehouse_excel?.ok, `Excel 物料 ${h.silos?.warehouse_excel?.material_rows || 0} 行`);
  setProbe('probe-json', h.silos?.purchase_wechat_json?.ok, `在途采购 ${h.silos?.purchase_wechat_json?.purchase_orders || 0} 笔`);

  const llmPill = document.getElementById('probe-llm');
  const llmTxt = document.getElementById('probe-llm-text');
  if (llmPill && llmTxt && h.llm) {
    llmTxt.textContent = h.llm.provider === 'deterministic' ? '确定性引擎' : `${h.llm.provider}`;
    llmPill.classList.toggle('is-warn', !h.llm.reachable);
    llmPill.title = h.llm.detail || '';
  }
}

/* AntV 风格微缩图 + AntD 环形 Progress */
function renderKpis() {
  const ins = state.inspection;
  if (!ins) return;
  document.getElementById('kpi-total').textContent = String(ins.total_orders);
  document.getElementById('kpi-ready-sub').textContent = `齐套可排 ${ins.ready_count} 批 · 产线同步`;
  document.getElementById('kpi-blocked').textContent = String(ins.blocked_count);
  document.getElementById('kpi-at-risk').textContent = String(ins.at_risk_count);
  document.getElementById('kpi-rate').textContent = String(ins.overall_kitting_rate);

  const waitingCount = state.approvals.filter((c) => c.status === 'WAITING_APPROVAL').length;
  document.getElementById('kpi-pending-cards').textContent = `待主管审批 ${waitingCount} 张`;
  document.getElementById('approval-badge').textContent = String(waitingCount);
  const siderBadge = document.getElementById('sider-approval-badge');
  if (siderBadge) {
    siderBadge.textContent = String(waitingCount);
    siderBadge.hidden = waitingCount === 0;
  }

  // 1. 订单齐套率微缩柱状图 (#spark-orders)
  const sparkOrders = document.getElementById('spark-orders');
  if (sparkOrders) {
    sparkOrders.replaceChildren();
    const svg = svgEl('svg', { viewBox: '0 0 78 36', width: '78', height: '36' });
    const bars = (ins.orders || []).slice(0, 6);
    const barW = 9;
    const gap = 3;
    bars.forEach((o, i) => {
      const h = Math.max(5, Math.round((o.kitting_rate / 100) * 30));
      const color = o.risk_status === 'BLOCKED_SHORTAGE' ? '#ff4d4f' : o.risk_status === 'AT_RISK_DELAY' ? '#faad14' : '#1677ff';
      svg.appendChild(svgEl('rect', { x: i * (barW + gap) + 4, y: 34 - h, width: barW, height: h, rx: 2, fill: color, opacity: '0.88' }));
    });
    sparkOrders.appendChild(svg);
  }

  // 2. 缺口批次微缩面积图 (#spark-shortage)
  const sparkShort = document.getElementById('spark-shortage');
  if (sparkShort) {
    sparkShort.replaceChildren();
    const svg = svgEl('svg', { viewBox: '0 0 78 36', width: '78', height: '36' });
    const pts = (ins.orders || []).slice(0, 5).map((o, i) => {
      const x = 6 + i * 16;
      const y = Math.max(5, 32 - Math.min(24, o.shortage_count * 11));
      return `${x},${y}`;
    });
    if (pts.length >= 2) {
      const areaD = `M6,34 L${pts.join(' L')} L${6 + (pts.length - 1) * 16},34 Z`;
      const lineD = `M${pts.join(' L')}`;
      svg.appendChild(svgEl('path', { d: areaD, fill: '#ffccc7', opacity: '0.65' }));
      svg.appendChild(svgEl('path', { d: lineD, fill: 'none', stroke: '#ff4d4f', 'stroke-width': '2', 'stroke-linecap': 'round' }));
    }
    sparkShort.appendChild(svg);
  }

  // 3. 临期风险微缩柱 (#spark-line-bar)
  const sparkLine = document.getElementById('spark-line-bar');
  if (sparkLine) {
    sparkLine.replaceChildren();
    const svg = svgEl('svg', { viewBox: '0 0 78 36', width: '78', height: '36' });
    (ins.line_loads || []).slice(0, 2).forEach((l, i) => {
      const y = 7 + i * 15;
      svg.appendChild(svgEl('rect', { x: 2, y, width: 74, height: 8, rx: 4, fill: '#f0f0f0' }));
      const w = Math.max(4, Math.min(74, Math.round((l.utilization_pct / 100) * 74)));
      svg.appendChild(svgEl('rect', { x: 2, y, width: w, height: 8, rx: 4, fill: l.utilization_pct >= 80 ? '#faad14' : '#1677ff' }));
    });
    sparkLine.appendChild(svg);
  }

  // 4. AntD Progress 环形仪表盘 (#kpi-ring-svg)
  const ringHost = document.getElementById('kpi-ring-svg');
  if (ringHost) {
    ringHost.replaceChildren();
    const rate = Math.max(0, Math.min(100, Number(ins.overall_kitting_rate) || 0));
    const r = 19;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - rate / 100);
    const strokeColor = rate >= 95 ? '#52c41a' : rate >= 85 ? '#1677ff' : '#ff4d4f';

    const svg = svgEl('svg', { viewBox: '0 0 48 48', width: '48', height: '48' });
    svg.appendChild(svgEl('circle', { cx: 24, cy: 24, r, fill: 'none', stroke: '#f0f0f0', 'stroke-width': '5' }));
    svg.appendChild(
      svgEl('circle', {
        cx: 24,
        cy: 24,
        r,
        fill: 'none',
        stroke: strokeColor,
        'stroke-width': '5',
        'stroke-linecap': 'round',
        'stroke-dasharray': c.toFixed(2),
        'stroke-dashoffset': offset.toFixed(2),
        transform: 'rotate(-90 24 24)',
      }),
    );
    svg.appendChild(
      svgEl(
        'text',
        { x: 24, y: 27, 'text-anchor': 'middle', 'font-size': '10', 'font-weight': '700', fill: 'rgba(0,0,0,0.85)' },
        `${Math.round(rate)}%`,
      ),
    );
    ringHost.appendChild(svg);
  }
}

/* AntV G2 风格关键物料 ATP 供需横向条图 */
function renderAtpBarChart() {
  const host = document.getElementById('atp-chart-host');
  const ins = state.inspection;
  if (!host || !ins) return;
  host.replaceChildren();

  const matMap = new Map();
  for (const row of state.excelRows || []) {
    matMap.set(row.material_code, {
      code: row.material_code,
      name: row.material_name,
      unit: row.unit,
      onHand: row.on_hand_qty,
      required: 0,
      shortage: 0,
      poCov: 0,
    });
  }
  for (const order of ins.orders || []) {
    for (const b of order.bom_details || []) {
      const cur = matMap.get(b.material_code) || {
        code: b.material_code,
        name: b.material_name,
        unit: b.unit,
        onHand: b.excel_on_hand_total,
        required: 0,
        shortage: 0,
        poCov: 0,
      };
      cur.required += b.required_qty;
      cur.shortage += b.shortage_qty;
      cur.poCov += b.covered_on_time_po;
      matMap.set(b.material_code, cur);
    }
  }

  const items = Array.from(matMap.values())
    .filter((m) => m.required > 0)
    .sort((a, b) => b.shortage - a.shortage || b.required - a.required)
    .slice(0, 4);

  const svg = svgEl('svg', { viewBox: '0 0 420 92', width: '100%', height: '92', role: 'img', 'aria-label': '关键物料供需与缺口图' });
  items.forEach((m, idx) => {
    const y = 6 + idx * 22;
    const maxVal = Math.max(m.required, m.onHand + m.poCov, 1);
    const barMaxW = 190;
    const reqW = Math.max(6, Math.round((m.required / maxVal) * barMaxW));
    const handW = Math.min(barMaxW, Math.round((m.onHand / maxVal) * barMaxW));
    const shortW = m.shortage > 0 ? Math.max(6, Math.round((m.shortage / maxVal) * barMaxW)) : 0;

    const g = svgEl('g', { style: 'cursor:pointer' });
    g.addEventListener('click', openExcelDialog);
    g.appendChild(svgEl('text', { x: 0, y: y + 12, 'font-size': '11', 'font-weight': '600', fill: 'rgba(0,0,0,0.78)' }, m.code));
    g.appendChild(svgEl('rect', { x: 78, y: y + 3, width: reqW, height: 10, rx: 3, fill: '#f0f0f0' }));
    g.appendChild(svgEl('rect', { x: 78, y: y + 3, width: handW, height: 10, rx: 3, fill: m.shortage > 0 ? '#69b1ff' : '#1677ff' }));
    if (shortW > 0) {
      g.appendChild(svgEl('rect', { x: 78 + Math.max(0, reqW - shortW), y: y + 3, width: shortW, height: 10, rx: 3, fill: '#ff4d4f' }));
    }
    const labelTxt = m.shortage > 0 ? `需${m.required} / 缺${m.shortage}${m.unit}` : `需${m.required} / 存${m.onHand}${m.unit}`;
    g.appendChild(
      svgEl(
        'text',
        { x: 276, y: y + 12, 'font-size': '11', fill: m.shortage > 0 ? '#cf1322' : 'rgba(0,0,0,0.55)', 'font-weight': m.shortage > 0 ? '600' : '400' },
        labelTxt,
      ),
    );
    svg.appendChild(g);
  });
  host.appendChild(svg);
}

function renderLineLoads() {
  const strip = document.getElementById('line-load-strip');
  const ins = state.inspection;
  if (!strip || !ins) return;
  strip.replaceChildren();
  for (const line of ins.line_loads || []) {
    const chip = el('div', 'line-chip');
    const head = el('div', 'line-chip-head');
    head.append(
      el('span', null, `${line.line_name} (${line.line_id})`),
      el('span', 'tabular', `${line.scheduled_hours_3d}/${line.capacity_3d}h (${line.utilization_pct}%)`),
    );
    const bar = el('div', 'load-bar');
    const fill = el('div', `load-bar-fill${line.utilization_pct >= 80 ? ' is-high' : ''}`);
    fill.style.width = `${Math.min(100, line.utilization_pct)}%`;
    bar.appendChild(fill);
    chip.append(head, bar);
    strip.appendChild(chip);
  }
}

function riskBadge(status) {
  const wrap = el('span', 'antd-badge-status');
  const dotCls = status === 'READY' ? 'is-ok' : status === 'AT_RISK_DELAY' ? 'is-warn' : 'is-err';
  const label = status === 'READY' ? '齐套可排' : status === 'AT_RISK_DELAY' ? '临期风险' : '缺料阻断';
  wrap.append(el('span', `antd-badge-dot ${dotCls}`), el('span', null, label));
  return wrap;
}

function approvalStatusTag(status) {
  if (status === 'EXECUTED') return el('span', 'antd-tag antd-tag-green', '已批准执行');
  if (status === 'REJECTED') return el('span', 'antd-tag', '已驳回');
  if (status === 'APPROVED') return el('span', 'antd-tag antd-tag-blue', '已批准待复核');
  return el('span', 'antd-tag antd-tag-gold', '待主管审批');
}

function renderInspectionTable() {
  const tbody = document.getElementById('inspection-tbody');
  const ins = state.inspection;
  if (!tbody || !ins) return;
  tbody.replaceChildren();

  const orders = ins.orders.filter((o) => state.filter === 'ALL' || o.risk_status === state.filter);
  if (!orders.length) {
    const tr = el('tr');
    const td = el('td', null, '当前筛选条件下暂无工单批次。');
    td.colSpan = 6;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  for (const o of orders) {
    const tr = el('tr');

    const th = el('th');
    th.scope = 'row';
    th.append(el('span', 'tabular', o.order_id), el('span', 'cell-sub', o.customer_name));

    const tdProd = el('td');
    tdProd.append(
      el('span', null, `${o.product_name} × ${o.quantity}`),
      el('span', 'cell-sub tabular', `交期 ${o.due_date} · ${o.line_id} ${o.line_hours}h`),
    );

    const tdRate = el('td');
    const rateWrap = el('div', 'rate-cell-wrap');
    const prog = el('div', 'mini-progress');
    const fillCls = o.risk_status === 'READY' ? 'is-ok' : o.risk_status === 'AT_RISK_DELAY' ? 'is-warn' : 'is-err';
    const fill = el('div', `mini-progress-fill ${fillCls}`);
    fill.style.width = `${Math.min(100, o.kitting_rate)}%`;
    prog.appendChild(fill);
    rateWrap.append(prog, el('span', 'tabular', `${o.kitting_rate}%`));
    tdRate.appendChild(rateWrap);

    const tdRisk = el('td');
    tdRisk.appendChild(riskBadge(o.risk_status));

    const tdRoot = el('td', 'root-cause-cell');
    tdRoot.textContent = o.blocking_summary;

    const tdOps = el('td');
    const links = el('div', 'action-links');
    const detailBtn = el('button', 'antd-link-btn', '溯源');
    detailBtn.type = 'button';
    detailBtn.addEventListener('click', () => openOrderDialog(o));
    links.appendChild(detailBtn);

    if (o.risk_status !== 'READY') {
      links.appendChild(el('span', 'antd-link-sep', '|'));
      const urgeBtn = el('button', 'antd-link-btn', '催料');
      urgeBtn.type = 'button';
      urgeBtn.addEventListener('click', () => triggerCreateUrge(o.order_id));
      links.appendChild(urgeBtn);
    }
    tdOps.appendChild(links);

    tr.append(th, tdProd, tdRate, tdRisk, tdRoot, tdOps);
    tbody.appendChild(tr);
  }
}

function renderFeedPanel() {
  const ins = state.inspection;
  const chartsPane = document.getElementById('insight-charts-pane');
  const feedWrap = document.getElementById('feed-panel-wrap');
  const container = document.getElementById('feed-panel-body');
  const countBadge = document.getElementById('feed-wechat-count');
  if (!ins || !container) return;

  if (countBadge) {
    countBadge.textContent = String((ins.wechat_alerts || []).length);
  }

  const isCharts = state.feedTab === 'charts';
  if (chartsPane) chartsPane.hidden = !isCharts;
  if (feedWrap) feedWrap.hidden = isCharts;
  if (isCharts) return;

  container.replaceChildren();
  if (state.feedTab === 'wechat') {
    for (const a of ins.wechat_alerts || []) {
      const item = el('div', `timeline-item sev-${a.severity || 'info'}`);
      const meta = el('div', 'feed-meta');
      meta.append(
        el('strong', null, `${a.source_group} · ${a.sender}`),
        el('span', 'tabular', `${a.timestamp}${a.po_id ? ` | ${a.po_id}` : ''}`),
      );
      item.append(meta, el('div', 'feed-msg', a.message));
      container.appendChild(item);
    }
    return;
  }

  if (state.feedTab === 'po') {
    for (const po of ins.purchase_orders || []) {
      const isDelayed = po.delay_days > 0 || po.status === 'DELAYED';
      const item = el('div', `timeline-item ${isDelayed ? 'sev-critical' : ''}`);
      const meta = el('div', 'feed-meta');
      meta.append(
        el('strong', 'tabular', `${po.po_id} · ${po.supplier}`),
        el('span', 'tabular', isDelayed ? `延期 +${po.delay_days} 天 → 预计 ${po.effective_eta}` : `按期预计 ${po.effective_eta}`),
      );
      item.append(meta, el('div', 'feed-msg', `${po.material_name} (${po.material_code}) · 在途 ${po.qty}`));
      container.appendChild(item);
    }
    return;
  }

  const notices = ins.outbound_notices || [];
  if (!notices.length) {
    container.appendChild(el('div', 'feed-msg', '暂无已批准外发的正式催料指令（需 PMC 主管审批后才会落盘发送）。'));
    return;
  }
  for (const n of notices) {
    const item = el('div', 'timeline-item');
    const meta = el('div', 'feed-meta');
    meta.append(
      el('strong', 'tabular', `${n.urge_id} · 关联 ${n.order_id}`),
      el('span', 'tabular', `${n.created_at} · 批准人 ${n.created_by}`),
    );
    item.append(meta, el('div', 'feed-msg', `致 ${n.supplier} (${n.po_id})：${n.material_code || '物料'} 缺口 ${n.shortage_qty} — ${n.note}`));
    container.appendChild(item);
  }
}

function renderApprovals() {
  const list = document.getElementById('approvals-list');
  const roleAlert = document.getElementById('approvals-role-alert');
  const role = getRole();
  if (roleAlert) {
    roleAlert.className = `antd-alert ${role === 'pmc_manager' ? 'antd-alert-info' : 'antd-alert-warning'}`;
    roleAlert.textContent =
      role === 'pmc_manager'
        ? '当前为 PMC 主管视角：点击「批准并执行」将正式落盘并触发物理复核。'
        : `当前为 [${role}] 视角：受 RBAC 锁态保护，点击批准将触发 403 越权拦截；右上角切为「PMC 主管」即可审批执行。`;
  }
  if (!list) return;
  list.replaceChildren();

  if (!state.approvals.length) {
    list.appendChild(el('div', 'antd-alert antd-alert-info', '暂无待办审批卡片。可在智能体对话发起插单，或在左侧表格点击「催料」。'));
    return;
  }

  for (const card of state.approvals) {
    const cls =
      card.status === 'WAITING_APPROVAL'
        ? 'is-waiting'
        : card.status === 'EXECUTED'
          ? 'is-executed'
          : 'is-rejected';
    const box = el('article', `approval-card ${cls}`);
    box.id = `card-${card.card_id}`;

    const head = el('div', 'approval-head');
    head.append(el('div', 'approval-title', card.title), approvalStatusTag(card.status));

    const meta = el('div', 'cell-sub tabular', `卡号 ${card.card_id} · 发起人 ${card.requested_by} · ${card.created_at}`);
    const summary = el('p', null, card.summary);
    summary.style.margin = '5px 0';

    const ul = el('ul', 'approval-evidence');
    for (const ev of card.evidence || []) {
      ul.appendChild(el('li', null, ev));
    }

    const suggest = el('div', 'cell-sub', `建议执行：${card.suggested_action}`);
    box.append(head, meta, summary, ul, suggest);

    if (card.status === 'WAITING_APPROVAL') {
      const actions = el('div', 'approval-actions');
      const commentInput = el('input', 'approval-comment-input');
      commentInput.type = 'text';
      commentInput.placeholder = '审批意见（可选）';
      commentInput.setAttribute('aria-label', `${card.card_id} 审批意见`);

      const approveBtn = el('button', 'antd-btn antd-btn-primary antd-btn-sm', '批准并执行');
      approveBtn.type = 'button';
      approveBtn.addEventListener('click', () => handleDecision(card.card_id, 'approve', commentInput.value));

      const rejectBtn = el('button', 'antd-btn antd-btn-danger-outline antd-btn-sm', '驳回');
      rejectBtn.type = 'button';
      rejectBtn.addEventListener('click', () => handleDecision(card.card_id, 'reject', commentInput.value));

      actions.append(commentInput, approveBtn, rejectBtn);
      box.appendChild(actions);
    } else if (card.verification_summary) {
      box.appendChild(el('div', 'verify-box', `${card.verification_passed ? '✓ ' : ''}${card.verification_summary}（决策人：${card.decided_by || '-'}）`));
    } else if (card.decision_comment) {
      box.appendChild(el('div', 'cell-sub', `处理备注：${card.decision_comment}（决策人：${card.decided_by || '-'}）`));
    }

    list.appendChild(box);
  }
}

function switchRightTab(tabName) {
  state.rightTab = tabName;
  const chatBtn = document.getElementById('tab-chat-btn');
  const appBtn = document.getElementById('tab-approvals-btn');
  const chatPane = document.getElementById('pane-chat');
  const appPane = document.getElementById('pane-approvals');

  const isChat = tabName === 'chat';
  chatBtn.classList.toggle('active', isChat);
  appBtn.classList.toggle('active', !isChat);
  chatBtn.setAttribute('aria-selected', String(isChat));
  appBtn.setAttribute('aria-selected', String(!isChat));
  chatPane.hidden = !isChat;
  appPane.hidden = isChat;
}

function appendUserMessage(text) {
  const feed = document.getElementById('chat-messages');
  const bubble = el('div', 'msg-bubble msg-user');
  bubble.appendChild(el('div', 'msg-text', text));
  feed.appendChild(bubble);
  feed.scrollTop = feed.scrollHeight;
}

function appendAgentMessage(data) {
  const feed = document.getElementById('chat-messages');
  const bubble = el('div', 'msg-bubble msg-agent');

  const head = el('div', 'copilot-head');
  const nameBox = el('div', 'copilot-name');
  nameBox.append(el('span', 'copilot-avatar', 'AI'), el('span', null, 'PMC Copilot'));
  head.appendChild(nameBox);

  if (data.llm_meta) {
    const llmTxt = data.llm_meta.fallback_triggered
      ? `降级→${data.llm_meta.actual_provider}`
      : `引擎:${data.llm_meta.actual_provider}`;
    head.appendChild(el('span', 'antd-tag antd-tag-blue', llmTxt));
  }
  bubble.appendChild(head);

  if (data.tool_traces && data.tool_traces.length) {
    const tl = el('div', 'trace-timeline');
    const maxLat = Math.max(...data.tool_traces.map((t) => Number(t.latency_ms) || 0.1), 1);
    for (const t of data.tool_traces) {
      const row = el('div', 'trace-row-item');
      row.appendChild(el('span', null, `${t.step} (${t.hits}条 · ${t.latency_ms}ms)`));
      const bar = el('div', 'trace-bar');
      const fill = el('div', 'trace-bar-fill');
      fill.style.width = `${Math.max(14, Math.round(((Number(t.latency_ms) || 0.1) / maxLat) * 100))}%`;
      bar.appendChild(fill);
      row.appendChild(bar);
      tl.appendChild(row);
    }
    bubble.appendChild(tl);
  }

  const msgBody = el('div', 'msg-text');
  appendFormattedText(msgBody, data.reply);
  bubble.appendChild(msgBody);

  if (data.assessment) {
    const a = data.assessment;
    const card = el('div', 'rush-assess-card');
    card.appendChild(
      el(
        'div',
        'tabular',
        `${a.line_id} 产能对比：需 ${a.required_line_hours}h / 剩余 ${a.remaining_line_hours}h（超载 ${a.capacity_overload_hours}h） · 建议交期 ${a.suggested_due_date}`,
      ),
    );
    const ratio = a.remaining_line_hours > 0 ? Math.min(100, Math.round((a.remaining_line_hours / Math.max(a.required_line_hours, 1)) * 100)) : 0;
    const bar = el('div', 'rush-cap-bar');
    const fill = el('div', 'rush-cap-fill');
    fill.style.width = `${Math.max(15, 100 - ratio)}%`;
    bar.appendChild(fill);
    card.appendChild(bar);
    bubble.appendChild(card);
  }

  if (data.approval_card) {
    const linkBar = el('div', 'msg-card-link');
    linkBar.appendChild(el('span', null, `已生成待审批卡 ${data.approval_card.card_id}`));
    const goBtn = el('button', 'antd-btn antd-btn-primary antd-btn-sm', '去审批卡片');
    goBtn.type = 'button';
    goBtn.addEventListener('click', () => switchRightTab('approvals'));
    linkBar.appendChild(goBtn);
    bubble.appendChild(linkBar);
  }

  feed.appendChild(bubble);
  feed.scrollTop = feed.scrollHeight;
}

async function refreshAll() {
  const [health, inspection, approvalsResp, excelResp] = await Promise.all([
    apiFetch('/api/health'),
    apiFetch('/api/inspection'),
    apiFetch('/api/approvals'),
    apiFetch('/api/silos/excel'),
  ]);
  state.health = health;
  state.inspection = inspection;
  state.approvals = approvalsResp.cards || [];
  state.excelRows = excelResp.rows || [];
  renderHealth();
  renderKpis();
  renderAtpBarChart();
  renderLineLoads();
  renderInspectionTable();
  renderFeedPanel();
  renderApprovals();
}

async function sendChat(text) {
  const trimmed = (text || '').trim();
  if (!trimmed) return;
  switchRightTab('chat');
  appendUserMessage(trimmed);

  const btn = document.getElementById('chat-send-btn');
  btn.disabled = true;
  try {
    const res = await apiFetch('/api/agent/chat', {
      method: 'POST',
      body: JSON.stringify({ message: trimmed }),
    });
    appendAgentMessage(res);
    await refreshAll();
    return res;
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

async function triggerCreateUrge(orderId) {
  try {
    const res = await apiFetch(`/api/approvals/urge/${encodeURIComponent(orderId)}`, {
      method: 'POST',
    });
    await refreshAll();
    switchRightTab('approvals');
    showToast(`已为 ${orderId} 生成催料审批卡 ${res.card.card_id}，等待主管批准`, 'ok');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleDecision(cardId, decision, comment) {
  try {
    const key = `ui-${cardId}-${decision}-${Date.now()}`;
    const res = await apiFetch(`/api/approvals/${encodeURIComponent(cardId)}/decision`, {
      method: 'POST',
      body: JSON.stringify({ decision, comment: comment || '', idempotency_key: key }),
    });
    await refreshAll();
    const c = res.card;
    if (c.status === 'EXECUTED') {
      showToast(`审批通过并物理复核完成：${c.verification_summary}`, 'ok');
    } else {
      showToast(`已驳回审批卡 ${c.card_id}`, 'warn');
    }
  } catch (err) {
    showToast(err.message, err.status === 403 ? 'warn' : 'error');
  }
}

/* 原生 <dialog> 弹窗（遵循 Modern Web Guidance） */
function setupDialogs() {
  const supportsClosedBy = 'closedBy' in HTMLDialogElement.prototype;
  for (const dialog of document.querySelectorAll('dialog')) {
    dialog.addEventListener('close', () => {
      dialog.returnValue = '';
    });
    if (!supportsClosedBy && dialog.getAttribute('closedby') === 'any') {
      let pressedOutside = false;
      const isOutside = (e) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      dialog.addEventListener('pointerdown', (e) => {
        pressedOutside = isOutside(e);
      });
      dialog.addEventListener('pointerup', (e) => {
        if (pressedOutside && isOutside(e)) dialog.close();
      });
    }
  }

  for (const btn of document.querySelectorAll('[data-close-dialog]')) {
    btn.addEventListener('click', () => {
      const target = document.getElementById(btn.getAttribute('data-close-dialog'));
      if (target && target.open) target.close();
    });
  }
}

function openOrderDialog(order) {
  const dlg = document.getElementById('order-dialog');
  document.getElementById('order-dialog-sub').textContent =
    `${order.order_id} · ${order.customer_name} · ${order.product_name} × ${order.quantity}（交期 ${order.due_date}，齐套率 ${order.kitting_rate}%）`;

  const body = document.getElementById('order-dialog-body');
  body.replaceChildren();

  const wrap = el('div', 'table-wrapper table-wrapper-short');
  wrap.tabIndex = 0;
  wrap.setAttribute('role', 'region');
  wrap.setAttribute('aria-label', 'BOM 物料扣减与溯源明细');

  const table = el('table');
  const thead = el('thead');
  const headTr = el('tr');
  for (const h of ['物料编码', '名称', '需求量', 'Excel 行/现货分配', '按期 PO 分配', '缺口', '溯源与原因']) {
    const th = el('th', null, h);
    th.scope = 'col';
    headTr.appendChild(th);
  }
  thead.appendChild(headTr);

  const tbody = el('tbody');
  for (const b of order.bom_details || []) {
    const tr = el('tr');
    tr.append(
      el('th', 'tabular', b.material_code),
      el('td', null, b.material_name),
      el('td', 'tabular', `${b.required_qty}${b.unit}`),
      el('td', 'tabular', `第${b.excel_row || '?'}行 · 分得 ${b.covered_on_hand}`),
      el('td', 'tabular', `${b.covered_on_time_po}`),
      el('td', 'tabular', b.shortage_qty > 0 ? `缺 ${b.shortage_qty}${b.unit}` : '0'),
      el('td', null, b.reason),
    );
    tbody.appendChild(tr);
  }
  table.append(thead, tbody);
  wrap.appendChild(table);
  body.appendChild(wrap);

  if (order.risk_status !== 'READY') {
    const footer = el('div', 'ops-actions');
    const urgeBtn = el('button', 'antd-btn antd-btn-primary', '为此批次生成催料审批卡');
    urgeBtn.type = 'button';
    urgeBtn.addEventListener('click', async () => {
      dlg.close();
      await triggerCreateUrge(order.order_id);
    });
    footer.appendChild(urgeBtn);
    body.appendChild(footer);
  }

  dlg.showModal();
}

async function openExcelDialog() {
  const dlg = document.getElementById('excel-dialog');
  await loadExcelTable();
  dlg.showModal();
}

async function loadExcelTable() {
  const data = await apiFetch('/api/silos/excel');
  state.excelRows = data.rows || [];
  const tbody = document.getElementById('excel-tbody');
  tbody.replaceChildren();
  for (const row of state.excelRows) {
    const tr = el('tr');
    const input = el('input', 'qty-input');
    input.type = 'number';
    input.min = '0';
    input.step = '1';
    input.value = String(row.on_hand_qty);
    input.setAttribute('aria-label', `${row.material_code} 现有库存`);

    const saveBtn = el('button', 'antd-btn antd-btn-primary antd-btn-sm', '写回 .xlsx');
    saveBtn.type = 'button';
    saveBtn.addEventListener('click', async () => {
      try {
        saveBtn.disabled = true;
        await apiFetch(`/api/silos/excel/${encodeURIComponent(row.material_code)}`, {
          method: 'PUT',
          body: JSON.stringify({ on_hand_qty: Number(input.value) }),
        });
        await loadExcelTable();
        await refreshAll();
        const dlg = document.getElementById('excel-dialog');
        if (dlg && dlg.open) dlg.close();
        showToast(`已将 ${row.material_code} 库存写回真实 Excel（第 ${row.excel_row} 行），大盘与图表已重算`, 'ok');
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });

    const tdSafety = el('td');
    const ratio = row.safety_stock > 0 ? Math.min(100, Math.round((row.on_hand_qty / (row.safety_stock * 3)) * 100)) : 100;
    const bar = el('div', 'mini-progress');
    const fill = el('div', `mini-progress-fill ${row.on_hand_qty <= row.safety_stock ? 'is-err' : 'is-ok'}`);
    fill.style.width = `${Math.max(10, ratio)}%`;
    bar.appendChild(fill);
    tdSafety.append(el('span', 'tabular', `安全线 ${row.safety_stock}`), bar);

    const tdInput = el('td');
    tdInput.appendChild(input);
    const tdOp = el('td');
    tdOp.appendChild(saveBtn);

    tr.append(
      el('th', 'tabular', `第 ${row.excel_row} 行`),
      el('td', 'tabular', row.material_code),
      el('td', null, `${row.material_name}（${row.spec} / ${row.unit}）`),
      el('td', null, row.warehouse_zone),
      tdSafety,
      tdInput,
      tdOp,
    );
    tbody.appendChild(tr);
  }
}

async function openOpsDialog() {
  const dlg = document.getElementById('ops-dialog');
  const [llmCfg, audits] = await Promise.all([
    apiFetch('/api/ops/llm'),
    apiFetch('/api/audit-logs?limit=30'),
  ]);
  document.getElementById('ops-provider').value = llmCfg.llm_provider || 'deterministic';
  document.getElementById('ops-timeout').value = String(llmCfg.llm_timeout_sec || 6);
  document.getElementById('ops-ollama-url').value = llmCfg.ollama_url || '';
  document.getElementById('ops-ollama-model').value = llmCfg.ollama_model || '';
  document.getElementById('ops-openai-url').value = llmCfg.openai_base_url || '';
  document.getElementById('ops-openai-model').value = llmCfg.openai_model || '';
  document.getElementById('ops-health-msg').textContent = llmCfg.health?.detail || '';

  const siloDiv = document.getElementById('ops-silo-summary');
  siloDiv.replaceChildren();
  if (state.health?.silos) {
    const s = state.health.silos;
    siloDiv.append(
      el('div', null, `• ERP SQLite (${s.erp_sqlite.path}): ${s.erp_sqlite.orders} 工单 / ${s.erp_sqlite.approval_cards} 审批卡 / ${s.erp_sqlite.urge_orders} 催料单`),
      el('div', null, `• 仓库台账 (${s.warehouse_excel.path}): ${s.warehouse_excel.material_rows} 种物料`),
      el('div', null, `• 采购微信流 (${s.purchase_wechat_json.path}): ${s.purchase_wechat_json.purchase_orders} 采购单 / ${s.purchase_wechat_json.wechat_alerts} 条消息`),
    );
  }

  const auditBody = document.getElementById('audit-tbody');
  auditBody.replaceChildren();
  for (const log of audits.logs || []) {
    const tr = el('tr');
    tr.append(
      el('td', 'tabular', log.timestamp),
      el('td', null, log.actor_role),
      el('td', null, log.action),
      el('td', 'tabular', log.target_id),
      el('td', null, log.outcome),
      el('td', null, log.detail),
    );
    auditBody.appendChild(tr);
  }

  dlg.showModal();
}

function markStep(stepNo) {
  for (const btn of document.querySelectorAll('.step-btn')) {
    const n = Number(btn.getAttribute('data-step'));
    btn.classList.toggle('is-active', n === stepNo);
    btn.classList.toggle('is-done', n < stepNo);
  }
}

async function runDemoStep(stepNo) {
  const hint = document.getElementById('walkthrough-hint');
  markStep(stepNo);

  if (stepNo === 1) {
    try {
      const res = await apiFetch('/api/events/supplier-delay', {
        method: 'POST',
        body: JSON.stringify({
          po_id: 'PO-2026-882',
          extra_delay_days: 2,
          wechat_message: '广东丰林木业李厂长：华南主干道限行，PO-2026-882 的18mm多层板预计晚到2天（延至12-11）。',
          sender: '广东丰林木业·李厂长',
        }),
      });
      await refreshAll();
      hint.textContent = `步骤1完成：已注入 PO-2026-882 延期2天，受影响批次变化 ${res.changes.length} 项。`;
      showToast('已注入微信供应商延期事件，齐套大盘与供需图表已同步更新', 'warn');
    } catch (err) {
      showToast(err.message, 'error');
    }
    return;
  }

  if (stepNo === 2) {
    await sendChat('早班全厂巡检：哪些批次缺料，怎么处理？');
    hint.textContent = '步骤2完成：已聚合三源数据输出早班预警汇报，并生成首张催料审批单。';
    return;
  }

  if (stepNo === 3) {
    await sendChat('广州客户紧急插单30套衣柜，2026-12-09交货能不能排？');
    hint.textContent = '步骤3完成：已测算 30 套衣柜物料缺口与产线超载，并生成紧急插单待审批卡。';
    return;
  }

  if (stepNo === 4) {
    if (!state.approvals.some((c) => c.status === 'WAITING_APPROVAL')) {
      await triggerCreateUrge('B2026-1208');
    }
    switchRightTab('approvals');
    const role = getRole();
    hint.textContent =
      role === 'pmc_manager'
        ? '步骤4就绪：当前为 PMC 主管视角，点击「批准并执行」即可完成落盘与物理复核。'
        : '步骤4就绪：跟单员点批准可触发 403 RBAC 拦截；切右上角为「PMC 主管」即可批准。';
    showToast('已切换到 HITL 审批卡片', 'info');
  }
}

function setupSiderNav() {
  const sider = document.getElementById('pro-sider');
  document.getElementById('btn-collapse-sider').addEventListener('click', () => {
    sider.classList.toggle('is-collapsed');
  });

  const themeBtn = document.getElementById('btn-sider-theme');
  themeBtn.addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-sider-theme') || 'dark';
    const next = cur === 'light' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-sider-theme', next);
    themeBtn.textContent = next === 'dark' ? '亮白侧栏' : '深蓝侧栏';
    try {
      localStorage.setItem('pmc_antd_sider_theme', next);
    } catch (_) {
      /* ignore */
    }
  });
  try {
    const saved = localStorage.getItem('pmc_antd_sider_theme');
    if (saved === 'dark' || saved === 'light') {
      document.documentElement.setAttribute('data-sider-theme', saved);
      themeBtn.textContent = saved === 'dark' ? '亮白侧栏' : '深蓝侧栏';
    }
  } catch (_) {
    /* ignore */
  }

  for (const item of document.querySelectorAll('.sider-item')) {
    item.addEventListener('click', () => {
      const target = item.getAttribute('data-nav');
      if (target === 'excel') {
        openExcelDialog();
        return;
      }
      if (target === 'ops') {
        openOpsDialog();
        return;
      }
      for (const btn of document.querySelectorAll('.sider-item')) {
        btn.classList.toggle('is-active', btn === item);
      }
      if (target === 'protable') {
        document.getElementById('protable-card')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      } else if (target === 'copilot') {
        switchRightTab('chat');
        document.getElementById('chat-input')?.focus();
      } else if (target === 'approvals') {
        switchRightTab('approvals');
      } else if (target === 'overview') {
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    });
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  setupDialogs();
  setupSiderNav();

  document.getElementById('role-select').addEventListener('change', (e) => {
    state.role = e.target.value;
    renderApprovals();
    showToast(
      state.role === 'pmc_manager' ? '已切换为 PMC 主管（拥有审批执行与模型管理权限）' : `已切换角色为 ${state.role}`,
      'info',
    );
  });

  document.getElementById('btn-open-excel').addEventListener('click', openExcelDialog);
  document.getElementById('btn-open-ops').addEventListener('click', openOpsDialog);

  const copyBtn = document.getElementById('btn-copy-docker');
  if (copyBtn) {
    copyBtn.addEventListener('click', async () => {
      const cmd = document.getElementById('docker-cmd-text')?.textContent || '';
      try {
        await navigator.clipboard.writeText(cmd);
        copyBtn.textContent = '已复制 ✓';
        setTimeout(() => { copyBtn.textContent = '复制命令'; }, 1800);
      } catch (_) {
        copyBtn.textContent = '请手动框选';
      }
    });
  }

  document.getElementById('btn-reset-sandbox').addEventListener('click', async () => {
    try {
      await apiFetch('/api/sandbox/reset', { method: 'POST' });
      document.getElementById('chat-messages').replaceChildren();
      markStep(0);
      document.getElementById('walkthrough-hint').textContent = '演示沙箱已重置到初始状态，可按 1~4 步重新演练。';
      await refreshAll();
      appendAgentMessage({
        reply: '已完成三源沙箱重置（ERP 5 批工单、仓库 Excel 7 种物料、3 笔在途采购单）。请点击上方 1~4 步演练条或在下方提问。',
        tool_traces: [],
      });
      showToast('沙箱数据已一键重置', 'ok');
    } catch (err) {
      showToast(err.message, 'error');
    }
  });

  for (const btn of document.querySelectorAll('.filter-chip')) {
    btn.addEventListener('click', () => {
      state.filter = btn.getAttribute('data-filter') || 'ALL';
      for (const b of document.querySelectorAll('.filter-chip')) {
        b.classList.toggle('active', b === btn);
      }
      renderInspectionTable();
    });
  }

  for (const btn of document.querySelectorAll('.subtab-btn')) {
    btn.addEventListener('click', () => {
      state.feedTab = btn.getAttribute('data-feed-tab') || 'charts';
      for (const b of document.querySelectorAll('.subtab-btn')) {
        const active = b === btn;
        b.classList.toggle('active', active);
        b.setAttribute('aria-selected', String(active));
      }
      renderFeedPanel();
    });
  }

  document.getElementById('tab-chat-btn').addEventListener('click', () => switchRightTab('chat'));
  document.getElementById('tab-approvals-btn').addEventListener('click', () => switchRightTab('approvals'));

  for (const chip of document.querySelectorAll('.prompt-chip')) {
    chip.addEventListener('click', () => sendChat(chip.getAttribute('data-prompt')));
  }

  document.getElementById('chat-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const input = document.getElementById('chat-input');
    const txt = input.value;
    if (!txt.trim()) return;
    input.value = '';
    await sendChat(txt);
  });

  document.getElementById('step-1-btn').addEventListener('click', () => runDemoStep(1));
  document.getElementById('step-2-btn').addEventListener('click', () => runDemoStep(2));
  document.getElementById('step-3-btn').addEventListener('click', () => runDemoStep(3));
  document.getElementById('step-4-btn').addEventListener('click', () => runDemoStep(4));

  document.getElementById('excel-upload-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById('excel-file-input');
    if (!fileInput.files || !fileInput.files.length) {
      showToast('请先选择一个 .xlsx 文件', 'warn');
      return;
    }
    const fd = new FormData();
    fd.append('file', fileInput.files[0]);
    try {
      await apiFetch('/api/silos/excel/upload', { method: 'POST', body: fd });
      fileInput.value = '';
      await loadExcelTable();
      await refreshAll();
      const dlg = document.getElementById('excel-dialog');
      if (dlg && dlg.open) dlg.close();
      showToast('已解析并替换真实 Excel 台账，大盘与供需图表已重算', 'ok');
    } catch (err) {
      showToast(err.message, 'error');
    }
  });

  document.getElementById('llm-config-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      const payload = {
        llm_provider: document.getElementById('ops-provider').value,
        llm_timeout_sec: Number(document.getElementById('ops-timeout').value || 6),
        ollama_url: document.getElementById('ops-ollama-url').value,
        ollama_model: document.getElementById('ops-ollama-model').value,
        openai_base_url: document.getElementById('ops-openai-url').value,
        openai_model: document.getElementById('ops-openai-model').value,
      };
      const res = await apiFetch('/api/ops/llm', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      document.getElementById('ops-health-msg').textContent = res.health?.detail || '已保存';
      await refreshAll();
      const dlg = document.getElementById('ops-dialog');
      if (dlg && dlg.open) dlg.close();
      showToast(`模型接入已切换为 ${res.llm_provider}`, res.health?.reachable ? 'ok' : 'warn');
    } catch (err) {
      document.getElementById('ops-health-msg').textContent = err.message;
      showToast(err.message, err.status === 403 ? 'warn' : 'error');
    }
  });

  try {
    await refreshAll();
    appendAgentMessage({
      reply:
        'PMC 智能体已就绪（实时连通 ERP SQLite、仓库 Excel 台账与采购微信异常流）。\n' +
        '可按上方 1~4 步演练条串联展示，或直接输入急单/批次核查问题。',
      tool_traces: [],
    });
  } catch (err) {
    showToast(`初始化加载失败：${err.message}`, 'error');
  }
});
