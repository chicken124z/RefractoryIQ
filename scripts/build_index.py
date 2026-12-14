import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.fde_agent.config import get_settings
from src.fde_agent.knowledge_base import KnowledgeBaseService


def main() -> None:
    settings = get_settings()
    kb = KnowledgeBaseService(
        settings.knowledge_dir,
        settings.chroma_dir,
        settings.embedding_model,
        embedding_provider=settings.embedding_provider,
        embedding_api_key=settings.embedding_api_key or settings.openai_api_key,
        embedding_base_url=settings.embedding_base_url or settings.openai_base_url,
    )
    print(json.dumps(kb.rebuild_index(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
