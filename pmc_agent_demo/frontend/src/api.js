/** 统一后端 API 客户端与 SSE 流式多步 Agent 读取器（相对路径适配子目录挂载） */

export function resolveApiUrl(url) {
  if (typeof url === 'string' && url.startsWith('/')) {
    return `.${url}`;
  }
  return url;
}

export async function apiFetch(url, options = {}, role = 'planner_assistant') {
  const headers = new Headers(options.headers || {});
  headers.set('X-PMC-Role', role);
  if (!(options.body instanceof FormData) && options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const resp = await fetch(resolveApiUrl(url), {
    ...options,
    headers,
    credentials: 'same-origin',
  });
  const contentType = resp.headers.get('content-type') || '';
  const data = contentType.includes('application/json') ? await resp.json() : await resp.text();
  if (!resp.ok) {
    const msg = typeof data === 'object' && data && data.detail ? data.detail : `请求失败 (${resp.status})`;
    const err = new Error(msg);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export async function streamAgent(message, history, role, onEvent, options = {}) {
  const resp = await fetch(resolveApiUrl('/api/agent/stream'), {
    method: 'POST',
    credentials: 'same-origin',
    signal: options.signal,
    headers: {
      'Content-Type': 'application/json',
      'X-PMC-Role': role,
    },
    body: JSON.stringify({ message, history, max_steps: 6 }),
  });

  if (!resp.ok || !resp.body) {
    let msg = `流式接口请求失败 (${resp.status})`;
    try {
      const errJson = await resp.json();
      if (errJson?.detail) msg = errJson.detail;
    } catch (_) {
      /* ignore */
    }
    throw new Error(msg);
  }

  const dispatchFrame = (chunk) => {
    for (const line of chunk.split(/\r?\n/)) {
      if (line.startsWith('data:')) {
        const raw = line.slice(5).trim();
        if (!raw) continue;
        try {
          const evt = JSON.parse(raw);
          onEvent(evt);
        } catch (_) {
          /* ignore malformed chunk */
        }
      }
    }
  };

  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split(/\r?\n\r?\n/);
    buffer = chunks.pop() || '';
    for (const chunk of chunks) {
      dispatchFrame(chunk);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) {
    for (const chunk of buffer.split(/\r?\n\r?\n/)) {
      if (chunk.trim()) dispatchFrame(chunk);
    }
  }
}
