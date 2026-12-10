"""Console entrypoint for `docs-drift`."""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    scripts_dir = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from docs_drift import main as _scripts_main  # type: ignore[import-not-found]

    return _scripts_main(argv)


if __name__ == "__main__":
    sys.exit(main())
