"""A tiny MCP server (Streamable HTTP, JSON responses) so Claude can use Tether's PC tools.

Only Nova's own Claude process connects to it (127.0.0.1, with the pairing token).
"""
import json

from aiohttp import web

import tools

SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _result(rid, result):
    return web.json_response({"jsonrpc": "2.0", "id": rid, "result": result})


def _error(rid, code, message):
    return web.json_response({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def make_handler(get_ctx):
    async def handle(request: web.Request):
        if request.method != "POST":
            return web.Response(status=405, headers={"Allow": "POST"})
        try:
            msg = await request.json()
        except json.JSONDecodeError:
            return _error(None, -32700, "parse error")
        if isinstance(msg, list):  # batches aren't needed by Claude Code
            return _error(None, -32600, "batch not supported")
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if rid is None:  # notification (e.g. notifications/initialized)
            return web.Response(status=202)
        if method == "initialize":
            want = params.get("protocolVersion", SUPPORTED[0])
            return _result(rid, {
                "protocolVersion": want if want in SUPPORTED else SUPPORTED[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "tether", "version": "2.0.0"},
                "instructions": "Tools that act on the user's Windows PC and phone.",
            })
        if method == "ping":
            return _result(rid, {})
        if method == "tools/list":
            return _result(rid, {"tools": tools.tool_specs()})
        if method == "tools/call":
            content, is_error = await tools.call_tool(get_ctx(), params.get("name", ""), params.get("arguments") or {})
            return _result(rid, {"content": content, "isError": is_error})
        if method in ("resources/list", "prompts/list"):
            return _result(rid, {method.split("/")[0]: []})
        return _error(rid, -32601, f"method not found: {method}")

    return handle
