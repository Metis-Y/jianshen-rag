# 健身管家 FitPal

一个结合「私有文档」与「个人训练数据」的健身问答助手。可以上传训练计划与营养资料，记录每天的
体重、睡眠与三餐，用自然语言提问：涉及原理与计划的问题依据资料回答并附引用出处，涉及个人进展的
问题（"这周进步了吗""该不该休息""离目标还多远"）基于真实记录回答，不编造。内置公共知识库，
新用户无需上传资料也能得到带出处的回答。

问答可通过 `AGENT_MODE` 切换两种模式。**固定管道**每轮检索资料、聚合记录并作答。
**Agent** 用 LangGraph 组织模型与工具调用，读取近期会话和个人记录，由模型决定是否检索、记录或直接回答。

## 功能

- **账号体系**：注册、登录（JWT），用户数据按账号隔离、互不可见。
- **资料库**：上传 PDF / Word / Markdown / TXT，自动解析、切分并向量化；重复上传通过 MD5
  去重复用已有结果；解析失败给出原因并支持重试；删除走「置 DELETED → 清磁盘/切片/向量 →
  删记录」，进程中断残留由启动扫描兜底。上传侧做安全校验：文件名清洗、格式白名单、文件头与
  编码检查。
- **公共知识库**：内置 32 份健身语料，覆盖训练、营养、恢复、损伤、体成分与人群场景，对全体
  用户可见，与个人资料同权参与检索。
- **训练记录**：记录动作、重量、组数、次数，自动按「重量 × 组数 × 次数」统计训练量；支持快速
  记录、删除与动作明细展开。
- **体征与饮食**：记录体重、睡眠时长、酸痛度及早餐、午餐、晚餐或夜宵，均可删除。
- **饮食营养识别**：在「记录 → 饮食」填写吃下的可食部分重量。表单和聊天预览查询公共食物库，库外食物可尝试估算。食物目录和营养数据来源见 [食物库](material/food_catalog.csv)。
- **训练与目标**：训练支持同一动作记录多组重量与次数，也可以只记动作名。「记录 → 偏好」可独立新增、编辑和归档体重或力量目标。

批量调整食物库时，从项目根目录运行 `python -m scripts.import_food_catalog` 校验 CSV，附加 `--apply` 才写入当前后端。
- **个人档案**：训练目标、目标体重、多条力量目标（动作名 + 目标重量）、长期忌口。
- **问答**：SSE 流式输出，附引用出处卡片；只回答健身相关问题，超出范围直接拒绝；数据类回答
  只引用真实记录、不编造；支持限定文档范围提问、历史会话回看、反馈可修改可取消。
- **统计**：资料数、训练天数、问答次数、好评率；对比近 7 天和前 7 天的训练次数及负重总量，展示带日期和记录天数的体重、睡眠与酸痛数据。
- **评估体系**：检索评估（100 题）+ 端到端评估（LLM 判卷要点覆盖率）各一条命令复现、跑分入 MLflow（`mlflow ui` 做历史对比），见
  [docs/评估手册.md](docs/评估手册.md)。
- **可观测 / 可追踪**：MLflow Tracing 记录检索、聚合和模型调用。在 `fitpal-chat` 实验中可查看工具调用、错误和模型返回的 token 用量。PostgreSQL 模式默认使用同一实例的 `fitpal_mlflow` 数据库，也可通过 `MLFLOW_TRACKING_URI` 指定追踪库。
- **演示数据**：`scripts/seed_demo.py` 生成 demo 账号、示例语料与公共知识库。

## 技术栈

| 层次 | 技术 |
| --- | --- |
| 后端 | Python 3.11 · FastAPI · SQLAlchemy · PostgreSQL |
| 检索 | ParadeDB BM25（Jieba）与 pgvector → RRF 融合 → 重排。LangChain 用于解析和切分 |
| 模型 | OpenAI 兼容 API：BAAI/bge-m3 向量化、bge-reranker-v2-m3 重排、对话模型可替换；支持函数式工具调用 |
| 认证 | PyJWT + bcrypt |
| 前端 | Vue 3 · Vite · Element Plus · Axios；生产用 nginx 反向代理（含 SSE 缓冲关闭） |

## 快速开始

### 1. 后端

```bash
conda create -n jianshen-rag python=3.11 -y
conda activate jianshen-rag
pip install -r requirements.txt

# 配置大模型 API Key（必须）
# Windows PowerShell:  $env:SILICONFLOW_API_KEY="sk-xxxx"
# Linux/macOS:        export SILICONFLOW_API_KEY="sk-xxxx"

uvicorn app.main:app --port 8000
```

- PostgreSQL 模式在 `.env` 设置 `STORAGE_BACKEND=postgresql` 和 `DATABASE_URL`。目标实例需能启用 `pg_search`、`vector`，并提前创建业务库及追踪库。首次启动会创建业务表和检索索引。
- `STORAGE_BACKEND=sqlite` 切换到 `SQLITE_PATH` 和 `CHROMA_DB_PATH` 对应的旧适配器。两套存储各自写入，切换前如需带走新增数据，先迁移再重启。
- PostgreSQL 模式的原始上传文件和磁盘切片保存在 `POSTGRES_DOCUMENT_DIR` 下，默认 `./data/postgresql`。从旧后端迁移时同时复制旧 `uploads` 和 `chunks`，使两个后端各自管理文件。
- 在线接口文档：http://127.0.0.1:8000/docs
- 接口契约（含 SSE 事件协议与错误码）：[docs/API.md](docs/API.md)

### 2. 前端

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173（/api 由 Vite 代理到 8000）
```

生产构建（可选）：

```bash
npm run build        # 生成前端产物 dist/
# nginx 配置见 frontend/nginx/conf/nginx.conf（默认 8090 端口）
```

### 3. 演示数据（可选）

```bash
python scripts/seed_demo.py
```

一次执行创建 demo 账号（demo / demo1234）并写入三天训练、体重、睡眠/酸痛、忌口与目标；给 demo
上传三份个人示例语料；重建公共知识库；归一化存量向量元数据。

只改公共语料时，用 `python scripts/rebuild_public_kb.py` 单独重建公共库，不重置 demo 记录。语料清单与来源见 [scripts/corpus_manifest.py](scripts/corpus_manifest.py) 与
[docs/语料来源.md](docs/语料来源.md)。脚本可重复执行：记录类数据会重置，个人资料通过 MD5 去重、
不重复入库。

## 配置项（环境变量）

对话、营养识别、输出审核和评估判卷统一请求关闭思考。硅基流动、阿里百炼和小米 MiMo 使用各自的关闭参数，其他兼容服务请选择非推理模型或在服务端关闭思考。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| SILICONFLOW_API_KEY | 必填 | 大模型平台 API Key；embedding 与 chat 未单独配置时共用 |
| EMBEDDING_BASE_URL / EMBEDDING_MODEL | https://api.siliconflow.cn/v1 / BAAI/bge-m3 | 向量化模型及服务地址 |
| CHAT_BASE_URL / CHAT_MODEL | https://api.siliconflow.cn/v1 / deepseek-ai/DeepSeek-V3 | 对话模型及服务地址，可替换 |
| AGENT_MODE | on | 问答模式：on = 工具调用（模型自选工具），off = 固定管道 |
| OUTPUT_GUARD | off | 输出侧护盾：回答后追加一次关思考 judge 判安全度（safe + confidence），off 关闭 |
| OUTPUT_GUARD_THRESHOLD | 0.5 | 护盾 judge 把握度阈值；safe=false 或 confidence 低于它即 flagged |
| JWT_SECRET / JWT_TTL_HOURS | dev-secret-change-me / 72 | JWT 密钥与有效期，生产务必更换 |
| CHUNK_SIZE / CHUNK_OVERLAP | 500 / 80 | 文档切分长度与重叠字符数 |
| DENSE_RECALL_K / BM25_RECALL_K / TOPK | 10 / 10 / 5 | 向量、BM25 的候选数与最终返回片段数 |
| RERANK_BASE_URL / RERANK_MODEL | https://api.siliconflow.cn/v1 / BAAI/bge-reranker-v2-m3 | 检索精排模型；key 缺省复用 SILICONFLOW_API_KEY，设为空退回纯向量粗排 |
| EMBEDDING_TIMEOUT / CHAT_TIMEOUT | 60 | 模型调用超时（秒） |
| MAX_UPLOAD_MB | 20 | 单文件上传上限 |
| DATA_DIR / SQLITE_PATH / UPLOAD_DIR / CHROMA_DB_PATH | ./data 等 | 数据目录（数据库、附件、向量库） |

## 目录结构

```
.
├── app/
│   ├── main.py             # 应用入口（路由注册、全局异常、启动恢复与后台清理）
│   ├── config.py           # 环境变量配置
│   ├── db.py               # SQLAlchemy 模型
│   ├── auth.py             # JWT 签发与校验
│   ├── schemas.py          # 请求 / 响应模型
│   ├── resp.py             # 统一响应包络 {code, message, data}
│   ├── repositories/       # 数据访问层（users / documents / records / chat / summary）
│   ├── services/           # pipeline 解析切分 / document_service 编排 / index 向量索引 / rag 问答与工具调用
│   └── routers/            # auth / documents / workouts / metrics / diets / preference / chat / conversations / stats
├── frontend/               # Vue 3 前端（登录 / 首页 / 资料 / 记录 / 问答）
├── scripts/
│   ├── seed_demo.py        # 演示数据种子（demo 账号 + 语料 + 公共库）
│   ├── corpus_manifest.py  # 公共语料清单（文件名 + 分类）
│   ├── rebuild_public_kb.py# 只重建公共知识库（不动 demo 记录）
│   ├── eval_retrieval.py         # 检索评估（top1/3/5、MRR、来源多样性）
│   └── eval_end_to_end.py     # 端到端评估（真实问答 + LLM 判卷要点覆盖率）
├── material/               # 个人示例语料 + public/ 公共知识库语料
├── docs/
│   ├── API.md              # 接口契约
│   ├── 评估手册.md         # 评估手册（检索 + 端到端两级的跑法、指标与阈值）
│   └── 语料来源.md         # 公共语料来源与写作约定
└── requirements.txt
```
