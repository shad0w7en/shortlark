"""PyInstaller entry point for StreamClipper.exe (console)."""

import multiprocessing

from stream_clipper.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
