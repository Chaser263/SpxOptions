"""Launch the live signal runner.

Usage:
    python scripts/03_live_runner.py              # paper mode (logs signals + simulated orders)
    python scripts/03_live_runner.py --dry-run     # signals only, no order calls
    python scripts/03_live_runner.py --live         # REAL orders — use with caution
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spx_bot.broker.runner import main

if __name__ == "__main__":
    main()
