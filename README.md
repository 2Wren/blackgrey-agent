# 黑灰产情报分析 Agent（Bytedance AI全栈挑战赛课题）

黑灰产情报分析 Agent 是一个面向企业外部风险监测的 LLM-first Agent Harness 系统。它把分散在运营上传、小红书、闲鱼、RSS/Atom 等来源中的情报线索，自动转化为可追溯的风险报告、证据链和结构化实体库。

项目的核心目标不是做一个固定流程看板，而是交付一个“会自主行动的情报分析师”：用户用自然语言提出问题，Agent 根据目标、证据新鲜度和工具结果，自主选择采集、清洗、分类、实体抽取、线索聚合和研判工具，并把结论和证据沉淀为历史研判。

> 合法边界：本项目只处理公开页面、RSS/Atom、运营上传数据，以及用户合法提供的 Cookie / browser storage state。不绕过登录、验证码、权限控制，不做签名逆向或平台风控规避；没有合法输入时会明确失败或报告证据不足。

## 核心能力

- **LLM-first Agent Harness**：LLM 不是只负责总结文本，而是在 harness 中逐步决定下一步调用哪个工具。
- **可插拔数据源**：当前暴露 `manual_upload`、`rss`、`xhs`、`goofish` 四类合法数据源，便于继续扩展。
- **证据新鲜度判断**：默认 24 小时内证据才算新鲜，可通过环境变量调整。
- **采集到研判的闭环**：采集 raw -> 清洗去重 -> 风险分类 -> 实体抽取 -> 线索聚合 -> 报告落库。
- **实体与线索绑定**：实体不是单独堆列表，而是绑定到具体样本和线索证据链。
- **截图证据支持**：浏览器态采集和图片上传可保存截图 / 图片证据，并绑定到风险样本。
- **多轮对话历史**：同一轮对话复用同一个 `run_id`，历史报告会更新而不是拆成多条碎片。
- **Fallback Reasoner**：未配置 LLM 或 LLM 失败时，系统仍可使用稳定兜底 reasoner 完成端到端流程。

## Agent Harness 设计

系统把每个能力封装为工具，由 Reasoner 在每一步选择动作。Harness 负责执行、校验、记录、去重保护、强制收束和持久化。

```text
用户问题
  -> classify_user_intent       识别目标、关键词、平台、风险场景
  -> inspect_evidence_state     检查证据库覆盖、新鲜度和未处理 raw
  -> search_memory              检索样本、线索、实体
  -> collect_*                  必要时调用合法数据源采集
  -> process_pipeline           清洗、去重、风险分类
  -> extract_entities_with_llm  抽取链接、账号、资产、价格、黑话等实体
  -> aggregate_leads            聚合风险线索
  -> judge_risk_with_llm        复杂语义研判，可选
  -> write_risk_report          生成结构化报告和引用证据
  -> persist_findings           持久化研判结果
```

关键约束写在 [backend/blackgrey_agent/agent/prompts.py](backend/blackgrey_agent/agent/prompts.py)：

- 每次只做一个工具调用决策或 final。
- 只能基于工具 observation 里的证据作答。
- 证据不足时必须明确说明。
- 不能编造样本、线索、账号、链接、群组、工具或实体。
- 不做登录绕过、验证码绕过、签名逆向、权限绕过或平台风控规避。

## 演示

![核心演示流程](docs/assets/demo/demo.gif)

### 1. 对话驱动的 Agent Loop

用户直接提出“有没有关于 TRAE 的相关线索？”，Agent 在对话中展示计划与工具流，并在右侧沉淀历史研判。

![对话与工具流](docs/assets/screenshots/01-chat-agent-loop.jpg)

### 2. 结构化风险报告

报告页聚合风险等级、研判结论、统计指标、风险分类、引用证据、趋势信号和建议动作。

![结构化风险报告](docs/assets/screenshots/02-risk-report.jpg)

### 3. 线索-样本-实体证据链

证据页按“线索 -> 样本 -> 绑定实体”组织证据，避免实体和样本孤立展示。

![线索证据链](docs/assets/screenshots/03-evidence-chain.png)

### 4. 数据源、授权和临时采集

配置页用于维护业务上下文、平台授权、临时采集和已配置数据源。小红书 / 闲鱼支持关键词采集，但必须使用合法登录态或 Cookie。

![数据源和授权配置](docs/assets/screenshots/04-source-config-auth.png)

### 5. 历史研判侧栏

历史研判独立为右侧边栏，类似 AI 对话历史。一次多轮对话会统一更新同一个历史记录。

![历史研判侧栏](docs/assets/screenshots/05-history-sidebar.png)

界面展示视频文件同时提供：

- [demo.mp4](docs/assets/demo/demo.mp4)
- [demo.gif](docs/assets/demo/demo.gif)



## 系统结构

```text
blackgrey-agent
├── backend/
│   ├── main.py                         FastAPI API 与静态资源入口
│   └── blackgrey_agent/
│       ├── agent/
│       │   ├── harness.py              Agent loop / 强制收束 / run 持久化
│       │   ├── reasoner.py             LLM reasoner + fallback reasoner
│       │   ├── toolbox.py              工具集合：采集、清洗、实体、报告
│       │   └── prompts.py              Agent / 风险研判 / 实体抽取提示词
│       ├── connectors/                 manual、rss、xhs、goofish
│       ├── storage/sqlite.py           SQLite 持久化
│       └── tools/                      规则分析、LLM 调用、工具注册
├── public/                             单页前端
├── scripts/
│   ├── worker.py                       后台采集 worker
│   ├── save_browser_state.py           合法浏览器登录态保存
│   └── generate_showcase_assets.py     README 展示素材生成
├── config/sources.example.json         数据源配置示例
├── tests/                              单元测试
└── docs/assets/                        README 截图与演示动图
```

## 快速开始

### Docker 运行

```bash
cp .env.example .env
docker compose up --build
```

打开：

```text
http://127.0.0.1:8000
```

停止：

```bash
docker compose down
```

只重启服务：

```bash
docker compose up -d app worker
```

### 本地开发运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
PYTHONPATH=backend uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

## LLM / vLLM 配置

系统支持 OpenAI-compatible API。复制 `.env.example` 为 `.env` 后填写：

```bash
AGENT_BASE_URL=http://127.0.0.1:8001/v1
AGENT_API_KEY=your-api-key
AGENT_MODEL=your-model
AGENT_MAX_STEPS=12
AGENT_TIMEOUT=20
AGENT_EVIDENCE_FRESHNESS_HOURS=24
BLACKGREY_DB=data/blackgrey.db
SOURCE_CONFIG_PATH=config/sources.json
```

`AGENT_BASE_URL` 可以填写服务 base URL、`/v1` 地址，或完整 `/chat/completions` 地址。系统会自动拼接 OpenAI-compatible Chat Completions 路径。

DeepSeek 示例：

```bash
AGENT_BASE_URL=https://api.deepseek.com
AGENT_API_KEY=sk-...
AGENT_MODEL=deepseek-v4-flash
```

检查模型是否连通：

```bash
curl -s http://127.0.0.1:8000/api/llm/test
```

未配置 LLM 时，前端会显示规则 fallback；Agent 使用 fallback reasoner，仍能跑通采集、处理、报告和落库。

## 数据源配置

默认读取：

```text
config/sources.json
```

可参考：

```text
config/sources.example.json
```

通用结构：

```json
{
  "sources": [
    {
      "id": "manual-notes",
      "source_type": "manual_upload",
      "name": "运营手动上传",
      "enabled": true,
      "target": "",
      "options": {}
    }
  ]
}
```

### manual_upload

适合运营粘贴聊天记录、帖子正文、评论、账号介绍、链接和图片 OCR 文本。

```json
{
  "id": "manual-notes",
  "source_type": "manual_upload",
  "name": "运营手动上传",
  "enabled": true,
  "options": {
    "text": "刷单返佣，垫付后返利，加V: risk8888",
    "links": ["https://example.com/post/123"],
    "images": [
      {
        "path": "data/imports/screenshot.png",
        "ocr_text": "图片里识别出来的文字"
      }
    ]
  }
}
```

### rss

适合论坛、公告站、博客或社区订阅源。

```json
{
  "id": "forum-rss",
  "source_type": "rss",
  "name": "论坛 RSS/Atom",
  "enabled": true,
  "target": "https://forum.example.com/feed.xml",
  "options": {
    "feeds": ["https://forum.example.com/feed.xml"]
  }
}
```

### xhs

小红书用于关键词搜索。第一次使用前需要保存合法浏览器登录态，之后只需要输入关键词。

```bash
PYTHONPATH=backend python3 scripts/save_browser_state.py --platform xhs
```

示例配置：

```json
{
  "id": "xhs-keyword",
  "source_type": "xhs",
  "name": "小红书关键词",
  "enabled": true,
  "target": "TRAE",
  "options": {
    "mode": "browser",
    "keyword": "TRAE",
    "storage_state_path": "data/secrets/xhs_state.json",
    "limit": 20
  }
}
```

### goofish

闲鱼用于关键词搜索。第一次使用前需要保存合法浏览器登录态或 Cookie。

```bash
PYTHONPATH=backend python3 scripts/save_browser_state.py --platform goofish
```

示例配置：

```json
{
  "id": "goofish-browser",
  "source_type": "goofish",
  "name": "闲鱼关键词",
  "enabled": true,
  "target": "TRAE",
  "options": {
    "mode": "browser",
    "keyword": "TRAE",
    "storage_state_path": "data/secrets/goofish_state.json",
    "max_pages": 1,
    "headless": true
  }
}
```

Docker 容器通常无法直接弹出宿主机浏览器。此时可以在前端“配置 -> 平台授权”里粘贴对应平台 Cookie，保存到本地 `data/secrets`。`data/secrets` 已被 `.gitignore` 忽略，不应提交到仓库。

## API 示例

运行一次 Agent：

```bash
curl -s -X POST http://127.0.0.1:8000/api/agent/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"有没有关于 TRAE 的相关线索？","max_steps":12}'
```

临时上传线索并处理：

```bash
curl -s -X POST http://127.0.0.1:8000/api/sources/collect \
  -H 'Content-Type: application/json' \
  -d '{
    "source_type": "manual_upload",
    "name": "运营上传",
    "options": {
      "text": "TRAE 账号买卖，接码换绑，联系 @seller_x"
    },
    "process": true
  }'
```

查看系统状态：

```bash
curl -s http://127.0.0.1:8000/api/system
curl -s http://127.0.0.1:8000/api/dashboard
```

导出样本 JSONL：

```bash
curl -s http://127.0.0.1:8000/api/export/samples.jsonl
```

## 开发与测试

```bash
PYTHONPATH=backend:. python3 -m unittest discover -s tests -p 'test_*.py'
PYTHONPATH=backend:. python3 -m compileall backend scripts tests
node --check public/app.js
```

生成 README 展示素材：

```bash
# 先启动服务
docker compose up -d app worker

# 容器内具备 Playwright Chromium
docker compose exec app python scripts/generate_showcase_assets.py --base-url http://127.0.0.1:8000
```

脚本会生成：

```text
docs/assets/screenshots/01-chat-agent-loop.png
docs/assets/screenshots/02-risk-report.png
docs/assets/screenshots/03-evidence-chain.png
docs/assets/screenshots/04-source-config-auth.png
docs/assets/screenshots/05-history-sidebar.png
docs/assets/demo/demo.webm
```

若环境存在 `ffmpeg`，脚本会同时导出：

```text
docs/assets/demo/demo.mp4
docs/assets/demo/demo.gif
```

如果机器没有系统 `ffmpeg`，也可以安装 Python wheel 版转码工具：

```bash
pip install imageio-ffmpeg
```

## 扩展新的数据源

新增 connector 的基本步骤：

1. 在 `backend/blackgrey_agent/connectors/` 下实现 connector。
2. 返回统一的 `RawItem`，不要在 connector 层做风险判断。
3. 在 `connectors/registry.py` 注册 `source_type`。
4. 在 `AgentToolbox._register()` 中注册对应 `collect_*` 工具。
5. 在 reasoner / prompt 中说明合法调用边界。
6. 增加测试，覆盖成功采集、失败原因、无合法授权等路径。

推荐保持 connector 只负责合法获取和标准化数据；清洗、分类、实体抽取、线索聚合由 pipeline 和 tool 层完成。

## 生产化注意事项

本项目面向比赛提交和端到端可交付原型，已经具备可运行 harness、工具编排、前端工作台、SQLite 持久化和 Docker 部署。进入生产环境前需要继续补强：

- 多租户和权限控制
- 数据源配额、频率限制和审计
- 任务队列与重试策略
- PostgreSQL / 对象存储替换本地 SQLite / 文件
- 更严格的 PII 脱敏与敏感字段加密
- 评测集、回归测试和工具调用成本统计

## 合法与安全声明

项目用于企业业务安全、反欺诈、品牌保护和外部风险情报分析。使用者需要确保数据来源、平台访问、Cookie / 登录态保存和后续处置符合适用法律法规、平台条款和企业授权边界。

系统不会也不应被用于：

- 绕过登录、验证码、权限控制或平台风控
- 未授权采集非公开数据
- 生成、购买、传播或利用黑灰产资源
- 对第三方平台进行攻击、规避或逆向

当证据不足或采集失败时，Agent 会明确说明原因，而不是生成模拟结论。
