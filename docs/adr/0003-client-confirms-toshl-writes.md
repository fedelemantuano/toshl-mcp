# Collect confirmation in the MCP client

Toshl MCP instances start in read-only mode. The operator enables write tools
explicitly at startup. For a deletion, Toshl MCP prepares an impact preview
and checks the target and its affected records again before writing. The MCP
client presents the preview and collects the user's confirmation. The client
also previews and confirms groups of writes before starting them.

MCP clients differ in how they present confirmation. This boundary supports
clients through the ordinary tool interface. The server checks the operation's
current impact, and the client is responsible for consent.

[MCP tool interaction model](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#user-interaction-model)
