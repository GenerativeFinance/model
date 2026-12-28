# Streamable HTTP: for local tests only

**Off.** The connector speaks over standard input and output, because then only the process that starts it can talk to it.
[`mcp/http.ts`](../../mcp/http.ts) is a function from a request to a response. It opens no port, no command or setting
turns it on, and a test fails if a file outside `tests/` uses it or listens. Only the test harness binds it, to
`127.0.0.1`, with the simulated provider.

A server for anything more is not decided. It needs an owner's request, a real authorization server and its own security
review. The handler refuses any address that is not a loopback number, and any use except `local_test`.

It follows the [MCP specification of 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

| Subject | Requirement | State |
| --- | --- | --- |
| Address | `127.0.0.1` or `::1`, never a name. Another address needs its own security review | Built |
| Origin | An `Origin` that is present and not on a fixed list gives 403. `*` and `null` cannot be listed | Built |
| Host header | Only the configured address and port, or 421. With the origin check this stops DNS rebinding | Built |
| Login | Every request needs its own access token for exactly this server, with the scope `cloudflare-connector:use`. A session ID is never a login | Built with test tokens. No authorization server |
| Permission | The scope only opens the door. The grant and the connector's policy still decide each tool and call, as over stdio | Built |
| Token use | Never passed on, kept or logged. A token for another server is refused like an unknown one | Built |
| Context | Made on the server from the verified login. Nothing from the body or a header changes principal, profile or capability | Built |
| Session | Random, bound to the login, ends after 15 minutes without a call and at revocation. A foreign session ID gives 404 | Built |
| Protocol header | `MCP-Protocol-Version` on every request after the start. A missing or unknown one gives 400 | Built. Stricter than the specification, which lets a server assume an old version |
| Streams | `GET` gives 405, and the server does not promise to announce a changed tool list | No streams, so nothing can be resumed |
| Limits | The same as in `mcp/server.ts`. Also for body size, slow bodies, requests at once and sessions per login | Built |
| Lost connection | Is not a cancellation. A change keeps its job, and the client reads its state | Built |
| Logs | Status and time per request, and the usual record of each call. No header, token, argument or result | Built |

## Tests

`tests/F/http.test.ts` covers a foreign origin, a wrong host, missing, foreign and expired tokens, a missing scope, a
replayed session, revocation during a call, oversized and slow bodies, a repeated change after a lost connection, and the
common transcript over a real socket. The official TypeScript SDK ran the same transcript, see
[`clients/compatibility-stand-in.json`](../../clients/compatibility-stand-in.json).

`not_run`: any other HTTP client, OAuth discovery, TLS, a proxy in front, and the real connector over HTTP.
