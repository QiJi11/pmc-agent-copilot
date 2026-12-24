# PMC Agent Copilot — 离散制造业缺料预警与紧急插单评估工作台

面向定制家居与离散制造工厂生产计划（PMC）场景的智能体系统：打通 **ERP SQLite 工单库**、**真实仓库 Excel 台账（`.xlsx`）** 与 **采购在途/通知群异常流** 三座数据孤岛，实现「缺料风险实时预警、急单产能齐套试算、关键动作不越权替代、主管审批闭环、私有化一键部署」。

- **技术栈**：`React 18` + `Vite 6` + `Ant Design 5` + `ECharts 5` ｜ `Python 3.12` + `FastAPI` + `Uvicorn` + `Pydantic v2` + `openpyxl` + `SQLite`

---

## 1. 系统架构与数据流

```mermaid
flowchart LR
    subgraph Silos["三源异构数据孤岛"]
        S1["ERP SQLite 工单与 BOM"]
        S2["仓库 Excel 库存台账 (.xlsx)"]
        S3["采购在途与异常消息流"]
    end

    S1 --> MRP["MRP 缺料齐套 & 插单产能试算引擎"]
    S2 --> MRP
    S3 --> MRP

    MRP --> RT["Agent Runtime & 3-Mode LLM Router (Deterministic / Ollama / OpenAI-Compat)"]
    RT -->|"生成催料/插单草稿 (不直接越权生效)"| RBAC["RBAC 角色鉴权 & 主管审批闭环"]
    RBAC -->|"审批落盘 & 回写台账"| API["FastAPI + Uvicorn (SSE 流式推送)"]
    API --> UI["React 18 + Ant Design 5 + ECharts 5 (PC / Mobile)"]
```

---

## 2. 核心工程亮点

| 模块 | 工程实现细节 |
| --- | --- |
| **三源数据孤岛打通** | 联合解析 SQLite 工单 BOM、基于 `openpyxl` 实时读写的真实 `.xlsx` 仓库台账，以及非结构化微信/群异常来料延误消息，消除人工对表误差。 |
| **确定性 MRP 计算内核** | 不把数字算术交给大模型幻觉：物料净缺口、在途时间线缓冲、开料 A 线 / 组装 B 线三日工时负荷均由确定性引擎实时重算。 |
| **Human-in-the-loop 审批** | 遵循「AI 只做信息补齐与草稿拟定，关键决策由人拍板」原则；跟单员发起催料/插单提案生成审批卡，必须经计划主管角色（RBAC 校验）批准后才允许生效执行。 |
| **真 `.xlsx` 在线交互与校验** | 支持在线修改库存并写回 `.xlsx`，提供台账下载与上传校验（大小/格式防护），修改后大盘、缺料红灯与甘特/柱状图联动重算。 |
| **三模 LLM 热切换与降级** | 内置 `deterministic`（零依赖本地推理）、`ollama`（内网私有大模型）、`openai_compat`（云端 API）三模路由；外网/接口超时自动无缝降级到本地引擎保障不断服。 |
| **单访客沙箱与配额保护** | 公网环境按访客 Cookie 隔离独立演示工作区，修改库存、模拟来料延误、跑全厂巡检互不干扰；内置每分钟滑动限流与每日调用配额保护。 |

---

## 3. 界面预览

<table>
  <tr>
    <td width="50%">
      <strong>PMC 指挥总览与实时齐套大盘</strong><br/>
      <img src="docs/assets/pmc-dashboard.png" alt="PMC Dashboard" />
    </td>
    <td width="50%">
      <strong>早班全厂巡检 & AI 决策助手</strong><br/>
      <img src="docs/assets/pmc-agent-workbench.png" alt="PMC Agent Workbench" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <strong>移动端指挥总览适配</strong><br/>
      <img src="docs/assets/pmc-mobile-dash.png" alt="PMC Mobile Dashboard" width="260" />
    </td>
    <td width="50%">
      <strong>移动端 AI 决策对话适配</strong><br/>
      <img src="docs/assets/pmc-mobile-agent.png" alt="PMC Mobile Agent" width="260" />
    </td>
  </tr>
</table>

---

## 4. 一分钟本地启动与部署

### 方式一：本地 Python 启动（安装依赖后，确定性模式无需外部模型或密钥）

使用 Python 3.12，在仓库根目录执行。首次安装依赖通常需要网络；仓库已包含前端构建产物，体验界面无需另装 Node.js。

Linux / macOS：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
LLM_PROVIDER=deterministic python -m uvicorn pmc_agent_demo.server:app --host 127.0.0.1 --port 8088
```

Windows PowerShell（无需修改全局脚本执行策略）：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:LLM_PROVIDER = 'deterministic'
.\.venv\Scripts\python.exe -m uvicorn pmc_agent_demo.server:app --host 127.0.0.1 --port 8088
```

浏览器打开：`http://127.0.0.1:8088`，也可访问 `http://127.0.0.1:8088/api/health` 检查后端健康状态。

直接启动 Python 时，运行配置从进程环境变量读取，不会自动加载 `.env`；需要调整 `LLM_PROVIDER` 等设置时请在启动前设置环境变量。下面的 Compose 方式才使用 `.env` 做变量替换。

### 方式二：Docker Compose 一键私有化部署（支持挂载本地 Ollama）

```bash
cp .env.example .env
docker compose up -d --build
# 如需连同本地 Ollama 私有大模型容器一起拉起：
# docker compose --profile local-llm up -d --build
```

### 方式三：前端开发调试（可选）

```bash
cd pmc_agent_demo/frontend
npm ci
npm run dev       # 本地热更新 (5173)
npm run build     # 编译输出至 ../static/dist
```

### 运行完整自动化测试

```bash
python -m pytest -v pmc_agent_demo/tests/test_pmc_agent.py
```

---

## License

[MIT](LICENSE)
