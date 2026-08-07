# The nginx host for `warden.mvsu.edu`

Building the Linux reverse proxy that publishes Warden at `https://warden.mvsu.edu`.

This is one of three documents for the move, and they divide by *who does the work*:

| Document | Who runs it |
| --- | --- |
| **This one** | You — the Linux proxy host |
| [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) | You — the Windows Server 2025 host running Warden |
| [NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md) | The network engineer — the FortiGate, and nothing else |

Written to be executed step by step, by a person or by a coding agent with a
shell on the box. Every section ends with a check that either passes or names
what is wrong; do not carry on past a failed check, because each step's failure
mode is masked by the next step's.

---

## 0. Before you start

You need these four facts. Two of them come from the Windows host, which is why
that guide is worth doing first — or at least far enough to know its address and
port.

| | Value | Where it comes from |
| --- | --- | --- |
| `WARDEN_HOST` | LAN IP of the Windows Warden server | You choose it |
| `WARDEN_PORT` | The port Warden listens on — `8080` or `8081` | `server.port` in `config.yaml` |
| `PROXY_IP` | This machine's LAN IP | `ip -4 addr` |
| `FORTIGATE_IP` | The FortiGate's inside address | The network engineer |

Set them in your shell now; the commands below use them verbatim.

```bash
export WARDEN_HOST=10.x.x.x
export WARDEN_PORT=8081
export PROXY_IP=10.y.y.y
export FORTIGATE_IP=10.z.z.z
```

**Sizing.** This host proxies bytes and terminates TLS; it holds no state. 2
vCPU, 2 GB RAM, 20 GB disk is generous. The only growth is `/var/log/nginx`.

**OS.** Ubuntu Server 24.04 LTS or RHEL 9 / Rocky 9. Commands below give both
where they differ. Do not domain-join this host — it needs no directory access,
and not joining it keeps the blast radius of a public-facing box small.

---

## 1. Install nginx

```bash
# Ubuntu
sudo apt update && sudo apt install -y nginx

# RHEL / Rocky
sudo dnf install -y nginx && sudo systemctl enable --now nginx
```

**Check:**

```bash
systemctl is-active nginx     # active
curl -sI http://localhost/ | head -1
```

Anything other than a running nginx here stops the build.

---

## 2. Reach the application before you proxy it

The single most common way this build goes wrong is spending an hour on TLS and
nginx while the Windows firewall has been silently dropping the connection the
whole time. Prove the path first.

```bash
curl -sS -m 5 "http://$WARDEN_HOST:$WARDEN_PORT/api/livez"
```

**Expect** a small JSON body and a `200`.

If it hangs or is refused, the problem is on the Windows side and there are only
three causes worth checking, in this order:

1. Warden is bound to `127.0.0.1` and so is not listening on the LAN at all —
   see §3 of the Windows guide, which is where `server.host`,
   `allow_non_loopback` and `acknowledge_insecure_binding` are set together;
2. Windows Firewall has no inbound rule for `WARDEN_PORT`, or its rule scopes
   the remote address to something other than this host's IP;
3. the service is not running.

Do not proceed until this curl returns 200. Every later symptom — `502`, a
gateway timeout, a blank page — has this as its most likely cause, and you will
diagnose it far more slowly from the far side of nginx.

---

## 3. DNS, and why it comes before the certificate

The certificate is issued by Let's Encrypt over the HTTP-01 challenge, which
proves control of the name by fetching a file from `http://warden.mvsu.edu/`.
That requires the public name to resolve to the FortiGate VIP **and** TCP 80 to
reach this host, *before* any certificate exists.

So the network engineer's work lands in the middle of yours. Give them
[NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md) now if
you have not; you need steps 1 and 2 of their §3 complete before §5 below.

**Check, from anywhere:**

```bash
dig +short warden.mvsu.edu        # the VIP
```

**If port 80 will not be opened at all**, that is fine and reasonably common —
use the DNS-01 challenge instead. It proves control by writing a TXT record
rather than serving a file, needs no inbound port, and works identically for
renewals. It costs an API credential for the `mvsu.edu` zone. §5 notes where the
two paths diverge; everything else in this document is the same.

---

## 4. The site configuration

Write it before requesting the certificate. certbot will edit this file in
place, and it is much easier to read its edit when you know what it started as.

```bash
sudo tee /etc/nginx/conf.d/warden.conf >/dev/null <<EOF
upstream warden {
    server $WARDEN_HOST:$WARDEN_PORT;
    keepalive 16;
}

server {
    listen 80;
    listen [::]:80;
    server_name warden.mvsu.edu;

    # certbot serves the HTTP-01 challenge from here; keep this location even
    # after the certificate exists, or renewals fail in 60 days when nobody is
    # thinking about this host.
    location /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name warden.mvsu.edu;

    # certbot fills in ssl_certificate / ssl_certificate_key in §5.

    # Warden accepts uploads up to 100 MB (security.web.max_body_bytes =
    # 104857600). nginx defaults to 1 MB, which rejects a real CSV import with a
    # 413 before the application ever sees it.
    client_max_body_size 100m;

    # Audits and imports are synchronous and can run for minutes. The default
    # 60s read timeout turns a working long job into a 504 partway through.
    proxy_connect_timeout 10s;
    proxy_send_timeout    600s;
    proxy_read_timeout    600s;

    # Warden serves a strict Content-Security-Policy and its own security
    # headers. Do not add HSTS, X-Frame-Options or a CSP here — a second,
    # different policy is how you get a console that renders blank.

    location / {
        proxy_pass http://warden;
        proxy_http_version 1.1;
        proxy_set_header Connection "";

        proxy_set_header Host              \$host;
        proxy_set_header X-Real-IP         \$remote_addr;
        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header X-Forwarded-Host  \$host;

        # Fills the audit log's \`device\` column. Warden used to take this from
        # \`tailscale-user-login\`, which does not exist off the tailnet — so
        # without a line here the column is empty on every record from now on,
        # which reads as "we don't know" rather than "we stopped collecting it".
        #
        # \$remote_addr is the honest minimum: it is the client address as nginx
        # sees it, which is at least a machine. If you have something better —
        # a client-certificate CN, a header your SSO proxy sets — put that here
        # instead. Warden reads this header only from a peer in
        # \`trusted_proxies\`, so a client cannot set its own.
        proxy_set_header X-Warden-Device   \$remote_addr;
    }
}
EOF
```

Five lines in there are load-bearing, and each fails in a way that does not
point at itself:

* **`Host $host`** — Warden rejects any request whose `Host` is not in
  `security.web.trusted_hosts` with a `400`. Passing nginx's own name through
  instead gives every request a 400 and no other clue.
* **`X-Forwarded-Proto $scheme`** — without it Warden believes the connection is
  plain HTTP: it stops emitting HSTS, and it can mint an `http://` OIDC redirect
  that Entra then refuses.
* **`X-Forwarded-For`** — this is what the audit log records. Warden honours it
  only from a peer listed in `security.web.trusted_proxies`, which must contain
  this host's IP (`PROXY_IP`). Get one of the two wrong and every administrative
  action in the log is attributed to the proxy.
* **`X-Warden-Device`** — the audit log's `device` column, empty on every record
  without it. The quietest of the five: nothing fails, the field just stops
  having a value, and you find out when you go looking for which machine did
  something.
* **`client_max_body_size`** — a `413` on a large CSV, and nothing in Warden's
  own logs, because the request never arrived.

**Check:**

```bash
sudo nginx -t
```

It will complain that the `ssl_certificate` directive is missing — expected;
§5 adds it. Any *other* error, fix now.

---

## 5. The certificate

```bash
# Ubuntu
sudo apt install -y certbot python3-certbot-nginx
# RHEL / Rocky
sudo dnf install -y certbot python3-certbot-nginx
```

**HTTP-01** (the default; needs DNS live and port 80 open):

```bash
sudo certbot --nginx -d warden.mvsu.edu --agree-tos -m <ops-mailbox>@mvsu.edu
```

**DNS-01** (no inbound port; needs a zone credential). Use the plugin for your
DNS provider — `certbot-dns-cloudflare`, `certbot-dns-rfc2136` for BIND/Windows
DNS with TSIG, and so on:

```bash
sudo certbot certonly --dns-rfc2136 \
    --dns-rfc2136-credentials /etc/letsencrypt/rfc2136.ini \
    -d warden.mvsu.edu --agree-tos -m <ops-mailbox>@mvsu.edu
```

then add the resulting paths to the `443` server block by hand and reload.

**If the campus issues its own certificates** — an internal CA or a commercial
wildcard — use that instead and skip certbot entirely. Warden does not care
where the certificate comes from; browsers do, and a certificate the campus
already trusts is one less renewal to remember.

**Check:**

```bash
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certificates          # names, expiry
systemctl list-timers | grep certbot
```

The timer matters as much as the certificate. A certificate that stops renewing
takes the console down 90 days later, on a day nobody connects to this build.

---

## 6. Host firewall

nginx should accept 80/443 from the FortiGate and nothing else. This host sits
in the public path; leaving it open to the whole LAN means the campus network
can bypass the firewall's inspection of it.

```bash
# Ubuntu / ufw
sudo ufw allow from $FORTIGATE_IP to any port 443 proto tcp
sudo ufw allow from $FORTIGATE_IP to any port 80 proto tcp
sudo ufw allow from <your-admin-subnet> to any port 22 proto tcp
sudo ufw enable

# RHEL / firewalld
sudo firewall-cmd --permanent --new-zone=fortigate
sudo firewall-cmd --permanent --zone=fortigate --add-source=$FORTIGATE_IP/32
sudo firewall-cmd --permanent --zone=fortigate --add-service=http --add-service=https
sudo firewall-cmd --permanent --zone=public --remove-service=http --remove-service=https
sudo firewall-cmd --reload
```

Add the SSH rule **before** enabling ufw, from a session you are not currently
using, or verify you can open a second one. Locking yourself out of a box that
has not been published yet is a slow afternoon.

**A caveat worth reading now rather than later.** If the FortiGate source-NATs
inbound traffic to its own address, then `$remote_addr` here is the firewall,
not the user — and Warden's audit log records the firewall for everyone even
though `trusted_proxies` is right. The handoff document asks the engineer to
preserve the source address. If they cannot, the fix is on this host: trust the
FortiGate's forwarded header explicitly.

```nginx
# Only if the FortiGate source-NATs AND sets X-Forwarded-For itself.
set_real_ip_from $FORTIGATE_IP;
real_ip_header X-Forwarded-For;
real_ip_recursive on;
```

Only add this once you have confirmed the FortiGate actually sets the header.
Trusting a header nobody sets means the first client to send their own
`X-Forwarded-For` writes whatever they like into your audit log.

---

## 7. Verify, from outside

Run these from a machine off the campus network, once DNS is cut. Each fails
distinctly, which is the point of running all of them.

| Check | Expected | A failure means |
| --- | --- | --- |
| `curl -sI https://warden.mvsu.edu/api/livez` | `200` | `502` ⇒ §2 path is broken; timeout ⇒ FortiGate policy |
| Same, look for `Strict-Transport-Security` | Present | Missing ⇒ `X-Forwarded-Proto` not reaching Warden, or `PROXY_IP` not in `trusted_proxies` |
| `curl -sI -H 'Host: evil.example' https://warden.mvsu.edu/api/livez` | `400` | `200` ⇒ `trusted_hosts` is `*` or nginx is not passing `$host` |
| `curl -sI http://warden.mvsu.edu/` | `301` to `https://` | — |
| Browse `https://warden.mvsu.edu/` | Microsoft sign-in, then the console | `AADSTS50011` ⇒ redirect URI not registered — Windows guide §5 |
| Sign in, open the audit log | **Your** client IP | The proxy's IP ⇒ `trusted_proxies`; the FortiGate's ⇒ source NAT, §6 |
| Upload a CSV of a few thousand rows | Preview renders | `413` ⇒ `client_max_body_size` |
| Run a full audit | Completes | `504` ⇒ `proxy_read_timeout` |

---

## 8. Running it

* **Logs.** `/var/log/nginx/access.log` is the record of what reached the
  application; `error.log` names the upstream when it does not. `journalctl -u
  nginx` for the service itself.
* **Restarting Warden signs everyone out** — sessions live in the Windows
  process's memory. nginx will return `502` for the few seconds it takes to come
  back. That is expected, not a proxy fault.
* **Log rotation** is configured by the distribution package. Confirm
  `/etc/logrotate.d/nginx` exists; it is the only thing on this host that grows.
* **Unattended upgrades** are worth enabling here. This box is public-facing and
  runs almost nothing, so the usual reason to hold back patches does not apply.

---

## Related

- [SETUP-GUIDE-WARDEN-MVSU-EDU.md](SETUP-GUIDE-WARDEN-MVSU-EDU.md) — the Windows host, and the config that has to agree with §4 here
- [NETWORK-HANDOFF-WARDEN-MVSU-EDU.md](NETWORK-HANDOFF-WARDEN-MVSU-EDU.md) — the FortiGate ask, self-contained
- [SETUP-GUIDE-SERVER-2025.md](SETUP-GUIDE-SERVER-2025.md) — building the Windows host from bare metal
- [OFFSITE-DEPLOYMENT.md](OFFSITE-DEPLOYMENT.md) — the WinSW service and the security model behind `trusted_proxies`
