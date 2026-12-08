"""Tests for the current FastMCP server package."""

import json
import sys
from pathlib import Path

import pytest


MCP_ROOT = Path(__file__).parents[1] / "tools" / "mcp"
sys.path.insert(0, str(MCP_ROOT))


def test_server_package_and_repository_mcp_config_exist():
    from purview_mcp_server import server

    assert Path(server.__file__).is_file()
    config = json.loads((MCP_ROOT.parents[1] / ".github" / "mcp.json").read_text())
    assert config["mcpServers"]["mslearn"]["type"] == "http"
    assert config["mcpServers"]["filesystem"]["command"] == "npx"


def test_server_loads_instructions():
    from purview_mcp_server.server import _load_instructions

    assert _load_instructions()


def test_server_configuration_reads_environment(monkeypatch):
    from purview_mcp_server.server import get_config

    monkeypatch.setenv("PURVIEW_ACCOUNT_NAME", "test-account")
    config = get_config()
    assert config.account_name == "test-account"
    assert config.timeout == 30


def test_server_configuration_requires_account_name(monkeypatch):
    from purview_mcp_server.server import get_config

    monkeypatch.delenv("PURVIEW_ACCOUNT_NAME", raising=False)
    with pytest.raises(ValueError, match="PURVIEW_ACCOUNT_NAME"):
        get_config()
