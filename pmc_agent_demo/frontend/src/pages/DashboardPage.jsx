import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Drawer,
  Progress,
  Row,
  Space,
  Statistic,
  Steps,
  Table,
  Tag,
  Typography,
} from 'antd';
import {
  AlertOutlined,
  CheckCircleOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  PlayCircleOutlined,
  RobotOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import EChartBox from '../components/EChartBox.jsx';
import QuickCopilotPanel from '../components/QuickCopilotPanel.jsx';
import { humanizeText, mapLine } from '../utils/zhLabels.js';

const { Text } = Typography;

export default function DashboardPage({
  isMobile = false,
  role,
  inspection,
  excelRows,
  approvals,
  llmConfig,
  quotaStatus,
  chatMessages,
  setChatMessages,
  onClearChat,
  onNavigate,
  onRefreshAll,
  onRunQuickDemoStep,
  onCreateUrge,
  onLaunchAgentPrompt,
}) {
  const [demoStep, setDemoStep] = useState(-1);
  const [stepLoading, setStepLoading] = useState(false);
  const [wideViewport, setWideViewport] = useState(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1280 : true,
  );
  const [panelExpanded, setPanelExpanded] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return undefined;
    const mq = window.matchMedia('(min-width: 1280px)');
    const sync = () => setWideViewport(mq.matches);
    sync();
    mq.addEventListener?.('change', sync);
    return () => mq.removeEventListener?.('change', sync);
  }, []);

  const showInlineCopilot = wideViewport && panelExpanded;

  const waitingCards = useMemo(
    () => (approvals || []).filter((c) => c.status === 'WAITING_APPROVAL').length,
    [approvals],
  );

  // 1. 物料供需缺口对比柱图
  const atpChartOption = useMemo(() => {
    const map = new Map();
    for (const r of excelRows || []) {
      map.set(r.material_code, {
        code: r.material_code,
        name: r.material_name,
        onHand: r.on_hand_qty,
        required: 0,
        shortage: 0,
      });
    }
    for (const o of inspection?.orders || []) {
      for (const b of o.bom_details || []) {
        const cur = map.get(b.material_code) || {
          code: b.material_code,
          name: b.material_name,
          onHand: b.excel_on_hand_total,
          required: 0,
          shortage: 0,
        };
        cur.required += b.required_qty;
        cur.shortage += b.shortage_qty;
        map.set(b.material_code, cur);
      }
    }
    const items = Array.from(map.values())
      .filter((x) => x.required > 0)
      .sort((a, b) => b.shortage - a.shortage || b.required - a.required)
      .slice(0, 6);

    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['需求总量', '仓库现货', '缺料缺口'], top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 10, right: 12, top: 32, bottom: 8, containLabel: true },
      xAxis: {
        type: 'category',
        data: items.map((i) => i.name.slice(0, 6)),
        axisLabel: { interval: 0, rotate: 18, fontSize: 11 },
      },
      yAxis: { type: 'value', splitLine: { lineStyle: { type: 'dashed', color: '#f0f0f0' } } },
      series: [
        { name: '需求总量', type: 'bar', barMaxWidth: 18, itemStyle: { color: '#d9d9d9', borderRadius: [4, 4, 0, 0] }, data: items.map((i) => i.required) },
        { name: '仓库现货', type: 'bar', barMaxWidth: 18, itemStyle: { color: '#1677ff', borderRadius: [4, 4, 0, 0] }, data: items.map((i) => i.onHand) },
        { name: '缺料缺口', type: 'bar', barMaxWidth: 18, itemStyle: { color: '#ff4d4f', borderRadius: [4, 4, 0, 0] }, data: items.map((i) => i.shortage) },
      ],
    };
  }, [inspection, excelRows]);

  // 2. 产线 3 日负荷柱图
  const lineOption = useMemo(() => {
    const lines = inspection?.line_loads || [];
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['已排(小时)', '总产能(小时)'], top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 10, right: 10, top: 34, bottom: 10, containLabel: true },
      xAxis: {
        type: 'category',
        data: lines.map((l) => `${mapLine(l.line_id)} (${l.utilization_pct}%)`),
        axisLabel: { interval: 0, fontSize: 11 },
      },
      yAxis: { type: 'value', splitLine: { lineStyle: { type: 'dashed', color: '#f0f0f0' } } },
      series: [
        {
          name: '已排(小时)',
          type: 'bar',
          barMaxWidth: 26,
          data: lines.map((l) => ({
            value: l.scheduled_hours_3d,
            itemStyle: { color: l.utilization_pct >= 80 ? '#ff4d4f' : '#1677ff', borderRadius: [4, 4, 0, 0] },
          })),
        },
        {
          name: '总产能(小时)',
          type: 'bar',
          barMaxWidth: 26,
          itemStyle: { color: '#bae0ff', borderRadius: [4, 4, 0, 0] },
          data: lines.map((l) => l.capacity_3d),
        },
      ],
    };
  }, [inspection]);

  // 3. 订单健康分布环图
  const riskPieOption = useMemo(() => {
    const ready = inspection?.ready_count || 0;
    const risk = inspection?.at_risk_count || 0;
    const blocked = inspection?.blocked_count || 0;
    return {
      tooltip: { trigger: 'item', formatter: '{b}: {c}批 ({d}%)' },
      legend: { bottom: 0, textStyle: { fontSize: 11 } },
      series: [
        {
          name: '订单状态',
          type: 'pie',
          radius: ['42%', '74%'],
          center: ['50%', '42%'],
          label: { show: true, position: 'inside', formatter: '{c}批', color: '#fff', fontWeight: 700, fontSize: 11 },
          data: [
            { value: ready, name: '齐套可排', itemStyle: { color: '#52c41a' } },
            { value: risk, name: '交期紧张', itemStyle: { color: '#faad14' } },
            { value: blocked, name: '缺料阻断', itemStyle: { color: '#ff4d4f' } },
          ],
        },
      ],
    };
  }, [inspection]);

  const handleStepRun = async (idx) => {
    setStepLoading(true);
    setDemoStep(idx);
    try {
      await onRunQuickDemoStep(idx);
    } finally {
      setStepLoading(false);
    }
  };

  const columns = [
    {
      title: '订单批号 / 客户',
      dataIndex: 'order_id',
      key: 'order_id',
      width: 150,
      render: (id, rec) => (
        <div>
          <Button
            type="link"
            size="small"
            className="tabular-num"
            style={{ padding: 0, height: 'auto', fontWeight: 700, whiteSpace: 'nowrap' }}
            onClick={() => onNavigate('orders', { type: 'order', value: id, label: `工单 ${id}` })}
          >
            {id}
          </Button>
          <div><Text type="secondary" style={{ fontSize: 12 }}>{rec.customer_name}</Text></div>
        </div>
      ),
    },
    {
      title: '产品与交期',
      key: 'product',
      width: 185,
      render: (_, rec) => (
        <div>
          <Text>{rec.product_name} × {rec.quantity}</Text>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              交期 {rec.due_date} · {mapLine(rec.line_id)} ({rec.line_hours}小时)
            </Text>
          </div>
        </div>
      ),
    },
    {
      title: '齐套率',
      dataIndex: 'kitting_rate',
      key: 'kitting_rate',
      width: 115,
      render: (rate, rec) => (
        <Progress
          percent={rate}
          size="small"
          status={rec.risk_status === 'BLOCKED_SHORTAGE' ? 'exception' : rec.risk_status === 'AT_RISK_DELAY' ? 'active' : 'success'}
        />
      ),
    },
    {
      title: '状态',
      dataIndex: 'risk_status',
      key: 'risk_status',
      width: 96,
      render: (st) => {
        if (st === 'READY') return <Badge status="success" text="齐套可排" />;
        if (st === 'AT_RISK_DELAY') return <Badge status="warning" text="交期紧张" />;
        return <Badge status="error" text="缺料阻断" />;
      },
    },
    {
      title: '缺料与延误原因',
      dataIndex: 'blocking_summary',
      key: 'blocking_summary',
      render: (txt) => humanizeText(txt),
    },
    {
      title: '操作',
      key: 'action',
      width: 165,
      render: (_, rec) => (
        <Space size={6}>
          <Button
            size="small"
            icon={<RobotOutlined />}
            onClick={() => onLaunchAgentPrompt(`请逐行查一下批次 ${rec.order_id} 缺什么料、对应库存表第几行，看看要不要先准备催料单。`)}
          >
            问助手
          </Button>
          {rec.risk_status !== 'READY' && (
            <Button size="small" type="primary" ghost onClick={() => onCreateUrge(rec.order_id)}>
              催料
            </Button>
          )}
        </Space>
      ),
    },
  ];

  const handleToggleCopilot = () => {
    if (wideViewport) {
      setPanelExpanded((v) => !v);
    } else {
      setDrawerOpen((v) => !v);
    }
  };

  return (
    <>
      <Row gutter={[14, 14]} align="top">
        <Col xs={24} xl={showInlineCopilot ? 16 : 24}>
          <Space direction="vertical" size={14} style={{ width: '100%' }}>
            <Card
              size="small"
              title={
                <Space>
                  <ThunderboltOutlined style={{ color: '#1677ff' }} />
                  <span>{isMobile ? '快速体验流程' : '快速体验流程（点击任意步骤即可一键联动）'}</span>
                </Space>
              }
              extra={
                <Space wrap>
                  <Button
                    size="small"
                    icon={showInlineCopilot ? <MenuFoldOutlined /> : <MenuUnfoldOutlined />}
                    onClick={handleToggleCopilot}
                  >
                    {showInlineCopilot ? '收起助手栏' : '展开助手栏'}
                  </Button>
                  <Button size="small" type="primary" icon={<RobotOutlined />} onClick={() => onNavigate('agent')}>
                    全屏对话
                  </Button>
                </Space>
              }
            >
              <Steps
                current={demoStep}
                size="small"
                items={[
                  {
                    title: '1. 模拟来料晚点',
                    description: (
                      <Button size="small" type="link" loading={stepLoading && demoStep === 0} icon={<PlayCircleOutlined />} style={{ padding: 0 }} onClick={() => handleStepRun(0)}>
                        丰林板材晚到2天
                      </Button>
                    ),
                  },
                  {
                    title: '2. 早班全厂巡检',
                    description: (
                      <Button size="small" type="link" style={{ padding: 0 }} onClick={() => handleStepRun(1)}>
                        汇总缺料与风险单
                      </Button>
                    ),
                  },
                  {
                    title: '3. 急单排产试算',
                    description: (
                      <Button size="small" type="link" style={{ padding: 0 }} onClick={() => handleStepRun(2)}>
                        30套衣柜急单评估
                      </Button>
                    ),
                  },
                  {
                    title: '4. 主管审批确认',
                    description: (
                      <Button size="small" type="link" style={{ padding: 0 }} onClick={() => handleStepRun(3)}>
                        去审批中心核准
                      </Button>
                    ),
                  },
                ]}
              />
            </Card>

            <Row gutter={[10, 10]}>
              <Col xs={12} sm={12} lg={6}>
                <Card hoverable onClick={() => onNavigate('orders')}>
                  <Statistic title="在制生产工单" value={inspection?.total_orders || 0} suffix="批" />
                  <Text type="secondary" style={{ fontSize: 12 }}>齐套可排 {inspection?.ready_count || 0} 批 · 点此管理订单</Text>
                </Card>
              </Col>
              <Col xs={12} sm={12} lg={6}>
                <Card hoverable onClick={() => onNavigate('orders', { type: 'status', value: 'BLOCKED_SHORTAGE', label: '缺料阻断工单' })}>
                  <Statistic
                    title="缺料阻断（红灯）"
                    value={inspection?.blocked_count || 0}
                    suffix="批"
                    valueStyle={{ color: '#cf1322' }}
                    prefix={<AlertOutlined />}
                  />
                  <Text type="secondary" style={{ fontSize: 12 }}>需优先发起催料或调产</Text>
                </Card>
              </Col>
              <Col xs={12} sm={12} lg={6}>
                <Card hoverable onClick={() => onNavigate('wechat')}>
                  <Statistic
                    title="交期紧张（黄灯）"
                    value={inspection?.at_risk_count || 0}
                    suffix="批"
                    valueStyle={{ color: '#d48806' }}
                  />
                  <Text type="secondary" style={{ fontSize: 12 }}>在途采购缓冲 ≤ 1 天</Text>
                </Card>
              </Col>
              <Col xs={12} sm={12} lg={6}>
                <Card hoverable onClick={() => onNavigate('approvals')}>
                  <Statistic
                    title="全厂物料齐套率"
                    value={inspection?.overall_kitting_rate || 0}
                    suffix="%"
                    valueStyle={{ color: '#1677ff' }}
                    prefix={<CheckCircleOutlined />}
                  />
                  <Tag color={waitingCards > 0 ? 'gold' : 'default'} style={{ marginTop: 4 }}>
                    待主管审批：{waitingCards} 单
                  </Tag>
                </Card>
              </Col>
            </Row>

            <Row gutter={[14, 14]}>
              <Col xs={24} lg={10}>
                <Card
                  title="物料供需缺口对比"
                  extra={<Button size="small" type="link" onClick={() => onNavigate('excel')}>查仓库库存</Button>}
                >
                  <EChartBox option={atpChartOption} height={isMobile ? 200 : 240} onChartClick={() => onNavigate('excel')} />
                </Card>
              </Col>
              <Col xs={24} md={12} lg={7}>
                <Card
                  title="产线 3 日负荷"
                  extra={<Button size="small" type="link" onClick={() => onNavigate('orders')}>急单试算</Button>}
                >
                  <EChartBox option={lineOption} height={isMobile ? 200 : 240} />
                </Card>
              </Col>
              <Col xs={24} md={12} lg={7}>
                <Card title="订单健康分布">
                  <EChartBox option={riskPieOption} height={isMobile ? 200 : 240} />
                </Card>
              </Col>
            </Row>

            <Card
              title="在制订单齐套预警明细"
              extra={
                <Space>
                  <Button size="small" onClick={() => onNavigate('orders')}>管理全部工单</Button>
                  <Button size="small" type="primary" icon={<RobotOutlined />} onClick={() => onLaunchAgentPrompt('做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。')}>
                    一键智能巡检
                  </Button>
                </Space>
              }
            >
              {(inspection?.blocked_count || 0) > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ marginBottom: 12 }}
                  message="审批原则：系统只做缺料预警与草稿拟定，所有正式发单催料和插单排产都须经计划主管批准。"
                />
              )}
              <Table
                rowKey="order_id"
                dataSource={inspection?.orders || []}
                columns={columns}
                pagination={false}
                size="middle"
                scroll={{ x: 820 }}
              />
            </Card>
          </Space>
        </Col>

        {showInlineCopilot && (
          <Col xs={24} xl={8} style={{ position: 'sticky', top: 14 }}>
            <QuickCopilotPanel
              role={role}
              approvals={approvals}
              llmConfig={llmConfig}
              quotaStatus={quotaStatus}
              chatMessages={chatMessages}
              setChatMessages={setChatMessages}
              onClearChat={onClearChat}
              onNavigate={onNavigate}
              onRefreshAll={onRefreshAll}
              onCollapse={() => setPanelExpanded(false)}
              compactHeight={350}
              autoCollapseIdle
            />
          </Col>
        )}
      </Row>

      <Drawer
        title="智能助手对话"
        placement="right"
        width={isMobile ? '100%' : 390}
        open={drawerOpen && !wideViewport}
        onClose={() => setDrawerOpen(false)}
      >
        <QuickCopilotPanel
          role={role}
          approvals={approvals}
          llmConfig={llmConfig}
          quotaStatus={quotaStatus}
          chatMessages={chatMessages}
          setChatMessages={setChatMessages}
          onClearChat={onClearChat}
          onNavigate={(page, focus) => {
            setDrawerOpen(false);
            onNavigate(page, focus);
          }}
          onRefreshAll={onRefreshAll}
          compactHeight={420}
        />
      </Drawer>
    </>
  );
}
