"""Console entry point for `docs-drift`."""

from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve()
    # An installed package carries the skill in _skill/. A source checkout is the skill.
    candidates = (here.parent / "_skill" / "scripts", here.parents[2] / "scripts")
    scripts_dir = next(p for p in candidates if (p / "docs_drift.py").is_file())
    sys.path.insert(0, str(scripts_dir))
    from docs_drift import main as run  # type: ignore[import-not-found]

    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
