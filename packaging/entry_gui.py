"""PyInstaller entry point for the StreamClipperGUI.exe desktop app."""

import multiprocessing

from stream_clipper.gui import gui_main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(gui_main())
