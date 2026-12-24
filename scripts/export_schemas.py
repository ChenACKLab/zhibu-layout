"""Export frozen JSON Schema files from src/schemas Pydantic models to docs/schemas/."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.schemas import export_json_schemas


def main() -> None:
    written = export_json_schemas(REPO_ROOT / "docs" / "schemas")
    for path in written:
        print(f"Exported: {path.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
