import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parents[2]
_DATA_DIR = ROOT_DIR / "data"
KNOWN_SKUS: tuple[str, ...] = ("RB-001", "RB-002", "RB-003", "RC-101", "IF-201")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    root_dir: Path = ROOT_DIR
    knowledge_dir: Path = ROOT_DIR / "knowledge"
    data_dir: Path = _DATA_DIR
    chroma_dir: Path = _DATA_DIR / "chroma"
    checkpoint_db_path: Path = _DATA_DIR / "checkpoints.sqlite"
    workbench_db_path: Path = _DATA_DIR / "workbench.sqlite"
    eval_report_path: Path = _DATA_DIR / "latest_eval_report.json"
    static_dir: Path = ROOT_DIR / "static"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_provider: str = "local"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    max_verification_retries: int = 1
    known_skus: tuple[str, ...] = KNOWN_SKUS
    demo_auth_enabled: bool = False
    demo_access_code: str = ""
    demo_auth_secret: str = ""
    demo_session_ttl_hours: int = 24
    demo_cookie_secure: bool = True
    demo_login_max_attempts: int = 5
    demo_login_lockout_minutes: int = 15
    demo_rate_limit_enabled: bool = False
    demo_rate_limit_per_minute: int = 10
    demo_rate_limit_per_day: int = 30
    demo_max_input_chars: int = 0
    demo_session_retention_hours: int = 24
    demo_cleanup_interval_minutes: int = 60

    @property
    def has_live_llm(self) -> bool:
        key = self.openai_api_key
        return bool(key) and key != "your_api_key_here" and not key.startswith("your_")


def get_settings() -> Settings:
    load_dotenv(ROOT_DIR / ".env", override=False)
    demo_auth_enabled = _env_bool("DEMO_AUTH_ENABLED", False)
    return Settings(
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com"),
        openai_model=os.getenv("OPENAI_MODEL", "deepseek-chat"),
        embedding_provider=(os.getenv("EMBEDDING_PROVIDER", "local") or "local").strip().lower(),
        embedding_model=os.getenv(
            "EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        ).strip(),
        embedding_api_key=os.getenv("EMBEDDING_API_KEY", "").strip(),
        embedding_base_url=os.getenv("EMBEDDING_BASE_URL", "").strip(),
        demo_auth_enabled=demo_auth_enabled,
        demo_access_code=os.getenv("DEMO_ACCESS_CODE", "").strip(),
        demo_auth_secret=os.getenv("DEMO_AUTH_SECRET", "").strip(),
        demo_session_ttl_hours=max(1, _env_int("DEMO_SESSION_TTL_HOURS", 24)),
        demo_cookie_secure=_env_bool("DEMO_COOKIE_SECURE", True),
        demo_login_max_attempts=max(1, _env_int("DEMO_LOGIN_MAX_ATTEMPTS", 5)),
        demo_login_lockout_minutes=max(1, _env_int("DEMO_LOGIN_LOCKOUT_MINUTES", 15)),
        demo_rate_limit_enabled=_env_bool("DEMO_RATE_LIMIT_ENABLED", demo_auth_enabled),
        demo_rate_limit_per_minute=max(1, _env_int("DEMO_RATE_LIMIT_PER_MINUTE", 10)),
        demo_rate_limit_per_day=max(1, _env_int("DEMO_RATE_LIMIT_PER_DAY", 30)),
        demo_max_input_chars=max(0, _env_int("DEMO_MAX_INPUT_CHARS", 500)),
        demo_session_retention_hours=max(0, _env_int("DEMO_SESSION_RETENTION_HOURS", 24)),
        demo_cleanup_interval_minutes=max(0, _env_int("DEMO_CLEANUP_INTERVAL_MINUTES", 60)),
    )
