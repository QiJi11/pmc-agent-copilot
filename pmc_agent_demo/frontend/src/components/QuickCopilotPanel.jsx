import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Input,
  Space,
  Tabs,
  Tag,
  Typography,
  message as antdMessage,
} from 'antd';
import {
  AuditOutlined,
  ClearOutlined,
  DownOutlined,
  FullscreenOutlined,
  LoadingOutlined,
  RobotOutlined,
  SendOutlined,
  UpOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { streamAgent } from '../api.js';
import { extractQuickActions, renderFormattedReply } from '../utils/formatText.jsx';
import { humanizeText } from '../utils/zhLabels.js';
import OrderDraftFormCard from './OrderDraftFormCard.jsx';

const { Text } = Typography;

const MINI_CHIPS = [
  { label: '早班巡检汇报', prompt: '做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。' },
  { label: '30套衣柜插单评估', prompt: '广州客户紧急插单30套衣柜，2026-12-09交货能不能排？请试算并提交审批。' },
  { label: '核查 B2026-1208 缺料', prompt: '逐行溯源批次 B2026-1208 缺什么料、对应仓库第几行？' },
];

export default function QuickCopilotPanel({
  role,
  approvals,
  llmConfig,
  quotaStatus,
  chatMessages,
  setChatMessages,
  onClearChat,
  onNavigate,
  onRefreshAll,
  onCollapse,
  compactHeight = 335,
  autoCollapseIdle = false,
}) {
  const [localMessages, setLocalMessages] = useState([
    {
      id: 'init',
      role: 'assistant',
      text: '你好，我是车间计划助手。点上方快捷问题或直接输入你想查的订单、物料和插单需求即可。',
    },
  ]);
  const messages = chatMessages || localMessages;
  const setMessages = setChatMessages || setLocalMessages;
  const realMessages = useMemo(
    () => (messages || []).filter((m) => m.id !== 'init' && m.id !== 'welcome'),
    [messages],
  );
  const hasConversation = realMessages.length > 0;
  const [chatExpanded, setChatExpanded] = useState(() => !autoCollapseIdle || hasConversation);
  const [inputVal, setInputVal] = useState('');
  const [streaming, setStreaming] = useState(false);
  const scrollRef = useRef(null);
  const abortRef = useRef(null);
  const streamingRef = useRef(false);
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const prevRealCountRef = useRef(realMessages.length);
  const prevMsgLenRef = useRef((messages || []).length);

  const maxChars = quotaStatus?.limits?.max_input_chars || 500;
  const waitingCards = useMemo(
    () => (approvals || []).filter((c) => c.status === 'WAITING_APPROVAL'),
    [approvals],
  );

  useEffect(() => () => {
    abortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (realMessages.length > prevRealCountRef.current) {
      setChatExpanded(true);
    }
    prevRealCountRef.current = realMessages.length;
  }, [realMessages.length]);

  useEffect(() => {
    const curLen = (messages || []).length;
    if (scrollRef.current && (streaming || curLen > prevMsgLenRef.current)) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
    prevMsgLenRef.current = curLen;
  }, [messages, streaming, chatExpanded]);

  const handleClearChat = () => {
    if (onClearChat) {
      onClearChat();
    } else {
      setMessages((prev) => prev.slice(0, 1));
    }
    if (autoCollapseIdle) {
      setChatExpanded(false);
    }
  };

  const showChatBody = !autoCollapseIdle || chatExpanded;

  const sendPrompt = async (promptText) => {
    const trimmed = String(promptText || '').trim().slice(0, maxChars);
    if (!trimmed || streamingRef.current) return;
    setChatExpanded(true);

    const historyPayload = (messagesRef.current || [])
      .filter((m) => m.id !== 'init' && m.id !== 'welcome')
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.text }));

    const userMsg = { id: `u-${Date.now()}`, role: 'user', text: trimmed };
    const assistantId = `a-${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      userMsg,
      {
        id: assistantId,
        role: 'assistant',
        text: '',
        statusText: '正在核查订单与库存，请稍候...',
        approvalCard: null,
        draftForm: null,
        draftSubmitted: null,
        loading: true,
      },
    ]);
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

  const renderStatusStrip = () => {
    const provider = llmConfig?.llm_provider || quotaStatus?.llm_provider || 'deterministic';
    const isDegraded = Boolean(quotaStatus?.degraded_mode);
    const isLive = provider !== 'deterministic' && !isDegraded;
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 6,
          flexWrap: 'wrap',
          padding: '6px 8px',
          background: isLive ? '#f6ffed' : '#fffbe6',
          border: `1px solid ${isLive ? '#b7eb8f' : '#ffe58f'}`,
          borderRadius: 6,
          fontSize: 12,
          marginBottom: 8,
        }}
      >
        <Space size={4}>
          <Badge status={isLive ? 'processing' : 'warning'} />
          <Text strong style={{ fontSize: 12 }}>
            {isLive ? '智能助手在线' : '基础演示模式'}
          </Text>
        </Space>
        {quotaStatus && provider !== 'deterministic' && (
          <Tag color={isDegraded ? 'orange' : 'green'} style={{ margin: 0 }}>
            今日余 {quotaStatus.visitor_calls_remaining}/{quotaStatus.visitor_calls_limit} 次
          </Tag>
        )}
      </div>
    );
  };

  return (
    <Card
      size="small"
      styles={{ body: { padding: '8px 12px 12px' } }}
      title={
        <Space size={6}>
          <RobotOutlined style={{ color: '#1677ff' }} />
          <span>智能助手</span>
        </Space>
      }
      extra={
        <Space size={4}>
          <Button size="small" type="link" icon={<FullscreenOutlined />} onClick={() => onNavigate('agent')}>
            全屏对话
          </Button>
          {onCollapse && (
            <Button size="small" onClick={onCollapse}>
              收起
            </Button>
          )}
        </Space>
      }
    >
      <Tabs
        size="small"
        defaultActiveKey="copilot"
        items={[
          {
            key: 'copilot',
            label: '智能对话',
            children: (
              <div>
                {renderStatusStrip()}
                <Space wrap size={[6, 6]} style={{ marginBottom: showChatBody ? 8 : 6 }}>
                  {MINI_CHIPS.map((c) => (
                    <Tag
                      key={c.label}
                      color="blue"
                      style={{ cursor: 'pointer', margin: 0 }}
                      onClick={() => sendPrompt(c.prompt)}
                    >
                      {c.label}
                    </Tag>
                  ))}
                </Space>

                {autoCollapseIdle && hasConversation && !chatExpanded && (
                  <div style={{ marginBottom: 6 }}>
                    <Button
                      size="small"
                      type="link"
                      icon={<DownOutlined />}
                      style={{ padding: 0, height: 'auto', fontSize: 12 }}
                      onClick={() => setChatExpanded(true)}
                    >
                      展开最近 {realMessages.length} 条对话
                    </Button>
                  </div>
                )}

                {autoCollapseIdle && chatExpanded && (
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      marginBottom: 4,
                    }}
                  >
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      对话区已向下展开
                    </Text>
                    <Space size={4}>
                      <Button
                        size="small"
                        type="text"
                        icon={<UpOutlined />}
                        style={{ fontSize: 12, paddingInline: 6 }}
                        onClick={() => setChatExpanded(false)}
                      >
                        收起对话
                      </Button>
                      <Button
                        size="small"
                        type="text"
                        icon={<ClearOutlined />}
                        style={{ fontSize: 12, paddingInline: 6 }}
                        onClick={handleClearChat}
                      >
                        清空
                      </Button>
                    </Space>
                  </div>
                )}

                {showChatBody && (
                  <div
                    ref={scrollRef}
                    style={{
                      ...(autoCollapseIdle
                        ? { minHeight: 160, maxHeight: 'min(540px, max(240px, calc(100vh - 300px)))' }
                        : { height: compactHeight }),
                      overflowY: 'auto',
                      background: '#fafafa',
                      border: '1px solid #f0f0f0',
                      borderRadius: 8,
                      padding: 10,
                      marginBottom: 8,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                    }}
                  >
                    {messages.map((m) => (
                    <div
                      key={m.id}
                      style={{
                        alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
                        maxWidth: m.role === 'user' ? '88%' : '100%',
                        width: m.role === 'assistant' ? '100%' : 'auto',
                        background: m.role === 'user' ? '#1677ff' : '#ffffff',
                        color: m.role === 'user' ? '#ffffff' : 'rgba(0,0,0,0.88)',
                        border: m.role === 'user' ? 'none' : '1px solid #e8e8e8',
                        borderRadius: 8,
                        padding: '8px 10px',
                        fontSize: 12.5,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                        <Space size={4}>
                          {m.role === 'user' ? <UserOutlined /> : <RobotOutlined style={{ color: '#1677ff' }} />}
                          <Text strong style={{ fontSize: 11.5, color: m.role === 'user' ? '#fff' : undefined }}>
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
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {m.statusText || '正在核查订单与库存，请稍候...'}
                        </Text>
                      ) : null}

                      {m.draftForm && (
                        <OrderDraftFormCard
                          compact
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

                      {(m.approvalCard || (m.role === 'assistant' && m.id !== 'init' && m.id !== 'welcome' && !m.loading && m.text)) && (() => {
                        const quickLinks =
                          m.role === 'assistant' && m.id !== 'init' && m.id !== 'welcome' && !m.loading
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
                          <Space wrap size={[4, 4]} style={{ marginTop: 6 }}>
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
                )}

                <Space.Compact style={{ width: '100%', marginTop: showChatBody ? 0 : 2 }}>
                  <Input
                    value={inputVal}
                    maxLength={maxChars}
                    showCount
                    disabled={streaming}
                    onChange={(e) => setInputVal(e.target.value)}
                    onPressEnter={() => {
                      const val = inputVal;
                      setInputVal('');
                      sendPrompt(val);
                    }}
                    placeholder={`问急单或查缺料（限${maxChars}字）`}
                  />
                  <Button
                    type="primary"
                    icon={<SendOutlined />}
                    loading={streaming}
                    onClick={() => {
                      const val = inputVal;
                      setInputVal('');
                      sendPrompt(val);
                    }}
                  >
                    发送
                  </Button>
                </Space.Compact>
              </div>
            ),
          },
          {
            key: 'hitl',
            label: (
              <Space size={4}>
                <AuditOutlined />
                <span>待主管审批</span>
                {waitingCards.length > 0 && <Badge count={waitingCards.length} size="small" />}
              </Space>
            ),
            children: (
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                {waitingCards.length === 0 ? (
                  <Alert
                    type="info"
                    showIcon
                    message="暂无待审批单据"
                    description="可通过早班巡检、插单评估或预警表「催料」按钮生成待审批单。"
                  />
                ) : (
                  waitingCards.map((c) => (
                    <Card key={c.card_id} size="small" title={c.title} extra={<Tag color="gold">待主管审批</Tag>}>
                      <Text type="secondary" style={{ fontSize: 12 }}>{humanizeText(c.summary)}</Text>
                      <div style={{ marginTop: 8 }}>
                        <Button size="small" type="primary" block onClick={() => onNavigate('approvals')}>
                          去审批中心处理
                        </Button>
                      </div>
                    </Card>
                  ))
                )}
              </Space>
            ),
          },
        ]}
      />
    </Card>
  );
}
