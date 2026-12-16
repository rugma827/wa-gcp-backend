import json
import asyncio
import os
import re
from typing import Dict, Any, List, Optional
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.sse import sse_client


def _auth_headers(url: str) -> dict:
    """Return Authorization header for a Cloud Run URL, empty dict for localhost."""
    if "localhost" in url or "127.0.0.1" in url:
        return {}
    try:
        from shared.gcp_auth import get_identity_token
        # Audience = scheme + host only
        from urllib.parse import urlparse
        p = urlparse(url)
        audience = f"{p.scheme}://{p.netloc}"
        return {"Authorization": f"Bearer {get_identity_token(audience)}"}
    except Exception as e:
        print(f"Warning: could not get identity token for {url}: {e}")
        return {}

class MCPManager:
    def __init__(self, config_path: str = None):
        if config_path is None:
            config_path = str(Path(__file__).parent / "mcp_config.json")
        self.config_path = config_path
        self.servers: Dict[str, dict] = {}
        
        # We store the active sessions and exit stacks so we can keep connections alive
        self.sessions: Dict[str, ClientSession] = {}
        self.exit_stacks: Dict[str, AsyncExitStack] = {}
        
        self.load_config()

    def load_config(self):
        try:
            raw = Path(self.config_path).read_text(encoding="utf-8")
            # Expand ${VAR} placeholders from environment
            raw = re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), m.group(0)), raw)
            data = json.loads(raw)
            self.servers = data.get("servers", {})
        except Exception as e:
            print(f"Could not load MCP config: {e}")

    async def _connect(self, server_name: str) -> Optional[ClientSession]:
        """Open a fresh connection to the named server."""
        cfg = self.servers.get(server_name)
        if not cfg:
            print(f"Server '{server_name}' not found in configuration.")
            return None

        server_type = cfg.get("type")
        stack = AsyncExitStack()
        try:
            if server_type == "stdio":
                server_params = StdioServerParameters(
                    command=cfg.get("command"), args=cfg.get("args", []), env=cfg.get("env")
                )
                read, write = await stack.enter_async_context(stdio_client(server_params))
            elif server_type == "sse":
                url = cfg.get("url")
                if not url:
                    raise ValueError(f"SSE server '{server_name}' requires a 'url'")
                headers = _auth_headers(url)
                read, write = await stack.enter_async_context(
                    sse_client(url, headers=headers)
                )
            else:
                raise ValueError(f"Unknown server type: {server_type}")

            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()

            self.sessions[server_name] = session
            self.exit_stacks[server_name] = stack
            print(f"Connected to MCP server: {server_name} ({server_type})")
            return session
        except Exception as e:
            print(f"Failed to connect to MCP server '{server_name}': {e}")
            await stack.aclose()
            return None

    async def get_client(self, server_name: str) -> Optional[ClientSession]:
        """
        Returns an active, initialized ClientSession for the requested server name.
        Reconnects automatically if the cached session is stale.
        """
        if server_name in self.sessions:
            # Probe the session with a lightweight ping; reconnect if it's dead
            try:
                await self.sessions[server_name].list_tools()
                return self.sessions[server_name]
            except Exception:
                print(f"MCP session for '{server_name}' is stale — reconnecting...")
                try:
                    await self.exit_stacks[server_name].aclose()
                except Exception:
                    pass  # cancel scope owned by a different task — stack is already dead
                del self.sessions[server_name]
                del self.exit_stacks[server_name]

        return await self._connect(server_name)

    async def cleanup(self):
        """Clean up all active sessions and network connections."""
        for name, stack in list(self.exit_stacks.items()):
            print(f"Closing MCP connection to {name}...")
            try:
                await stack.aclose()
            except Exception:
                pass  # cancel scope owned by a different task — safe to discard
        self.sessions.clear()
        self.exit_stacks.clear()

# Global instance
mcp_manager = MCPManager()
