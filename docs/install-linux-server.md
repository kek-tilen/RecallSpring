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

**A disk that can mount late.** A USB disk, or any disk with `nofail` in `/etc/fstab`, may mount after Docker has
started RecallSpring. A container then keeps seeing the empty folder that was there before, and every backup fails
until RecallSpring restarts. Two settings prevent it:

- Backups: mount the disk (or a bind mount of a folder on it) **exactly** at the folder you gave as `--backups`, and add
  `RS_BACKUP_MOUNT=rslave` to `.env`. A disk that mounts later is then seen without a restart. It does not work for a
  folder deeper inside the disk, and it is for Linux only.
- Uploads: let Docker wait for the disk with `RS_DATA_HOST_DIR`, so that nothing is written beside it. With the disk
  mounted at `/srv/data`, `sudo systemctl edit docker` and add the two lines below. They apply from the next start of
  the computer; Docker then does not start while that disk is missing.

```ini
[Unit]
RequiresMountsFor=/srv/data
```

**Uploads on a bigger disk.** The uploads, secrets and run state live in `data` in the install folder. Some
installers give `/` only a part of the disk (Rocky Linux, RHEL and Alma: 70 GB, the rest in `/home`). To keep them
elsewhere, stop RecallSpring, copy the folder with its owner and permissions, point `RS_DATA_HOST_DIR` in `.env`
at it and start again; keep the old folder until the new one works:

```sh
recallspring backup && recallspring stop
sudo cp -a /opt/recallspring/data /home/recallspring-data   # any folder on the bigger disk
echo 'RS_DATA_HOST_DIR=/home/recallspring-data' >> /opt/recallspring/.env
recallspring start
```

With SELinux enforcing, give the new folder the same label as the old one (`sudo chcon -R --reference
/opt/recallspring/data /home/recallspring-data`). The database stays in Docker's own volume.

The install prints a one-time link with your address. Open it once the proxy works (section 2).

**Already installed?** Add `RS_BIND`, `RS_REMOTE_URL` and `RS_TRUSTED_PROXIES` to the `.env` in the install folder,
then `recallspring start`.

**Inviting others?** Name yourself as this server's operator: set `RS_OPERATOR_NAME` (a name) and
`RS_OPERATOR_CONTACT` (an e-mail or an https address) in the `.env` in the install folder, then
`recallspring start`. Learners see them on the join and sign-in pages and in Settings › Data & backups › Privacy, next
to the [Privacy Notice](https://recallspring.org/privacy/) and the
[Data Retention & Deletion Policy](https://recallspring.org/retention/). Under the GDPR you are the controller of
their data. Until both are set, Settings › Server reminds you and the join page says the operator is not named.

To email invitations, sign-in notices and links for a forgotten password, set up a mail server: [docs/email.md](email.md) (optional).

To let anybody make an account, within limits you set: [docs/open-sign-up.md](open-sign-up.md) (off until you turn it on).

Turn on two-step sign-in for your own account, and keep a copy of the server's key:
[docs/two-step-sign-in.md](two-step-sign-in.md).

### Firewall and SELinux

- Docker opens its published ports itself, past firewalld's zones. Listening on the VPN address is what keeps
  RecallSpring off your home network; there is nothing to open in firewalld.
- With SELinux enforcing (Fedora, RHEL, Rocky, Alma): if a container cannot write its data folder (`recallspring logs`
  shows "Permission denied", `sudo ausearch -m avc -ts recent` shows denials), give the folders the container label:
  `sudo semanage fcontext -a -t container_file_t "/opt/recallspring/(data|backups)(/.*)?"` and then
  `sudo restorecon -R /opt/recallspring`. Not needed when Docker runs without SELinux support (its default:
  `docker info` lists no `selinux` under Security Options), which is how it was tested on Rocky Linux 10.1.

### Rocky Linux, RHEL and Alma 10

Docker's packages install, but the daemon may not start (`journalctl -u docker` says why). Two gaps were found on
Rocky Linux 10.1 on 2026-11-28:

- `failed to create NAT chain DOCKER: ... 'ipv4' is not a valid backend`: firewalld needs the `iptables` command
  to add Docker's rules. `sudo dnf install iptables-nft`, then `sudo systemctl restart firewalld` (it checks for
  `iptables` only when it starts) and `sudo systemctl start docker`.
- `Extension addrtype revision 0 not supported, missing kernel module?`: the running kernel has no
  `kernel-modules-extra` (where RHEL 10 keeps `xt_addrtype`, `nft_compat` and `br_netfilter`). Install it for the
  running kernel (`sudo dnf install kernel-modules-extra-$(uname -r)`). If the repository only has it for a newer
  kernel, install that kernel with it (`kernel`, `kernel-modules-extra`, and `kernel-devel` when drivers are built
  with DKMS) and reboot. Before the reboot, `sudo dkms status` should show every DKMS driver (a graphics driver, for
  example) as `installed` for the new kernel; build it with `sudo dkms install <module>/<version> -k <kernel>`, or a
  newer driver version if it does not build. The previous kernel stays in the boot menu.

## 2. The proxy

An nginx example: one new site in its own file (for example `/etc/nginx/sites-available/recallspring`, linked from
`sites-enabled`), so nothing else served there changes. Check it with `nginx -t` and load it with
`systemctl reload nginx` (no restart).

```nginx
# Requests per address on the web routes (ADR-016 §7): a coarse guard against floods. Each learner also has a
# per-minute limit in the API. Keep the rate generous: many learners may share one address (a university network).
# Not on /mcp: assistants such as Claude call from their provider's cloud, so many learners arrive from few
# addresses; the connector limits each token instead.
limit_req_zone $binary_remote_addr zone=recallspring:10m rate=30r/s;

server {
    listen 443 ssl http2;         # nginx 1.25.1 and newer: "listen 443 ssl;" and "http2 on;" instead
    server_name study.example.org;
    ssl_certificate     /etc/letsencrypt/live/study.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/study.example.org/privkey.pem;

    client_max_body_size 1100m;   # uploads up to 100 MB, imports of an export up to 1 GB

    location /mcp {               # the connector for Codex, Antigravity and Claude
        proxy_pass http://10.0.0.2:4319;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 120s;
    }

    location / {
        proxy_pass http://10.0.0.2:4318;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;      # replies that arrive piece by piece (chat)
        proxy_read_timeout 300s;
        limit_req zone=recallspring burst=120 nodelay;
        limit_req_status 429;
    }
}

server {
    listen 80;
    server_name study.example.org;
    location ^~ /.well-known/acme-challenge/ { root /var/www/letsencrypt; }
    location / { return 301 https://$host$request_uri; }
}
```

- The DNS name points to the proxy. Add the port 80 block first (it is enough for the certificate), reload, then get
  the certificate from Let's Encrypt with certbot and the webroot above:
  `sudo certbot certonly --webroot -w /var/www/letsencrypt -d study.example.org`. Then add the 443 block and reload
  again. Certbot from the distribution renews by itself (`systemctl list-timers certbot.timer`); a deploy hook in
  `/etc/letsencrypt/renewal-hooks/deploy/` with `nginx -t && systemctl reload nginx` makes nginx use the new
  certificate. `sudo certbot renew --dry-run` checks the renewal.
- If this is the only site on port 443 there, nginx also answers HTTPS for any other name and for the bare IP with
  this certificate and RecallSpring. To refuse those instead, add
  `server { listen 443 ssl default_server; ssl_reject_handshake on; }` to the same file.
- When the RecallSpring server is off, nginx waits up to 60 s and then shows its own error page. A clear page instead, a
  message on your phone and one to your learners: [outages.md](outages.md).
- `X-Forwarded-For $remote_addr` replaces whatever the client sent, so the address RecallSpring sees is the one nginx
  saw.
- Behind the proxy, RecallSpring sees the request from the proxy's VPN address when Docker forwards the port with
  the source kept (Linux default). To check: sign in once, then `recallspring logs` shows your own public address,
  not the proxy's.

## 3. Moving your data from another computer

Make a backup there (Settings › Backups › Back up now, or `recallspring backup`), copy its current deletion journal and its snapshot folder and the
`files` folder next to it (from the backups folder) into a folder under the server's backups folder, for example
`<backups>/from-laptop/snapshots/<name>` and `<backups>/from-laptop/files`, and restore it into a new database:

```sh
/opt/recallspring/recallspring admin backup-restore --from /backups/from-laptop --snapshot <name> \
  --removed-list /backups/from-laptop/removed-for-good.jsonl \
  --database recallspring_restored --storage /data/storage-restored
```

Then switch to it as in [install-docker.md](install-docker.md#7-going-back-restore-a-backup), with the same deletion
journal at the configured path. Stop the old computer's API and worker before the final backup so its data stays
fixed. The recovered database has your account. Sign in with your password, register a passkey at the HTTPS address
if you use one, and reconnect assistants with fresh credentials.

## 4. What works from where

- **Web app and passkeys**: from anywhere, at the HTTPS address. Passkeys need that name; they do not work at an IP
  address.
- **Codex and Antigravity**: the connector at `https://study.example.org/mcp` with a token
  ([remote-connector.md](remote-connector.md)).
- **Claude** (Desktop, claude.ai, phone): not yet. Claude connects from Anthropic's cloud and needs its own sign-in
  (OAuth) to the connector, which RecallSpring does not offer yet ([remote-connector.md](remote-connector.md)).
- **On a phone or tablet** (2026-11-29): the web app, installed from the browser, with Review now and Results laid
  out for it. No assistant works from a phone yet, so "Review in…" says "Not yet on phone"; answers saved there wait
  for a grade until your assistant grades them on a computer. Without a connection the app says that it cannot be reached,
  and an answer you were typing stays on the phone as a draft (for 7 days) until you save it.
- **Sign in with ChatGPT**: not from a server. OpenAI sends the sign-in back to `http://127.0.0.1` on the computer
  that runs RecallSpring.

Tested locally on 2026-11-28 with nginx in front of a Docker install: the web app and health check through HTTPS,
`Secure` cookies over HTTPS (not over plain HTTP), passkey options for the HTTPS name (refused for another origin),
the connector answering through `/mcp`, the client address taken from the proxy only (a forged `X-Forwarded-For`
sent directly is ignored).

Tested on a real server the same day: Rocky Linux 10.1 (SELinux enforcing, firewalld, Docker CE 29) listening on its
WireGuard address, nginx 1.24 on Ubuntu 24.04 as the proxy with a Let's Encrypt certificate (certbot webroot,
renewal dry run), the web app and a phone install of it, a backup moved from a Windows computer and restored, and
Codex with the remote connector (a question answered and graded). Not reachable on the server's home network
address. Not tested yet: Docker with SELinux support turned on.
