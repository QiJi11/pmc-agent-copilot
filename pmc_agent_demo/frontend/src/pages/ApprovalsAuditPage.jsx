import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Input,
  Segmented,
  Space,
  Table,
  Tag,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  LockOutlined,
  SafetyCertificateOutlined,
  UnlockOutlined,
} from '@ant-design/icons';
import { apiFetch } from '../api.js';
import {
  humanizeText,
  mapAction,
  mapApprovalStatus,
  mapOutcome,
  mapRole,
} from '../utils/zhLabels.js';

const { Text } = Typography;

export default function ApprovalsAuditPage({ role, onChangeRole, approvals, auditLogs, navFocus, onClearNavFocus, onRefreshAll, onNavigate }) {
  const [filterStatus, setFilterStatus] = useState('ALL');
  const [comments, setComments] = useState({});
  const [busyId, setBusyId] = useState('');
  const [logKeyword, setLogKeyword] = useState('');
  const [highlightedCardId, setHighlightedCardId] = useState('');

  useEffect(() => {
    if (!navFocus || navFocus.tab !== 'approvals') return;
    if (navFocus.type === 'card') {
      const cid = String(navFocus.value || '').toUpperCase();
      setFilterStatus('ALL');
      setHighlightedCardId(cid);
      requestAnimationFrame(() => {
        document.getElementById(`approval-card-${cid}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    }
  }, [navFocus, approvals]);

  const filteredCards = useMemo(
    () => (approvals || []).filter((c) => filterStatus === 'ALL' || c.status === filterStatus),
    [approvals, filterStatus],
  );

  const filteredLogs = useMemo(() => {
    const kw = logKeyword.trim().toLowerCase();
    return (auditLogs || []).filter((l) => {
      if (!kw) return true;
      return (
        mapAction(l.action).toLowerCase().includes(kw) ||
        l.target_id.toLowerCase().includes(kw) ||
        humanizeText(l.detail).toLowerCase().includes(kw) ||
        mapOutcome(l.outcome).toLowerCase().includes(kw)
      );
    });
  }, [auditLogs, logKeyword]);

  const handleDecision = async (cardId, decision) => {
    setBusyId(cardId);
    try {
      const res = await apiFetch(
        `/api/approvals/${encodeURIComponent(cardId)}/decision`,
        {
          method: 'POST',
          body: JSON.stringify({
            decision,
            comment: comments[cardId] || '',
            idempotency_key: `react-${cardId}-${decision}-${Date.now()}`,
          }),
        },
        role,
      );
      await onRefreshAll();
      if (res.card.status === 'EXECUTED') {
        antdMessage.success(`审批已通过并落实：${humanizeText(res.card.verification_summary)}`);
      } else {
        antdMessage.warning(`已驳回审批单 ${res.card.card_id}`);
      }
    } catch (err) {
      if (err.status === 403) {
        await onRefreshAll();
        antdMessage.warning('权限不足：当前为跟单员身份，请切为「计划主管」后再点批准执行');
      } else {
        antdMessage.error(err.message);
      }
    } finally {
      setBusyId('');
    }
  };

  return (
    <Space direction="vertical" size={14} style={{ width: '100%' }}>
      <Alert
        type={role === 'pmc_manager' ? 'success' : 'warning'}
        showIcon
        icon={role === 'pmc_manager' ? <UnlockOutlined /> : <LockOutlined />}
        message={
          role === 'pmc_manager'
            ? '当前身份：计划主管 — 拥有批准催料与正式排产入库权限'
            : `当前身份：${mapRole(role)} — 仅可提交草稿，批准动作会自动拦截并记录到下方操作日志`
        }
        action={
          <Space>
            <Button size="small" onClick={() => onChangeRole('planner_assistant')} disabled={role === 'planner_assistant'}>
              切为跟单员
            </Button>
            <Button size="small" type="primary" onClick={() => onChangeRole('pmc_manager')} disabled={role === 'pmc_manager'}>
              切为计划主管
            </Button>
          </Space>
        }
      />

      <Card
        title="待主管审批队列"
        extra={
          <Space wrap>
            {highlightedCardId && (
              <Button
                size="small"
                onClick={() => {
                  setHighlightedCardId('');
                  onClearNavFocus?.();
                }}
              >
                清除定位
              </Button>
            )}
            <Segmented
              size="small"
              value={filterStatus}
              onChange={setFilterStatus}
              options={[
                { label: '全部', value: 'ALL' },
                { label: '待主管审批', value: 'WAITING_APPROVAL' },
                { label: '已批准执行', value: 'EXECUTED' },
                { label: '已驳回', value: 'REJECTED' },
              ]}
            />
          </Space>
        }
      >
        {filteredCards.length === 0 ? (
          <Alert type="info" showIcon message="当前筛选下暂无审批单。可在指挥总览、订单页或智能助手中生成。" />
        ) : (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            {filteredCards.map((c) => (
              <Card
                key={c.card_id}
                id={`approval-card-${c.card_id}`}
                className={c.card_id === highlightedCardId ? 'pmc-card-highlight' : ''}
                size="small"
                title={
                  <Space wrap>
                    <Text strong>{humanizeText(c.title)}</Text>
                    <Tag color={c.status === 'EXECUTED' ? 'green' : c.status === 'REJECTED' ? 'default' : 'gold'}>
                      {mapApprovalStatus(c.status)}
                    </Tag>
                    {c.card_id === highlightedCardId && <Tag color="blue">已定位</Tag>}
                  </Space>
                }
                extra={
                  <Space size={8}>
                    {c.order_id && typeof onNavigate === 'function' && (
                      <Button
                        size="small"
                        type="link"
                        style={{ padding: 0, height: 'auto' }}
                        onClick={() => onNavigate('orders', { type: 'order', value: c.order_id, label: `工单 ${c.order_id}` })}
                      >
                        看工单 {c.order_id} ↗
                      </Button>
                    )}
                    <Text type="secondary" style={{ fontSize: 12 }}>{c.card_id}</Text>
                  </Space>
                }
              >
                <p style={{ margin: '0 0 6px' }}>{humanizeText(c.summary)}</p>
                <ul style={{ margin: '0 0 8px', paddingLeft: 18, fontSize: 12, color: 'rgba(0,0,0,0.65)' }}>
                  {(c.evidence || []).map((ev, idx) => (
                    <li key={idx}>{humanizeText(ev)}</li>
                  ))}
                </ul>
                <Text type="secondary" style={{ fontSize: 12 }}>建议处理：{humanizeText(c.suggested_action)}</Text>

                {c.status === 'WAITING_APPROVAL' ? (
                  <div style={{ marginTop: 10, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <Input
                      size="small"
                      style={{ flex: '1 1 180px' }}
                      placeholder="审批意见（可选）"
                      value={comments[c.card_id] || ''}
                      onChange={(e) => setComments((prev) => ({ ...prev, [c.card_id]: e.target.value }))}
                    />
                    <Button
                      size="small"
                      type="primary"
                      icon={<CheckCircleOutlined />}
                      loading={busyId === c.card_id}
                      onClick={() => handleDecision(c.card_id, 'approve')}
                    >
                      批准并执行
                    </Button>
                    <Button
                      size="small"
                      danger
                      icon={<CloseCircleOutlined />}
                      loading={busyId === c.card_id}
                      onClick={() => handleDecision(c.card_id, 'reject')}
                    >
                      驳回
                    </Button>
                  </div>
                ) : (
                  c.verification_summary && (
                    <Alert
                      style={{ marginTop: 10 }}
                      type="success"
                      showIcon
                      icon={<SafetyCertificateOutlined />}
                      message={`已核验落盘（审批人：${mapRole(c.decided_by || '-')}）`}
                      description={humanizeText(c.verification_summary)}
                    />
                  )
                )}
              </Card>
            ))}
          </Space>
        )}
      </Card>

      <Card
        size="small"
        title="系统操作记录"
        extra={
          <Input
            size="small"
            placeholder="搜索操作 / 单号 / 已拦截"
            value={logKeyword}
            onChange={(e) => setLogKeyword(e.target.value)}
            style={{ width: 200 }}
            allowClear
          />
        }
      >
        <Table
          size="small"
          rowKey="log_id"
          dataSource={filteredLogs}
          pagination={{ pageSize: 6 }}
          columns={[
            { title: '时间', dataIndex: 'timestamp', width: 155 },
            { title: '操作身份', dataIndex: 'actor_role', width: 110, render: (r) => mapRole(r) },
            { title: '操作内容', dataIndex: 'action', width: 150, render: (a) => mapAction(a) },
            { title: '涉及单号', dataIndex: 'target_id', width: 130 },
            {
              title: '处理结果',
              dataIndex: 'outcome',
              width: 90,
              render: (v) => (
                <Tag color={v === 'DENIED' ? 'red' : v === 'SUCCESS' ? 'green' : 'gold'}>
                  {mapOutcome(v)}
                </Tag>
              ),
            },
            { title: '详情说明', dataIndex: 'detail', render: (d) => humanizeText(d) },
          ]}
        />
      </Card>
    </Space>
  );
}
