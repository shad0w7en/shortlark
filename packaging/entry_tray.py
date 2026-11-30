"""PyInstaller entry point for StreamClipperTray.exe (no console window)."""

import multiprocessing

from stream_clipper.gui import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
