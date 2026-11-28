# RecallSpring on a Linux server behind a reverse proxy

Decided 2026-11-28. For when RecallSpring runs on a server at home (or any Linux machine) and you want to reach it
from your phone and other computers over HTTPS, through a reverse proxy on another machine with a public address
(for example a small VPS), connected to the server by a VPN such as WireGuard.

```
phone, laptop ──HTTPS──> reverse proxy (public address, TLS certificate)
                             │  VPN (e.g. WireGuard)
                             ▼
                          server: RecallSpring in Docker, listening on its VPN address only
```

- The server keeps everything: the database, your files and the backups. The proxy keeps nothing but its
  configuration and the certificate.
- RecallSpring listens on the server's VPN address, so neither the server's own network nor the internet reaches it
  directly; only the proxy does.
- It is the same install as [install-docker.md](install-docker.md), with three more options.

For one computer only, you do not need any of this: the normal install listens on 127.0.0.1.

## 1. The server

1. **Docker Engine** with Compose v2 from Docker's own instructions for your distribution
   (docs.docker.com/engine/install). Start it and enable it at boot.
2. The install runs as your normal user, so that user needs to use Docker: `sudo usermod -aG docker <you>`, then sign
   out and in. Members of the `docker` group can do anything a root user can on that machine; on a server only you
   use, that is the usual trade-off.
3. The VPN is up and the server has its VPN address (for example `10.0.0.2`); the proxy reaches it there.

Install, with the VPN address, the public address and the proxy's VPN address:

```sh
curl -fsSL https://recallspring.org/install.sh | sh -s -- \
  --dir /opt/recallspring \
  --bind 10.0.0.2 \
  --url https://study.example.org \
  --trusted-proxy 10.0.0.1
```

| Option | Setting in `.env` | What it does |
| --- | --- | --- |
| `--bind` | `RS_BIND` | the address the web app (4318) and the connector (4319) listen on. Never `0.0.0.0`: that would open RecallSpring to every network the server is on. |
| `--url` | `RS_REMOTE_URL` | the address people use. Passkeys, the setup link, the connector address in Settings and links from the assistant use it. |
| `--trusted-proxy` | `RS_TRUSTED_PROXIES` | the proxy's address as RecallSpring sees it (IPs or networks, comma separated). Only from there are `X-Forwarded-For` and `X-Forwarded-Proto` believed, so sign-in limits count each real client, nobody can claim another address, and the cookies are `Secure`. |

`/opt/recallspring` must exist and belong to you first (`sudo mkdir /opt/recallspring && sudo chown $USER:
/opt/recallspring`). Put the backups on another disk if you have one (`--backups`).

The install prints a one-time link with your address. Open it once the proxy works (section 2).

**Already installed?** Add `RS_BIND`, `RS_REMOTE_URL` and `RS_TRUSTED_PROXIES` to the `.env` in the install folder,
then `recallspring start`.

### Firewall and SELinux

- Docker opens its published ports itself, past firewalld's zones. Listening on the VPN address is what keeps
  RecallSpring off your home network; there is nothing to open in firewalld.
- With SELinux enforcing (Fedora, RHEL, Rocky, Alma): if a container cannot write its data folder (`recallspring logs`
  shows "Permission denied", `sudo ausearch -m avc -ts recent` shows denials), give the folders the container label:
  `sudo semanage fcontext -a -t container_file_t "/opt/recallspring/(data|backups)(/.*)?"` and then
  `sudo restorecon -R /opt/recallspring`. Not needed when Docker runs without SELinux support (its default).

## 2. The proxy

An nginx example: one new server block in its own file, so nothing else served there changes. Check it with
`nginx -t` and load it with `systemctl reload nginx` (no restart).

```nginx
server {
    listen 443 ssl;
    http2 on;
    server_name study.example.org;
    ssl_certificate     /etc/letsencrypt/live/study.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/study.example.org/privkey.pem;

    client_max_body_size 1100m;   # uploads up to 100 MB, imports of an export up to 1 GB

    location /mcp {               # the connector for Codex, Antigravity and Claude
        proxy_pass http://10.0.0.2:4319;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    location / {
        proxy_pass http://10.0.0.2:4318;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;      # replies that arrive piece by piece (chat)
        proxy_read_timeout 300s;
    }
}

server {
    listen 80;
    server_name study.example.org;
    location /.well-known/acme-challenge/ { root /var/www/letsencrypt; }
    location / { return 301 https://$host$request_uri; }
}
```

- The DNS name points to the proxy. The certificate comes from Let's Encrypt (e.g. certbot with the webroot above).
- `X-Forwarded-For $remote_addr` replaces whatever the client sent, so the address RecallSpring sees is the one nginx
  saw.
- Behind the proxy, RecallSpring sees the request from the proxy's VPN address when Docker forwards the port with
  the source kept (Linux default). To check: sign in once, then `recallspring logs` shows your own public address,
  not the proxy's.

## 3. What works from where

- **Web app and passkeys**: from anywhere, at the HTTPS address. Passkeys need that name; they do not work at an IP
  address.
- **Codex and Antigravity**: the connector at `https://study.example.org/mcp` with a token
  ([remote-connector.md](remote-connector.md)).
- **Claude** (Desktop, claude.ai, phone): the same address, and `RS_REMOTE_FROM_INTERNET=true` in `.env`, because
  Claude connects from Anthropic's cloud.
- **Sign in with ChatGPT**: not from a server. OpenAI sends the sign-in back to `http://127.0.0.1` on the computer
  that runs RecallSpring.

Tested locally on 2026-11-28 with nginx in front of a Docker install: the web app and health check through HTTPS,
`Secure` cookies over HTTPS (not over plain HTTP), passkey options for the HTTPS name (refused for another origin),
the connector answering through `/mcp`, the client address taken from the proxy only (a forged `X-Forwarded-For`
sent directly is ignored). Not tested yet: SELinux enforcing on a real server, and a certificate from Let's Encrypt.
