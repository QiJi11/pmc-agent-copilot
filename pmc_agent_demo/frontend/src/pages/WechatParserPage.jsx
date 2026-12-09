import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Input,
  Row,
  Space,
  Table,
  Tabs,
  Tag,
  Timeline,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  CheckOutlined,
  MessageOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import { apiFetch } from '../api.js';
import { humanizeText, mapRiskStatus } from '../utils/zhLabels.js';

const { TextArea } = Input;
const { Text } = Typography;

const SAMPLE_WECHAT_MSGS = [
  {
    label: '示例1：丰林板材晚到2天',
    sender: '广东丰林木业·李厂长',
    text: '广东丰林木业李厂长：华南主干道限行，PO-2026-882 的18mm多层实木板预计晚到2天。',
  },
  {
    label: '示例2：坚美铝拉手推迟三天（纯口语）',
    sender: '佛山坚美铝材·张工',
    text: '各位老师抱歉，坚美铝材今天阳极氧化槽检修，极窄铝合金拉手那批货要推迟三天才能发出。',
  },
  {
    label: '示例3：欧普灯带延到12月12日',
    sender: '深圳欧普灯控·陈总',
    text: '陈总：深圳欧普灯控灯带驱控芯片明天才能入库，PO-2026-888 预计要到12月12日到厂。',
  },
];

export default function WechatParserPage({ role, inspection, navFocus, onClearNavFocus, onRefreshAll }) {
  const [rawText, setRawText] = useState(SAMPLE_WECHAT_MSGS[0].text);
  const [senderHint, setSenderHint] = useState(SAMPLE_WECHAT_MSGS[0].sender);
  const [parsing, setParsing] = useState(false);
  const [injecting, setInjecting] = useState(false);
  const [preview, setPreview] = useState(null);
  const [activeTab, setActiveTab] = useState('po');
  const [highlightedPoId, setHighlightedPoId] = useState('');

  useEffect(() => {
    if (!navFocus || navFocus.tab !== 'wechat') return;
    if (navFocus.type === 'po') {
      const pid = String(navFocus.value || '').toUpperCase();
      setActiveTab('po');
      setHighlightedPoId(pid);
      requestAnimationFrame(() => {
        document.querySelector(`[data-row-key="${pid}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    }
  }, [navFocus, inspection]);

  const handleParse = async () => {
    if (!rawText.trim()) {
      antdMessage.warning('请先输入或粘贴微信群消息内容');
      return;
    }
    setParsing(true);
    try {
      const res = await apiFetch(
        '/api/wechat/parse',
        { method: 'POST', body: JSON.stringify({ raw_text: rawText, sender: senderHint || null }) },
        role,
      );
      setPreview(res);
      antdMessage.success(`解析完成：关联采购单 ${res.parsed.po_id}，影响 ${res.predicted_changes.length} 批订单`);
    } catch (err) {
      antdMessage.error(err.message);
    } finally {
      setParsing(false);
    }
  };

  const handleConfirmInject = async () => {
    if (!preview?.parsed) return;
    setInjecting(true);
    try {
      const p = preview.parsed;
      const res = await apiFetch(
        '/api/events/supplier-delay',
        {
          method: 'POST',
          body: JSON.stringify({
            po_id: p.po_id,
            extra_delay_days: p.extra_delay_days,
            wechat_message: p.raw_text,
            sender: p.sender,
          }),
        },
        role,
      );
      await onRefreshAll();
      setPreview(null);
      antdMessage.success(`已正式录入 ${p.po_id} 晚到 ${p.extra_delay_days} 天，全厂预警状态已同步更新（${res.changes.length} 项变化）`);
    } catch (err) {
      antdMessage.error(err.message);
    } finally {
      setInjecting(false);
    }
  };

  return (
    <Row gutter={[14, 14]} align="top">
      <Col xs={24} lg={11}>
        <Card
          title={
            <Space>
              <MessageOutlined style={{ color: '#52c41a' }} />
              <span>微信来料消息解析与影响预演</span>
            </Space>
          }
        >
          <Space wrap size={[6, 6]} style={{ marginBottom: 10 }}>
            {SAMPLE_WECHAT_MSGS.map((s) => (
              <Tag
                key={s.label}
                color="blue"
                style={{ cursor: 'pointer', margin: 0 }}
                onClick={() => {
                  setRawText(s.text);
                  setSenderHint(s.sender);
                  setPreview(null);
                }}
              >
                {s.label}
              </Tag>
            ))}
          </Space>

          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            <Input
              addonBefore="发送人"
              value={senderHint}
              onChange={(e) => setSenderHint(e.target.value)}
              placeholder="例如：广东丰林木业·李厂长"
            />
            <TextArea
              rows={4}
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
              placeholder="随便粘贴供应商或车间在微信群发的延期消息，点击下面按钮即可提前看影响..."
            />
            <Button type="primary" icon={<ThunderboltOutlined />} loading={parsing} onClick={handleParse} block>
              智能解析并预演影响（不改正式数据）
            </Button>
          </Space>

          {preview && (
            <Card size="small" style={{ marginTop: 14, background: '#fafafa' }} title="解析结果与连锁影响预演">
              <Descriptions size="small" column={2} bordered>
                <Descriptions.Item label="关联采购单"><Tag color="blue">{preview.parsed.po_id}</Tag></Descriptions.Item>
                <Descriptions.Item label="供应商">{preview.parsed.supplier}</Descriptions.Item>
                <Descriptions.Item label="涉及物料">{preview.parsed.material_name}</Descriptions.Item>
                <Descriptions.Item label="晚到天数"><Tag color="red">晚到 {preview.parsed.extra_delay_days} 天</Tag></Descriptions.Item>
                <Descriptions.Item label="原预计到货">{preview.parsed.current_eta}</Descriptions.Item>
                <Descriptions.Item label="延期后到货"><Text strong type="danger">{preview.parsed.predicted_eta}</Text></Descriptions.Item>
                <Descriptions.Item label="全厂齐套率" span={2}>
                  {preview.before_kitting_rate}% → <Text strong type="danger">{preview.after_kitting_rate}%</Text>
                </Descriptions.Item>
              </Descriptions>

              <div style={{ marginTop: 10 }}>
                <Text strong style={{ fontSize: 12 }}>预计波及订单（{preview.predicted_changes.length} 项变化）：</Text>
                {preview.predicted_changes.length === 0 ? (
                  <Alert style={{ marginTop: 6 }} type="info" message="暂未引起既有订单状态改变，但安全缓冲时间会缩短。" />
                ) : (
                  <Space direction="vertical" size={6} style={{ width: '100%', marginTop: 6 }}>
                    {preview.predicted_changes.map((c) => (
                      <Alert
                        key={c.order_id}
                        type="warning"
                        showIcon
                        message={`${c.order_id}（${c.customer_name}）：${mapRiskStatus(c.before_status)} → ${mapRiskStatus(c.after_status)}`}
                        description={humanizeText(c.detail)}
                      />
                    ))}
                  </Space>
                )}
              </div>

              <Button
                type="primary"
                danger
                icon={<CheckOutlined />}
                loading={injecting}
                onClick={handleConfirmInject}
                style={{ marginTop: 12 }}
                block
              >
                确认录入并同步更新全厂预警
              </Button>
            </Card>
          )}
        </Card>
      </Col>

      <Col xs={24} lg={13}>
        <Card title="采购在途单 & 微信群消息动态">
          {highlightedPoId && (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 10 }}
              message={`已定位到在途采购单：${highlightedPoId}`}
              action={
                <Button
                  size="small"
                  onClick={() => {
                    setHighlightedPoId('');
                    onClearNavFocus?.();
                  }}
                >
                  清除定位
                </Button>
              }
            />
          )}
          <Tabs
            activeKey={activeTab}
            onChange={setActiveTab}
            items={[
              {
                key: 'po',
                label: `在途采购单 (${inspection?.purchase_orders?.length || 0})`,
                children: (
                  <Table
                    size="small"
                    rowKey="po_id"
                    pagination={false}
                    dataSource={inspection?.purchase_orders || []}
                    rowClassName={(rec) => (rec.po_id === highlightedPoId ? 'pmc-row-highlight' : '')}
                    columns={[
                      { title: '采购单号', dataIndex: 'po_id', render: (id) => <Text strong>{id}</Text> },
                      { title: '供应商', dataIndex: 'supplier' },
                      { title: '物料', render: (_, r) => `${r.material_name} (${r.material_code})` },
                      { title: '数量', dataIndex: 'qty' },
                      { title: '预计到货', dataIndex: 'effective_eta' },
                      {
                        title: '状态',
                        render: (_, r) =>
                          r.delay_days > 0 || r.status === 'DELAYED' ? (
                            <Tag color="red">延期 +{r.delay_days} 天</Tag>
                          ) : (
                            <Tag color="green">按期在途</Tag>
                          ),
                      },
                    ]}
                  />
                ),
              },
              {
                key: 'wechat',
                label: `微信群通知记录 (${inspection?.wechat_alerts?.length || 0})`,
                children: (
                  <Timeline
                    style={{ marginTop: 8, maxHeight: 380, overflowY: 'auto', paddingTop: 4 }}
                    items={(inspection?.wechat_alerts || []).map((a) => ({
                      color: a.severity === 'critical' ? 'red' : a.severity === 'warning' ? 'orange' : 'blue',
                      children: (
                        <div>
                          <Space size={6} wrap>
                            <Text strong>{a.source_group}</Text>
                            <Text type="secondary" style={{ fontSize: 12 }}>{a.sender}</Text>
                            <Tag>{a.timestamp}</Tag>
                            {a.po_id && <Tag color="blue">{a.po_id}</Tag>}
                          </Space>
                          <div style={{ marginTop: 2 }}>{a.message}</div>
                        </div>
                      ),
                    }))}
                  />
                ),
              },
              {
                key: 'outbound',
                label: `已发出催料回执 (${inspection?.outbound_notices?.length || 0})`,
                children: (
                  <Table
                    size="small"
                    rowKey="urge_id"
                    pagination={false}
                    dataSource={inspection?.outbound_notices || []}
                    locale={{ emptyText: '暂无已发出的催料单（需主管在审批中心批准后生成）' }}
                    columns={[
                      { title: '催料单号', dataIndex: 'urge_id' },
                      { title: '关联批次', dataIndex: 'order_id' },
                      { title: '供应商', dataIndex: 'supplier' },
                      { title: '缺口', dataIndex: 'shortage_qty' },
                      { title: '批准人', render: (_, r) => r.created_by === 'pmc_manager' ? '计划主管' : r.created_by },
                      { title: '说明', dataIndex: 'note', render: (t) => humanizeText(t) },
                    ]}
                  />
                ),
              },
            ]}
          />
        </Card>
      </Col>
    </Row>
  );
}
