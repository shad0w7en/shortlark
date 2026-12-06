r"""PyInstaller entry point for speech\ShortlarkSpeech.exe (AI Shorts speech recognition).

A folder-style build (onedir), started by Shortlark only while it makes a Short."""

import multiprocessing

from stream_clipper.speech_helper import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
