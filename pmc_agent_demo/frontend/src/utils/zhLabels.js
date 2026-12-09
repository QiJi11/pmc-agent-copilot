/** 全站业务状态、角色、产线与操作日志中文映射 */

export const APPROVAL_STATUS_ZH = {
  WAITING_APPROVAL: '待主管审批',
  APPROVED: '已批准',
  EXECUTED: '已批准执行',
  REJECTED: '已驳回',
};

export const RISK_STATUS_ZH = {
  READY: '齐套可排',
  AT_RISK_DELAY: '交期紧张',
  BLOCKED_SHORTAGE: '缺料阻断',
};

export const ROLE_ZH = {
  pmc_manager: '计划主管',
  planner_assistant: '跟单员',
  viewer: '只读查看',
  system: '系统',
};

export const LINE_ZH = {
  'LINE-A': '开料A线',
  'LINE-B': '组装B线',
};

export const OUTCOME_ZH = {
  SUCCESS: '成功',
  DENIED: '已拦截',
  WARN: '提醒',
};

export const ACTION_ZH = {
  SANDBOX_INIT: '初始化演示数据',
  SANDBOX_RESET: '恢复初始演示数据',
  CREATE_URGE_CARD: '生成催料审批单',
  CREATE_RUSH_CARD: '生成插单审批单',
  CARD_APPROVE: '审批通过请求',
  CARD_APPROVE_EXECUTED: '批准并执行落盘',
  CARD_REJECT: '驳回审批单',
  EXCEL_UPDATE_QTY: '修改仓库库存',
  EXCEL_UPLOAD_REPLACE: '导入覆盖库存表',
  INJECT_SUPPLIER_DELAY: '录入供应商延期',
  ERP_CREATE_ORDER: '新建生产工单',
  ERP_UPDATE_ORDER: '修改生产工单',
  ERP_DELETE_ORDER: '删除生产工单',
  UPDATE_LLM_CONFIG: '调整助手配置',
};

export function mapRiskStatus(status) {
  return RISK_STATUS_ZH[status] || status || '-';
}

export function mapApprovalStatus(status) {
  return APPROVAL_STATUS_ZH[status] || status || '-';
}

export function mapRole(role) {
  return ROLE_ZH[role] || role || '-';
}

export function mapLine(lineId) {
  return LINE_ZH[lineId] || lineId || '-';
}

export function mapOutcome(outcome) {
  return OUTCOME_ZH[outcome] || outcome || '-';
}

export function mapAction(action) {
  return ACTION_ZH[action] || action || '-';
}

export function humanizeText(text) {
  let out = String(text || '');
  out = out
    .replaceAll('OrderRiskStatus.BLOCKED_SHORTAGE', '缺料阻断')
    .replaceAll('OrderRiskStatus.AT_RISK_DELAY', '交期紧张')
    .replaceAll('OrderRiskStatus.READY', '齐套可排')
    .replaceAll('BLOCKED_SHORTAGE', '缺料阻断')
    .replaceAll('AT_RISK_DELAY', '交期紧张')
    .replace(/\bREADY\b/g, '齐套可排')
    .replace(/\bWAITING_APPROVAL\b/g, '待主管审批')
    .replace(/\bEXECUTED\b/g, '已批准执行')
    .replace(/\bREJECTED\b/g, '已驳回')
    .replace(/LINE-A/g, '开料A线')
    .replace(/LINE-B/g, '组装B线')
    .replace(/\bERP\b/g, '生产订单系统')
    .replace(/\bHITL\b/g, '人工审批')
    .replace(/\bATP\b/g, '齐套')
    .replace(/Excel/gi, '库存台账')
    .replace(/\bPMC 主管\b/g, '计划主管')
    .replace(/\bPMC\b/g, '计划');
  return out;
}
