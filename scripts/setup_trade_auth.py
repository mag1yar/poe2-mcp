#!/usr/bin/env python3
"""
How to enable automatic trade search.

Prints the instructions and the account-risk warning. It does not open a browser,
read cookies or write .env: the owner puts POESESSID into .env by hand.

Usage:
    python scripts/setup_trade_auth.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.api.trade_api import TRADE_AUTH_HELP  # noqa: E402
from src.config import settings  # noqa: E402

if __name__ == "__main__":
    print(TRADE_AUTH_HELP.format(status="set" if settings.POESESSID else "not set"))
