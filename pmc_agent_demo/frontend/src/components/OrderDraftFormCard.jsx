import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Input,
  InputNumber,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd';
import {
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  FormOutlined,
  PlusOutlined,
  ReloadOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { apiFetch } from '../api.js';

const { Text } = Typography;

export const PRODUCT_PROCESS_TEMPLATES = {
  全屋极简衣柜套餐: { label: '全屋极简衣柜套餐', line_id: 'LINE-A', hoursPerSet: 0.6 },
  门墙柜一体化护墙系统: { label: '门墙柜一体化护墙系统', line_id: 'LINE-A', hoursPerSet: 0.65 },
  轻奢橱柜组合: { label: '轻奢橱柜组合', line_id: 'LINE-A', hoursPerSet: 0.65 },
  高定开放式衣帽间: { label: '高定开放式衣帽间', line_id: 'LINE-B', hoursPerSet: 1.0 },
  标准化玄关收纳柜: { label: '标准化玄关收纳柜', line_id: 'LINE-B', hoursPerSet: 0.35 },
};

const PRODUCT_OPTIONS = Object.values(PRODUCT_PROCESS_TEMPLATES).map((item) => ({
  value: item.label,
  shortLabel: item.label,
  label: `${item.label}（${item.line_id === 'LINE-A' ? '开料A线' : '组装B线'} · ${item.hoursPerSet}小时/套）`,
}));

const LINE_OPTIONS = [
  { value: 'LINE-A', label: '开料A线' },
  { value: 'LINE-B', label: '组装B线' },
];

const PRIORITY_OPTIONS = [
  { value: 1, label: '1 - 最高（急单插单）' },
  { value: 2, label: '2 - 高优' },
  { value: 3, label: '3 - 普通' },
  { value: 4, label: '4 - 延后' },
  { value: 5, label: '5 - 备库' },
];

function computeDefaultHours(productName, quantity) {
  const tmpl = PRODUCT_PROCESS_TEMPLATES[productName] || PRODUCT_PROCESS_TEMPLATES['全屋极简衣柜套餐'];
  const q = Number(quantity) || 1;
  return Number((tmpl.hoursPerSet * Math.max(1, q)).toFixed(2));
}

function formatLineCn(lineId) {
  return lineId === 'LINE-A' ? '开料A线' : lineId === 'LINE-B' ? '组装B线' : lineId || '未指定';
}

export default function OrderDraftFormCard({
  form,
  role,
  submitted,
  compact = false,
  onSubmitted,
  onRefreshAll,
  onNavigate,
}) {
  const initVals = form?.values || {};
  const [values, setValues] = useState({
    order_id: initVals.order_id || '',
    customer_name: initVals.customer_name || '',
    product_name: initVals.product_name || '全屋极简衣柜套餐',
    quantity: Number(initVals.quantity) || 10,
    due_date: initVals.due_date || '2026-12-11',
    priority: Number(initVals.priority) || 2,
    line_id: initVals.line_id || 'LINE-A',
    line_hours:
      Number(initVals.line_hours) ||
      computeDefaultHours(initVals.product_name || '全屋极简衣柜套餐', Number(initVals.quantity) || 10),
  });
  const [manualHours, setManualHours] = useState(false);
  const [submitting, setSubmitting] = useState(null);
  const [errorMsg, setErrorMsg] = useState('');

  useEffect(() => {
    const v = form?.values;
    if (!v) return;
    setValues({
      order_id: v.order_id || '',
      customer_name: v.customer_name || '',
      product_name: v.product_name || '全屋极简衣柜套餐',
      quantity: Number(v.quantity) || 10,
      due_date: v.due_date || '2026-12-11',
      priority: Number(v.priority) || 2,
      line_id: v.line_id || 'LINE-A',
      line_hours: Number(v.line_hours) || computeDefaultHours(v.product_name, v.quantity),
    });
    setManualHours(false);
    setErrorMsg('');
  }, [form?.draft_id]);

  if (!form) return null;

  const missingSet = new Set(form.missing_fields || []);
  const isRush = form.mode === 'rush_order';
  const recommendApproval = form.recommended_action === 'approval';
  const isReadOnlyRole = role === 'viewer';

  const handleProductChange = (nextProduct) => {
    const tmpl = PRODUCT_PROCESS_TEMPLATES[nextProduct];
    setManualHours(false);
    setValues((prev) => ({
      ...prev,
      product_name: nextProduct,
      line_id: tmpl ? tmpl.line_id : prev.line_id,
      line_hours: computeDefaultHours(nextProduct, prev.quantity),
    }));
  };

  const handleQuantityChange = (nextQty) => {
    if (nextQty === null || nextQty === undefined || nextQty === '') {
      setValues((prev) => ({
        ...prev,
        quantity: null,
        line_hours: manualHours ? prev.line_hours : null,
      }));
      return;
    }
    const num = Number(nextQty);
    if (!Number.isFinite(num)) return;
    const qty = Math.min(5000, num);
    setValues((prev) => ({
      ...prev,
      quantity: qty,
      line_hours: manualHours ? prev.line_hours : qty >= 1 ? computeDefaultHours(prev.product_name, qty) : null,
    }));
  };

  const handleDirectCreate = async () => {
    setErrorMsg('');
    const cust = String(values.customer_name || '').trim();
    if (!cust || cust === '待填客户') {
      setErrorMsg('请先填写客户名称后再直接新建工单。');
      return;
    }
    const qtyNum = Number(values.quantity);
    if (!Number.isFinite(qtyNum) || qtyNum < 1 || qtyNum > 5000) {
      setErrorMsg('生产数量需为 1–5000 的有效数字。');
      return;
    }
    const hrsNum =
      values.line_hours === null || values.line_hours === undefined || values.line_hours === ''
        ? computeDefaultHours(values.product_name, qtyNum)
        : Number(values.line_hours);
    if (!Number.isFinite(hrsNum) || hrsNum <= 0) {
      setErrorMsg('额定工时必须大于 0 小时。');
      return;
    }
    if (!values.due_date || !/^\d{4}-\d{2}-\d{2}$/.test(values.due_date)) {
      setErrorMsg('期望交期格式需为 YYYY-MM-DD（例如 2026-12-13）。');
      return;
    }
    setSubmitting('direct');
    try {
      const payload = {
        order_id: values.order_id.trim() ? values.order_id.trim().toUpperCase() : null,
        customer_name: cust,
        product_name: values.product_name,
        quantity: Math.round(qtyNum),
        due_date: values.due_date,
        priority: Number(values.priority) || 2,
        line_id: values.line_id,
        line_hours: Number(hrsNum.toFixed(2)),
      };
      const res = await apiFetch('/api/erp/orders', { method: 'POST', body: JSON.stringify(payload) }, role);
      onSubmitted?.({ kind: 'direct', order: res.order });
      Promise.resolve(onRefreshAll?.()).catch(() => {});
    } catch (err) {
      setErrorMsg(err?.message || '新建工单请求失败');
    } finally {
      setSubmitting(null);
    }
  };

  const handleSubmitApproval = async () => {
    setErrorMsg('');
    const cust = String(values.customer_name || '').trim();
    if (!cust || cust === '待填客户') {
      setErrorMsg('请先填写客户名称后再提交主管审批。');
      return;
    }
    const qtyNum = Number(values.quantity);
    if (!Number.isFinite(qtyNum) || qtyNum < 1 || qtyNum > 5000) {
      setErrorMsg('生产数量需为 1–5000 的有效数字。');
      return;
    }
    if (!values.due_date || !/^\d{4}-\d{2}-\d{2}$/.test(values.due_date)) {
      setErrorMsg('期望交期格式需为 YYYY-MM-DD（例如 2026-12-13）。');
      return;
    }
    setSubmitting('approval');
    try {
      const res = await apiFetch(
        '/api/rush-order/simulate',
        {
          method: 'POST',
          body: JSON.stringify({
            customer_name: cust,
            product_name: values.product_name,
            quantity: Math.round(qtyNum),
            due_date: values.due_date,
            create_approval_card: true,
          }),
        },
        role,
      );
      onSubmitted?.({
        kind: 'approval',
        approval_card: res.approval_card,
        assessment: res.assessment,
        snapshotValues: { ...values, customer_name: cust, quantity: Math.round(qtyNum) },
      });
      Promise.resolve(onRefreshAll?.()).catch(() => {});
    } catch (err) {
      setErrorMsg(err?.message || '提交主管审批失败');
    } finally {
      setSubmitting(null);
    }
  };

  if (submitted) {
    if (submitted.kind === 'direct' && submitted.order) {
      const ord = submitted.order;
      const bomCount = Array.isArray(ord.bom) ? ord.bom.length : 0;
      return (
        <div className="pmc-kv-form pmc-kv-form-done" style={{ marginTop: 12 }}>
          <div className="pmc-kv-header">
            <Space size={8} wrap>
              <CheckCircleOutlined style={{ color: '#16a34a', fontSize: 16 }} />
              <Text strong style={{ color: '#14532d', fontSize: 15 }}>
                生产工单已落库：{ord.order_id}
              </Text>
              <Tag color="green" style={{ fontSize: 12.5 }}>
                已自动展开 {bomCount} 项 BOM
              </Tag>
            </Space>
            <Button
              size="middle"
              type="text"
              style={{ whiteSpace: 'nowrap' }}
              icon={<ReloadOutlined />}
              onClick={() => {
                setValues((prev) => ({
                  ...prev,
                  order_id: ord.order_id && prev.order_id === ord.order_id ? '' : prev.order_id,
                }));
                onSubmitted?.(null);
              }}
            >
              再建一单
            </Button>
          </div>
          <div className={`pmc-kv-grid ${compact ? 'pmc-kv-grid-compact' : ''}`}>
            <div className="pmc-kv-row">
              <span className="pmc-kv-key">工单编号</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.order_id}</span>
            </div>
            <div className="pmc-kv-row">
              <span className="pmc-kv-key">生产数量</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.quantity} 套</span>
            </div>
            <div className="pmc-kv-row pmc-kv-row-full">
              <span className="pmc-kv-key">客户名称</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.customer_name}</span>
            </div>
            <div className="pmc-kv-row pmc-kv-row-full">
              <span className="pmc-kv-key">产品型号</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.product_name}</span>
            </div>
            <div className="pmc-kv-row">
              <span className="pmc-kv-key">期望交期</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.due_date}</span>
            </div>
            <div className="pmc-kv-row">
              <span className="pmc-kv-key">排产产线</span>
              <span className="pmc-kv-val pmc-kv-val-static">{formatLineCn(ord.line_id)}</span>
            </div>
            <div className="pmc-kv-row pmc-kv-row-full">
              <span className="pmc-kv-key">额定工时</span>
              <span className="pmc-kv-val pmc-kv-val-static">{ord.line_hours} 小时</span>
            </div>
          </div>
          <div className="pmc-kv-footer">
            <Space wrap size={10}>
              <Button
                size="middle"
                type="primary"
                style={{ whiteSpace: 'nowrap' }}
                onClick={() =>
                  onNavigate?.('orders', {
                    type: 'order',
                    value: ord.order_id,
                    label: `工单 ${ord.order_id}`,
                  })
                }
              >
                查看工单 {ord.order_id} ↗
              </Button>
            </Space>
          </div>
        </div>
      );
    }

    const card = submitted.approval_card;
    const snap = submitted.snapshotValues || values;
    return (
      <div className="pmc-kv-form pmc-kv-form-done" style={{ marginTop: 12 }}>
        <div className="pmc-kv-header">
          <Space size={8} wrap>
            <CheckCircleOutlined style={{ color: '#2563eb', fontSize: 16 }} />
            <Text strong style={{ color: '#1d4ed8', fontSize: 15 }}>
              已提交主管审批{card?.card_id ? `：${card.card_id}` : ''}
            </Text>
            <Tag color="blue" style={{ fontSize: 12.5 }}>
              待 PMC 主管签批
            </Tag>
          </Space>
          <Button
            size="middle"
            type="text"
            style={{ whiteSpace: 'nowrap' }}
            icon={<ReloadOutlined />}
            onClick={() => onSubmitted?.(null)}
          >
            再建一单
          </Button>
        </div>
        <div style={{ padding: '10px 14px', fontSize: 14, color: '#0f172a', lineHeight: 1.55 }}>
          {snap.customer_name} · {snap.product_name} {snap.quantity} 套（交期 {snap.due_date}，{formatLineCn(snap.line_id)}）
          {card?.summary ? ` — ${card.summary}` : ''}
        </div>
        <div className="pmc-kv-footer">
          <Space wrap size={10}>
            <Button
              size="middle"
              type="primary"
              style={{ whiteSpace: 'nowrap' }}
              onClick={() =>
                onNavigate?.(
                  'approvals',
                  card?.card_id
                    ? { type: 'card', value: card.card_id, label: `审批单 ${card.card_id}` }
                    : null,
                )
              }
            >
              去审批中心处理 ↗
            </Button>
          </Space>
        </div>
      </div>
    );
  }

  return (
    <div className="pmc-kv-form" style={{ marginTop: 12 }} data-draft-id={form.draft_id}>
      <div className="pmc-kv-header">
        <Space size={8} wrap>
          <FormOutlined style={{ color: '#1677ff', fontSize: 16 }} />
          <Text strong style={{ fontSize: 15, color: '#0f172a' }}>
            新建生产工单
          </Text>
          <Tag color={isRush ? 'volcano' : 'blue'} style={{ fontSize: 12.5 }}>
            {isRush ? '急单插单' : '常规建单'}
          </Tag>
        </Space>
        <Text style={{ fontSize: 12.5, color: '#475569', fontFamily: 'monospace' }}>
          草稿 #{form.draft_id}
        </Text>
      </div>

      {form.conflict_hint ? (
        <div
          className={`pmc-kv-hint ${
            recommendApproval ? 'pmc-kv-hint-warn' : 'pmc-kv-hint-ok'
          }`}
        >
          {recommendApproval ? (
            <ExclamationCircleOutlined style={{ color: '#d97706', marginTop: 3, fontSize: 15 }} />
          ) : (
            <CheckCircleOutlined style={{ color: '#16a34a', marginTop: 3, fontSize: 15 }} />
          )}
          <span>{form.conflict_hint}</span>
        </div>
      ) : null}

      {isReadOnlyRole ? (
        <Alert
          type="warning"
          showIcon
          style={{ margin: '10px 14px 0', padding: '8px 12px', fontSize: 13 }}
          message="当前为只读访客角色（仅可查看），如需落库或提交审批请在右上角切换为计划员或 PMC 主管；直接点击仍会触发权限校验并返回中文提示。"
        />
      ) : null}

      <div className={`pmc-kv-grid ${compact ? 'pmc-kv-grid-compact' : ''}`}>
        <div className="pmc-kv-row">
          <span className="pmc-kv-key">工单编号</span>
          <div className="pmc-kv-val">
            <Input
              size="middle"
              aria-label="工单编号"
              data-field="order_id"
              value={values.order_id}
              disabled={submitting !== null}
              placeholder="留空自动分配 B2026-xxxx"
              onChange={(e) => setValues((prev) => ({ ...prev, order_id: e.target.value }))}
            />
          </div>
        </div>

        <div className="pmc-kv-row">
          <span className="pmc-kv-key">生产数量</span>
          <div className="pmc-kv-val">
            <InputNumber
              size="middle"
              min={1}
              max={5000}
              addonAfter="套"
              style={{ width: '100%' }}
              aria-label="生产数量"
              data-field="quantity"
              value={values.quantity}
              disabled={submitting !== null}
              onChange={handleQuantityChange}
            />
          </div>
        </div>

        <div className="pmc-kv-row pmc-kv-row-full">
          <span className="pmc-kv-key">客户名称</span>
          <div className="pmc-kv-val">
            <Input
              size="middle"
              aria-label="客户名称"
              data-field="customer_name"
              status={
                missingSet.has('customer_name') && (!values.customer_name || values.customer_name === '待填客户')
                  ? 'warning'
                  : undefined
              }
              value={values.customer_name}
              disabled={submitting !== null}
              placeholder="请输入客户名称"
              onChange={(e) => setValues((prev) => ({ ...prev, customer_name: e.target.value }))}
            />
          </div>
        </div>

        <div className="pmc-kv-row pmc-kv-row-full">
          <span className="pmc-kv-key">产品型号</span>
          <div className="pmc-kv-val">
            <Select
              size="middle"
              style={{ width: '100%' }}
              aria-label="产品型号"
              data-field="product_name"
              optionLabelProp="shortLabel"
              value={values.product_name}
              disabled={submitting !== null}
              options={PRODUCT_OPTIONS}
              onChange={handleProductChange}
            />
          </div>
        </div>

        <div className="pmc-kv-row">
          <span className="pmc-kv-key">期望交期</span>
          <div className="pmc-kv-val">
            <Input
              size="middle"
              type="date"
              aria-label="期望交期"
              data-field="due_date"
              value={values.due_date}
              disabled={submitting !== null}
              onChange={(e) => setValues((prev) => ({ ...prev, due_date: e.target.value }))}
            />
          </div>
        </div>

        <div className="pmc-kv-row">
          <span className="pmc-kv-key">优先级</span>
          <div className="pmc-kv-val">
            <Select
              size="middle"
              style={{ width: '100%' }}
              aria-label="优先级"
              data-field="priority"
              value={values.priority}
              disabled={submitting !== null}
              options={PRIORITY_OPTIONS}
              onChange={(val) => setValues((prev) => ({ ...prev, priority: Number(val) }))}
            />
          </div>
        </div>

        <div className="pmc-kv-row">
          <span className="pmc-kv-key">排产产线</span>
          <div className="pmc-kv-val">
            <Select
              size="middle"
              style={{ width: '100%' }}
              aria-label="排产产线"
              data-field="line_id"
              value={values.line_id}
              disabled={submitting !== null}
              options={LINE_OPTIONS}
              onChange={(val) => setValues((prev) => ({ ...prev, line_id: val }))}
            />
          </div>
        </div>

        <div className="pmc-kv-row">
          <span className="pmc-kv-key">额定工时</span>
          <div className="pmc-kv-val">
            <InputNumber
              size="middle"
              min={0.1}
              max={500}
              step={0.1}
              addonAfter="小时"
              style={{ flex: 1, minWidth: 0 }}
              aria-label="额定工时"
              data-field="line_hours"
              value={values.line_hours}
              disabled={submitting !== null}
              onChange={(val) => {
                setManualHours(true);
                if (val === null || val === undefined || val === '') {
                  setValues((prev) => ({ ...prev, line_hours: null }));
                  return;
                }
                const num = Number(val);
                if (Number.isFinite(num)) {
                  setValues((prev) => ({ ...prev, line_hours: num }));
                }
              }}
            />
            {manualHours ? (
              <Button
                size="small"
                type="link"
                style={{ paddingInline: 4, whiteSpace: 'nowrap' }}
                onClick={() => {
                  setManualHours(false);
                  setValues((prev) => ({
                    ...prev,
                    line_hours: computeDefaultHours(prev.product_name, prev.quantity),
                  }));
                }}
              >
                按定额重算
              </Button>
            ) : null}
          </div>
        </div>
      </div>

      {errorMsg ? (
        <Alert
          type="error"
          showIcon
          style={{ margin: '10px 14px 0', padding: '8px 12px', fontSize: 13 }}
          message={errorMsg}
        />
      ) : null}

      <div className="pmc-kv-footer">
        <Space wrap size={10}>
          <Button
            size="middle"
            style={{ whiteSpace: 'nowrap' }}
            type={recommendApproval ? 'default' : 'primary'}
            icon={<PlusOutlined />}
            loading={submitting === 'direct'}
            disabled={submitting !== null}
            onClick={handleDirectCreate}
          >
            直接新建工单
          </Button>
          <Button
            size="middle"
            style={{ whiteSpace: 'nowrap' }}
            type={recommendApproval ? 'primary' : 'default'}
            icon={<SendOutlined />}
            loading={submitting === 'approval'}
            disabled={submitting !== null}
            onClick={handleSubmitApproval}
          >
            提交主管审批
          </Button>
        </Space>
        <Text style={{ fontSize: 13, color: '#475569' }}>
          提交后系统按产品自动展开 BOM 并重算全厂齐套率
        </Text>
      </div>
    </div>
  );
}
