import React from 'react';
import { Typography } from 'antd';

const { Text } = Typography;

const ENTITY_PATTERN_SRC =
  '(PO-20\\d{2}-\\d{3,4}|B20\\d{2}-\\d{3,4}|CARD-[A-Za-z0-9]+|MAT-[A-Za-z0-9]+|开料A线|组装B线|LINE-A|LINE-B|(?:仓库台账|库存台账|库存表|仓库表|台账)?第\\s*\\d+\\s*行)';

export function resolveEntityTarget(rawToken) {
  const token = String(rawToken || '').trim();
  if (!token) return null;
  const up = token.toUpperCase();

  if (/^B20\d{2}-\d{3,4}$/.test(up)) {
    return {
      page: 'orders',
      focus: { type: 'order', value: up, label: `工单 ${up}` },
      title: `点击查看工单 ${up} 排产与用料明细`,
      quickLabel: `查 ${up}`,
    };
  }
  if (/^PO-20\d{2}-\d{3,4}$/.test(up)) {
    return {
      page: 'wechat',
      focus: { type: 'po', value: up, label: `采购单 ${up}` },
      title: `点击查看采购单 ${up} 在途状态`,
      quickLabel: `采购 ${up}`,
    };
  }
  if (/^MAT-[A-Z0-9]+$/.test(up)) {
    return {
      page: 'excel',
      focus: { type: 'material', value: up, label: `物料 ${up}` },
      title: `点击查看仓库物料 ${up} 库存`,
      quickLabel: `查物料 ${up}`,
    };
  }
  if (/^CARD-[A-Z0-9]+$/.test(up)) {
    return {
      page: 'approvals',
      focus: { type: 'card', value: up, label: `审批单 ${up}` },
      title: `点击前往审批中心处理 ${up}`,
      quickLabel: `审批 ${up}`,
    };
  }
  if (token === '开料A线' || up === 'LINE-A') {
    return {
      page: 'orders',
      focus: { type: 'line', value: 'LINE-A', label: '开料A线' },
      title: '点击筛选查看开料A线工单',
      quickLabel: '筛选开料A线',
    };
  }
  if (token === '组装B线' || up === 'LINE-B') {
    return {
      page: 'orders',
      focus: { type: 'line', value: 'LINE-B', label: '组装B线' },
      title: '点击筛选查看组装B线工单',
      quickLabel: '筛选组装B线',
    };
  }
  const rowM = token.match(/^(?:仓库台账|库存台账|库存表|仓库表|台账)?第\s*(\d+)\s*行$/);
  if (rowM && Number(rowM[1]) > 0) {
    const rowNum = Number(rowM[1]);
    return {
      page: 'excel',
      focus: { type: 'excel_row', value: rowNum, label: `库存第 ${rowNum} 行` },
      title: `点击查看仓库台账第 ${rowNum} 行`,
      quickLabel: `库存第${rowNum}行`,
    };
  }
  return null;
}

export function extractQuickActions(text, limit = 4) {
  const src = String(text || '');
  if (!src) return [];
  const re = new RegExp(ENTITY_PATTERN_SRC, 'g');
  const seen = new Set();
  const out = [];
  for (const m of src.matchAll(re)) {
    const target = resolveEntityTarget(m[0]);
    if (!target) continue;
    const key = `${target.page}:${target.focus.type}:${target.focus.value}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      key,
      label: target.quickLabel,
      page: target.page,
      focus: target.focus,
      title: target.title,
    });
    if (out.length >= limit) break;
  }
  return out;
}

function renderWithEntities(segment, keyPrefix, onNavigate, interactive) {
  const text = String(segment || '');
  if (!interactive || typeof onNavigate !== 'function' || !text) {
    return text;
  }
  const re = new RegExp(ENTITY_PATTERN_SRC, 'g');
  const nodes = [];
  let last = 0;
  let idx = 0;
  for (const m of text.matchAll(re)) {
    const start = m.index ?? 0;
    const token = m[0];
    const target = resolveEntityTarget(token);
    if (!target) continue;
    if (start > last) {
      nodes.push(<React.Fragment key={`${keyPrefix}-et-${idx++}`}>{text.slice(last, start)}</React.Fragment>);
    }
    nodes.push(
      <button
        key={`${keyPrefix}-el-${idx++}`}
        type="button"
        className="pmc-entity-link"
        title={target.title}
        onClick={() => onNavigate(target.page, target.focus)}
      >
        <span>{token}</span>
        <span style={{ fontSize: 10, opacity: 0.85 }}>↗</span>
      </button>,
    );
    last = start + token.length;
  }
  if (nodes.length === 0) {
    return text;
  }
  if (last < text.length) {
    nodes.push(<React.Fragment key={`${keyPrefix}-et-${idx++}`}>{text.slice(last)}</React.Fragment>);
  }
  return nodes;
}

function renderInline(line, keyPrefix, onNavigate, interactive) {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  const parts = [];
  let last = 0;
  let idx = 0;
  for (const m of line.matchAll(tokenRe)) {
    const start = m.index ?? 0;
    if (start > last) {
      parts.push(
        <React.Fragment key={`${keyPrefix}-t-${idx++}`}>
          {renderWithEntities(line.slice(last, start), `${keyPrefix}-s-${idx}`, onNavigate, interactive)}
        </React.Fragment>,
      );
    }
    const raw = m[0];
    if (raw.startsWith('**')) {
      parts.push(
        <strong key={`${keyPrefix}-b-${idx++}`}>
          {renderWithEntities(raw.slice(2, -2), `${keyPrefix}-bi-${idx}`, onNavigate, interactive)}
        </strong>,
      );
    } else {
      const inner = raw.slice(1, -1);
      const directTarget = resolveEntityTarget(inner);
      if (directTarget && interactive && typeof onNavigate === 'function') {
        parts.push(
          <button
            key={`${keyPrefix}-ce-${idx++}`}
            type="button"
            className="pmc-entity-link"
            title={directTarget.title}
            onClick={() => onNavigate(directTarget.page, directTarget.focus)}
          >
            <span>{inner}</span>
            <span style={{ fontSize: 10, opacity: 0.85 }}>↗</span>
          </button>,
        );
      } else {
        parts.push(<Text code key={`${keyPrefix}-c-${idx++}`}>{inner}</Text>);
      }
    }
    last = start + raw.length;
  }
  if (last < line.length) {
    parts.push(
      <React.Fragment key={`${keyPrefix}-t-${idx++}`}>
        {renderWithEntities(line.slice(last), `${keyPrefix}-e-${idx}`, onNavigate, interactive)}
      </React.Fragment>,
    );
  }
  return parts;
}

export function renderFormattedReply(text, optionsOrTrailing = null) {
  const isConfigObj =
    optionsOrTrailing &&
    typeof optionsOrTrailing === 'object' &&
    !React.isValidElement(optionsOrTrailing) &&
    ('trailingNode' in optionsOrTrailing || 'onNavigate' in optionsOrTrailing || 'interactive' in optionsOrTrailing);

  const trailingNode = isConfigObj ? optionsOrTrailing.trailingNode ?? null : optionsOrTrailing;
  const onNavigate = isConfigObj ? optionsOrTrailing.onNavigate ?? null : null;
  const interactive = isConfigObj ? optionsOrTrailing.interactive !== false : false;

  const lines = String(text || '').split(/\r?\n/);
  const lastIdx = lines.length - 1;
  return lines.map((line, i) => {
    const suffix = i === lastIdx ? trailingNode : null;
    const trimmed = line.trim();
    if (!trimmed) {
      return suffix ? <div key={`sp-${i}`} style={{ lineHeight: 1.6 }}>{suffix}</div> : <div key={`sp-${i}`} style={{ height: 6 }} />;
    }
    if (/^-{3,}$/.test(trimmed)) {
      return <hr key={`hr-${i}`} style={{ border: 0, borderTop: '1px solid #f0f0f0', margin: '8px 0' }} />;
    }
    const hMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      const level = hMatch[1].length;
      const fontSize = level === 1 ? 15 : level === 2 ? 14 : 13.5;
      return (
        <div key={`h-${i}`} style={{ fontWeight: 700, fontSize, margin: '6px 0 3px' }}>
          {renderInline(hMatch[2], `h-${i}`, onNavigate, interactive)}
          {suffix}
        </div>
      );
    }
    const liMatch = trimmed.match(/^[-•]\s+(.+)$/);
    if (liMatch) {
      return (
        <div key={`li-${i}`} style={{ paddingLeft: 10, position: 'relative', lineHeight: 1.6 }}>
          <span style={{ position: 'absolute', left: 0 }}>•</span>
          {renderInline(liMatch[1], `li-${i}`, onNavigate, interactive)}
          {suffix}
        </div>
      );
    }
    return (
      <div key={`p-${i}`} style={{ lineHeight: 1.6 }}>
        {renderInline(line, `p-${i}`, onNavigate, interactive)}
        {suffix}
      </div>
    );
  });
}
