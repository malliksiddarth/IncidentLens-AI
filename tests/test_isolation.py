"""Ground-truth isolation: nothing on the investigation path may import or read fault-injection labels."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "incidentlens"
INVESTIGATION_PACKAGES = ["agents", "mcp_server", "rag", "telemetry", "storage"]
FORBIDDEN_MODULES = ("incidentlens.environment", "incidentlens.evaluation")
FORBIDDEN_STRINGS = ("ground_truth", "injections.jsonl", "active_fault", "expected_category", "/internal/chaos", "__admin")


def _files():
    for pkg in INVESTIGATION_PACKAGES:
        yield from (ROOT / pkg).rglob("*.py")


@pytest.mark.parametrize("path", list(_files()), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_forbidden_imports(path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_MODULES), f"{path}: imports {node.module}"
        if isinstance(node, ast.Import):
            for a in node.names:
                assert not a.name.startswith(FORBIDDEN_MODULES), f"{path}: imports {a.name}"


@pytest.mark.parametrize("path", list(_files()), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_ground_truth_references(path):
    text = path.read_text()
    allowed = {"telemetry/readers.py": {"ground_truth"}}  # only the guard that *refuses* access
    rel = str(path.relative_to(ROOT))
    for s in FORBIDDEN_STRINGS:
        if s in allowed.get(rel, set()):
            continue
        assert s not in text, f"{rel} references '{s}'"


def test_mcp_server_environment_is_filtered():
    from incidentlens.agents.mcp_client import MCPToolbox

    tb = MCPToolbox()
    env = tb.params.env
    assert set(env) == {k for k in env if k.startswith(("IL_", "PYTHON", "HOME", "PATH", "LANG"))}
    assert not any("GROUND" in k.upper() or "CHAOS" in k.upper() for k in env)


def test_mcp_tools_are_read_only():
    text = (ROOT / "mcp_server" / "server.py").read_text()
    assert "httpx.post" not in text and ".post(" not in text and "DELETE" not in text.upper().replace("ISDELETED", "")
