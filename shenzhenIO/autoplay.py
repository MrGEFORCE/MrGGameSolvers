"""Launch the foreground recognition and playback CLI."""

from runpy import run_module


if __name__ == "__main__":
    run_module("cv.autoplay", run_name="__main__")
