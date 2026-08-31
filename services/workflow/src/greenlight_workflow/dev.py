from __future__ import annotations

from pathlib import Path

import uvicorn

from .config import get_settings


def main() -> None:
    settings = get_settings()
    source_root = Path(__file__).resolve().parents[1]
    uvicorn.run(
        "greenlight_workflow.main:app",
        host=settings.workflow_host,
        port=settings.workflow_port,
        reload=True,
        reload_dirs=[str(source_root)],
    )


if __name__ == "__main__":
    main()
