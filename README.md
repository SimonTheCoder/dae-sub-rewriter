# dae-sub-rewriter

A small, dependency-free HTTP service that rewrites proxy subscriptions into
[DAE](https://github.com/daeuniverse/dae) **proxy-chain** format so every
upstream node tunnels through a single trusted exit.

```
host ──> exit (trusted, first hop) ──tunnel──> channel (upstream node) ──> internet
```

Each node from your upstream subscription becomes a *channel* line:

```
trojan://user@1.2.3.4:8888?security=tls&type=tcp#exit-via-Singapore-01 -> vless://uuid@sg1.example.com:443?...#Singapore 01
```

DAE dials the exit URI directly and tunnels the connection through the channel,
so all traffic lands on the exit — useful for "unified exit" topologies where
you control one trusted server and want every node to terminate there.

## Features

- **Zero dependencies** — Python 3.8+ standard library only
- Generic: any number of named upstreams, any exit URI (trojan / vless / ss / …)
- All configuration via environment variables — **no hardcoded credentials**
- Base64 and plain-text subscriptions; vmess JSON and fragment node names
- Dedupes nodes by host:port, drops provider notices (`剩余流量` / `套餐到期` …)
  while keeping nodes whose names are Chinese or emoji-only
- Disk cache with graceful fallback when an upstream is down
- `GET /healthz` liveness probe

Deploying this with an AI agent? [`AGENTS.md`](AGENTS.md) is a step-by-step,
verification-gated deployment runbook you can hand over as-is.

## Quick start

```bash
export EXIT_URI="trojan://user@1.2.3.4:8888?security=tls&type=tcp"
export UPSTREAMS='{"css": "https://provider.example.com/sub?token=CHANGE_ME"}'
python3 rewriter.py
```

Then point DAE (or any client) at `http://127.0.0.1:5680/css`.

## Configuration

| Variable       | Default      | Description                                              |
| -------------- | ------------ | -------------------------------------------------------- |
| `EXIT_URI`     | *(required)* | URI of the trusted exit, e.g. `trojan://user@host:443?security=tls`. The fragment is appended per channel. |
| `UPSTREAMS`    | `{}`         | JSON object mapping a short name to an upstream subscription URL, e.g. `{"css": "https://…", "kitty": "https://…"}`. Each name becomes an endpoint `GET /<name>`. |
| `PORT`         | `5680`       | Listen port.                                             |
| `BIND`         | `127.0.0.1`  | Listen address (use `0.0.0.0` inside Docker).            |
| `CACHE_DIR`    | `./cache`    | Directory for cached rewrites (fallback when upstream is unreachable). |
| `EXIT_NAME`    | `exit`       | Name embedded in the fragment: `<exit>#<EXIT_NAME>-via-<channel>`. |
| `FETCH_TIMEOUT`| `30`         | Upstream fetch timeout in seconds.                       |

### Endpoints

| Path         | Behaviour                                                              |
| ------------ | ---------------------------------------------------------------------- |
| `GET /<name>`| Fetches the upstream, rewrites it, caches it, returns plain text.       |
| `GET /healthz` | Returns `200 ok`.                                                    |

If an upstream fails and a cache exists, the cached rewrite is served; without
a cache it returns `502`.

## Using the rewritten subscription in DAE

The output is plain text, one DAE **node-level proxy chain** per line (the same
form as `chains: 'a -> b'` in dae's `example.dae`):

```
trojan://user@1.2.3.4:8888?security=tls&type=tcp#exit-via-Singapore-01 -> vless://uuid@sg1.example.com:443?...#Singapore 01
```

So it can be consumed directly as a subscription. Everything before `#` is the
exit that gets dialed; the fragment (`#exit-via-<channel>`) is the node name DAE
shows.

### 1. Check the endpoint

```bash
curl -s http://127.0.0.1:5680/healthz            # ok
curl -s http://127.0.0.1:5680/css | head -n 1   # first chained node
```

### 2. Add the subscription to `config.dae`

In the `subscription` block of `/etc/dae/config.dae` (or a file under
`/etc/dae/config.d/`), give each endpoint a tag and point it at the rewriter:

```dae
subscription {
    # tag: 'url'  — the tag is what `subtag()` filters on below
    rewriten: 'http://127.0.0.1:5680/css'
    rewriten_kitty: 'http://127.0.0.1:5680/kitty'
}
```

If DAE runs in a container or another network namespace, `127.0.0.1` is not the
rewriter — use the host/container address and start the rewriter with
`BIND=0.0.0.0`.

### 3. Put the nodes in a group

```dae
group {
    proxy {
        # Only chained nodes from this subscription.
        # Adjust the keyword if you changed EXIT_NAME (default: exit).
        filter: subtag(rewriten) && name(keyword: 'exit-via-')
        policy: min_moving_avg
    }
}
```

- `subtag(rewriten)` selects nodes that came from that subscription.
- `name(keyword: 'exit-via-')` matches the fragment this tool generates, which
  keeps channel/status lines out and avoids mixing in plain upstream nodes.

### 4. Route through the group

```dae
routing {
    pname(NetworkManager) -> direct
    dip(224.0.0.0/3, 'ff00::/8') -> direct
    dip(geoip:private) -> direct
    domain(geosite:cn) -> direct

    fallback: proxy
}
```

### 5. Reload

```bash
sudo systemctl reload dae    # or: sudo dae reload
```

DAE reads the subscription when it (re)loads, so reload after the upstream
changed if you want fresh nodes. The rewriter re-fetches on every request (and
falls back to its cache when a provider is down), so a reload picks up whatever
is reachable at that moment.

### Troubleshooting

| Symptom | Check |
| ------- | ----- |
| No nodes appear after reload | `curl` the endpoint manually, then `journalctl -u dae -e` for subscription-fetch errors. An empty body usually means the upstream failed **and** no cache exists. |
| Nodes appear but traffic fails | The exit URI is dialed directly from the DAE host, so it must be reachable there (TLS parameters, firewall, correct port). Channels are only used through it. |
| Names look truncated or dash-replaced | Node names are sanitised to `[A-Za-z0-9._-]`; a Chinese/emoji-only name falls back to its `host-port`, and colliding names get a `-2` suffix. Dedupe is by `host:port`. |
| `subtag()` finds nothing | The tag lives in `subscription { }`, not in the URL; `subtag()` needs the tag, `name()` matches the node label. |

## Docker

A prebuilt image is published to GitHub Container Registry on every push to
`main`:

```bash
cp .env.example .env      # fill in EXIT_URI and UPSTREAMS, then chmod 600 .env
docker compose up -d
```

Compose pulls `ghcr.io/simonthecoder/dae-sub-rewriter:latest` rather than
building, and reads the credentials from `.env` (`EXIT_URI` and `UPSTREAMS` are
required — Compose aborts with a clear message if either is missing). To run it
without Compose:

```bash
docker run -d -p 5680:5680 \
  -e BIND=0.0.0.0 \
  -e EXIT_URI="trojan://user@1.2.3.4:8888?security=tls&type=tcp" \
  -e UPSTREAMS='{"css": "https://provider.example.com/sub?token=CHANGE_ME"}' \
  -v "$PWD/cache:/cache" \
  ghcr.io/simonthecoder/dae-sub-rewriter:latest
```

To build your own image instead of using the published one:

```bash
docker build -t dae-sub-rewriter .
```

### Next to a DAE container

If DAE runs from a compose stack (typically `network_mode: host` + privileged,
e.g. `/opt/stacks/dae/compose.yaml`), copy the `sub-rewriter:` block from
[`examples/dae-compose-service.yml`](examples/dae-compose-service.yml) into
that stack's `services:` map and put the secrets in a sibling
`sub-rewriter.env` (template: [`.env.example`](.env.example)).

The fragment publishes the endpoint on loopback only
(`127.0.0.1:5680`), which is enough because DAE shares the host network, so
`config.dae` still uses `http://127.0.0.1:5680/<name>`. It also ships a
`/healthz` healthcheck, so you can pin startup order with:

```yaml
    dae:
      depends_on:
        sub-rewriter:
          condition: service_healthy
```

## Development

```bash
python3 -m unittest discover -s tests -v
```

## Security notes

- The service performs **no authentication** — bind it to `127.0.0.1` or put it
  behind a reverse proxy / VPN if it must be reachable.
- Only rewrite subscriptions you are allowed to redistribute.
- `EXIT_URI` and `UPSTREAMS` may contain credentials; keep them in your
  environment / secret store, never in the repo (see `.gitignore`).

## License

[MIT](LICENSE)

