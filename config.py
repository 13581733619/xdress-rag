"""集中读取 .env 配置，供 run_chat.py / image_rag.py 共用。

所有模型名、接口地址、密钥、超时、并发与分块参数一律来自 .env，
业务代码不再硬编码任何服务信息。

约定：
    1. .env 位于项目根目录，用绝对路径加载，与当前工作目录无关。
    2. 系统环境变量优先于 .env（override=False），与 lightrag 官方行为一致。
    3. 本模块必须在 lightrag.llm.openai 之前导入：该模块在 import 时就把
       EMBEDDING_USE_BASE64 等变量固化为模块级常量，晚加载会导致行为不符。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

# 先于任何 lightrag 导入完成 .env 加载（见模块 docstring 第 3 条）
load_dotenv(ENV_FILE, override=False)


def _env(name: str, default: str = "") -> str:
    """读取环境变量；未设置或为空串时返回默认值。"""
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    return _env(name, "true" if default else "false").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


# ---------------------------------------------------------------- 服务端口
# 9621 = lightrag-server 官方服务；9680 = 本项目自带对话网页
HOST = _env("HOST", "127.0.0.1")
PORT = _env_int("PORT", 9621)
WEB_HOST = _env("WEB_HOST", "127.0.0.1")
WEB_PORT = _env_int("WEB_PORT", 9680)

# ---------------------------------------------------------------- 访问口令
# 公网开放时用于保护对话网页：非空则启用登录门禁（Cookie 校验），
# 留空则不启用（仅本机访问时保持原样）。口令只保存在本机 .env，不下发前端。
ACCESS_TOKEN = _env("ACCESS_TOKEN")

# 知识库存储目录（与 lightrag-server 共用，实现图谱同步）
WORKING_DIR = Path(_env("WORKING_DIR", str(BASE_DIR / "rag_storage")))

# ---------------------------------------------------------------- 文本 LLM
LLM_BINDING = _env("LLM_BINDING", "openai")
LLM_HOST = _env("LLM_BINDING_HOST", "https://api.openai.com/v1")
LLM_API_KEY = _env("LLM_BINDING_API_KEY")
LLM_MODEL = _env("LLM_MODEL", "gpt-4o-mini")
LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 600)

# ---------------------------------------------------------------- 视觉模型
# 视觉模型用于 RAG-anything 的图片 / 表格 / 公式解析，默认与文本模型同端点同 key
VISION_HOST = _env("VISION_BINDING_HOST", LLM_HOST)
VISION_API_KEY = _env("VISION_BINDING_API_KEY", LLM_API_KEY)
VISION_MODEL = _env("VISION_MODEL", LLM_MODEL)

# ---------------------------------------------------------------- 向量嵌入
EMBEDDING_HOST = _env("EMBEDDING_BINDING_HOST", LLM_HOST)
EMBEDDING_API_KEY = _env("EMBEDDING_BINDING_API_KEY", LLM_API_KEY)
EMBEDDING_MODEL = _env("EMBEDDING_MODEL", "text-embedding-3-small")
EMBEDDING_DIM = _env_int("EMBEDDING_DIM", 1536)
EMBEDDING_TOKEN_LIMIT = _env_int("EMBEDDING_TOKEN_LIMIT", 8192)
EMBEDDING_SEND_DIM = _env_bool("EMBEDDING_SEND_DIM", False)
EMBEDDING_BATCH_NUM = _env_int("EMBEDDING_BATCH_NUM", 8)

# ---------------------------------------------------------------- 文生图
# 对话页「AI生图」使用：DashScope 原生异步文生图接口（compatible-mode 无 /images/generations）
IMAGE_GEN_HOST = _env("IMAGE_GEN_HOST", "https://dashscope.aliyuncs.com")
IMAGE_GEN_MODEL = _env("IMAGE_GEN_MODEL", "wanx2.1-t2i-turbo")
IMAGE_GEN_SIZE = _env("IMAGE_GEN_SIZE", "1024*1024")

# ---------------------------------------------------------------- 并发 / 分块
MAX_ASYNC = _env_int("MAX_ASYNC", 4)
MAX_PARALLEL_INSERT = _env_int("MAX_PARALLEL_INSERT", 2)
TIMEOUT = _env_int("TIMEOUT", 600)
CHUNK_SIZE = _env_int("CHUNK_SIZE", 1200)
# lightrag-server 读 CHUNK_OVERLAP_SIZE，兼容旧名 CHUNK_OVERLAP
CHUNK_OVERLAP = _env_int("CHUNK_OVERLAP_SIZE", _env_int("CHUNK_OVERLAP", 100))
SUMMARY_LANGUAGE = _env("SUMMARY_LANGUAGE", "English")

# 图片命中相似度阈值
IMAGE_SIMILARITY_THRESHOLD = float(_env("IMAGE_SIMILARITY_THRESHOLD", "0.55"))

# ---------------------------------------------------------------- 图谱存储后端
# 与 lightrag-server 官方环境变量一致，便于 9621 / 9680 两个服务共用同一后端
GRAPH_STORAGE = _env("LIGHTRAG_GRAPH_STORAGE", "NetworkXStorage")
NEO4J_URI = _env("NEO4J_URI", "bolt://127.0.0.1:7687")
NEO4J_USERNAME = _env("NEO4J_USERNAME", "neo4j")
NEO4J_PASSWORD = _env("NEO4J_PASSWORD", "")
NEO4J_DATABASE = _env("NEO4J_DATABASE", "neo4j")
NEO4J_WORKSPACE = _env("NEO4J_WORKSPACE", "base")


def normalize_graph_storage(value: str) -> str:
    """把 .env / 网页传入的后端名规范化为 LightRAG 存储类名。"""
    key = (value or "").strip().lower().replace("-", "").replace("_", "")
    if key in ("neo4j", "neo4jstorage"):
        return "Neo4JStorage"
    return "NetworkXStorage"


GRAPH_STORAGE = normalize_graph_storage(GRAPH_STORAGE)


def apply_graph_env() -> None:
    """把图谱存储配置同步到 os.environ（Neo4JStorage.initialize 从环境变量读取）。"""
    os.environ["LIGHTRAG_GRAPH_STORAGE"] = GRAPH_STORAGE
    os.environ["NEO4J_URI"] = NEO4J_URI
    os.environ["NEO4J_USERNAME"] = NEO4J_USERNAME
    os.environ["NEO4J_PASSWORD"] = NEO4J_PASSWORD
    os.environ["NEO4J_DATABASE"] = NEO4J_DATABASE
    os.environ["NEO4J_WORKSPACE"] = NEO4J_WORKSPACE


apply_graph_env()


def reload_models() -> None:
    """重新读取 .env 并刷新模型相关常量（网页端改配置后立即生效）。

    只刷新文本 / 视觉 / 嵌入三组模型参数，端口、工作目录等启动期配置不变。
    """
    from dotenv import dotenv_values

    for key, value in dotenv_values(ENV_FILE).items():
        if value is not None:
            os.environ[key] = value

    global LLM_BINDING, LLM_HOST, LLM_API_KEY, LLM_MODEL, LLM_TIMEOUT
    global VISION_HOST, VISION_API_KEY, VISION_MODEL
    global EMBEDDING_HOST, EMBEDDING_API_KEY, EMBEDDING_MODEL
    global EMBEDDING_DIM, EMBEDDING_TOKEN_LIMIT, EMBEDDING_SEND_DIM, EMBEDDING_BATCH_NUM
    global GRAPH_STORAGE, NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD, NEO4J_DATABASE, NEO4J_WORKSPACE

    LLM_BINDING = _env("LLM_BINDING", "openai")
    LLM_HOST = _env("LLM_BINDING_HOST", "https://api.openai.com/v1")
    LLM_API_KEY = _env("LLM_BINDING_API_KEY")
    LLM_MODEL = _env("LLM_MODEL", "gpt-4o-mini")
    LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 600)

    VISION_HOST = _env("VISION_BINDING_HOST", LLM_HOST)
    VISION_API_KEY = _env("VISION_BINDING_API_KEY", LLM_API_KEY)
    VISION_MODEL = _env("VISION_MODEL", LLM_MODEL)

    EMBEDDING_HOST = _env("EMBEDDING_BINDING_HOST", LLM_HOST)
    EMBEDDING_API_KEY = _env("EMBEDDING_BINDING_API_KEY", LLM_API_KEY)
    EMBEDDING_MODEL = _env("EMBEDDING_MODEL", "text-embedding-3-small")
    EMBEDDING_DIM = _env_int("EMBEDDING_DIM", 1536)
    EMBEDDING_TOKEN_LIMIT = _env_int("EMBEDDING_TOKEN_LIMIT", 8192)
    EMBEDDING_SEND_DIM = _env_bool("EMBEDDING_SEND_DIM", False)
    EMBEDDING_BATCH_NUM = _env_int("EMBEDDING_BATCH_NUM", 8)

    GRAPH_STORAGE = normalize_graph_storage(_env("LIGHTRAG_GRAPH_STORAGE", "NetworkXStorage"))
    NEO4J_URI = _env("NEO4J_URI", "bolt://127.0.0.1:7687")
    NEO4J_USERNAME = _env("NEO4J_USERNAME", "neo4j")
    NEO4J_PASSWORD = _env("NEO4J_PASSWORD", "")
    NEO4J_DATABASE = _env("NEO4J_DATABASE", "neo4j")
    NEO4J_WORKSPACE = _env("NEO4J_WORKSPACE", "base")
    apply_graph_env()

