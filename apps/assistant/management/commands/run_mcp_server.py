"""Serves the store's tools to an external MCP client over standard input and output."""

import os

import anyio
from django.core.management.base import BaseCommand, CommandError
from mcp.server.stdio import stdio_server

from apps.accounts import services as accounts
from apps.assistant.mcp_server import build_server

TOKEN_VARIABLE = "STORE_MCP_TOKEN"


class Command(BaseCommand):
    help = f"Run the MCP server over stdio. Put a personal API token in {TOKEN_VARIABLE}."

    def handle(self, *args, **options):
        token = os.environ.get(TOKEN_VARIABLE, "")
        if accounts.user_for_token(token) is None:
            raise CommandError(f"Set {TOKEN_VARIABLE} to a valid personal API token.")
        # Standard output belongs to the protocol: nothing else may be written to it.
        server = build_server(lambda: accounts.user_for_token(token), "mcp", manage_connections=True)

        async def serve():
            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())

        anyio.run(serve)
