"""Basic smoke tests for the current Purview FastMCP package."""

import json
import sys
from pathlib import Path


MCP_ROOT = Path(__file__).parents[1] / "tools" / "mcp"
sys.path.insert(0, str(MCP_ROOT))


def test_server_import():
    import purview_mcp_server.server as server

    assert server.mcp.name == "purview-mcp-server"


def test_server_initialization(monkeypatch):
    from purview_mcp_server.server import get_config

    monkeypatch.setenv("PURVIEW_ACCOUNT_NAME", "test-account")
    assert get_config().account_name == "test-account"


def test_tool_listing():
    from purview_mcp_server.server import mcp

    assert callable(mcp.run)


def test_client_imports():
    from purviewcli.client import Entity, Glossary, UnifiedCatalogClient

    assert Entity and Glossary and UnifiedCatalogClient


def test_mcp_types():
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import TextContent, Tool

    assert Server and stdio_server and Tool and TextContent


def test_repository_config_is_parseable():
    config = json.loads((MCP_ROOT.parents[1] / ".github" / "mcp.json").read_text())
    assert "mcpServers" in config
