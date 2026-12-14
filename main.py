import sys
from pathlib import Path

import uvicorn


if __name__ == "__main__":
    project_root = str(Path(__file__).resolve().parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    uvicorn.run("src.fde_agent.api:app", host="127.0.0.1", port=8000, reload=False)
