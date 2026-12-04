"""Compatibility entry point for the Supervisor Public monitor display."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from supervisor_public.monitor import main  # noqa: E402


if __name__ == "__main__":
    main()
