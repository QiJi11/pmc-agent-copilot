import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Drawer,
  Layout,
  Menu,
  Popconfirm,
  Select,
  Space,
  Tag,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  AuditOutlined,
  DashboardOutlined,
  FileExcelOutlined,
  MenuOutlined,
  MessageOutlined,
  ReloadOutlined,
  RobotOutlined,
  TableOutlined,
} from '@ant-design/icons';
import { apiFetch } from './api.js';
import useViewportProfile from './hooks/useViewportProfile.js';
import { mapRole } from './utils/zhLabels.js';
import AgentWorkbenchPage from './pages/AgentWorkbenchPage.jsx';
import ApprovalsAuditPage from './pages/ApprovalsAuditPage.jsx';
import DashboardPage from './pages/DashboardPage.jsx';
import OrdersPage from './pages/OrdersPage.jsx';
import WarehouseExcelPage from './pages/WarehouseExcelPage.jsx';
import WechatParserPage from './pages/WechatParserPage.jsx';

const { Header, Sider, Content } = Layout;
const { Text } = Typography;

const INITIAL_CHAT_MESSAGES = [
  {
    id: 'welcome',
    role: 'assistant',
    text: '你好，我是车间计划助手。你可以直接问我今天订单的齐套情况、缺料批次、产线负荷或紧急插单评估。',
  },
];

export default function App() {
  const { isMobile } = useViewportProfile();
  const [activePage, setActivePage] = useState('dashboard');
  const [collapsed, setCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [role, setRole] = useState('planner_assistant');

  const [health, setHealth] = useState(null);
  const [inspection, setInspection] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const [excelRows, setExcelRows] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [llmConfig, setLlmConfig] = useState(null);
  const [quotaStatus, setQuotaStatus] = useState(null);
  const [pendingPrompt, setPendingPrompt] = useState('');
  const [navFocus, setNavFocus] = useState(null);
  const [chatMessages, setChatMessages] = useState(INITIAL_CHAT_MESSAGES);

  const handleClearChat = useCallback(() => {
    setChatMessages(INITIAL_CHAT_MESSAGES);
  }, []);

  const navigateTo = useCallback((page, focus = null) => {
    setActivePage(page);
    setNavFocus(focus ? { ...focus, tab: page, ts: Date.now() } : null);
  }, []);

  const refreshAll = useCallback(async (overrideRole) => {
    const r = overrideRole || role;
    const [h, ins, appResp, xlResp, logsResp, llm, qStat] = await Promise.all([
      apiFetch('/api/health', {}, r),
      apiFetch('/api/inspection', {}, r),
      apiFetch('/api/approvals', {}, r),
      apiFetch('/api/silos/excel', {}, r),
      apiFetch('/api/audit-logs?limit=40', {}, r),
      apiFetch('/api/ops/llm', {}, r),
      apiFetch('/api/quota/status', {}, r),
    ]);
    setHealth(h);
    setInspection(ins);
    setApprovals(appResp.cards || []);
    setExcelRows(xlResp.rows || []);
    setAuditLogs(logsResp.logs || []);
    setLlmConfig(llm);
    setQuotaStatus(qStat);
  }, [role]);

  useEffect(() => {
    refreshAll().catch((err) => {
      antdMessage.error(`初始化数据加载失败：${err.message}`);
    });
  }, []);

  const handleRoleChange = (nextRole) => {
    setRole(nextRole);
    antdMessage.info(
      nextRole === 'pmc_manager'
        ? '已切换为计划主管（可直接批准催料与插单）'
        : `已切换当前身份为：${mapRole(nextRole)}`,
    );
  };

  const handleReset = async () => {
    try {
      await apiFetch('/api/sandbox/reset', { method: 'POST' }, role);
      setChatMessages(INITIAL_CHAT_MESSAGES);
      await refreshAll();
      antdMessage.success('全部演示数据已恢复为初始状态');
    } catch (err) {
      antdMessage.error(err.message);
    }
  };

  const handleCreateUrge = async (orderId) => {
    try {
      const res = await apiFetch(`/api/approvals/urge/${encodeURIComponent(orderId)}`, { method: 'POST' }, role);
      await refreshAll();
      navigateTo('approvals', { type: 'card', value: res.card.card_id, label: `审批单 ${res.card.card_id}` });
      antdMessage.success(`已为 ${orderId} 生成催料审批单（${res.card.card_id}）`);
    } catch (err) {
      antdMessage.error(err.message);
    }
  };

  const handleLaunchAgentPrompt = (promptText) => {
    setPendingPrompt(promptText);
    navigateTo('agent');
  };

  const handleRunQuickDemoStep = async (stepIndex) => {
    if (stepIndex === 0) {
      const res = await apiFetch(
        '/api/events/supplier-delay',
        {
          method: 'POST',
          body: JSON.stringify({
            po_id: 'PO-2026-882',
            extra_delay_days: 2,
            wechat_message: '广东丰林木业李厂长：华南主干道限行，PO-2026-882 的18mm多层板预计晚到2天。',
            sender: '广东丰林木业·李厂长',
          }),
        },
        role,
      );
      await refreshAll();
      antdMessage.warning(`已完成第 1 步：录入采购单晚到 2 天，影响订单变化 ${res.changes.length} 项`);
    } else if (stepIndex === 1) {
      handleLaunchAgentPrompt('做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。');
    } else if (stepIndex === 2) {
      handleLaunchAgentPrompt('广州客户紧急插单30套衣柜，2026-12-09交货能不能排？请试算并提交审批。');
    } else if (stepIndex === 3) {
      if (!approvals.some((c) => c.status === 'WAITING_APPROVAL')) {
        await handleCreateUrge('B2026-1208');
      } else {
        setActivePage('approvals');
      }
    }
  };

  const waitingCount = approvals.filter((c) => c.status === 'WAITING_APPROVAL').length;

  const menuItems = [
    { key: 'dashboard', icon: <DashboardOutlined />, label: '指挥总览' },
    { key: 'agent', icon: <RobotOutlined />, label: '智能助手对话' },
    { key: 'orders', icon: <TableOutlined />, label: '订单排产与插单' },
    { key: 'excel', icon: <FileExcelOutlined />, label: '仓库库存台账' },
    { key: 'wechat', icon: <MessageOutlined />, label: '微信通知与采购' },
    {
      key: 'approvals',
      icon: <AuditOutlined />,
      label: (
        <Space size={6}>
          <span>主管审批与记录</span>
          {waitingCount > 0 && <Badge count={waitingCount} size="small" />}
        </Space>
      ),
    },
  ];

  const mobileNavItems = [
    { key: 'dashboard', icon: <DashboardOutlined />, label: '总览' },
    { key: 'agent', icon: <RobotOutlined />, label: '助手' },
    { key: 'orders', icon: <TableOutlined />, label: '工单' },
    { key: 'excel', icon: <FileExcelOutlined />, label: '台账' },
    { key: 'approvals', icon: <AuditOutlined />, label: '审批', badge: waitingCount },
  ];

  const renderSiderProbes = (light = false) => (
    <div className={`pmc-sider-probes ${light ? 'is-light' : ''}`}>
      <div style={{ fontWeight: 600, marginBottom: 6, fontSize: 11, opacity: 0.75 }}>
        数据接入状态
      </div>
      <Space direction="vertical" size={4} style={{ width: '100%' }}>
        <Badge status={health?.silos?.erp_sqlite?.ok ? 'success' : 'error'} text={<span style={{ color: 'inherit', fontSize: 12 }}>订单系统 ({health?.silos?.erp_sqlite?.orders || 0}批)</span>} />
        <Badge status={health?.silos?.warehouse_excel?.ok ? 'success' : 'error'} text={<span style={{ color: 'inherit', fontSize: 12 }}>仓库台账 ({health?.silos?.warehouse_excel?.material_rows || 0}料)</span>} />
        <Badge status={health?.silos?.purchase_wechat_json?.ok ? 'success' : 'error'} text={<span style={{ color: 'inherit', fontSize: 12 }}>在途采购 ({health?.silos?.purchase_wechat_json?.purchase_orders || 0}单)</span>} />
      </Space>
    </div>
  );

  return (
    <Layout className="pmc-root-layout">
      {!isMobile && (
        <Sider
          collapsible
          collapsed={collapsed}
          onCollapse={setCollapsed}
          breakpoint="lg"
          collapsedWidth={64}
          width={214}
          theme="dark"
        >
          <div className="pmc-logo-box">
            <div className="pmc-logo-badge">智</div>
            {!collapsed && (
              <div style={{ lineHeight: 1.25 }}>
                <div style={{ fontWeight: 700, fontSize: 14, color: '#fff' }}>
                  智联生产计划
                </div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,0.6)' }}>
                  工厂排产与齐套平台
                </div>
              </div>
            )}
          </div>

          <Menu
            theme="dark"
            mode="inline"
            selectedKeys={[activePage]}
            items={menuItems}
            onClick={({ key }) => navigateTo(key, null)}
            style={{ borderInlineEnd: 0, marginTop: 8 }}
          />

          {!collapsed && renderSiderProbes(false)}
        </Sider>
      )}

      <Layout>
        {isMobile ? (
          <Header
            style={{
              background: '#ffffff',
              padding: '6px 10px',
              height: 'auto',
              minHeight: 52,
              lineHeight: 'normal',
              borderBottom: '1px solid #f0f0f0',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              position: 'sticky',
              top: 0,
              zIndex: 900,
            }}
          >
            <Space size={4} style={{ minWidth: 0 }}>
              <Button
                type="text"
                aria-label="打开导航菜单"
                icon={<MenuOutlined />}
                style={{ width: 40, height: 40, flexShrink: 0 }}
                onClick={() => setMobileMenuOpen(true)}
              />
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                <div className="pmc-logo-badge" style={{ width: 26, height: 26, fontSize: 12 }}>智</div>
                <Text strong style={{ fontSize: 15, whiteSpace: 'nowrap' }}>智联生产计划</Text>
              </div>
            </Space>

            <Space size={6} style={{ flexShrink: 0 }}>
              {quotaStatus?.degraded_mode ? (
                <Tag color="orange" style={{ margin: 0, fontSize: 12 }}>基础模式</Tag>
              ) : (llmConfig?.llm_provider || 'deterministic') === 'deterministic' ? (
                <Tag color="blue" style={{ margin: 0, fontSize: 12 }}>演示</Tag>
              ) : (
                <Tag color="green" style={{ margin: 0, fontSize: 12 }}>
                  余{quotaStatus?.visitor_calls_remaining ?? '-'}/{quotaStatus?.visitor_calls_limit ?? '-'}
                </Tag>
              )}
              <Select
                size="small"
                className="pmc-mobile-role-select"
                value={role}
                onChange={handleRoleChange}
                style={{ width: 92 }}
                popupMatchSelectWidth={190}
                optionLabelProp="shortLabel"
                options={[
                  { value: 'planner_assistant', label: '角色：跟单员（仅提单）', shortLabel: '跟单员' },
                  { value: 'pmc_manager', label: '角色：计划主管（可审批）', shortLabel: '计划主管' },
                  { value: 'viewer', label: '角色：只读查看', shortLabel: '只读' },
                ]}
              />
            </Space>
          </Header>
        ) : (
          <Header
            style={{
              background: '#ffffff',
              padding: '8px 18px',
              height: 'auto',
              minHeight: 52,
              lineHeight: 'normal',
              borderBottom: '1px solid #f0f0f0',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: 10,
            }}
          >
            <Space size={8}>
              <Text strong style={{ fontSize: 15, whiteSpace: 'nowrap' }}>工厂生产计划与缺料预警平台</Text>
              <Tag color="blue" style={{ margin: 0 }}>基准日 {health?.base_date || '2026-12-07'}</Tag>
            </Space>

            <Space size={8} wrap>
              {quotaStatus?.degraded_mode ? (
                <Tag color="orange" style={{ margin: 0 }}>基础模式（今日智能次数已满）</Tag>
              ) : (llmConfig?.llm_provider || 'deterministic') === 'deterministic' ? (
                <Tag color="blue" style={{ margin: 0 }}>基础演示模式</Tag>
              ) : (
                <Tag color="green" style={{ margin: 0 }}>
                  智能对话 今日余 {quotaStatus?.visitor_calls_remaining ?? '-'}/{quotaStatus?.visitor_calls_limit ?? '-'} 次
                </Tag>
              )}
              <Select
                size="small"
                value={role}
                onChange={handleRoleChange}
                style={{ width: 176 }}
                options={[
                  { value: 'planner_assistant', label: '角色：跟单员（仅提单）' },
                  { value: 'pmc_manager', label: '角色：计划主管（可审批）' },
                  { value: 'viewer', label: '角色：只读查看' },
                ]}
              />
              <Popconfirm title="确认将订单、库存和审批数据恢复到初始演示状态？" onConfirm={handleReset}>
                <Button size="small" icon={<ReloadOutlined />}>恢复演示数据</Button>
              </Popconfirm>
            </Space>
          </Header>
        )}

        <Content
          style={{
            padding: isMobile ? '10px 10px calc(78px + env(safe-area-inset-bottom, 0px))' : 16,
            overflowY: 'auto',
          }}
        >
          {quotaStatus?.degraded_mode && (
            <Alert
              type="warning"
              showIcon
              banner
              style={{ marginBottom: 12, borderRadius: 8 }}
              message="今日智能对话次数已达上限，当前已自动切换为本地计算模式继续核查和演示。"
            />
          )}
          {activePage === 'dashboard' && (
            <DashboardPage
              isMobile={isMobile}
              role={role}
              inspection={inspection}
              excelRows={excelRows}
              approvals={approvals}
              llmConfig={llmConfig}
              quotaStatus={quotaStatus}
              chatMessages={chatMessages}
              setChatMessages={setChatMessages}
              onClearChat={handleClearChat}
              onNavigate={navigateTo}
              onRefreshAll={refreshAll}
              onRunQuickDemoStep={handleRunQuickDemoStep}
              onCreateUrge={handleCreateUrge}
              onLaunchAgentPrompt={handleLaunchAgentPrompt}
            />
          )}
          {activePage === 'agent' && (
            <AgentWorkbenchPage
              isMobile={isMobile}
              role={role}
              llmConfig={llmConfig}
              quotaStatus={quotaStatus}
              chatMessages={chatMessages}
              setChatMessages={setChatMessages}
              onClearChat={handleClearChat}
              pendingPrompt={pendingPrompt}
              onClearPendingPrompt={() => setPendingPrompt('')}
              onRefreshAll={refreshAll}
              onNavigate={navigateTo}
            />
          )}
          {activePage === 'orders' && (
            <OrdersPage
              role={role}
              inspection={inspection}
              navFocus={navFocus}
              onClearNavFocus={() => setNavFocus(null)}
              onRefreshAll={refreshAll}
              onNavigate={navigateTo}
            />
          )}
          {activePage === 'excel' && (
            <WarehouseExcelPage
              role={role}
              excelRows={excelRows}
              navFocus={navFocus}
              onClearNavFocus={() => setNavFocus(null)}
              onRefreshAll={refreshAll}
            />
          )}
          {activePage === 'wechat' && (
            <WechatParserPage
              role={role}
              inspection={inspection}
              navFocus={navFocus}
              onClearNavFocus={() => setNavFocus(null)}
              onRefreshAll={refreshAll}
            />
          )}
          {activePage === 'approvals' && (
            <ApprovalsAuditPage
              role={role}
              onChangeRole={handleRoleChange}
              approvals={approvals}
              auditLogs={auditLogs}
              navFocus={navFocus}
              onClearNavFocus={() => setNavFocus(null)}
              onRefreshAll={refreshAll}
              onNavigate={navigateTo}
            />
          )}
        </Content>
      </Layout>

      {isMobile && (
        <>
          <nav className="pmc-mobile-nav" aria-label="移动端主导航">
            {mobileNavItems.map((item) => {
              const active = activePage === item.key;
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`pmc-mobile-nav-item ${active ? 'pmc-mobile-nav-item-active' : ''}`}
                  onClick={() => navigateTo(item.key, null)}
                >
                  {item.badge ? (
                    <Badge count={item.badge} size="small" offset={[4, -2]}>
                      <span style={{ fontSize: 18, lineHeight: 1 }}>{item.icon}</span>
                    </Badge>
                  ) : (
                    <span style={{ fontSize: 18, lineHeight: 1 }}>{item.icon}</span>
                  )}
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>

          <Drawer
            title={
              <Space size={8}>
                <div className="pmc-logo-badge" style={{ width: 26, height: 26, fontSize: 12 }}>智</div>
                <span>智联生产计划</span>
              </Space>
            }
            placement="left"
            width={264}
            open={mobileMenuOpen}
            onClose={() => setMobileMenuOpen(false)}
          >
            <Space direction="vertical" size={12} style={{ width: '100%' }}>
              <Tag color="blue" style={{ margin: 0, alignSelf: 'flex-start' }}>
                基准日 {health?.base_date || '2026-12-07'}
              </Tag>
              <Menu
                mode="inline"
                selectedKeys={[activePage]}
                items={menuItems}
                onClick={({ key }) => {
                  setMobileMenuOpen(false);
                  navigateTo(key, null);
                }}
                style={{ borderInlineEnd: 0 }}
              />
              {renderSiderProbes(true)}
              <Popconfirm
                title="确认将订单、库存和审批数据恢复到初始演示状态？"
                onConfirm={() => {
                  setMobileMenuOpen(false);
                  handleReset();
                }}
              >
                <Button block icon={<ReloadOutlined />} style={{ minHeight: 44 }}>
                  恢复演示数据
                </Button>
              </Popconfirm>
            </Space>
          </Drawer>
        </>
      )}
    </Layout>
  );
}
