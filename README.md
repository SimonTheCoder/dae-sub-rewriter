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
- Dedupes nodes by host:port, drops CJK status lines (剩余流量 / 套餐到期 …)
- Disk cache with graceful fallback when an upstream is down
- `GET /healthz` liveness probe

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

## Docker

A prebuilt image is published to GitHub Container Registry on every push to
`main`:

```bash
docker run -d -p 5680:5680 \
  -e BIND=0.0.0.0 \
  -e EXIT_URI="trojan://user@1.2.3.4:8888?security=tls&type=tcp" \
  -e UPSTREAMS='{"css": "https://provider.example.com/sub?token=CHANGE_ME"}' \
  -v "$PWD/cache:/cache" \
  ghcr.io/simonthecoder/dae-sub-rewriter:latest
```

Or build locally:

```bash
docker compose up -d --build
# or: docker build -t dae-sub-rewriter .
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
