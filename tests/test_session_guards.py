"""Guards: persist before ACK, and no destructive opcodes in the session module."""

from __future__ import annotations

import ast
from pathlib import Path

SESSION = Path(__file__).resolve().parents[1] / "custom_components" / "ringconn" / "session.py"
FORBIDDEN_CMDS = {0x08, 0x09, 0x0B, 0x20}


def test_session_source_does_not_encode_factory_or_ota_commands() -> None:
    source = SESSION.read_text()
    tree = ast.parse(source)
    command_args = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"command_frame", "sync_open_frame"} and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant):
                    command_args.append(first.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "_write" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, (bytes, bytearray)):
                    if first.value:
                        command_args.append(first.value[0])
    assert FORBIDDEN_CMDS.isdisjoint(set(command_args))
    assert "persist_then_ack" in source
    assert "0x054" not in source
