"""Scoped, one-off BKM legacy Services route. No POST, forms or CRM changes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import fcntl
import os
import signal
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urljoin

SITE = "https://24bkm.com"
DST = SITE + "/services.html"
MARKER = b"# BKM legacy Services route, 2026-12-11"
ALIASES = ("/services", "/services/")
ANCHOR = ("services.html", "1639318e979146f30d847053c4b251c57457079c12d64e6ba3f34d00e995e3ee")
SAFETY_PAGES = ("/", "/services.html", "/news.html", "/sitemap.xml", "/assets/lead-form.js")
MAX_RC = 1_000_000


def request(path):
    result = subprocess.run(
        ["curl", "-q", "--silent", "--show-error", "--max-time", "8",
         "--max-filesize", str(MAX_RC), "--proto", "=https", "--no-location",
         "--header", "Cache-Control: no-cache", "--user-agent", "BKM route release check/1.0",
         "--write-out", "\nBKM-RESPONSE-METADATA\n%{http_code}\n%{redirect_url}", SITE + path],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=9)
    body, tail = result.stdout.rsplit(b"\nBKM-RESPONSE-METADATA\n", 1)
    status, location = tail.split(b"\n", 1)
    status = int(status)
    if len(body) > MAX_RC:
        raise RuntimeError("HTTP control too large")
    return status, location.decode("ascii") or None, sha256(body).hexdigest() if status == 200 else None


def probes(status, stamp, previous=None):
    params = "?utm_source=bkm-route-check&sample=a%2Bb&check=" + stamp
    dynamic = "/api/lead.php" + params   # GET only, the handler returns 405
    notfound = "/services/bkm-route-negative-20261211" + params
    old = tuple(p + q for p in ALIASES for q in (params, ""))
    paths = SAFETY_PAGES + (dynamic, notfound) + old
    with ThreadPoolExecutor(max_workers=6) as pool:
        out = dict(zip(paths, pool.map(request, paths)))
    content = {p: out[p][2] for p in SAFETY_PAGES}
    if any(out[p][0] != 200 or not content[p] for p in SAFETY_PAGES):
        raise RuntimeError("expected public pages to return 200")
    if content["/services.html"] != ANCHOR[1]:
        raise RuntimeError("public canonical has changed")
    if out[dynamic][0] != 405 or out[notfound][0] != 404:
        raise RuntimeError("PHP or 404 control changed")
    if previous is not None and content != previous:
        raise RuntimeError("unrelated content changed")
    for p in old:
        status_got, location, _ = out[p]
        query = params if p.endswith(params) else ""
        if status_got != status or (status != 404 and (not location or urljoin(SITE, location) != DST + query)):
            raise RuntimeError("legacy route or query verification failed")
    return content


def snapshot(path):
    try:
        file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(file, "rb") as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.getuid() or s.st_size > 64_000:
            raise RuntimeError("not an ordinary release-owned file")
        data = f.read(64_001)
        if len(data) != s.st_size:
            raise RuntimeError("concurrent file change")
        return (data, stat.S_IMODE(s.st_mode), s.st_gid, s.st_ino, s.st_mtime_ns)


def recipe(orig, code):
    if code not in (302, 301) or MARKER in orig or b"\0" in orig or orig.rstrip().endswith(b"\\"):
        raise RuntimeError("unexpected existing routing rules")
    return orig + b"\n\n" + MARKER + b"\n" + (
        '<IfModule mod_alias.c>\nRedirectMatch %d "^/services/?$" "%s"\n</IfModule>\n' % (code, DST)
    ).encode("ascii")


def stage(path, data, mode, gid):
    with path.open("xb") as f:
        if os.fstat(f.fileno()).st_gid != gid:
            os.fchown(f.fileno(), -1, gid)
        os.fchmod(f.fileno(), mode)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def run(root, private, checks=probes, apply=False):
    if root.is_symlink() or root.resolve() != root or not root.is_dir():
        raise RuntimeError("wrong public directory")
    if private.resolve() != private or private == root or root in private.parents or not private.is_dir():
        raise RuntimeError("wrong private release directory")
    s = private.stat()
    if s.st_uid != os.getuid() or s.st_mode & 0o077 or s.st_dev != root.stat().st_dev:
        raise RuntimeError("unsafe backup or non-atomic staging")
    lock = os.open(private / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        canonical = snapshot(root / ANCHOR[0])
        if not canonical or sha256(canonical[0]).hexdigest() != ANCHOR[1]:
            raise RuntimeError("not the verified production site")
        cfg = root / ".htaccess"
        before = snapshot(cfg)
        origin = before[0] if before else b""
        mode, gid = before[1:3] if before else (0o644, canonical[2])
        if MARKER in origin:
            checks(301, "replay")
            return "Already live; no write"
        expected = checks(404, "before")
        if not apply:
            return "Old routes and controls match; no write"
        candidates = (recipe(origin, 302), recipe(origin, 301))
        work = Path(tempfile.mkdtemp(prefix="services-route-20261211-", dir=private))
        if before:
            # Keep owner data private by the 0700 parent and use originals for rollback.
            stage(work/"routing.original", origin, mode, gid)
            if snapshot(work/"routing.original")[:3] != before[:3]:
                raise RuntimeError("backup does not match")
        else:
            stage(work/"original-absent", b"", 0o600, gid)
        stages = (work/"routing-test", work/"routing-final")
        for path, data in zip(stages, candidates):
            stage(path, data, mode, gid)
        current = before
        try:
            for status, path, data in zip((302, 301), stages, candidates):
                if snapshot(cfg) != current:
                    raise RuntimeError("another process changed routing; do not overwrite")
                # The staged inode survives os.replace, so know exactly what may be rolled back.
                new_current = snapshot(path)
                os.replace(path, cfg)
                current = new_current
                if current[0] != data or snapshot(cfg) != current:
                    raise RuntimeError("post-write mismatch")
                checks(status, "try" + str(status), expected)
        except BaseException:
            if current != before and snapshot(cfg) == current:
                if before:
                    stage(work/"rollback", (work/"routing.original").read_bytes(), mode, gid)
                    os.replace(work/"rollback", cfg)
                else:
                    cfg.unlink()
                reverted = snapshot(cfg)
                if (reverted is None) != (before is None) or (reverted and reverted[:3] != before[:3]):
                    raise RuntimeError("recovery was not verified locally")
                # Keep the original cause if the local restoration succeeded.
            raise
        return "Both legacy Services aliases return 301, queries and all controls verified"
    finally:
        os.close(lock)


def stop(_sig, _frame):
    raise InterruptedError("release interrupted")


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    if not datetime(2026, 12, 11, 18, 24, tzinfo=timezone.utc) <= now < datetime(2026, 12, 11, 18, 50, tzinfo=timezone.utc):
        raise SystemExit("one-off release expired")
    if sys.argv[1:] not in ([], ["--apply"]):
        raise SystemExit("unexpected arguments")
    signal.signal(signal.SIGTERM, stop)
    print(run(Path.home()/"public_html", Path.home()/".bkm_news_publish", apply=(sys.argv[1:] == ["--apply"])))
