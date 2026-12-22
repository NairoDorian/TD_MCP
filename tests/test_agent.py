"""Test agent script compilation and schemas."""

from bridge.td_mcp_agent import TOOLS_SCHEMA, _execute_tool


def test_agent_schema():
    assert len(TOOLS_SCHEMA) > 10
    names = [t["function"]["name"] for t in TOOLS_SCHEMA]
    assert "create_node" in names
    assert "build_and_verify" in names
    for n in ["connect_nodes", "rename_node", "copy_node", "auto_layout",
              "get_node", "set_node_color", "set_node_comment", "map_network", "save_tox",
              "disconnect_nodes", "get_connections", "exec_node_method", "snapshot_network",
              "restore_network", "get_performance", "validate_network", "set_flags",
              "find_nodes", "set_node_position", "timeline", "export_recipe", "import_recipe",
              "caption_viewport"]:
        assert n in names, n
    print("ok  agent schemas compile correctly and include extended tools")


def test_tool_execution_mock():
    # If the bridge is not running, _execute_tool should fail gracefully returning {"ok": False}
    res = _execute_tool("project_info", {}, port=9999)  # unused port
    assert res["ok"] is False
    assert "error" in res
    print("ok  tool execution handles errors gracefully when bridge is offline")


def test_save_and_load_session_accept_dict_and_str(tmp_path, monkeypatch):
    import bridge.td_mcp_agent as agent
    monkeypatch.setattr(agent, "SESSION_DIR", str(tmp_path))
    agent.clear_session_memory()
    s_path = str(tmp_path / "custom.json")
    saved = agent._save_session({"session_id": "s1", "path": s_path})
    assert saved["ok"] is True
    assert (tmp_path / "custom.json").is_file()
    agent.clear_session_memory()
    loaded = agent._load_session({"path": s_path})
    assert loaded["ok"] is True
    assert loaded["session_id"] == "custom"
    # Defensive string compatibility
    saved2 = agent._save_session("s2")
    assert saved2["ok"] is True
    loaded2 = agent._load_session("s2")
    assert loaded2["ok"] is True
    assert loaded2["session_id"] == "s2"
