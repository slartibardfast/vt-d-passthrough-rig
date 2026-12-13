"""Test-wide settings.

The launcher refuses a start outside the hardware window (06:15 to 12:00 UTC). The suite drives
the launcher at any hour, so it stands at a moment inside the window unless a test overrides it.
The refusal itself is exercised with a closed-window value.
"""
import os

os.environ.setdefault("WINDOW_NOW", "1200")
