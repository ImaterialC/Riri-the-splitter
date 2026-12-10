"""Command-line entry point for Riri Splitter."""
from __future__ import annotations
from . import engine


def main() -> int:
    """Run the command-line interface."""
    return engine.main()


if __name__ == "__main__":
    raise SystemExit(main())
