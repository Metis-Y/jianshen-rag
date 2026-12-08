"""集中配置：优先读项目根目录 .env（见 .env.example），其次系统环境变量。"""
import os
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()  # 加载项目根目录的 .env（见 .env.example），不存在则跳过

# 安全
JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-change-me")
JWT_ALGO = "HS256"
JWT_TTL_HOURS = int(os.getenv("JWT_TTL_HOURS", "72"))

# 模型：embedding 与 chat 各自独立配置，支持跨平台混搭
SILICONFLOW_API_KEY = os.getenv("SILICONFLOW_API_KEY", "")   # 默认凭证（两个平台未单独配时用它）

EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", SILICONFLOW_API_KEY)
EMBEDDING_BASE_URL = os.getenv("EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")

CHAT_API_KEY = os.getenv("CHAT_API_KEY", SILICONFLOW_API_KEY)
CHAT_BASE_URL = os.getenv("CHAT_BASE_URL", "https://api.siliconflow.cn/v1")
CHAT_MODEL = os.getenv("CHAT_MODEL", "deepseek-ai/DeepSeek-V3")


def chat_no_thinking() -> dict | None:
    """为所有生成请求统一使用服务方支持的关思考参数。"""
    provider = urlsplit(CHAT_BASE_URL).hostname
    if provider in {
        "api.siliconflow.cn", "api.siliconflow.com",
        "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
    }:
        return {"enable_thinking": False}
    if provider == "api.xiaomimimo.com":
        return {"thinking": {"type": "disabled"}}
    # 兼容其它 OpenAI 协议服务，避免发送它们可能拒绝的厂商参数。
    return None


# Agent 模式：on = 工具调用问答（模型自选工具），off = 固定管道（检索→聚合→生成）
AGENT_MODE = os.getenv("AGENT_MODE", "on").strip().lower() != "off"
# Agent 每轮/最终回答的最大输出 token 数（被截断时 finish_reason=length）
AGENT_MAX_OUTPUT_TOKENS = int(os.getenv("AGENT_MAX_OUTPUT_TOKENS", "4096"))
# 输出侧护盾：回答生成后追加一次关思考的 judge，判安全度与把握度（safe + confidence）
OUTPUT_GUARD = os.getenv("OUTPUT_GUARD", "off").strip().lower() != "off"
OUTPUT_GUARD_THRESHOLD = float(os.getenv("OUTPUT_GUARD_THRESHOLD", "0.5"))

# 重排：粗召回候选后用 rerank 模型精排（key 缺省复用 SILICONFLOW_API_KEY）
RERANK_API_KEY = os.getenv("RERANK_API_KEY", SILICONFLOW_API_KEY)
RERANK_BASE_URL = os.getenv("RERANK_BASE_URL", "https://api.siliconflow.cn/v1")
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")

# 检索/切分 超参
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "500"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "80"))
DENSE_RECALL_K = int(os.getenv("DENSE_RECALL_K", "10"))
BM25_RECALL_K = int(os.getenv("BM25_RECALL_K", "10"))
TOPK = int(os.getenv("TOPK", "5"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))

# 模型调用超时（秒）：embedding / chat 客户端显式超时，上游无响应时快速失败而非长时间挂起
EMBEDDING_TIMEOUT = float(os.getenv("EMBEDDING_TIMEOUT", "60"))
CHAT_TIMEOUT = float(os.getenv("CHAT_TIMEOUT", "60"))

# 存储
DATA_DIR = os.getenv("DATA_DIR", "./data")
DATABASE_URL = os.getenv("DATABASE_URL", "")
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "postgresql" if DATABASE_URL else "sqlite").strip().lower()
MLFLOW_TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "")
SQLITE_PATH = os.getenv("SQLITE_PATH", "./data/jianshen.db")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "./data/uploads")
CHUNKS_DIR = os.path.join(DATA_DIR, "chunks")
if STORAGE_BACKEND == "postgresql":
    postgres_docs = os.getenv("POSTGRES_DOCUMENT_DIR", os.path.join(DATA_DIR, "postgresql"))
    UPLOAD_DIR = os.path.join(postgres_docs, "uploads")
    CHUNKS_DIR = os.path.join(postgres_docs, "chunks")
CHROMA_DB_PATH = os.getenv("CHROMA_DB_PATH", "./chroma_db")
