import hashlib
import json
import os
from pathlib import Path

# src/kb/config.py 往上兩層就是專案根目錄
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


def vault_from_env() -> bool:
    return bool(os.environ.get("KB_VAULT"))


def load_vault() -> Path:
    """環境變數 KB_VAULT > data/settings.json 的 "vault" > 專案裡的 vault/。CLI 和 App 共用。"""
    if vault_from_env():
        return Path(os.environ["KB_VAULT"])
    try:
        vault = json.loads((DATA / "settings.json").read_text(encoding="utf-8")).get("vault")
    except (OSError, ValueError, AttributeError):  # 沒有或壞掉的設定檔當作沒有設定，程式照樣能啟動
        vault = None
    return Path(vault) if isinstance(vault, str) and vault else ROOT / "vault"


def save_vault(vault: Path) -> None:
    """寫進設定檔並立刻生效；其他模組都在呼叫時才讀 VAULT，所以不必重開程式。"""
    global VAULT
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "settings.json").write_text(json.dumps({"vault": str(vault)}, ensure_ascii=False) + "\n", encoding="utf-8")
    VAULT = vault


VAULT = load_vault()


def chroma_dir(vault: Path) -> Path:
    """每個 vault 各自的 Chroma 資料夾，切換 vault 時索引不會混在一起。"""
    digest = hashlib.sha1(str(vault.resolve()).encode()).hexdigest()[:8]
    return DATA / "chroma" / f"{vault.name}-{digest}"


LLM_BASE_URL = "http://localhost:1234/v1"
CHAT_MODEL = "google/gemma-4-e4b"
EMBED_MODEL = "text-embedding-bge-m3"

MAX_CHUNK_CHARS = 500  # 每塊最多幾個字
TOP_K = 5              # 最後交給 LLM 幾塊

