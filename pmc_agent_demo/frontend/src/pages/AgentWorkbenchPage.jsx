import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Col,
  Input,
  List,
  Progress,
  Row,
  Space,
  Tag,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  ClearOutlined,
  LoadingOutlined,
  QuestionCircleOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { streamAgent } from '../api.js';
import { extractQuickActions, renderFormattedReply } from '../utils/formatText.jsx';
import OrderDraftFormCard from '../components/OrderDraftFormCard.jsx';

const { Text } = Typography;

const QUICK_PROMPTS = [
  '广州客户紧急插单30套衣柜，2026-12-09交货能不能排？请试算并提交审批。',
  '做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。',
  '帮我解析这段微信通知并评估影响：丰林木业李厂长说18mm多层板高速封路预计晚到2天。',
  '查一下仓库台账里哪些物料库存偏低，再对比开料A线和组装B线未来3天产能。',
  '逐行查一下 B2026-1208 缺什么料、对应库存表第几行？',
];

export default function AgentWorkbenchPage({
  isMobile = false,
  role,
  llmConfig,
  quotaStatus,
  chatMessages,
  setChatMessages,
  onClearChat,
  pendingPrompt,
  onClearPendingPrompt,
  onRefreshAll,
  onNavigate,
}) {
  const [localMessages, setLocalMessages] = useState([
    {
      id: 'welcome',
      role: 'assistant',
      text: '你好，我是车间计划助手。你可以直接问我今天订单的齐套情况、缺料批次、产线负荷或紧急插单评估。',
    },
  ]);
  const messages = chatMessages || localMessages;
  const setMessages = setChatMessages || setLocalMessages;
  const [inputVal, setInputVal] = useState('');
  const [streaming, setStreaming] = useState(false);
  const scrollRef = useRef(null);
  const abortRef = useRef(null);
  const streamingRef = useRef(false);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const maxInputChars = quotaStatus?.limits?.max_input_chars || 500;

  useEffect(() => () => {
    abortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  const runPrompt = async (text) => {
    const trimmed = (text || '').trim().slice(0, maxInputChars);
    if (!trimmed || streamingRef.current) return;

    const historyPayload = (messagesRef.current || [])
      .filter((m) => m.id !== 'welcome' && m.id !== 'init')
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.text }));

    const userMsg = { id: `u-${Date.now()}`, role: 'user', text: trimmed };
    const assistantId = `a-${Date.now()}`;
    const initAssistant = {
      id: assistantId,
      role: 'assistant',
      text: '',
      statusText: '正在核查订单与库存，请稍候...',
      approvalCard: null,
      draftForm: null,
      draftSubmitted: null,
      loading: true,
    };

    setMessages((prev) => [...prev, userMsg, initAssistant]);
    const controller = new AbortController();
    abortRef.current = controller;
    streamingRef.current = true;
    setStreaming(true);

    const patchAssistant = (updater) => {
      setMessages((prev) => prev.map((m) => (m.id === assistantId ? updater(m) : m)));
    };

    try {
      await streamAgent(trimmed, historyPayload, role, (evt) => {
        if (evt.type === 'status') {
          patchAssistant((m) => ({ ...m, statusText: evt.text || m.statusText }));
        } else if (evt.type === 'reply_delta') {
          patchAssistant((m) => ({
            ...m,
            text: (m.text || '') + (evt.delta || ''),
            loading: true,
          }));
        } else if (evt.type === 'approval_card') {
          patchAssistant((m) => ({ ...m, approvalCard: evt.card }));
          Promise.resolve(onRefreshAll()).catch(() => {});
        } else if (evt.type === 'order_draft_form') {
          patchAssistant((m) => ({ ...m, draftForm: evt.form }));
        } else if (evt.type === 'reply') {
          patchAssistant((m) => ({ ...m, text: evt.text, loading: false, statusText: '' }));
        } else if (evt.type === 'done') {
          patchAssistant((m) => ({
            ...m,
            loading: false,
            statusText: '',
            text: (m.text || '').trim() ? m.text : '已完成核查，暂无更多需要补充的内容。',
          }));
        }
      }, { signal: controller.signal });
      await onRefreshAll();
    } catch (err) {
      if (err?.name === 'AbortError') {
        return;
      }
      patchAssistant((m) => ({ ...m, text: `请求失败：${err.message}`, loading: false, statusText: '' }));
      antdMessage.error(err.message);
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      streamingRef.current = false;
      setStreaming(false);
    }
  };

  useEffect(() => {
    if (pendingPrompt) {
      const p = pendingPrompt;
      onClearPendingPrompt();
      runPrompt(p);
    }
  }, [pendingPrompt]);

  const isLiveMode = (llmConfig?.llm_provider || 'deterministic') !== 'deterministic' && !quotaStatus?.degraded_mode;

  return (
    <Row gutter={[14, 14]} align="top">
      <Col xs={24} lg={17} xl={18}>
        <Card
          title={
            <Space>
              <RobotOutlined style={{ color: '#1677ff' }} />
              <span>智能助手对话</span>
            </Space>
          }
          extra={
            <Button
              size="small"
              icon={<ClearOutlined />}
              onClick={() => (onClearChat ? onClearChat() : setMessages((prev) => prev.slice(0, 1)))}
            >
              清空对话
            </Button>
          }
        >
          <div className="pmc-quick-strip" style={{ marginBottom: 8 }}>
            {QUICK_PROMPTS.map((q) => (
              <Tag
                key={q}
                color="blue"
                style={{ cursor: 'pointer', margin: 0, flexShrink: 0 }}
                onClick={() => runPrompt(q)}
              >
                {q.length > 26 ? `${q.slice(0, 26)}...` : q}
              </Tag>
            ))}
          </div>

          <div
            ref={scrollRef}
            style={{
              height: isMobile ? 'clamp(210px, calc(100dvh - 305px), 460px)' : 560,
              overflowY: 'auto',
              background: '#fafafa',
              border: '1px solid #f0f0f0',
              borderRadius: 8,
              padding: 12,
              marginBottom: 12,
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
            }}
          >
            {messages.map((m) => (
              <div
                key={m.id}
                style={{
                  alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                  maxWidth: m.role === 'user' ? '82%' : '100%',
                  width: m.role === 'assistant' ? '100%' : 'auto',
                  background: m.role === 'user' ? '#1677ff' : '#ffffff',
                  color: m.role === 'user' ? '#ffffff' : 'rgba(0,0,0,0.88)',
                  border: m.role === 'user' ? 'none' : '1px solid #e8e8e8',
                  borderRadius: 8,
                  padding: '10px 12px',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <Space size={6}>
                    {m.role === 'user' ? <UserOutlined /> : <RobotOutlined style={{ color: '#1677ff' }} />}
                    <Text strong style={{ color: m.role === 'user' ? '#fff' : undefined, fontSize: 12 }}>
                      {m.role === 'user' ? '我' : '计划助手'}
                    </Text>
                    {m.loading && <LoadingOutlined style={{ color: '#1677ff' }} />}
                  </Space>
                </div>

                {m.text ? (
                  <div className="agent-bubble-pre">
                    {renderFormattedReply(m.text, {
                      trailingNode: m.loading ? <span className="pmc-stream-cursor" /> : null,
                      onNavigate,
                      interactive: m.role === 'assistant' && !m.loading,
                    })}
                  </div>
                ) : m.loading ? (
                  <Text type="secondary" style={{ fontSize: 13 }}>
                    {m.statusText || '正在核查订单与库存，请稍候...'}
                  </Text>
                ) : null}

                {m.draftForm && (
                  <OrderDraftFormCard
                    form={m.draftForm}
                    role={role}
                    submitted={m.draftSubmitted}
                    onSubmitted={(res) =>
                      setMessages((prev) =>
                        prev.map((item) => (item.id === m.id ? { ...item, draftSubmitted: res } : item)),
                      )
                    }
                    onRefreshAll={onRefreshAll}
                    onNavigate={onNavigate}
                  />
                )}

                {(m.approvalCard || (m.role === 'assistant' && m.id !== 'welcome' && m.id !== 'init' && !m.loading && m.text)) && (() => {
                  const quickLinks =
                    m.role === 'assistant' && m.id !== 'welcome' && m.id !== 'init' && !m.loading
                      ? extractQuickActions(m.text).filter(
                          (q) =>
                            !(m.approvalCard && q.focus?.type === 'card' && q.focus?.value === m.approvalCard.card_id) &&
                            !(
                              m.draftSubmitted?.approval_card &&
                              q.focus?.type === 'card' &&
                              q.focus?.value === m.draftSubmitted.approval_card.card_id
                            ) &&
                            !(m.draftForm && q.focus?.type === 'order' && q.focus?.value === m.draftForm.values?.order_id) &&
                            !(
                              m.draftSubmitted?.order &&
                              q.focus?.type === 'order' &&
                              q.focus?.value === m.draftSubmitted.order.order_id
                            ),
                        )
                      : [];
                  if (!m.approvalCard && quickLinks.length === 0) return null;
                  return (
                    <Space wrap size={[6, 6]} style={{ marginTop: 8 }}>
                      {m.approvalCard && (
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          onClick={() =>
                            onNavigate('approvals', {
                              type: 'card',
                              value: m.approvalCard.card_id,
                              label: `审批单 ${m.approvalCard.card_id}`,
                            })
                          }
                        >
                          查看生成的审批单 ({m.approvalCard.card_id})
                        </Button>
                      )}
                      {quickLinks.map((q) => (
                        <Button key={q.key} size="small" onClick={() => onNavigate(q.page, q.focus)}>
                          {q.label} ↗
                        </Button>
                      ))}
                    </Space>
                  );
                })()}
              </div>
            ))}
          </div>

          <Space.Compact style={{ width: '100%' }}>
            <Input
              value={inputVal}
              maxLength={maxInputChars}
              showCount
              onChange={(e) => setInputVal(e.target.value)}
              onPressEnter={() => {
                const v = inputVal;
                setInputVal('');
                runPrompt(v);
              }}
              placeholder={`输入问题（限 ${maxInputChars} 字，例如：紧急插单 20 套橱柜下周交货行不行）`}
              disabled={streaming}
            />
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={streaming}
              onClick={() => {
                const v = inputVal;
                setInputVal('');
                runPrompt(v);
              }}
            >
              发送
            </Button>
          </Space.Compact>
        </Card>
      </Col>

      <Col xs={24} lg={7} xl={6}>
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <Card
            size="small"
            title={
              <Space>
                <SafetyCertificateOutlined style={{ color: '#52c41a' }} />
                <span>今日对话额度</span>
              </Space>
            }
          >
            <Alert
              type={isLiveMode ? 'success' : 'info'}
              showIcon
              style={{ marginBottom: 10 }}
              message={isLiveMode ? '智能对话服务正常可用' : '当前处于基础演示模式'}
              description="所有涉及发单催料、插单排产的建议都只生成草稿，须经计划主管确认后才会真正生效。"
            />

            {quotaStatus && (
              <Space direction="vertical" size={10} style={{ width: '100%' }}>
                <div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                    <span>您今日剩余对话次数（每分钟限 {quotaStatus.ip_per_minute_limit} 次）</span>
                    <Text strong>{quotaStatus.visitor_calls_remaining} / {quotaStatus.visitor_calls_limit} 次</Text>
                  </div>
                  <Progress
                    size="small"
                    percent={Math.min(100, Math.round((quotaStatus.visitor_calls_used / Math.max(1, quotaStatus.visitor_calls_limit)) * 100))}
                    status={quotaStatus.visitor_calls_remaining <= 0 ? 'exception' : 'active'}
                  />
                </div>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  如当天次数用完，系统仍会自动切换本地计算模式，不影响您继续查单与演示。
                </Text>
              </Space>
            )}
          </Card>

          <Card
            size="small"
            title={
              <Space>
                <QuestionCircleOutlined style={{ color: '#1677ff' }} />
                <span>常用业务问法示例</span>
              </Space>
            }
          >
            <List
              size="small"
              dataSource={[
                { title: '早班全厂巡检', q: QUICK_PROMPTS[1] },
                { title: '紧急插单评估', q: QUICK_PROMPTS[0] },
                { title: '查单个批次缺料', q: QUICK_PROMPTS[4] },
                { title: '查库存与产线负荷', q: QUICK_PROMPTS[3] },
                { title: '解析来料晚到微信', q: QUICK_PROMPTS[2] },
              ]}
              renderItem={(item) => (
                <List.Item
                  actions={[
                    <Button key="ask" size="small" type="link" onClick={() => runPrompt(item.q)}>
                      问一句
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={<Text strong style={{ fontSize: 13 }}>{item.title}</Text>}
                    description={<Text type="secondary" style={{ fontSize: 12 }}>{item.q}</Text>}
                  />
                </List.Item>
              )}
            />
          </Card>
        </Space>
      </Col>
    </Row>
  );
}
