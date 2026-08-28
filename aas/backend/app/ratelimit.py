"""Login brute-force throttling.

Deliberately counts FAILURES ONLY. A successful login clears the counter, so
legitimate traffic is never throttled no matter how often it authenticates —
which matters here, because the Pi agent's uploader re-logs-in whenever its
cached token expires (agent/aas_agent/uploader.py) and must not be locked out
mid-upload by a stranger guessing passwords from another address.

Two independent counters, because they catch different attacks:

  per IP        one host guessing many passwords, or spraying many usernames
  per username  a distributed attempt at one account from many addresses

Either tripping is enough to refuse. The username counter is what makes a
botnet spraying `admin` from 500 IPs actually get stopped.

In-memory and per-process ON PURPOSE. This deployment is a single uvicorn
worker on one Pi, so a shared store would be complexity with no benefit. The
consequences to know:
  * counters reset when the backend restarts. An attacker who can make you
    restart repeatedly can reset their budget — but they would need to already
    be able to do that.
  * running >1 worker (`--workers N`) silently multiplies every limit by N.
    If you ever scale out, move this to Redis rather than raising the limits.

Not a substitute for a strong password or for fail2ban at the edge; it is the
layer that keeps an online guessing attack slow enough to be useless.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

# Tuned so a person who genuinely forgot their password is inconvenienced, not
# locked out for the afternoon, while online guessing is made pointless:
# 10 tries / 15 min is ~960/day, against a token_urlsafe-class password.
MAX_FAILURES_PER_IP = 10
MAX_FAILURES_PER_USER = 10
WINDOW_SEC = 15 * 60

# Trim book-keeping so a long-running process cannot accumulate one deque per
# address seen. Cheap because it only runs when the table is already large.
_MAX_TRACKED_KEYS = 4096

_ip_failures: dict[str, deque[float]] = defaultdict(deque)
_user_failures: dict[str, deque[float]] = defaultdict(deque)

# The Pi agent talks to the backend over loopback, so its uploader shares an
# "IP" with anything else on this host. Without this exemption a stranger
# guessing `admin` through the reverse proxy — which also arrives as 127.0.0.1
# if the proxy is misconfigured and sends no X-Forwarded-For — would exhaust
# the loopback budget and lock the agent out of uploading photos. Availability
# of the farm's own control plane is not worth trading for it.
#
# This exempts loopback from the PER-IP counter only. The per-username counter
# still applies to every caller, loopback included, so a local process cannot
# brute-force an account either; it just cannot deny service to other accounts.
_IP_EXEMPT = {"127.0.0.1", "::1", "localhost"}


def _prune(dq: deque[float], now: float) -> None:
    cutoff = now - WINDOW_SEC
    while dq and dq[0] < cutoff:
        dq.popleft()


def _sweep(table: dict[str, deque[float]], now: float) -> None:
    if len(table) <= _MAX_TRACKED_KEYS:
        return
    for key in [k for k, dq in table.items() if not dq or dq[-1] < now - WINDOW_SEC]:
        del table[key]


def client_ip(request: Request) -> str:
    """The caller's address.

    X-Forwarded-For is trusted ONLY because this app is meant to sit behind a
    reverse proxy you control (see deploy/DEPLOY.md). If you ever expose
    uvicorn directly to the internet, a client can forge that header and give
    itself a fresh rate-limit budget per request — so don't.
    """
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check(request: Request, username: str) -> None:
    """Raise 429 if this IP or username is over budget. Call BEFORE verifying
    the password, so a locked-out caller costs no bcrypt work."""
    now = time.monotonic()
    ip = client_ip(request)

    checks = [(_user_failures, username.lower(), MAX_FAILURES_PER_USER)]
    if ip not in _IP_EXEMPT:
        checks.append((_ip_failures, ip, MAX_FAILURES_PER_IP))

    for table, key, limit in checks:
        dq = table.get(key)
        if dq is None:
            continue
        _prune(dq, now)
        if len(dq) >= limit:
            retry = int(WINDOW_SEC - (now - dq[0])) + 1
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many failed sign-in attempts. Try again later.",
                headers={"Retry-After": str(max(retry, 1))},
            )


def record_failure(request: Request, username: str) -> None:
    now = time.monotonic()
    ip = client_ip(request)
    targets = [(_user_failures, username.lower())]
    if ip not in _IP_EXEMPT:
        targets.append((_ip_failures, ip))
    for table, key in targets:
        dq = table[key]
        _prune(dq, now)
        dq.append(now)
        _sweep(table, now)


def record_success(request: Request, username: str) -> None:
    """Clear both counters. This is what keeps the agent's service account, and
    anyone who mistyped once, out of the penalty box."""
    _ip_failures.pop(client_ip(request), None)
    _user_failures.pop(username.lower(), None)


def _reset_all_for_tests() -> None:
    _ip_failures.clear()
    _user_failures.clear()
