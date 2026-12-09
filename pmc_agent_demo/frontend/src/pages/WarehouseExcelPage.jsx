import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  InputNumber,
  Progress,
  Space,
  Table,
  Tag,
  Typography,
  Upload,
  message as antdMessage,
} from 'antd';
import {
  DownloadOutlined,
  FileExcelOutlined,
  SaveOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { apiFetch, resolveApiUrl } from '../api.js';

const { Text } = Typography;

export default function WarehouseExcelPage({ role, excelRows, navFocus, onClearNavFocus, onRefreshAll }) {
  const [draftQtys, setDraftQtys] = useState({});
  const [savingCode, setSavingCode] = useState('');
  const [uploading, setUploading] = useState(false);
  const [highlightedCode, setHighlightedCode] = useState('');

  useEffect(() => {
    const next = {};
    for (const r of excelRows || []) {
      next[r.material_code] = r.on_hand_qty;
    }
    setDraftQtys(next);
  }, [excelRows]);

  useEffect(() => {
    if (!navFocus || navFocus.tab !== 'excel') return;
    let targetCode = '';
    if (navFocus.type === 'material') {
      targetCode = String(navFocus.value || '').toUpperCase();
    } else if (navFocus.type === 'excel_row') {
      const matched = (excelRows || []).find((r) => Number(r.excel_row) === Number(navFocus.value));
      targetCode = matched?.material_code || '';
    }
    setHighlightedCode(targetCode);
    if (targetCode) {
      requestAnimationFrame(() => {
        document.querySelector(`[data-row-key="${targetCode}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    }
  }, [navFocus, excelRows]);

  const handleSaveQty = async (code) => {
    setSavingCode(code);
    try {
      await apiFetch(
        `/api/silos/excel/${encodeURIComponent(code)}`,
        { method: 'PUT', body: JSON.stringify({ on_hand_qty: Number(draftQtys[code] ?? 0) }) },
        role,
      );
      await onRefreshAll();
      antdMessage.success(`已保存 ${code} 现有库存，全部订单齐套率已自动重算`);
    } catch (err) {
      antdMessage.error(err.message);
    } finally {
      setSavingCode('');
    }
  };

  const handleCustomUpload = async ({ file, onSuccess, onError }) => {
    setUploading(true);
    const fd = new FormData();
    fd.append('file', file);
    try {
      await apiFetch('/api/silos/excel/upload', { method: 'POST', body: fd }, role);
      await onRefreshAll();
      antdMessage.success('已导入新库存表并同步重算全厂齐套率');
      onSuccess?.('ok');
    } catch (err) {
      antdMessage.error(err.message);
      onError?.(err);
    } finally {
      setUploading(false);
    }
  };

  const columns = [
    {
      title: '表格行号',
      dataIndex: 'excel_row',
      width: 110,
      render: (r) => <Tag color="green">第 {r} 行</Tag>,
    },
    {
      title: '物料编码',
      dataIndex: 'material_code',
      width: 120,
      render: (c) => <Text strong className="tabular-num">{c}</Text>,
    },
    {
      title: '物料名称与规格',
      render: (_, rec) => (
        <div>
          <Text>{rec.material_name}</Text>
          <div><Text type="secondary" style={{ fontSize: 12 }}>{rec.spec} · {rec.unit}</Text></div>
        </div>
      ),
    },
    {
      title: '库区',
      dataIndex: 'warehouse_zone',
      width: 110,
    },
    {
      title: '安全库存水位',
      width: 170,
      render: (_, rec) => {
        const pct = rec.safety_stock > 0 ? Math.min(100, Math.round((rec.on_hand_qty / (rec.safety_stock * 3)) * 100)) : 100;
        const low = rec.on_hand_qty <= rec.safety_stock;
        return (
          <div>
            <Text style={{ fontSize: 12 }}>安全线：{rec.safety_stock} {rec.unit}</Text>
            <Progress percent={pct} size="small" status={low ? 'exception' : 'normal'} showInfo={false} />
          </div>
        );
      },
    },
    {
      title: '现有库存（改完点保存即重算齐套）',
      width: 245,
      render: (_, rec) => (
        <Space>
          <InputNumber
            min={0}
            value={draftQtys[rec.material_code]}
            onChange={(val) => setDraftQtys((prev) => ({ ...prev, [rec.material_code]: val ?? 0 }))}
            aria-label={`${rec.material_code} 现有库存`}
          />
          <Button
            type="primary"
            size="small"
            icon={<SaveOutlined />}
            loading={savingCode === rec.material_code}
            onClick={() => handleSaveQty(rec.material_code)}
          >
            保存库存
          </Button>
        </Space>
      ),
    },
  ];

  return (
    <Space direction="vertical" size={14} style={{ width: '100%' }}>
      <Alert
        type="info"
        showIcon
        message="仓库实时库存台账"
        description="这里可以直接改库存数量，或者导出表格在电脑上编辑后重新导入，保存后会立刻重算所有订单的齐套率。"
      />

      <Card
        title={
          <Space>
            <FileExcelOutlined style={{ color: '#52c41a' }} />
            <span>在库物料明细表</span>
          </Space>
        }
        extra={
          <Space wrap>
            <Button icon={<DownloadOutlined />} href={resolveApiUrl('/api/silos/excel/download')} download="warehouse_inventory.xlsx">
              导出库存表格
            </Button>
            <Upload accept=".xlsx" showUploadList={false} customRequest={handleCustomUpload}>
              <Button type="primary" icon={<UploadOutlined />} loading={uploading}>
                导入覆盖库存表
              </Button>
            </Upload>
          </Space>
        }
      >
        {highlightedCode && (
          <Alert
            type="success"
            showIcon
            style={{ marginBottom: 12 }}
            message={`已定位到仓库物料行：${highlightedCode}`}
            action={
              <Button
                size="small"
                onClick={() => {
                  setHighlightedCode('');
                  onClearNavFocus?.();
                }}
              >
                清除定位
              </Button>
            }
          />
        )}
        <Table
          rowKey="material_code"
          dataSource={excelRows || []}
          columns={columns}
          rowClassName={(rec) => (rec.material_code === highlightedCode ? 'pmc-row-highlight' : '')}
          pagination={false}
          scroll={{ x: 820 }}
        />
      </Card>
    </Space>
  );
}
