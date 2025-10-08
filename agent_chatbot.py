#!/usr/bin/env python3
"""
CData Connect AI Agent Chatbot using Claude Agent SDK.
Demonstrates building production-ready AI agents with stateful conversations,
automatic context management, and native MCP tool integration.
"""

import os
import json
import base64
import asyncio
from typing import Optional, Dict, Any
from functools import partial
import requests
from claude_agent_sdk import query, ClaudeSDKClient, ClaudeAgentOptions, tool, create_sdk_mcp_server
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


class MCPClient:
    """Client for interacting with CData Connect AI MCP server over HTTP."""

    def __init__(self, server_url: str, email: Optional[str] = None, access_token: Optional[str] = None):
        self.server_url = server_url.rstrip('/')
        self.session = requests.Session()

        # Set default headers for MCP JSON-RPC
        self.session.headers.update({
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream'
        })

        if email and access_token:
            # Basic authentication: email:personal_access_token
            credentials = f"{email}:{access_token}"
            encoded_credentials = base64.b64encode(credentials.encode()).decode()
            self.session.headers.update({
                'Authorization': f'Basic {encoded_credentials}'
            })

    def _parse_sse_response(self, response_text: str) -> dict:
        """Parse Server-Sent Events (SSE) response."""
        # SSE format: event: message\ndata: {...}\n\n
        for line in response_text.split('\n'):
            if line.startswith('data: '):
                data_json = line[6:]  # Remove 'data: ' prefix
                return json.loads(data_json)
        raise ValueError("No data found in SSE response")

    def list_tools(self) -> list:
        """Get available tools from the MCP server."""
        response = self.session.post(
            self.server_url,
            json={
                "jsonrpc": "2.0",
                "method": "tools/list",
                "params": {},
                "id": 1
            }
        )
        response.raise_for_status()

        # Parse SSE response
        result = self._parse_sse_response(response.text)
        return result.get("result", {}).get("tools", [])

    def call_tool(self, tool_name: str, arguments: dict) -> dict:
        """Call a tool on the MCP server."""
        response = self.session.post(
            self.server_url,
            json={
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": arguments
                },
                "id": 2
            }
        )
        response.raise_for_status()

        # Parse SSE response
        result = self._parse_sse_response(response.text)
        return result.get("result", {})


class MCPAgentChatbot:
    """
    Production-ready AI agent chatbot for CData Connect AI.
    Uses Claude Agent SDK for stateful conversations and automatic context management.
    """

    def __init__(self, mcp_server_url: str, email: Optional[str] = None, access_token: Optional[str] = None):
        self.mcp_client = MCPClient(mcp_server_url, email, access_token)

        # Load available tools from MCP server
        print("Connecting to CData Connect AI MCP server...")
        self.mcp_tools_list = self.mcp_client.list_tools()

        print(f"✓ Loaded {len(self.mcp_tools_list)} tools from MCP server")
        if self.mcp_tools_list:
            print("  Available tools:")
            for tool_info in self.mcp_tools_list[:5]:  # Show first 5
                print(f"    - {tool_info.get('name', 'unknown')}")
            if len(self.mcp_tools_list) > 5:
                print(f"    ... and {len(self.mcp_tools_list) - 5} more")

        # Create custom MCP tool wrappers for the Agent SDK
        self.agent_tools = self._create_agent_tools()

        # Create MCP server for Agent SDK
        self.mcp_server = create_sdk_mcp_server(
            name="cdata_connect",
            tools=self.agent_tools
        )

    async def _tool_handler(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Call the MCP tool and return results."""
        print(f"Calling tool: {tool_name}")
        result = self.mcp_client.call_tool(tool_name, args)

        # Format result for Agent SDK
        return {
            "content": [{
                "type": "text",
                "text": json.dumps(result, indent=2)
            }]
        }

    def _create_agent_tools(self) -> list:
        """Create Agent SDK tool wrappers for MCP tools."""
        agent_tools = []

        for tool_info in self.mcp_tools_list:
            tool_name = tool_info.get("name")
            tool_description = tool_info.get("description", "")
            tool_schema = tool_info.get("inputSchema", {})

            # Create tool with decorator using partial to bind tool_name
            agent_tool = tool(
                name=tool_name,
                description=tool_description,
                input_schema=tool_schema
            )(partial(self._tool_handler, tool_name))

            agent_tools.append(agent_tool)

        return agent_tools

    async def _extract_response(self, message_stream) -> str:
        """Extract final response from message stream."""
        async for message in message_stream:
            if hasattr(message, 'result'):
                return str(message.result)
        return ""

    async def chat_once(self, user_message: str) -> str:
        """
        Send a single query and get a response.
        Creates a new session for each query.
        """
        options = ClaudeAgentOptions(
            system_prompt="You are a helpful assistant with access to CData Connect AI data sources.",
            mcp_servers={"cdata_connect": self.mcp_server},
            permission_mode="bypassPermissions"  # Auto-approve all tools for CLI
        )

        return await self._extract_response(query(prompt=user_message, options=options))

    def create_session(self) -> ClaudeSDKClient:
        """
        Create a stateful conversation session.
        Maintains context across multiple turns.

        IMPORTANT: Must be used with async context manager (async with)
        to ensure proper cleanup of resources and API connections.

        Example:
            client = chatbot.create_session()
            async with client:
                response = await chatbot.chat_session(client, "Hello")
        """
        options = ClaudeAgentOptions(
            system_prompt="You are a helpful assistant with access to CData Connect AI data sources.",
            mcp_servers={"cdata_connect": self.mcp_server},
            permission_mode="bypassPermissions"  # Auto-approve all tools for CLI
        )

        return ClaudeSDKClient(options=options)

    async def chat_session(self, client: ClaudeSDKClient, user_message: str) -> str:
        """Send a message in a stateful session."""
        # Send query and receive response
        await client.query(user_message)

        return await self._extract_response(client.receive_response())


async def interactive_mode(chatbot: MCPAgentChatbot):
    """Run the chatbot in interactive mode with stateful sessions."""
    print("\nChatbot ready! Type 'quit' to exit.\n")

    # Create a stateful session
    client = chatbot.create_session()

    # Use async context manager to ensure proper resource cleanup
    async with client:
        while True:
            try:
                user_input = input("You: ").strip()

                if not user_input:
                    continue

                if user_input.lower() in ['quit', 'exit', 'q']:
                    print("Goodbye!")
                    break

                # Use the stateful session for continuous conversation
                response = await chatbot.chat_session(client, user_input)
                print(f"\nAssistant: {response}\n")

            except KeyboardInterrupt:
                print("\nGoodbye!")
                break
            except Exception as e:
                print(f"Error: {e}\n")


async def main():
    """Run the chatbot in interactive mode."""
    # CData Connect AI MCP Server configuration
    MCP_SERVER_URL = "https://mcp.cloud.cdata.com/mcp/"

    # Get credentials from environment
    CDATA_EMAIL = os.environ.get("CDATA_EMAIL")
    CDATA_ACCESS_TOKEN = os.environ.get("CDATA_ACCESS_TOKEN")

    print("=== CData Connect AI Agent Chatbot ===")
    print(f"MCP Server: {MCP_SERVER_URL}\n")

    # Handle Basic authentication
    email = CDATA_EMAIL
    access_token = CDATA_ACCESS_TOKEN

    if not email or not access_token:
        print("⚠️  CData credentials not found.")
        print("\nThis app requires your CData email and personal access token.")
        print("\nTo configure:")
        print("  export CDATA_EMAIL='your_email@example.com'")
        print("  export CDATA_ACCESS_TOKEN='your_personal_access_token'")
        print("\nOr enter your credentials now:\n")

        if not email:
            email = input("CData Email: ").strip()
        if not access_token:
            access_token = input("Personal Access Token: ").strip()

        if not email or not access_token:
            print("\n✗ Both email and access token are required.\n")
            return

        print("\n✓ Credentials accepted\n")

    try:
        chatbot = MCPAgentChatbot(MCP_SERVER_URL, email, access_token)
    except Exception as e:
        print(f"✗ Error connecting to MCP server: {e}")
        print("\nPossible issues:")
        print("  - Invalid email or access token")
        print("  - Network connectivity issues")
        print("  - Server unavailable")
        return

    await interactive_mode(chatbot)


if __name__ == "__main__":
    asyncio.run(main())
