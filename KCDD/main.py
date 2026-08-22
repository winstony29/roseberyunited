from __future__ import annotations

try:
    from .server import main
except ImportError:  # pragma: no cover - supports direct `python main.py`
    from server import main


if __name__ == "__main__":
    main()
