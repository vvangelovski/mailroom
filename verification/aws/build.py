"""Produce a single CloudFormation upload from the shared parser and AWS backend."""

from pathlib import Path
from textwrap import indent

ROOT = Path(__file__).resolve().parent


def render():
    code = (
        (ROOT / "handler.py")
        .read_text()
        .replace(
            "from verification.relay import Inbox",
            (ROOT.parent / "relay.py").read_text(),
        )
    )
    return (
        (ROOT / "stack.in")
        .read_text()
        .replace("INLINE_SOURCE", indent(code.rstrip(), " " * 10))
    )


if __name__ == "__main__":
    (ROOT / "mailroom-relay.yaml").write_text(render())
