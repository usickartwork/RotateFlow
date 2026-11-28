#!/usr/bin/env python3
"""
RotateFlow — Local Video Rotator & Google Photos Staging Application
Entry point for launching the macOS desktop application.
"""
import sys
import os

# Ensure project root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.application import RotateFlowApplication


def main() -> int:
    app_runner = RotateFlowApplication(sys.argv)
    return app_runner.run()


if __name__ == "__main__":
    sys.exit(main())
