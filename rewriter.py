#!/usr/bin/env python3
"""dae-sub-rewriter — generic subscription rewriter for DAE proxy chains.

Rewrites any number of upstream proxy subscriptions (base64 or plain text,
one node URI per line) into DAE "proxy-chain" lines that tunnel every node
through a single trusted exit:

    <exit-uri>#<exit-name>-via-<channel> -> <original node URI>

DAE dials the exit URI directly (the GFW-exposed hop) and tunnels the
connection through the *channel* (the original node); all traffic lands on
the exit. This fits "unified exit" topologies where you control one trusted
server and want every upstream node to terminate there.

All configuration comes from environment variables — no hardcoded
credentials. See README.md for the full reference.

Endpoints:
  GET /<name>     -> rewritten subscription for upstream <name> (cached)
  GET /healthz    -> liveness probe
"""

import base64
import http.server
import json
import os
import re
import sys
import urllib.request
from urllib.parse import unquote

# Defaults (override via environment, see README.md)
DEFAULT_PORT = 5680
DEFAULT_BIND = "127.0.0.1"
DEFAULT_CACHE_DIR = "./cache"
DEFAULT_EXIT_NAME = "exit"
DEFAULT_FETCH_TIMEOUT = 30
USER_AGENT = "dae-sub-rewriter/1.0"


# ---------------------------------------------------------------------------
# Parsing / rewriting helpers
# ---------------------------------------------------------------------------

def fetch(url: str, timeout: int = DEFAULT_FETCH_TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _b64decode(data: bytes) -> bytes:
    """Tolerant base64: ignore whitespace, accept URL-safe alphabet, pad to 4."""
    compact = b"".join(data.split())
    compact += b"=" * (-len(compact) % 4)
    return base64.b64decode(compact, altchars=b"-_", validate=True)


def decode_subscription(raw: bytes) -> str:
    """Subscriptions arrive base64-encoded (sometimes twice); fall back to plain text."""
    text = raw
    for _ in range(3):
        try:
            text = _b64decode(text).decode("utf-8").encode()
        except (ValueError, UnicodeDecodeError):
            break
    return text.decode("utf-8", errors="replace")


def channel_name(line: str) -> str:
    """Extract a short unique name from a node URI (vmess JSON ps or fragment)."""
    if line.startswith("vmess://"):
        try:
            d = json.loads(_b64decode(line[8:].encode()).decode())
            if d.get("ps"):
                return str(d["ps"])
        except Exception:
            pass
    frag = line.rsplit("#", 1)[1] if "#" in line else ""
    name = unquote(frag).strip()
    return name or "unknown"


def host_port(line: str) -> str:
    """host:port of a node URI (used to dedupe nodes)."""
    if line.startswith("vmess://"):
        try:
            d = json.loads(_b64decode(line[8:].encode()).decode())
            return f"{d.get('add', '?')}:{d.get('port', '?')}"
        except Exception:
            pass
    m = re.match(r"[^@/]+://[^@]*@?([^:/?]+):(\d+)", line)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    return line


# Subscription info notices ("剩余流量：100 GB", "套餐到期：…") are not nodes.
# Match a keyword list rather than "contains CJK", so nodes with Chinese names
# (香港 01, 美国-洛杉矶) survive instead of being dropped with the notices.
STATUS_MARKERS = (
    "剩余",
    "流量",
    "到期",
    "过期",
    "套餐",
    "重置",
    "官网",
    "订阅",
    "续费",
    "购买",
    "客服",
    "群组",
    "频道",
    "通知",
    "试用",
    "邀请",
    "expire",
    "traffic",
    "remain",
    "valid until",
    "subscription",
)


def is_status_line(name: str) -> bool:
    low = name.lower()
    return any(marker in low for marker in STATUS_MARKERS)


def _slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "-", text).strip("-")


def sanitize(name: str) -> str:
    """Make a fragment-safe channel name (drop emoji/spaces, keep letters/digits/-_)."""
    return _slug(name) or "node"


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff\uf900-\ufaff]", text))


def channel_label(line: str, hp: str) -> str:
    """Fragment label for a node: sanitised name, falling back to host:port.

    A Chinese name slugs to digits only ("香港 01" -> "01"), which is useless
    and collides across nodes, so such nodes are labelled by host:port. Emoji
    prefixes are fine: "🇩🇪Germany 02" keeps its readable part.
    """
    name = channel_name(line)
    if not has_cjk(name):
        label = _slug(name)
        if label:
            return label
    return _slug(hp) or "node"


def rewrite(raw: bytes, exit_uri: str, exit_name: str = DEFAULT_EXIT_NAME) -> bytes:
    """Turn a raw upstream subscription into DAE proxy-chain lines.

    Nodes are deduped by host:port and provider notices (剩余流量 / 套餐到期 / …)
    are skipped by keyword, not by script, so Chinese-named nodes are kept.
    Each surviving node becomes a channel chained through the configured exit.
    """
    best = {}  # host:port -> node line (first one wins)
    for line in decode_subscription(raw).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "://" not in line:
            continue
        if is_status_line(channel_name(line)):
            continue  # "剩余流量：100GB" style notice, not a node
        best.setdefault(host_port(line), line)

    out = []
    # An EXIT_URI may carry its own fragment (e.g. "...#vps61-trojan"); it is
    # replaced by the per-channel name, otherwise the line would end up with a
    # second "#" and dae would read the whole tail as one node name.
    exit_base = exit_uri.split("#", 1)[0]
    out, used = [], set()
    for hp, line in best.items():
        label = channel_label(line, hp)
        unique, n = label, 2
        while unique in used:  # two nodes may share a name
            unique, n = f"{label}-{n}", n + 1
        used.add(unique)
        exit_line = f"{exit_base}#{exit_name}-via-{unique}"
        out.append(f"{exit_line} -> {line}")
    return ("\n".join(out) + "\n").encode("utf-8")


def write_cache(path: str, body: bytes) -> None:
    """Write the cached rewrite atomically with 0600.

    The cache holds live node credentials (subscription content), so it must
    not be world-readable; os.replace keeps readers from seeing a partial file.
    """
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(body)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    config = None  # dict set by main()

    def log_message(self, fmt, *args):
        sys.stderr.write("[rewriter] %s\n" % (fmt % args))

    def do_GET(self):
        cfg = self.config
        if self.path == "/healthz":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return

        name = self.path.strip("/")
        if name not in cfg["upstreams"]:
            self.send_error(404)
            return

        cache_file = os.path.join(cfg["cache_dir"], name + ".txt")
        try:
            body = rewrite(
                fetch(cfg["upstreams"][name], cfg["fetch_timeout"]),
                exit_uri=cfg["exit_uri"],
                exit_name=cfg["exit_name"],
            )
            write_cache(cache_file, body)
        except Exception as e:
            sys.stderr.write(
                "[rewriter] upstream %s failed: %r; serving cache\n" % (name, e)
            )
            if not os.path.exists(cache_file):
                self.send_error(502, "upstream down and no cache")
                return
            with open(cache_file, "rb") as f:
                body = f.read()

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config(environ=os.environ) -> dict:
    """Read all configuration from the environment."""
    upstreams_raw = environ.get("UPSTREAMS", "{}").strip()
    try:
        upstreams = json.loads(upstreams_raw)
    except json.JSONDecodeError as e:
        raise ValueError(
            "UPSTREAMS must be a JSON object {name: url}, got: %r" % upstreams_raw
        ) from e
    if not isinstance(upstreams, dict) or not upstreams:
        raise ValueError("UPSTREAMS must be a non-empty JSON object")

    exit_uri = environ.get("EXIT_URI", "").strip()
    if not exit_uri:
        raise ValueError(
            "EXIT_URI must be set, e.g. trojan://user@1.2.3.4:443?security=tls"
        )

    return {
        "bind": environ.get("BIND", DEFAULT_BIND),
        "port": int(environ.get("PORT", DEFAULT_PORT)),
        "cache_dir": environ.get("CACHE_DIR", DEFAULT_CACHE_DIR),
        "exit_uri": exit_uri,
        "exit_name": (
            environ.get("EXIT_NAME", DEFAULT_EXIT_NAME).strip() or DEFAULT_EXIT_NAME
        ),
        "fetch_timeout": int(environ.get("FETCH_TIMEOUT", DEFAULT_FETCH_TIMEOUT)),
        "upstreams": upstreams,
    }


def main() -> int:
    try:
        cfg = load_config()
    except ValueError as e:
        print("[rewriter] bad configuration: %s" % e, file=sys.stderr)
        return 1

    os.makedirs(cfg["cache_dir"], mode=0o700, exist_ok=True)
    Handler.config = cfg
    srv = http.server.ThreadingHTTPServer((cfg["bind"], cfg["port"]), Handler)
    print(
        "[rewriter] %d upstream(s); exit=%s; listening on %s:%d"
        % (len(cfg["upstreams"]), cfg["exit_name"], cfg["bind"], cfg["port"]),
        flush=True,
    )
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
