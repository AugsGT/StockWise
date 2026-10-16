"""The MCP server. One server object serves one signed-in user.

The same server answers the assistant page (through the SDK's in-memory client) and
external MCP clients (through stdio, see the run_mcp_server command).
"""

import json

import mcp.types as types
from asgiref.sync import sync_to_async
from django.db import close_old_connections
from mcp.server.lowlevel import Server

from apps.assistant.runner import run_tool
from apps.assistant.tools import TOOLS

NOT_SIGNED_IN = {
    "code": "PERMISSION_DENIED", "message": "The token is not valid or has been revoked.", "details": {},
}


def build_server(get_user, channel, manage_connections=False):
    """`get_user` is asked on every request, so a revoked token or a disabled account
    stops working at once. `manage_connections` is for the long-running stdio process;
    inside a web request Django looks after database connections."""

    def database(function):
        def run(*args):
            if manage_connections:
                close_old_connections()
            try:
                return function(*args)
            finally:
                if manage_connections:
                    close_old_connections()

        return sync_to_async(run, thread_sensitive=True)

    def available():
        user = get_user()
        if user is None or not user.can("assistant.use"):
            return []
        return [tool for tool in TOOLS.values() if all(user.can(p) for p in tool.permissions)]

    def call(name, arguments):
        user = get_user()
        if user is None:
            return NOT_SIGNED_IN, True
        return run_tool(user, name, arguments, channel)

    async def list_tools(context, params):
        return types.ListToolsResult(tools=[
            types.Tool(name=t.name, description=t.description, input_schema=t.arguments.model_json_schema())
            for t in await database(available)()
        ])

    async def call_tool(context, params):
        result, failed = await database(call)(params.name, params.arguments)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result))],
            structured_content=result, is_error=failed,
        )

    return Server("store", on_list_tools=list_tools, on_call_tool=call_tool)
