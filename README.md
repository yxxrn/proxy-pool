# proxy-pool

Free HTTP proxy pool builder + validator, run on GitHub Actions (public repo, free minutes).

Every 5 minutes a workflow downloads ~8,000 candidate proxies from 10 public lists,
validates each one through the proxy against the target API endpoint (no auth needed —
a reachable request answers `403 {"msg":"Not authenticated"}`, and that counts as alive),
then force-pushes the alive list to a per-target branch:

| Branch | File | Validation URL |
|---|---|---|
| `pools-twex` | `twex_alive.txt` | `https://api.twexapi.io/balance` |
| `pools-weir` | `weir_alive.txt` | `https://api.weirapp.io/v1/usage` |

Files start with a header line `# refreshed <UTC ISO> alive=<n>` followed by one
`ip:port` per line. Previously published proxies are re-validated on every run
so alive ones stay in the pool.

A consumer (e.g. the VPS watcher) fetches
`https://raw.githubusercontent.com/yxxrn/proxy-pool/pools-twex/twex_alive.txt?cb=<epoch>`,
re-validates the small alive list locally with the same HTTP check, and atomically replaces its local pool file.

## Manual run

```
gh workflow run pool.yml
gh run list --workflow=pool.yml -L 5
```

No secrets are used; the workflow only needs the default `GITHUB_TOKEN` with
`contents: write` to push the pool branches.

## Trigger fallback

GitHub's cron scheduler can delay `schedule` runs by many minutes. A consumer that
sees stale output (>10 min) pushes a fresh root commit to the `trigger` branch
(via a deploy key). That push matches `on.push.branches: [trigger]` and starts the
same workflow immediately.
