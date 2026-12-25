# Streamable HTTP: specification only

**Not implemented.** The server speaks over standard input and output, because then only the process that starts it can
talk to it. This page says what an HTTP transport must do before anyone builds one. An owner has to ask for it first.

It follows the [MCP specification of 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

| Subject | Requirement |
| --- | --- |
| Address | Bind to `127.0.0.1`. Another address needs its own security review |
| Origin | Refuse a request whose `Origin` is present and not on a fixed list with 403. This stops DNS rebinding |
| Host header | Accept only the configured name and port |
| Login | Every request needs its own access token for exactly this server. A session ID is never a login |
| Token use | Never pass a client's token on to Cloudflare. Never accept a token that was issued for something else |
| Context | Made on the server from the verified login. Nothing from the body or a header changes principal, profile or capability |
| Session | Random, bound to the login, ends after 15 minutes without a call and at revocation. A foreign session ID gives 404 |
| Protocol header | `MCP-Protocol-Version` on every request after the start. An unknown one gives 400 |
| Resumed streams | Event IDs are bound to one session and one stream. No event is sent on another stream |
| Limits | The same as in `mcp/server.ts`: size, calls at once, deadlines. Also a limit for connections and slow bodies |
| Lost connection | Is not a cancellation. A change keeps its job, and the client reads its state |
| Logs | Tool, decision, time and `auditId`. No header, token, argument or result |

## Tests that must exist first

Foreign origin, wrong host, missing and foreign token, replayed session, revocation during a stream, oversized and slow
body, a repeated change after a lost connection, and the common transcript of `clients/transcript-core.json`.
