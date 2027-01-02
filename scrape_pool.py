#!/usr/bin/env python3
"""Single-shot free-proxy pool refresher (stdlib only) for GitHub Actions.

Every run:
  1. download candidates from public proxy sources
  2. validate every candidate (plus the previously published pool) through the
     proxy against a target API endpoint. No auth is needed: a reachable request
     answers 200/401 or 403 with "not authenticated". 403 network-gated, 429 and
     timeouts are rejected.
  3. write the alive list to --out and print ALIVE=<n> as the last stdout line

Usage:
  python3 scrape_pool.py --verify-url https://api.twexapi.io/balance \
      --out twex_alive.txt --old old_twex.txt --workers 200 --timeout 6
"""
from __future__ import annotations

import argparse
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

SOURCES = [
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
    "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt",
    "https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt",
    "https://raw.githubusercontent.com/zloi-user/hideip.me/main/http.txt",
    "https://vakhov.github.io/fresh-proxy-list/http.txt",
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=all&ssl=all&anonymity=all",
    "https://www.proxy-list.download/api/v1/get?type=http",
]
IPPORT_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})(?!\d)")
PRIVATE_PREFIXES = ("10.", "127.", "169.254.", "192.168.", "0.", "255.")
NET_HINTS = ("full free trial", "first 5,000", "on this network")
SSL_CTX = ssl.create_default_context()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    print(f"[{now_iso()}] {msg}", flush=True)


def valid_ip(ip: str) -> bool:
    if ip.startswith(PRIVATE_PREFIXES):
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def parse_proxies(text: str) -> set[str]:
    out: set[str] = set()
    for m in IPPORT_RE.finditer(text):
        ip, port = m.group(1), m.group(2)
        p = int(port)
        if 1 <= p <= 65535 and valid_ip(ip):
            out.add(f"{ip}:{port}")
    return out


def fetch_source(url: str, timeout: float) -> set[str]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "proxy-pool-scraper/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(4_000_000).decode("utf-8", "replace")
        return parse_proxies(body)
    except Exception as e:  # noqa: BLE001 - one dead source must not kill the run
        log(f"source fail {url.split('/')[2] if '://' in url else url}: {str(e)[:80]}")
        return set()


def read_pool_file(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            out = []
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                line = re.sub(r"^[a-z0-9]+://", "", line, flags=re.I)
                if line:
                    out.append(line)
            return out
    except OSError:
        return []


def validate_one(proxy: str, verify_url: str, timeout: float) -> bool:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": "http://" + proxy, "https": "http://" + proxy}),
        urllib.request.HTTPSHandler(context=SSL_CTX),
    )
    req = urllib.request.Request(verify_url, headers={"User-Agent": "proxy-pool-scraper/1.0"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status in (200, 401)
    except urllib.error.HTTPError as e:
        if e.code in (200, 401):
            return True
        if e.code == 403:
            try:
                body = e.read(2000).decode("utf-8", "replace").lower()
            except Exception:
                body = ""
            # reachable target without auth -> alive; 403 network-gated -> dead route
            return "not authenticated" in body and not any(h in body for h in NET_HINTS)
        return False
    except Exception:
        return False


def write_pool(path: str, alive: list[str]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"# refreshed {now_iso()} alive={len(alive)}\n")
        for p in alive:
            f.write(p + "\n")
    import os

    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--verify-url", required=True, help="URL fetched through each proxy")
    ap.add_argument("--out", required=True, help="alive list output path")
    ap.add_argument("--old", action="append", default=[], help="previous pool file(s) to re-validate")
    ap.add_argument("--workers", type=int, default=int(__import__("os").environ.get("WORKERS", "200")))
    ap.add_argument("--timeout", type=float, default=6.0)
    ap.add_argument("--max-cand", type=int, default=2500)
    args = ap.parse_args()

    t0 = time.time()
    old_list: list[str] = []
    for p in args.old:
        old_list.extend(read_pool_file(p))
    old_list.extend(read_pool_file(args.out))
    old_set = {p for p in old_list if p}

    candidates: set[str] = set()
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as ex:
        for got in ex.map(lambda u: fetch_source(u, 15.0), SOURCES):
            candidates |= got

    rest = sorted(candidates - old_set)
    random.shuffle(rest)
    if len(old_set) + len(rest) > args.max_cand:
        rest = rest[: max(0, args.max_cand - len(old_set))]
    todo = sorted(old_set) + rest
    log(f"candidates={len(candidates)} validating={len(todo)} (old={len(old_set)})")

    alive: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for p, ok in zip(todo, ex.map(lambda x: validate_one(x, args.verify_url, args.timeout), todo)):
            if ok:
                alive.append(p)
    alive = sorted(set(alive))
    fresh_new = [p for p in alive if p not in old_set]
    log(f"alive={len(alive)} fresh_new={len(fresh_new)} in {time.time() - t0:.0f}s")

    if alive:
        write_pool(args.out, alive)
        log(f"wrote {len(alive)} proxies -> {args.out}")
    else:
        log("no alive proxies; output untouched")
    print(f"ALIVE={len(alive)}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - never fail the workflow on a cycle error
        log(f"cycle error: {e!r}")
        print("ALIVE=0", flush=True)
        sys.exit(0)
