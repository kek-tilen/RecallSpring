# When the server does not answer (optional)

For a RecallSpring server that other people use, or that you reach through a reverse proxy
([install-linux-server.md](install-linux-server.md)). Without any of this RecallSpring works the same; an outage just
looks worse than it is.

| Who | What they get |
|---|---|
| A learner opening a page | A page that says the problem is on the server's side and tries again every minute |
| The app that is already open, and assistants | `503` with a short JSON answer instead of an HTML error page |
| You | A message on your phone, and another when it answers again |
| Learners afterwards | Your message on Today, from Settings › Server › Message to learners |

The files are in [infra/proxy](../infra/proxy). All of them go to the **proxy**, not to the RecallSpring server: a server
that is down cannot say so itself. When the proxy is down too, learners who have opened the app before see a page kept in
their browser, and others see their browser's own error.

## 1. The page (nginx)

Copy the two pages to the proxy:

```sh
sudo install -d -m 755 /var/www/recallspring-unavailable
sudo install -m 644 unavailable.html unavailable.json /var/www/recallspring-unavailable/
```

In RecallSpring's own site file, above `server`:

```nginx
# When RecallSpring does not answer: a page for people, JSON for the app and for assistants.
map $uri $rs_unavailable {
    default                                                       /_rs_unavailable/unavailable.html;
    ~^/(api/|mcp|\.well-known/|oauth/(token|register|revoke)$)    /_rs_unavailable/unavailable.json;
}
```

and inside the `server` block for port 443, before the `location` blocks:

```nginx
    proxy_connect_timeout 5s;     # the default is 60 s: that long a visitor waits for a server that is off
    error_page 502 504 =503 $rs_unavailable;
    location ^~ /_rs_unavailable/ {
        internal;
        alias /var/www/recallspring-unavailable/;
        etag off;
        if_modified_since off;
        add_header Retry-After 60 always;
        add_header Cache-Control "no-store" always;
        add_header X-RecallSpring-Unavailable 1 always;   # tells the installed app to show this page, not its own
        add_header X-Content-Type-Options nosniff always;
        add_header Content-Security-Policy "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
    }
```

If your `server` block sets `Strict-Transport-Security`, repeat that line inside this `location`: nginx does not pass
`add_header` on to a block that has its own. Then `sudo nginx -t && sudo systemctl reload nginx`.

Only a server that does not answer gives this page. Errors that RecallSpring sends itself pass unchanged, so do not add
`proxy_intercept_errors`. A restart after an update shows the page for a few seconds.

## 2. A message on your phone

A small script asks every minute whether RecallSpring is ready. After three misses in a row it sends one message, and one
more when it answers again, with how long it took. It needs systemd and `curl`, no Docker, and keeps nothing but the
times of the current outage.

```sh
sudo install -m 755 recallspring-watch /usr/local/bin/
sudo install -m 644 recallspring-watch.service recallspring-watch.timer /etc/systemd/system/
sudo install -m 600 /dev/null /etc/recallspring-watch.conf
sudoedit /etc/recallspring-watch.conf
```

Four lines in that file:

```
CHECK_URL=https://study.example.org/api/v1/health/ready
ALERT_URL=https://ntfy.sh/your-topic
TIME_ZONE=Europe/Paris
NOTE=After a power cut it waits for its disk passphrase.
```

`ALERT_URL` can be the ntfy topic you use in Settings › Server › Alerts. Who knows it can read it, so only root reads the
file, and the address is in no log and no process list. `MISSES=5` waits longer before it tells you. Try it once, then
turn it on:

```sh
sudo systemctl daemon-reload
sudo systemctl start recallspring-watch.service && echo it works
sudo systemctl enable --now recallspring-watch.timer
```

`journalctl -u recallspring-watch` shows what it did. To remove it:
`sudo systemctl disable --now recallspring-watch.timer`, then delete the four files.

It cannot tell you about an outage of the proxy itself.

## 3. Telling learners afterwards

**Settings › Server › Message to learners** (a Cloud server, or one with more than one account): a title and a message in
plain text, for 1 to 30 days. *After an outage* and *Planned work* start you off; fill in the parts in brackets. Everybody
sees it on Today until they close it. There is one message at a time: a new one takes the place of the last, also for
those who closed that, and *Take it back* removes it at once. The card says how many learners closed it, not who.

Assistants do not get the message, and it is not sent by email. A restore from a backup does not bring an old one back.
