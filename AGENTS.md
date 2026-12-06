# AGENTS.md — deploy dae-sub-rewriter

Instructions for an AI agent (or a human following a checklist) that has been asked to
"deploy this project". Follow them in order; every step has a verification gate, and you
must not claim success without running it.

## What this project does

A tiny HTTP service that turns subscription URLs into **DAE proxy-chain lines**
(`<EXIT_URI>#<EXIT_NAME>-via-<node> -> <node>`), so every channel node is dialed through
one trusted exit. Two endpoints matter:

| Path | Meaning |
| ---- | ------- |
| `GET /<name>` | rewritten subscription for the upstream keyed `<name>` |
| `GET /healthz` | `ok` when the process is up |

It is stateless apart from a cache directory (which contains live node credentials —
treat it as secret). Configuration is **environment only**; there is no config file.

## Hard rules

1. **Never write real credentials into a tracked file.** `EXIT_URI`, `UPSTREAMS` and
   anything with a token/password belong in an untracked `.env`, an `env_file:`, or the
   user's secret manager. If you create a file with secrets, `chmod 600` it and keep it
   outside the git checkout.
2. **Never invent secrets.** `EXIT_URI` and `UPSTREAMS` have no defaults. If the user has
   not supplied them, stop and ask; do not deploy with placeholders from `.env.example`.
3. **Never `git add -A` blindly** in this repo. Check `git status` and confirm no `.env`,
   `cache/` or generated file is staged.
4. **Back up before editing host infrastructure**: copy `compose.yaml` and `config.dae`
   next to the original (`*.bak`) before touching them.
5. **Do not fabricate verification output.** Paste the real command output.

## Step 0 — discover the environment

```bash
docker version --format '{{.Server.Version}}'          # docker present?
docker compose version                                  # compose v2?
ss -ltn | grep -E ':5680\b' || echo "port 5680 free"    # port already taken?
docker ps --format '{{.Names}}\t{{.Image}}' | grep -Ei 'dae|rewriter' || true
docker inspect dae --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' 2>/dev/null
```

Decide the mode:

- an existing `dae` stack (compose file found above) → **Mode A** (deploy next to DAE)
- no DAE, just standing the service up → **Mode B** (standalone)

## Step 1 — obtain the image

Prefer the published image; it is built from `main` by `.github/workflows/docker.yml`.

```bash
docker pull ghcr.io/simonthecoder/dae-sub-rewriter:latest
```

Only build locally if the user asks for it or the registry is unreachable:

```bash
docker build -t ghcr.io/simonthecoder/dae-sub-rewriter:latest .
```

Gate: the pull/build exits 0. Record the digest (`docker image inspect --format '{{index
.RepoDigests 0}}' …`) for your final report.

## Step 2 — collect configuration from the user

Ask for, or confirm, exactly these values (see `.env.example`):

| Variable | Required | Notes |
| -------- | -------- | ----- |
| `EXIT_URI` | yes | full node URI of the trusted exit; a trailing `#fragment` is replaced automatically |
| `UPSTREAMS` | yes | JSON object `{"name": "url", …}`; each key becomes `GET /<name>` |
| `EXIT_NAME` | no | default `exit`; appears as `#<EXIT_NAME>-via-<node>` |
| `PORT` / `BIND` | no | default `5680` / `127.0.0.1`; in a container use `BIND=0.0.0.0` |
| `CACHE_DIR` | no | default `./cache`; the image uses `/cache` |
| `FETCH_TIMEOUT` | no | default `30` seconds |

Validate `UPSTREAMS` before writing it:

```bash
python3 -c 'import json,os;d=json.loads(os.environ["UPSTREAMS"]);assert d and all(isinstance(v,str) for v in d.values());print("ok", list(d))'
```

## Step 3A — Mode A: deploy into the existing DAE compose stack

This is the recommended layout: DAE runs with `network_mode: host`, the rewriter publishes
on loopback only, and DAE reaches it at `http://127.0.0.1:5680/<name>`.

1. Write secrets to `<stack_dir>/sub-rewriter.env` (`chmod 600`, never in git):

   ```dotenv
   EXIT_URI=…
   EXIT_NAME=exit
   UPSTREAMS={"css": "https://…", "kitty": "https://…"}
   CACHE_DIR=/cache
   FETCH_TIMEOUT=30
   ```

2. Insert the `sub-rewriter` service from
   [`examples/dae-compose-service.yml`](examples/dae-compose-service.yml) into the
   `services:` map of `<stack_dir>/compose.yaml` (back it up first). The block is:

   ```yaml
     sub-rewriter:
       image: ghcr.io/simonthecoder/dae-sub-rewriter:latest
       container_name: sub-rewriter
       restart: unless-stopped
       env_file: [./sub-rewriter.env]
       environment:
         BIND: 0.0.0.0
         CACHE_DIR: /cache
       ports: ["127.0.0.1:5680:5680"]     # loopback only
       volumes: ["./sub-rewriter-cache:/cache"]
       healthcheck:
         test: [CMD, python, -c, "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5680/healthz', timeout=3)"]
         interval: 30s
         timeout: 5s
         retries: 3
         start_period: 5s
   ```

3. Optionally order startup in the `dae` service:

   ```yaml
     depends_on:
       sub-rewriter:
         condition: service_healthy
   ```

4. Apply and wait for health:

   ```bash
   cd <stack_dir>
   docker compose config --quiet                 # YAML must be valid
   docker compose up -d --force-recreate sub-rewriter
   docker inspect sub-rewriter --format '{{.State.Health.Status}}'   # poll until "healthy"
   ```

5. Verify the service (Step 4), then wire DAE (Step 5).

## Step 3B — Mode B: standalone

```bash
cp .env.example .env && chmod 600 .env         # user fills in the real values
docker compose up -d                           # pulls the published image
docker compose ps
```

For a one-off container without compose:

```bash
docker run -d --name sub-rewriter --restart unless-stopped -p 127.0.0.1:5680:5680 \
  --env-file .env -e BIND=0.0.0.0 -e CACHE_DIR=/cache -v "$PWD/cache:/cache" \
  ghcr.io/simonthecoder/dae-sub-rewriter:latest
```

## Step 4 — verification gate (mandatory)

```bash
curl -fsS -m 5 http://127.0.0.1:5680/healthz                       # -> ok
curl -fsS -m 60 http://127.0.0.1:5680/<name> -o /tmp/sub.txt
grep -c . /tmp/sub.txt                                             # node count > 0
head -n 1 /tmp/sub.txt | grep -q ' -> '                            # chain syntax present
head -n 1 /tmp/sub.txt | sed 's/->.*//' | grep -q '#<EXIT_NAME>-via-'
```

Pass criteria:

- `/healthz` prints `ok`
- every configured upstream returns **more than zero** lines (zero ⇒ upstream failed, was
  base64 that failed to decode, or all lines were treated as provider notices — see
  Troubleshooting)
- each line is `<exit>#<exit_name>-via-<label> -> <node>` and labels are unique
- if a request fails, the service serves its cache instead; a `502` means "upstream down
  **and** no cache"

## Step 5 — wire it into `config.dae`

Edit `<dae_config_dir>/config.dae` (back it up first):

```dae
subscription {
    rewriten: 'http://127.0.0.1:5680/css'        # tag: 'rewriter url'
    rewriten_kitty: 'http://127.0.0.1:5680/kitty'
}

group {
    proxy {
        filter: subtag(rewriten) && name(keyword: 'exit-via-')
        policy: min_moving_avg
    }
}

routing {
    pname(NetworkManager) -> direct
    dip(224.0.0.0/3, 'ff00::/8') -> direct
    dip(geoip:private) -> direct
    domain(geosite:cn) -> direct

    fallback: proxy
}
```

- Adjust `exit-via-` if the deployment uses a non-default `EXIT_NAME`.
- `subtag()` takes the subscription **tag**, `name()` matches the node label.
- If DAE does *not* share the host network, replace `127.0.0.1` with the rewriter's
  host/container address and start the rewriter with `BIND=0.0.0.0`.

Apply and verify:

```bash
docker exec dae dae reload                                  # expect "OK"
docker logs --since 2m dae 2>&1 | grep -o 'alive_dialers=[0-9]*' | tail -1   # > 0
docker logs --since 2m dae 2>&1 | grep -o 'exit-via-[^ ]*' | head -3          # chained dialers
```

Reloading DAE briefly re-establishes connections; if the reload reports an error, restore
the `config.dae` backup and reload again before investigating.

## Step 6 — rollback

```bash
cd <stack_dir> && cp compose.yaml.bak compose.yaml && docker compose up -d sub-rewriter
cp <dae_config_dir>/config.dae.bak <dae_config_dir>/config.dae && docker exec dae dae reload
```

To pin a known-good build instead of `latest`, use the immutable tag
`ghcr.io/simonthecoder/dae-sub-rewriter:sha-<commit>`.

## Troubleshooting

| Symptom | Likely cause / action |
| ------- | --------------------- |
| `address already in use` on 5680 | another rewriter is still running: `docker ps --filter name=rewriter`, stop it, or publish `5681:5680` and update the subscription URL |
| `up -d` did not change the image | compose does not re-pull `:latest`; use `docker pull` + `up -d --force-recreate`, or `pull_policy: always` |
| `/healthz` fails | container crashed on config: `docker logs sub-rewriter`. A missing `EXIT_URI` or invalid `UPSTREAMS` JSON exits immediately |
| Endpoint returns 0 lines | upstream unreachable (check network/DNS from inside the container), base64 not decodable, or every line matched a provider-notice keyword |
| Endpoint returns `502` | upstream failed and no cache exists yet; wait for the provider or bundle a different upstream |
| Nodes appear in DAE but traffic fails | the exit URI is dialed directly from the DAE host — check its TLS/SNI parameters and firewall |
| Cache/state unreadable | cache files are written `0600`; the directory should be `0700`. Never loosen this: the cache holds node credentials |
| Labels look like `host.example.com-443` | the node's own name was Chinese/emoji-only and fell back to `host:port`; colliding labels get a `-2` suffix |

## Report back

State: mode used, image + digest, files created/modified (with paths), the verification
command output (health, node counts, DAE dialer count), and anything you had to change on
the host. Never paste secret values — mask tokens and passwords.