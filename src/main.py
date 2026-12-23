"""Compatibility launcher. No implicit legacy configuration or production startup."""

from src.dga.__main__ import main as run

if __name__ == "__main__":
    run()
