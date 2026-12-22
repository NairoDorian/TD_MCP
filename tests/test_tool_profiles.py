"""Tests for TD_MCP_TOOL_PROFILE (core | build | full) on live and offline servers."""

import asyncio

from td_mcp import server_live, server_offline


def test_live_tool_profiles(monkeypatch):
    monkeypatch.delenv("TD_MCP_TOOL_PROFILE", raising=False)
    full = asyncio.run(server_live._live_list_tools(None, None)).tools
    full_http = server_live._http_tool_meta()
    assert len(full) == len(server_live._TOOL_META)
    assert len(full_http) == len(full)

    monkeypatch.setenv("TD_MCP_TOOL_PROFILE", "core")
    core = asyncio.run(server_live._live_list_tools(None, None)).tools
    core_http = server_live._http_tool_meta()
    core_names = {t.name for t in core}
    assert {t["name"] for t in core_http} == core_names
    assert 0 < len(core_names) < len(full)
    assert {"project_info", "create_node", "set_parameters", "get_errors", "search_network", "list_dialogs"} <= core_names

    monkeypatch.setenv("TD_MCP_TOOL_PROFILE", "build")
    build = asyncio.run(server_live._live_list_tools(None, None)).tools
    build_names = {t.name for t in build}
    assert core_names < build_names < {t.name for t in full}
    assert {"build_network", "edit_custom_parameters", "reinit_extensions", "dismiss_dialog"} <= build_names


def test_offline_tool_profiles(monkeypatch):
    monkeypatch.delenv("TD_MCP_TOOL_PROFILE", raising=False)
    full = asyncio.run(server_offline._offline_list_tools(None, None)).tools
    assert len(full) == 66

    monkeypatch.setenv("TD_MCP_TOOL_PROFILE", "core")
    core = asyncio.run(server_offline._offline_list_tools(None, None)).tools
    core_names = {t.name for t in core}
    assert 0 < len(core_names) < len(full)
    assert {"td_docs_search", "td_validate_build", "td_project_read", "td_journal"} <= core_names

    monkeypatch.setenv("TD_MCP_TOOL_PROFILE", "build")
    build = asyncio.run(server_offline._offline_list_tools(None, None)).tools
    build_names = {t.name for t in build}
    assert core_names < build_names < {t.name for t in full}
    assert {"td_build_3d_scene", "td_project_edit", "td_memory_save"} <= build_names
