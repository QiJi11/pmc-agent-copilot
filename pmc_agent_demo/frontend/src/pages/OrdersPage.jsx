import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  CalculatorOutlined,
  DeleteOutlined,
  EditOutlined,
  EyeOutlined,
  PlusOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { apiFetch } from '../api.js';
import EChartBox from '../components/EChartBox.jsx';
import { humanizeText, mapLine } from '../utils/zhLabels.js';

const { Text } = Typography;

const PRODUCT_OPTIONS = [
  { value: '全屋极简衣柜套餐', label: '全屋极简衣柜套餐 (开料A线 · 0.6小时/套)' },
  { value: '门墙柜一体化护墙系统', label: '门墙柜一体化护墙系统 (开料A线 · 0.65小时/套)' },
  { value: '轻奢橱柜组合', label: '轻奢橱柜组合 (开料A线 · 0.65小时/套)' },
  { value: '高定开放式衣帽间', label: '高定开放式衣帽间 (组装B线 · 1.0小时/套)' },
  { value: '标准化玄关收纳柜', label: '标准化玄关收纳柜 (组装B线 · 0.35小时/套)' },
];

export default function OrdersPage({ role, inspection, navFocus, onClearNavFocus, onRefreshAll, onNavigate }) {
  const [activeTab, setActiveTab] = useState('crud');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [lineFilter, setLineFilter] = useState('ALL');
  const [searchText, setSearchText] = useState('');
  const [highlightedOrderId, setHighlightedOrderId] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [editingOrder, setEditingOrder] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [drawerOrder, setDrawerOrder] = useState(null);
  const handledFocusTsRef = useRef(0);

  const [rushResult, setRushResult] = useState(null);
  const [rushLoading, setRushLoading] = useState(false);

  const [orderForm] = Form.useForm();
  const [rushForm] = Form.useForm();

  useEffect(() => {
    if (!navFocus || navFocus.tab !== 'orders') return;
    if (handledFocusTsRef.current === navFocus.ts) return;

    setActiveTab('crud');
    if (navFocus.type === 'order') {
      const oid = String(navFocus.value || '').toUpperCase();
      setStatusFilter('ALL');
      setLineFilter('ALL');
      setSearchText('');
      setHighlightedOrderId(oid);
      const matched = (inspection?.orders || []).find((o) => o.order_id.toUpperCase() === oid);
      if (matched) {
        setDrawerOrder(matched);
      }
      if (inspection?.orders) {
        handledFocusTsRef.current = navFocus.ts;
      }
      requestAnimationFrame(() => {
        document.querySelector(`[data-row-key="${oid}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    } else if (navFocus.type === 'line') {
      setStatusFilter('ALL');
      setSearchText('');
      setHighlightedOrderId('');
      setDrawerOrder(null);
      setLineFilter(navFocus.value || 'ALL');
      handledFocusTsRef.current = navFocus.ts;
    } else if (navFocus.type === 'status') {
      setLineFilter('ALL');
      setSearchText('');
      setHighlightedOrderId('');
      setDrawerOrder(null);
      setStatusFilter(navFocus.value || 'ALL');
      handledFocusTsRef.current = navFocus.ts;
    }
  }, [navFocus, inspection]);

  const clearLocationFocus = () => {
    setHighlightedOrderId('');
    setLineFilter('ALL');
    setStatusFilter('ALL');
    setSearchText('');
    onClearNavFocus?.();
  };

  const filteredOrders = useMemo(() => {
    const kw = searchText.trim().toLowerCase();
    return (inspection?.orders || []).filter((o) => {
      if (statusFilter !== 'ALL' && o.risk_status !== statusFilter) return false;
      if (lineFilter !== 'ALL' && o.line_id !== lineFilter) return false;
      if (!kw) return true;
      return (
        o.order_id.toLowerCase().includes(kw) ||
        o.customer_name.toLowerCase().includes(kw) ||
        o.product_name.toLowerCase().includes(kw)
      );
    });
  }, [inspection, statusFilter, lineFilter, searchText]);

  const openCreateModal = () => {
    setEditingOrder(null);
    orderForm.setFieldsValue({
      order_id: '',
      customer_name: '佛山定制展厅新客户',
      product_name: '全屋极简衣柜套餐',
      quantity: 15,
      due_date: '2026-12-13',
      priority: 2,
      line_id: 'LINE-A',
    });
    setModalOpen(true);
  };

  const openEditModal = (rec) => {
    setEditingOrder(rec);
    orderForm.setFieldsValue({
      customer_name: rec.customer_name,
      product_name: rec.product_name,
      quantity: rec.quantity,
      due_date: rec.due_date,
      priority: rec.priority,
      line_id: rec.line_id,
      line_hours: rec.line_hours,
    });
    setModalOpen(true);
  };

  const handleSaveOrder = async (values) => {
    setSubmitting(true);
    try {
      if (editingOrder) {
        await apiFetch(
          `/api/erp/orders/${encodeURIComponent(editingOrder.order_id)}`,
          { method: 'PUT', body: JSON.stringify(values) },
          role,
        );
        antdMessage.success(`已更新工单 ${editingOrder.order_id}，全厂齐套已同步重算`);
      } else {
        const res = await apiFetch(
          '/api/erp/orders',
          { method: 'POST', body: JSON.stringify(values) },
          role,
        );
        antdMessage.success(`已新建工单 ${res.order.order_id}，用料清单已展开并重算齐套`);
      }
      setModalOpen(false);
      await onRefreshAll();
    } catch (err) {
      antdMessage.error(err.message);
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteOrder = async (orderId) => {
    try {
      await apiFetch(`/api/erp/orders/${encodeURIComponent(orderId)}`, { method: 'DELETE' }, role);
      antdMessage.success(`已删除工单 ${orderId}，并同步重算剩余齐套库存`);
      await onRefreshAll();
    } catch (err) {
      antdMessage.error(err.message);
    }
  };

  const handleSimulateRush = async (values, createCard = false) => {
    setRushLoading(true);
    try {
      const res = await apiFetch(
        '/api/rush-order/simulate',
        {
          method: 'POST',
          body: JSON.stringify({
            customer_name: values.customer_name,
            product_name: values.product_name,
            quantity: values.quantity,
            due_date: values.due_date,
            create_approval_card: createCard,
          }),
        },
        role,
      );
      setRushResult(res);
      if (createCard && res.approval_card) {
        await onRefreshAll();
        antdMessage.success(`已提交紧急插单审批单（${res.approval_card.card_id}），请计划主管确认`);
      }
    } catch (err) {
      antdMessage.error(err.message);
    } finally {
      setRushLoading(false);
    }
  };

  const rushCapOption = useMemo(() => {
    const a = rushResult?.assessment;
    if (!a) return null;
    return {
      tooltip: { trigger: 'axis' },
      grid: { left: 20, right: 20, top: 20, bottom: 26, containLabel: true },
      xAxis: { type: 'category', data: [`${mapLine(a.line_id)} 剩余工时`, '本次插单需求', '超载缺口'] },
      yAxis: { type: 'value', name: '小时' },
      series: [
        {
          type: 'bar',
          barMaxWidth: 42,
          data: [
            { value: a.remaining_line_hours, itemStyle: { color: '#52c41a', borderRadius: [4, 4, 0, 0] } },
            { value: a.required_line_hours, itemStyle: { color: '#1677ff', borderRadius: [4, 4, 0, 0] } },
            { value: a.capacity_overload_hours, itemStyle: { color: '#ff4d4f', borderRadius: [4, 4, 0, 0] } },
          ],
        },
      ],
    };
  }, [rushResult]);

  const columns = [
    {
      title: '工单号 / 客户',
      dataIndex: 'order_id',
      width: 145,
      render: (id, rec) => (
        <div>
          <Text strong className="tabular-num" style={{ whiteSpace: 'nowrap' }}>{id}</Text>
          <div><Text type="secondary" style={{ fontSize: 12 }}>{rec.customer_name}</Text></div>
        </div>
      ),
    },
    {
      title: '产品与数量',
      width: 155,
      render: (_, rec) => `${rec.product_name} × ${rec.quantity}`,
    },
    {
      title: '交期与产线',
      width: 180,
      render: (_, rec) => (
        <span className="tabular-num">{rec.due_date} · {mapLine(rec.line_id)} ({rec.line_hours}小时) · {rec.priority}级</span>
      ),
    },
    {
      title: '齐套率',
      dataIndex: 'kitting_rate',
      width: 105,
      render: (rate, rec) => (
        <Progress
          percent={rate}
          size="small"
          status={rec.risk_status === 'BLOCKED_SHORTAGE' ? 'exception' : rec.risk_status === 'AT_RISK_DELAY' ? 'active' : 'success'}
        />
      ),
    },
    {
      title: '订单状态',
      dataIndex: 'risk_status',
      width: 96,
      render: (st) =>
        st === 'READY' ? <Badge status="success" text="齐套可排" /> : st === 'AT_RISK_DELAY' ? <Badge status="warning" text="交期紧张" /> : <Badge status="error" text="缺料阻断" />,
    },
    {
      title: '缺料与延误原因',
      dataIndex: 'blocking_summary',
      render: (txt) => humanizeText(txt),
    },
    {
      title: '操作',
      width: 168,
      render: (_, rec) => (
        <Space size={4}>
          <Button size="small" icon={<EyeOutlined />} onClick={() => setDrawerOrder(rec)}>明细</Button>
          <Button size="small" icon={<EditOutlined />} onClick={() => openEditModal(rec)}>修改</Button>
          <Popconfirm title={`确认删除工单 ${rec.order_id}？`} onConfirm={() => handleDeleteOrder(rec.order_id)}>
            <Button size="small" danger icon={<DeleteOutlined />} />
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <Card>
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'crud',
            label: '生产工单管理',
            children: (
              <>
                {(highlightedOrderId || lineFilter !== 'ALL' || navFocus?.tab === 'orders') && (
                  <Alert
                    type="info"
                    showIcon
                    style={{ marginBottom: 12 }}
                    message={
                      highlightedOrderId
                        ? `已从对话定位到工单：${highlightedOrderId}`
                        : lineFilter !== 'ALL'
                          ? `已自动筛选产线：${mapLine(lineFilter)}（共 ${filteredOrders.length} 批在制工单）`
                          : `已定位到：${navFocus?.label || '订单管理'}`
                    }
                    action={
                      <Button size="small" onClick={clearLocationFocus}>
                        清除定位/显示全部
                      </Button>
                    }
                  />
                )}
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: 10, marginBottom: 14 }}>
                  <Space wrap>
                    <Input
                      prefix={<SearchOutlined />}
                      placeholder="搜工单号 / 客户 / 产品"
                      value={searchText}
                      onChange={(e) => setSearchText(e.target.value)}
                      style={{ width: 200 }}
                      allowClear
                    />
                    <Segmented
                      value={statusFilter}
                      onChange={setStatusFilter}
                      options={[
                        { label: '全部状态', value: 'ALL' },
                        { label: '缺料阻断', value: 'BLOCKED_SHORTAGE' },
                        { label: '交期紧张', value: 'AT_RISK_DELAY' },
                        { label: '齐套可排', value: 'READY' },
                      ]}
                    />
                    <Segmented
                      value={lineFilter}
                      onChange={setLineFilter}
                      options={[
                        { label: '全部产线', value: 'ALL' },
                        { label: '开料A线', value: 'LINE-A' },
                        { label: '组装B线', value: 'LINE-B' },
                      ]}
                    />
                  </Space>
                  <Button type="primary" icon={<PlusOutlined />} onClick={openCreateModal}>
                    新建生产工单
                  </Button>
                </div>

                <Table
                  rowKey="order_id"
                  dataSource={filteredOrders}
                  columns={columns}
                  rowClassName={(rec) => (rec.order_id === highlightedOrderId ? 'pmc-row-highlight' : '')}
                  pagination={{ pageSize: 8 }}
                  scroll={{ x: 920 }}
                />
              </>
            ),
          },
          {
            key: 'rush',
            label: '紧急插单试算',
            children: (
              <Row gutter={[16, 16]}>
                <Col xs={24} lg={9}>
                  <Card size="small" title="填写急单参数（实时核查库存与产能）">
                    <Form
                      form={rushForm}
                      layout="vertical"
                      initialValues={{
                        customer_name: '广州急单客户',
                        product_name: '全屋极简衣柜套餐',
                        quantity: 30,
                        due_date: '2026-12-09',
                      }}
                      onFinish={(vals) => handleSimulateRush(vals, false)}
                    >
                      <Form.Item name="customer_name" label="客户名称" rules={[{ required: true }]}>
                        <Input />
                      </Form.Item>
                      <Form.Item name="product_name" label="产品型号模板" rules={[{ required: true }]}>
                        <Select options={PRODUCT_OPTIONS} />
                      </Form.Item>
                      <Row gutter={10}>
                        <Col span={12}>
                          <Form.Item name="quantity" label="套数" rules={[{ required: true }]}>
                            <InputNumber min={1} max={500} style={{ width: '100%' }} />
                          </Form.Item>
                        </Col>
                        <Col span={12}>
                          <Form.Item name="due_date" label="期望交期 (年-月-日)" rules={[{ required: true }]}>
                            <Input placeholder="2026-12-09" />
                          </Form.Item>
                        </Col>
                      </Row>
                      <Space style={{ width: '100%' }} direction="vertical">
                        <Button type="primary" htmlType="submit" icon={<CalculatorOutlined />} loading={rushLoading} block>
                          试算能否排产（不改正式订单）
                        </Button>
                        <Button
                          block
                          loading={rushLoading}
                          onClick={async () => {
                            const vals = await rushForm.validateFields();
                            await handleSimulateRush(vals, true);
                          }}
                        >
                          试算并提交主管审批单
                        </Button>
                      </Space>
                    </Form>
                  </Card>
                </Col>
                <Col xs={24} lg={15}>
                  {rushResult?.assessment ? (
                    <Space direction="vertical" size={12} style={{ width: '100%' }}>
                      <Alert
                        type={rushResult.assessment.feasible ? 'success' : 'error'}
                        showIcon
                        message={
                          rushResult.assessment.feasible
                            ? `可直接排入：${rushResult.assessment.customer_name} ${rushResult.assessment.quantity}套物料与产线均满足`
                            : `暂不能直排：存在缺料或产线超载（建议交付日顺延至 ${rushResult.assessment.suggested_due_date}）`
                        }
                        description={humanizeText(rushResult.assessment.recommendations.join('；'))}
                        action={
                          rushResult.approval_card && (
                            <Button size="small" type="primary" onClick={() => onNavigate('approvals')}>
                              去审批中心
                            </Button>
                          )
                        }
                      />
                      <Card size="small" title="产线工时对比">
                        <EChartBox option={rushCapOption} height={200} />
                      </Card>
                      <Card size="small" title="本次插单逐项物料核查明细">
                        <Table
                          size="small"
                          rowKey="material_code"
                          pagination={false}
                          dataSource={rushResult.assessment.material_checks}
                          columns={[
                            { title: '物料编码', dataIndex: 'material_code' },
                            { title: '名称', dataIndex: 'material_name' },
                            { title: '需求量', dataIndex: 'required_qty' },
                            { title: '现货可用', dataIndex: 'covered_on_hand' },
                            {
                              title: '缺口',
                              dataIndex: 'shortage_qty',
                              render: (v, r) => (v > 0 ? <Tag color="red">缺 {v}{r.unit}</Tag> : <Tag color="green">够用</Tag>),
                            },
                            { title: '台账行号', dataIndex: 'excel_row', render: (r) => `第 ${r} 行` },
                          ]}
                        />
                      </Card>
                    </Space>
                  ) : (
                    <Card>
                      <Alert
                        type="info"
                        showIcon
                        message="请在左侧自由调整套数、产品与交期后点击试算，可实时查看缺料明细与产线负荷。"
                      />
                    </Card>
                  )}
                </Col>
              </Row>
            ),
          },
        ]}
      />

      <Modal
        title={editingOrder ? `修改工单 · ${editingOrder.order_id}` : '新建生产工单（自动展开用料）'}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => orderForm.submit()}
        confirmLoading={submitting}
      >
        <Form form={orderForm} layout="vertical" onFinish={handleSaveOrder}>
          {!editingOrder && (
            <Form.Item name="order_id" label="工单编号（留空自动生成）">
              <Input placeholder="例如 B2026-1299" />
            </Form.Item>
          )}
          <Form.Item name="customer_name" label="客户名称" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="product_name" label="产品型号（按标准工艺计算用料）" rules={[{ required: true }]}>
            <Select options={PRODUCT_OPTIONS} />
          </Form.Item>
          <Row gutter={10}>
            <Col span={8}>
              <Form.Item name="quantity" label="数量" rules={[{ required: true }]}>
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="due_date" label="交期 (年-月-日)" rules={[{ required: true }]}>
                <Input />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="priority" label="优先级 (1最高)" rules={[{ required: true }]}>
                <InputNumber min={1} max={5} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={10}>
            <Col span={12}>
              <Form.Item name="line_id" label="产线">
                <Select options={[{ value: 'LINE-A', label: '开料A线' }, { value: 'LINE-B', label: '组装B线' }]} />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="line_hours" label="额定工时（留空自动算）">
                <InputNumber min={1} max={500} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Modal>

      <Drawer
        title={drawerOrder ? `订单用料核查明细 · ${drawerOrder.order_id}` : '订单用料明细'}
        width={680}
        open={Boolean(drawerOrder)}
        onClose={() => setDrawerOrder(null)}
      >
        {drawerOrder && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Alert
              type={drawerOrder.risk_status === 'READY' ? 'success' : 'warning'}
              showIcon
              message={`${drawerOrder.customer_name} · ${drawerOrder.product_name} × ${drawerOrder.quantity}（交期 ${drawerOrder.due_date}）`}
              description={humanizeText(drawerOrder.blocking_summary)}
            />
            <Table
              size="small"
              rowKey="material_code"
              pagination={false}
              dataSource={drawerOrder.bom_details}
              columns={[
                {
                  title: '物料编码',
                  dataIndex: 'material_code',
                  render: (code) => (
                    <Button
                      type="link"
                      size="small"
                      style={{ padding: 0, height: 'auto' }}
                      onClick={() => {
                        setDrawerOrder(null);
                        onNavigate('excel', { type: 'material', value: code, label: `物料 ${code}` });
                      }}
                    >
                      {code} ↗
                    </Button>
                  ),
                },
                { title: '名称', dataIndex: 'material_name' },
                { title: '需求量', dataIndex: 'required_qty' },
                {
                  title: '台账行号 / 分配',
                  render: (_, b) => (
                    <Button
                      type="link"
                      size="small"
                      style={{ padding: 0, height: 'auto' }}
                      onClick={() => {
                        setDrawerOrder(null);
                        onNavigate('excel', {
                          type: b.excel_row ? 'excel_row' : 'material',
                          value: b.excel_row || b.material_code,
                          label: b.excel_row ? `库存第 ${b.excel_row} 行` : `物料 ${b.material_code}`,
                        });
                      }}
                    >
                      第{b.excel_row || '?'}行 · {b.covered_on_hand} ↗
                    </Button>
                  ),
                },
                { title: '按期采购', dataIndex: 'covered_on_time_po' },
                { title: '缺口', dataIndex: 'shortage_qty', render: (v) => (v > 0 ? <Tag color="red">{v}</Tag> : 0) },
                { title: '说明', dataIndex: 'reason', render: (t) => humanizeText(t) },
              ]}
            />
          </Space>
        )}
      </Drawer>
    </Card>
  );
}
