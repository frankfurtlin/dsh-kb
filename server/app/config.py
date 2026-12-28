"""运行期配置：唯一从环境变量读路径的地方。

数据源默认指向 betterlife 的只读目录（报告由 Hermes cron 写进去），插件不复制、
不改写它们；本插件唯一的写入点是 `KB_DATA_DIR` 下的 SQLite 索引库（摘要/正文缓存
与已读/收藏状态）。没有登录体系、没有公开开关——鉴权由 DSH 反代负责。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SERVER_DIR = APP_DIR.parent
PLUGIN_ROOT = SERVER_DIR.parent
WEB_DIR = APP_DIR / "web"
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

# 插件版本：从 package.json 读（dsh-kb 与 host 半同版本），用于页脚 / -v 头 / 健康检查。
def _plugin_version() -> str:
    try:
        data = json.loads((PLUGIN_ROOT / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "0.0.0")
    except Exception:
        return "0.0.0"


APP_VERSION = _plugin_version()

# 静态资源指纹：文件名 + mtime + 大小 的短 hash。
# 模板里把 `?v=<ASSET_VERSION>` 拼到 css/js 上，配合 static 的 immutable 缓存：
# 改了文件 → 指纹变 → 浏览器强制取新；没改 → 一直命中长缓存。
def _asset_version() -> str:
    digest = hashlib.sha1()
    try:
        for path in sorted(STATIC_DIR.glob("*")):
            if not path.is_file():
                continue
            stat = path.stat()
            digest.update(path.name.encode("utf-8"))
            digest.update(f"{stat.st_mtime_ns}:{stat.st_size}".encode("ascii"))
    except OSError:
        return "dev"
    return digest.hexdigest()[:8]


ASSET_VERSION = _asset_version()

# v1.0：存量报告与附件全部迁进索引库 + 私有 blob，这里只需要一个空目录充当
# 扫描根与路径校验边界；默认放插件自己的 data/ 下，不再占工作区顶层。
DEFAULT_REPORTS_DIR = str(SERVER_DIR / "data" / "reports")
# 插件自己的索引库（SQLite：报告元数据 + 摘要/正文文本 + 已读/收藏状态）。
# 与 reports/ 分离：报告目录始终只读，本目录是插件唯一写入位置。
DEFAULT_DATA_DIR = str(SERVER_DIR / "data")


def _path_env(name: str, default: str) -> Path:
    raw = os.environ.get(name, "").strip() or default
    return Path(raw).expanduser()


# 报告根目录（只读）：扫描这里建立索引。
REPORTS_DIR = _path_env("KB_REPORTS_DIR", DEFAULT_REPORTS_DIR)
# 索引数据库目录（唯一写入点）。
DATA_DIR = _path_env("KB_DATA_DIR", DEFAULT_DATA_DIR)
INDEX_FILE = DATA_DIR / "kb.sqlite"

# DSH 反代挂载前缀：报告正文里的内链统一改写成这个前缀下的绝对路径，
# 这样 iframe 直连 8916（/kb/...）与 DSH 内（/kb/...）都能打开。
ROUTE_PREFIX = "/kb"

# ---------- P6：公开报告共享（对外匿名只读） ----------
# 公开页由 Caddy 在 hermes 域名上单独反代到本服务（/kb-public/*），不经过 DSH 鉴权。
# 前端「复制链接」按钮显示的绝对地址；部署换域名时改这个环境变量即可。
PUBLIC_BASE_URL = (os.environ.get("KB_PUBLIC_BASE_URL", "").strip()
                   or "https://hermes.frankfurtlin.top/kb-public").rstrip("/")

# ---------- R1：AI 分类 ----------
CLASSIFY_AUTO = os.environ.get("KB_CLASSIFY_AUTO", "0").strip() not in ("0", "false", "False", "")
CLASSIFY_BATCH = max(1, min(20, int(os.environ.get("KB_CLASSIFY_BATCH", "4") or 4)))
CLASSIFY_INTERVAL = max(10, int(os.environ.get("KB_CLASSIFY_INTERVAL", "60") or 60))
CLASSIFY_CONCURRENCY = max(1, min(4, int(os.environ.get("KB_CLASSIFY_CONCURRENCY", "2") or 2)))

# ---------- AI（P1–P5）：模型能力由 DSH 自己的 LLM（dsh-agent 默认模型）提供 ----------
# 后端不持有任何模型密钥：所有模型请求发到 host 插件的内部 AI 桥
# （/kb/_internal/ai），桥再用 DSH 的默认模型完成调用并回传文本。
# 桥只接受回环地址 + 共享密钥；密钥文件由 host 半生成（0600），后端只读。
AI_URL = (os.environ.get("KB_AI_URL", "").strip() or "http://127.0.0.1:3080/kb/_internal/ai").rstrip("/")
AI_SECRET_FILE = _path_env("KB_AI_SECRET_FILE", str(SERVER_DIR / ".ai-secret"))
# 单次模型调用超时（秒）：RAG/周报要调模型，留足余量。
AI_TIMEOUT = float(os.environ.get("KB_AI_TIMEOUT", "180") or 180)
AI_MAX_TOKENS = max(400, int(os.environ.get("KB_AI_MAX_TOKENS", "2000") or 2000))
# 同一进程两次模型请求的最小间隔（秒）；提速由 DSH 侧限流决定，默认不额外节流。
AI_MIN_INTERVAL = max(0.0, float(os.environ.get("KB_AI_MIN_INTERVAL", "0") or 0))
# 后台自动补全：每 AI_INTERVAL 秒取 AI_BATCH 条未处理的报告。
AI_AUTO = os.environ.get("KB_AI_AUTO", "0").strip().lower() not in ("0", "false", "no", "off")
AI_BATCH = max(1, int(os.environ.get("KB_AI_BATCH", "3") or 3))
AI_INTERVAL = max(10.0, float(os.environ.get("KB_AI_INTERVAL", "120") or 120))
AI_CONCURRENCY = max(1, int(os.environ.get("KB_AI_CONCURRENCY", "2") or 2))
AI_BODY_LIMIT = max(1000, int(os.environ.get("KB_AI_BODY_LIMIT", "6000") or 6000))

# ---------- AI（P2）：本地向量（fastembed + ONNX，不依赖外部 embedding API） ----------
# 模型与 HF 缓存都放在插件自己的 data/ 下（沙箱只允许写 workspace）。
EMBED_ENABLED = os.environ.get("KB_EMBED_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
EMBED_MODEL = (os.environ.get("KB_EMBED_MODEL", "").strip() or "BAAI/bge-small-zh-v1.5")
EMBED_MODEL_DIR = str(_path_env("KB_EMBED_MODEL_DIR", str(DATA_DIR / "models")))
EMBED_HF_HOME = str(_path_env("KB_EMBED_HF_HOME", str(DATA_DIR / "hf-cache")))
EMBED_HF_ENDPOINT = (os.environ.get("KB_EMBED_HF_ENDPOINT", "").strip() or "https://hf-mirror.com")
# 建向量时每篇文档送入模型的正文上限（标题/摘要/标签已在前面）。
EMBED_BODY_LIMIT = max(500, int(os.environ.get("KB_EMBED_BODY_LIMIT", "2000") or 2000))
# 后台建向量的批次大小与批次间隔（秒）。
EMBED_BATCH = max(1, int(os.environ.get("KB_EMBED_BATCH", "16") or 16))
# 块级索引（检索结果连回原文）：后台补建的节奏与批量。
TRACE_ENABLED = os.environ.get("KB_TRACE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
TRACE_INTERVAL = max(30.0, float(os.environ.get("KB_TRACE_INTERVAL", "120") or 120))
TRACE_BATCH = max(1, int(os.environ.get("KB_TRACE_BATCH", "3") or 3))
BLOCK_EMBED_BATCH = max(1, int(os.environ.get("KB_BLOCK_EMBED_BATCH", "32") or 32))
EMBED_INTERVAL = max(0.5, float(os.environ.get("KB_EMBED_INTERVAL", "2") or 2))
# 向量补完之后转低频巡检的间隔：新投喂的文档要能自动补上，线程不能退出
EMBED_IDLE_INTERVAL = max(10.0, float(os.environ.get("KB_EMBED_IDLE_INTERVAL", "120") or 120))
# 混合检索权重：语义分 / 词法命中 / 新鲜度加成。
HYBRID_WEIGHT_SEMANTIC = float(os.environ.get("KB_HYBRID_SEMANTIC", "0.62") or 0.62)
HYBRID_WEIGHT_LEXICAL = float(os.environ.get("KB_HYBRID_LEXICAL", "0.38") or 0.38)
HYBRID_WEIGHT_PPR = float(os.environ.get("KB_HYBRID_WEIGHT_PPR", "0.15") or 0.15)
# P0-1：语义模式的最低相似度（去中心余弦）。bge 原始余弦有 0.3–0.5 的全局偏移，
# 必须先在 hybrid_search 里减去语料中心向量，这个阈值才有意义。
SEMANTIC_MIN_SCORE = float(os.environ.get("KB_SEMANTIC_MIN_SCORE", "0.35") or 0.35)
# ---------- P10/P12：知识图谱节点（reports/ 的派生物；与 LLM Wiki 分层） ----------
# 节点 markdown 目录：pages/<slug>.md + SCHEMA/index/log 元数据，可直接用 Obsidian 打开。
# 默认在插件根目录（而不是 data/），方便整目录当 Obsidian vault；内容由编译任务重写。
GRAPH_DIR = _path_env("KB_GRAPH_DIR", str(PLUGIN_ROOT / "graph"))
GRAPH_AUTO = os.environ.get("KB_GRAPH_AUTO", "1").strip().lower() not in ("0", "false", "no", "off")
# 一个实体至少在多少篇报告里出现才建节点（1 = 全建，可能上千个）。
GRAPH_MIN_REPORTS = max(1, int(os.environ.get("KB_GRAPH_MIN_REPORTS") or 2))
# 单次编译最多生成多少节点（防止一次把长尾全铺开）。
GRAPH_MAX_NODES = max(1, int(os.environ.get("KB_GRAPH_MAX_NODES") or 400))
# 标签覆盖多少篇报告才建主题节点。
GRAPH_TOPIC_MIN_REPORTS = max(1, int(os.environ.get("KB_GRAPH_TOPIC_MIN_REPORTS") or 5))

# ---------- P13：LLM Wiki（模型撰写的文章，与图谱分层） ----------
# 文章 markdown 输出目录；与图谱的 graph/ 分开，方便只同步 wiki 目录到 Obsidian。
WIKI_DIR = _path_env("KB_WIKI_ARTICLES_DIR", str(PLUGIN_ROOT / "wiki"))
WIKI_AUTO = os.environ.get("KB_WIKI_AUTO", "0").strip().lower() not in ("0", "false", "no", "off")

# 上面三个 *_AUTO 默认 **0**：定时轮询已经不是默认路径，入库事件才触发（见 AI_ON_INGEST）。
# 保留开关只为兼容老部署；打开会重新出现常驻线程。
#
# 入库即触发一次 AI 处理（2026-12-03）：不做任何定时轮询，只在 create_document 成功后排队一次。
# 这是 *_AUTO 轮询线程的替代；两者可以共存（轮询默认已在 .env.local 关掉）。
AI_ON_INGEST = os.environ.get("KB_AI_ON_INGEST", "1").strip().lower() not in ("0", "false", "no", "off")
# 一批入库处理完后最多补写一篇 Wiki（0 = 入库不碰 Wiki，只在手动触发时生成）。
WIKI_ON_INGEST = os.environ.get("KB_WIKI_ON_INGEST", "1").strip().lower() not in ("0", "false", "no", "off")
# 后台每轮生成几篇 / 间隔秒（每篇一次模型调用，默认保守）。
WIKI_BATCH = max(1, int(os.environ.get("KB_WIKI_BATCH") or 1))
WIKI_INTERVAL = max(30.0, float(os.environ.get("KB_WIKI_INTERVAL") or 180))
# 读路径不再同步扫描：后台线程按这个间隔增量同步一次索引。
SYNC_ENABLED = os.environ.get("KB_SYNC_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
SYNC_INTERVAL = max(15.0, float(os.environ.get("KB_SYNC_INTERVAL") or 120))

# 候选阈值：主题/实体覆盖多少篇报告才写文章；单篇最多引几篇来源。
WIKI_MIN_REPORTS = max(1, int(os.environ.get("KB_WIKI_MIN_REPORTS") or 3))
WIKI_MAX_SOURCES = max(3, int(os.environ.get("KB_WIKI_MAX_SOURCES") or 12))
# 每篇来源送给模型的摘要/正文长度上限（控制上下文与费用）。
WIKI_SOURCE_CHARS = max(400, int(os.environ.get("KB_WIKI_SOURCE_CHARS") or 2400))
WIKI_NOTE_CHARS = max(800, int(os.environ.get("KB_WIKI_NOTE_CHARS") or 5000))
WIKI_MAX_TOKENS = max(600, int(os.environ.get("KB_WIKI_MAX_TOKENS") or 6000))
# 两段式生成：先出大纲（每节标来源编号），再逐节写正文。慢一些，长文更稳。
WIKI_TWO_STAGE = (os.environ.get("KB_WIKI_TWO_STAGE") or "").strip() in ("1", "true", "yes")
# 单次 Wiki 运行（生成/回验/笔记/缺口消解）的 token 预算；0 = 不限。
WIKI_RUN_BUDGET_TOKENS = max(0, int(os.environ.get("KB_WIKI_RUN_BUDGET_TOKENS") or 0))
# 生成成功后是否自动跑一遍回验（默认关：回验会再调一次模型，可手动/批量触发）。
WIKI_VERIFY_ON_GENERATE = (os.environ.get("KB_WIKI_VERIFY_ON_GENERATE") or "").strip().lower() in (
    "1", "true", "yes", "on",
)


def _wiki_model_env(stage: str) -> dict | None:
    raw = (os.environ.get(f"KB_WIKI_MODEL_{stage.upper()}") or "").strip()
    if not raw:
        return None
    if "/" in raw:
        provider, model = raw.split("/", 1)
        if provider.strip() and model.strip():
            return {"provider": provider.strip(), "model": model.strip()}
    return {"provider": "", "model": raw}


WIKI_MODELS = {
    stage: _wiki_model_env(stage)
    for stage in ("generate", "verify", "notes", "resolve", "organize", "ask")
}
