"""Offline make.fun grader. No authentication, imports from the trader or network."""

import os
from pathlib import Path


def main():
    blob = (Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot")) / "PREDICTED.json").read_bytes()
    if not 0 < len(blob) <= 16384:
        raise ValueError("invalid binding length")
    output = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output.mkdir(parents=True, exist_ok=True)
    (output / "PREDICTED.json").write_bytes(blob)


if __name__ == "__main__":
    main()
