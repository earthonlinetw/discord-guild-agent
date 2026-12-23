"""Explicit entrypoint: importing src.dga performs no I/O."""

import argparse
import asyncio
import json

from .demo import demo


def main() -> None:
    parser = argparse.ArgumentParser(prog="dga")
    parser.add_argument("command", choices=("demo",))
    parser.parse_args()
    print(json.dumps(asyncio.run(demo()), indent=2))


if __name__ == "__main__":
    main()
