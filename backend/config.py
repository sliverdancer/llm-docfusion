"""
绯荤粺閰嶇疆鏂囦欢
"""
import os
from pathlib import Path

# 椤圭洰鏍圭洰褰?
BASE_DIR = Path(__file__).resolve().parent

# 涓婁紶鏂囦欢瀛樺偍鐩綍
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

# 濉啓鍚庣殑琛ㄦ牸杈撳嚭鐩綍
OUTPUT_DIR = BASE_DIR / "outputs"
OUTPUT_DIR.mkdir(exist_ok=True)

# 缂栬緫鍣ㄥ鍏ユā鏉垮瓨鍌ㄧ洰褰?(淇濈暀鍘熷 DOCX 鐢ㄤ簬鏍煎紡鍥炲～瀵煎嚭)
EDITOR_TEMPLATE_DIR = BASE_DIR / "uploads" / "editor_templates"
EDITOR_TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)

EDITOR_SOURCE_DIR = BASE_DIR / "uploads" / "editor_sources"
EDITOR_SOURCE_DIR.mkdir(parents=True, exist_ok=True)

# 鏁版嵁搴撻厤缃?
DATABASE_URL = f"sqlite:///{BASE_DIR / 'data.db'}"

# LLM 閰嶇疆 (DeepSeek) 鈥?涓绘ā鍨嬶紝鐢ㄤ簬濉〃绛夊鏉傛帹鐞?
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")  # deepseek-chat = DeepSeek-V3
LLM_REASONER_MODEL = os.getenv("LLM_REASONER_MODEL", "deepseek-reasoner")  # DeepSeek-R1
LLM_API_TIMEOUT_SECONDS = float(os.getenv("LLM_API_TIMEOUT_SECONDS", "45"))

# LLM 鎻愬彇涓撶敤閰嶇疆 鈥?蹇€熸ā鍨嬶紝鐢ㄤ簬鏂囨。淇℃伅鎻愬彇 + DeepSeek fallback
LLM_EXTRACT_API_KEY = os.getenv("LLM_EXTRACT_API_KEY", "")
LLM_EXTRACT_BASE_URL = os.getenv("LLM_EXTRACT_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
LLM_EXTRACT_MODEL = os.getenv("LLM_EXTRACT_MODEL", "qwen3.5-flash")
DOC_OP_MODEL_CONTEXT_LIMIT = int(os.getenv("DOC_OP_MODEL_CONTEXT_LIMIT", "128000"))
DOC_OP_LLM_MAX_OUTPUT_TOKENS = int(os.getenv("DOC_OP_LLM_MAX_OUTPUT_TOKENS", "8000"))
DOC_OP_CONTEXT_SAFETY_MARGIN_TOKENS = int(os.getenv("DOC_OP_CONTEXT_SAFETY_MARGIN_TOKENS", "4000"))
DOC_OP_MIN_OUTPUT_RESERVE_TOKENS = int(os.getenv("DOC_OP_MIN_OUTPUT_RESERVE_TOKENS", "2500"))
DOC_OP_OUTPUT_GROWTH_RATIO = float(os.getenv("DOC_OP_OUTPUT_GROWTH_RATIO", "1.15"))
DOC_OP_LLM_TIMEOUT_SECONDS = float(os.getenv("DOC_OP_LLM_TIMEOUT_SECONDS", "18"))
DOC_OP_LLM_MAX_RETRIES = int(os.getenv("DOC_OP_LLM_MAX_RETRIES", "0"))
DOCX_HORIZONTAL_AUTO_EXPAND_LIMIT = int(os.getenv("DOCX_HORIZONTAL_AUTO_EXPAND_LIMIT", "1000"))
DOCX_HORIZONTAL_AUTO_EXPAND_HARD_LIMIT = int(os.getenv("DOCX_HORIZONTAL_AUTO_EXPAND_HARD_LIMIT", "5000"))
DOCX_HORIZONTAL_AUTO_EXPAND_CELL_BUDGET = int(os.getenv("DOCX_HORIZONTAL_AUTO_EXPAND_CELL_BUDGET", "250000"))

# 鏂囨。澶勭悊閰嶇疆
MAX_CHUNK_SIZE = 30000  # LLM 鍗曟澶勭悊鐨勬渶澶у瓧绗︽暟
MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB

# 鏀寔鐨勬枃浠剁被鍨?
SUPPORTED_DOC_TYPES = {".doc", ".docx", ".xlsx", ".md", ".txt", ".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif", ".webp"}
SUPPORTED_TEMPLATE_TYPES = {".docx", ".xlsx"}

