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
| `/oauth/revoke` | the app signs out (RFC 7009): its sign-in ends |
| `/oauth/register` | dynamic registration for apps without a metadata document; public clients only |

- **Only on https.** Sign-in is offered when `RS_REMOTE_URL` is an https address (or this computer's, for trying
  it out); on a plain http address over a network the metadata answers 404 and assistants use a connector token, so
  codes and tokens never travel unencrypted.
- **Which apps.** With `RS_DEPLOYMENT=cloud` only the documented return addresses of Claude
  (`https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`) and ChatGPT
  (`https://chatgpt.com/connector_platform_oauth_redirect`, `https://chatgpt.com/connector/oauth/<id>`), and apps
  on the learner's own computer (`http://127.0.0.1`, `http://localhost`, any port) may sign in. A server of one's
  own accepts any https app with a plain host name and the default port; its page warns "RecallSpring does not know
  this app" and names the address it returns to.
- **Who counts as known (2026-12-07, after the independent review).** Only what the server verified: one of the
  return addresses above, or Claude Code's published metadata address. An app never becomes known by the name it
  gives itself; an app on the learner's computer called "Codex" is shown as "an app on your computer calling itself
  Codex" (its name still labels its grades), and so is its row in Settings and its entry in History after Allow
  ("An app calling itself Claude", 2026-12-08). Every page says to allow only a sign-in the learner started: as a
  warning for apps on the learner's computer and unknown apps, and for Claude and ChatGPT "only if you just added
  RecallSpring in your own Claude".
- **Errors go back to the app on their own** only at the known return addresses and on the learner's computer;
  any other app's malformed request shows RecallSpring's page, so a link on the server's address cannot send a
  browser to an address anyone registered.
- **Client ID metadata documents.** An app whose `client_id` is an https address (Claude's way) is read from that
  address: public internet only (names are resolved; never this server's own network), no redirects, uncompressed,
  at most 16 KB and 5 seconds for the whole read (a watchdog cuts off connecting, headers and body alike), no
  database connection held meanwhile, at most eight at once and two per caller, read again after a day. An address
  that could not be read is answered from memory for a minute. When reading again fails or every place is taken, a
  document stored in the last 7 days still serves, so an app that signed in before is not shut out.
- **One permission:** exactly what a connector token allows (read, plus saving answers, grades, questions and
  notes; never delete or settings). The page says so.
- **Every new sign-in asks.** Refreshing a running one never does. The same app signing in again for the same
  learner replaces its earlier sign-in when the app is reached through the internet (Claude, ChatGPT) or registered
  itself (Codex registers once per computer: two computers, two sign-ins). Claude Code's published metadata address
  is the same on every computer, so there each computer keeps its own sign-in, and one not used for 30 days ends.
- **Ends** on Disconnect (Settings › Assistants), a password change or sign-in link (a code allowed in the last
  minute is cancelled too), suspension or deletion of the account, the app signing out, a code used twice, a
  refresh token used again more than 30 seconds after its first use, or sooner from another address than the first
  use (it may have been copied; sooner from the same address it is an app that retried: refused, the sign-in goes
  on, and History notes it), a change of the server's address, or 30 days without use. History records each
  sign-in and why it ended.
- Codes, tokens and request ids are random and stored only as SHA-256 hashes. A sign-in counts like the assistant's
  token: the same daily limit, per-learner limits and grade labels. The remote connector keeps one API client per
  sign-in, so an assistant's MCP session goes on when its hourly access token changes; all of them share one
  connection pool and send their token with each request. Its 401 names the sign-in metadata only while the API
  offers sign-in for that same address (asked once a minute), so a connector the API has no address for (Docker
  without `RS_REMOTE_URL`) never sends an assistant in a circle.
- **Limits.** Per caller in the app (an IPv6 caller counts by its /64): `/oauth/authorize` 60 a minute and 20
  sign-in requests started in 10 minutes; `/oauth/token` and `/oauth/revoke` 120 a minute; `/oauth/register` 20
  attempts an hour and 20 registrations made a day. Server-wide, as a last resort far above any caller's share:
  past 5000 unanswered sign-in requests the oldest expire (the newest always gets through), and 5000 registrations
  made a day (refused ones never count). Over a limit the answer is `429` with `Retry-After` (the page says "busy"
  for `/oauth/authorize`). A body over 64 KB on these paths is `413`, whatever its framing.
  The limits see the caller's address only when the proxy is in `RS_TRUSTED_PROXIES`.
- **Claude's and ChatGPT's own addresses (2026-12-10).** Their servers register, read metadata and exchange tokens
  for every learner who connects them, from a few addresses. An address inside a range the provider publishes counts
  as that provider, one caller with larger shares: `/oauth/token` and `/oauth/revoke` 1200 a minute,
  `/oauth/register` 200 attempts an hour and 1000 registrations made a day (only registrations whose every return
  address is that provider's own callback; anything else from its range has the ordinary share), and six metadata
  reads at once. A refresh token used again from another of the provider's addresses is therefore the same caller
  (refused, not ended). Being in a range never makes an app known: only its return address does. Anthropic's
  outbound ranges are built in (they "will not change without notice"); OpenAI's list (`chatgpt-connectors.json`)
  is built in as a dated copy and "can change": an operator may keep a newer copy, as OpenAI serves it, and name it
  in `RS_OAUTH_OPENAI_RANGES_FILE` (in the Docker install, for example, save it in the data folder with
  `curl -fsSL -o data/openai-ranges.json https://openai.com/chatgpt-connectors.json`, set
  `RS_OAUTH_OPENAI_RANGES_FILE=/data/openai-ranges.json` in `.env`, then `recallspring start`; a newer file is read
  without a restart). RecallSpring never fetches the list itself. A broken file, or one with a range wider than /8,
  is not used and the built-in copy serves. A list that is out of date only gives ChatGPT's new addresses the
  ordinary shares.
- **Apps that sign in (2026-12-10).** *Settings › Server › Apps that sign in* shows which apps signed learners in
  (how many learners each, never who). End an app's sign-ins, block one registration, block an app RecallSpring does
  not know, or block a return host; known assistants are never blocked as a whole. On a server whose page cannot be
  reached: `recallspring oauth-apps` (list), `recallspring oauth-apps block <client_id> --also-host`,
  `recallspring oauth-apps block-host <host>`. With alerts set up (*Settings › Server › Alerts*), your phone hears
  of an unknown app the first time it signs a learner in from a return host.
- **Housekeeping.** An app that never started a sign-in is forgotten after a day; one that did keeps its
  registration a year after its last use (the app keeps its `client_id` and cannot learn it was forgotten).
- No proxy change is needed on a server whose proxy already sends everything except `/mcp` to the app.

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
**From another computer**. A new account sees the same steps in its first steps (/welcome, 2026-12-10), where each
assistant's box turns green by itself once it signs in or first uses a token.

**Claude** (claude.ai, Desktop and phone; needs `RS_REMOTE_FROM_INTERNET=true`):

1. Press **Add to Claude** in RecallSpring (the first steps or Settings › Assistants). It opens claude.ai's **Add custom
   connector** window with the name RecallSpring and the address `…/mcp` filled in
   (`https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=RecallSpring&connectorUrl=<the
   address, percent-encoded>`); claude.ai shows that the values came from a link, and nothing is added until the
   learner confirms. Check them, add it, then press **Connect**. By hand: Settings › Connectors › **Add custom
   connector**, name it RecallSpring and paste `…/mcp`; leave the advanced settings (client ID, secret) empty. Adding
   it once at claude.ai is enough for the Desktop and phone apps. On a Team or Enterprise plan an Owner adds custom
   connectors for the organisation.
2. Claude opens RecallSpring's sign-in: check that it says Claude and returns you to claude.ai, then **Allow**.
3. **Check connection**.

**ChatGPT** (2026-12-10):

- *The ChatGPT app on a computer* includes Codex and uses Codex's MCP servers: Settings › Plugins › MCPs ›
  **Add server**, name RecallSpring, type Streamable HTTP, the address `…/mcp`, no header. It signs in as Codex,
  with OpenAI's published metadata address `https://chatgpt.com/oauth/codex/client.json` and a return address on
  the learner's computer (loopback), so RecallSpring's page names Codex and warns that the app runs on this
  computer. Such a sign-in counts for Codex and for ChatGPT (`openai_app` on the sign-in; Settings › Assistants and
  the first steps turn green for either). Tested 2026-12-10: the app listed the learner's courses.
- *chatgpt.com* (OpenAI's cloud; needs `RS_REMOTE_FROM_INTERNET=true`; Business, Enterprise and Edu plans per
  OpenAI's help, read 2026-12-10): **Plugins › + › Add custom MCP server**, the address `…/mcp`, OAuth, then
  **Allow** on RecallSpring's sign-in (it returns to chatgpt.com). Not yet tested with a real account.

ChatGPT's menus change often; the address and the sign-in are what matter. Sign in with ChatGPT (chat inside
RecallSpring) is only for RecallSpring on one's own computer.

**Codex** (sign-in): add `[mcp_servers.recallspring]` with `url = "https://study.example.org/mcp"` to
`~/.codex/config.toml`, run `codex mcp login recallspring`, press **Allow** in the browser, then **Check connection**.
(`codex mcp add recallspring --url …` writes the same entry and opens the sign-in at once.) `codex mcp logout`
forgets the sign-in only on that computer, and the server is not told: to end it, press **Disconnect** in
**Settings › Assistants** (tested 2026-12-17). A token (below) still works, for example for an older Codex.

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
