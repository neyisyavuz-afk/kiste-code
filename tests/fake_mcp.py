"""A small MCP server for the tests (official SDK): stdio by default, ``--http <port>`` for streamable HTTP.

Tools: echo (text back), big (a large result), fail (a tool error), secret (filtered out by the allowlist
tests), untyped (schema without properties).
"""
import os
import sys

from mcp.server.mcpserver import MCPServer

server = MCPServer('kcode-fake')


@server.tool(description='Returns the text unchanged.')
def echo(text: str, times: int = 1) -> str:
    return ' '.join([text] * times)


@server.tool(description='Returns a large result (n lines).')
def big(n: int = 5000) -> str:
    return '\n'.join(f'Line {i}: ' + 'x' * 40 for i in range(1, n + 1))


@server.tool(description='Always fails.')
def fail() -> str:
    raise RuntimeError('deliberate failure')


@server.tool(description='Hidden by the allowlist on purpose.')
def secret() -> str:
    return 'secret-value'


@server.tool(description='Ends the server.')
def die() -> str:
    os._exit(3)


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--http':
        import anyio
        anyio.run(lambda: server.run_streamable_http_async(port=int(sys.argv[2])))
    else:
        server.run()
