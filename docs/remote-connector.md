# Remote connector: an assistant on another computer

Decided 2026-11-27. When RecallSpring runs on one computer (for example a home server) and you study on another,
the assistant connects to RecallSpring's address instead of a connector installed next to it. Nothing is installed on
the computer you study on.

| Assistant | Connects from | What it needs |
| --- | --- | --- |
| Codex | the computer it runs on | an address that computer can reach (home network, VPN or internet) |
| Antigravity | the computer it runs on | the same |
| Claude (Desktop, claude.ai, phone) | Anthropic's cloud | an address reachable from the internet over HTTPS on port 443 |

The local connector (a process started by Claude Desktop, Codex or Antigravity on the computer RecallSpring runs on)
stays for installs on one computer; the remote one does not replace it.

## How it works

- `recallspring-mcp --http` serves the same tools at `http://127.0.0.1:4319/mcp` over MCP streamable HTTP (JSON
  responses). The proxy that serves RecallSpring's address sends `/mcp` there and everything else to the API.
- Every request needs either the access token of an assistant that signed in (`Authorization: Bearer rso_…`, see
  "Signing in" below) or a connector token in `Authorization: Bearer rsc_…` or `X-API-Key: rsc_…`. Without one the
  answer is `401` with `WWW-Authenticate: Bearer resource_metadata="<address>/.well-known/oauth-protected-resource/mcp"`,
  which starts the assistant's sign-in. The process checks a new token with the API
  (`GET /api/v1/connector/hello`, counted like any connector request) and remembers an accepted one for 5 minutes;
  each tool call is checked again by the API. A revoked token stops working at once for tools and within 5 minutes
  for new connections.
- An MCP session belongs to the token that began it; a request with another token gets 404.
- Tokens are the normal connector tokens: per assistant, stored by the API only as a hash, revocable in
  Settings › Assistants, counted towards the daily request limit, and the assistant's grades are labelled with its
  name. The remote process keeps no token file and no secret of its own.
- DNS rebinding protection stays on: only the public address and this computer may call.
- A signed-in assistant's access token is accepted until it ends (one hour), not for the usual 5 minutes.

## Signing in (OAuth, 2026-12-07)

Claude (claude.ai, Desktop, phone) and Codex sign in to RecallSpring at its address instead of using a copied token
(ADR-016 §9). The assistant reads the server's metadata, opens RecallSpring's own sign-in page
(`/oauth/consent`), and the learner checks who is asking and presses **Allow**. Nothing is copied by hand.

| Address | What |
| --- | --- |
| `/.well-known/oauth-protected-resource/mcp` (and without `/mcp`) | resource `<address>/mcp`, this server as its authorization server, scope `connector` |
| `/.well-known/oauth-authorization-server` | the endpoints below; PKCE `S256` only; `client_id_metadata_document_supported`; public clients (`none`) |
| `/oauth/authorize` | checks the app and its exact return address, then sends the browser to the sign-in page |
| `/oauth/token` | a code (once, within a minute, with PKCE) for an access token (1 hour) and a refresh token (30 days, used once: each use gives a new one) |
| `/oauth/register` | dynamic registration for apps without a metadata document; public clients only |

- **Which apps.** With `RS_DEPLOYMENT=cloud` only known return addresses (`claude.ai`, `claude.com`, `chatgpt.com`)
  and apps on the learner's own computer (`http://127.0.0.1`, `http://localhost`, any port) may sign in. A server
  of one's own accepts any https app; its page warns "RecallSpring does not know this app" and names the address it
  returns to.
- **Client ID metadata documents.** An app whose `client_id` is an https address (Claude's way) is read from that
  address: public internet only (names are resolved; never this server's own network), no redirects, at most
  16 KB and 5 seconds, read again after a day.
- **One permission:** exactly what a connector token allows (read, plus saving answers, grades, questions and
  notes; never delete or settings). The page says so.
- **Every new sign-in asks.** Refreshing a running one never does.
- **Ends** on Disconnect (Settings › Assistants), a password change or sign-in link, suspension or deletion of the
  account, a refresh token or code used twice (it may have been copied), a change of the server's address, or 30
  days without use. History records each sign-in and why it ended.
- Codes, tokens and request ids are random and stored only as SHA-256 hashes. A sign-in counts like the assistant's
  token: the same daily limit, per-learner limits and grade labels.
- `/oauth/authorize` (60 a minute), `/oauth/token` (120 a minute) and `/oauth/register` (20 an hour) are limited per
  address in the app. No proxy change is needed on a server whose proxy already sends everything except `/mcp` to
  the app.

## Server settings

In `services/api/.env` and for the remote process:

| Setting | Meaning |
| --- | --- |
| `RS_REMOTE_URL` | the address other computers use, for example `https://study.example.org` (no path). Settings then shows `…/mcp` and the "From another computer" steps. Empty: the connector works on this computer only. |
| `RS_REMOTE_FROM_INTERNET` | `true` only when that address is reachable from the internet over HTTPS on port 443; Settings then shows the Claude steps. |
| `RS_API_URL` | for the remote process: where the API listens (default `http://127.0.0.1:4318`). |

Start it next to the API:

```powershell
$env:RS_REMOTE_URL = "https://study.example.org"
services\mcp\.venv\Scripts\recallspring-mcp --http --port 4319
```

The proxy route (nginx example; an additive `location`, validated with `nginx -t` and reloaded gracefully):

```nginx
location /mcp {
    proxy_pass http://127.0.0.1:4319;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 120s;
}
```

Opening an address to the internet is an infrastructure step on the server and proxy: it needs its own approval and
changes nothing on other sites served there.

Each token sends at most 4 calls to the API at once (`RS_MCP_API_CONCURRENCY`) and the connector at most 16 in all
(`RS_MCP_API_TOTAL`), so one learner's assistant never slows another's; a refused token is answered for a minute
without asking the API again, and each learner has a per-minute limit in the API (ADR-016 §7). Do not limit `/mcp`
per address in the proxy: assistants such as Claude call from their provider's cloud, so many learners share a few
addresses and would slow one another.

## Set up an assistant

Settings › Assistants › the assistant › Set up (or Manage › Set up again or on another computer) ›
**From another computer**:

**Claude** (claude.ai, Desktop and phone; needs `RS_REMOTE_FROM_INTERNET=true`):

1. In Claude: Settings › Connectors › **Add custom connector**. Name it RecallSpring and paste `…/mcp`; leave the
   advanced settings (client ID, secret) empty. Adding it once at claude.ai is enough for the Desktop and phone apps.
2. Claude opens RecallSpring's sign-in: check that it says Claude and returns you to claude.ai, then **Allow**.
3. **Check connection**.

**Codex** (sign-in): add `[mcp_servers.recallspring]` with `url = "https://study.example.org/mcp"` to
`~/.codex/config.toml`, run `codex mcp login recallspring`, press **Allow** in the browser, then **Check connection**.
A token (below) still works, for example for an older Codex.

**With a token** (Antigravity, or Codex if preferred):

1. **Make a token** for the assistant. It is shown once.
2. **Codex:** `setx RECALLSPRING_TOKEN "<the token>"` in PowerShell on the computer you study on (only your Windows
   account can read it), then add to `~/.codex/config.toml` and restart Codex:

   ```toml
   [mcp_servers.recallspring]
   url = "https://study.example.org/mcp"
   bearer_token_env_var = "RECALLSPRING_TOKEN"
   ```

   **Antigravity:** add `"recallspring": {"serverUrl": "https://study.example.org/mcp", "headers": {"Authorization":
   "Bearer <the token>"}}` under `mcpServers` in `~/.gemini/config/mcp_config.json`, then restart Antigravity.

3. **Check connection** waits for the assistant's first request (the token's "last used" time) and then says
   Connected.

Disconnect in Settings revokes all of an assistant's tokens and ends its sign-ins at once (recorded in History);
each sign-in also has its own Disconnect. Unticking an assistant asks whether to disconnect it too. ChatGPT's
connectors and apps RecallSpring does not know are listed under "Other apps signed in".
