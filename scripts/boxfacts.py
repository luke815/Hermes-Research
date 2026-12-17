"""boxfacts: what the box says about itself, read at each supervise pass into ops/boot.json and printed by box_report.

The box restarts as a whole every so often (2026-12-16 about 19:00-19:40 UTC, 2026-12-17 08:26:20 UTC and earlier):
a new boot_id, fresh low pids, every daemon killed. It looks like a Fly.io Machine (the hostname is a Machine ID),
where PID 1 is Fly's init and the Hermes gateway is the main process, so a gateway exit, an OOM kill of it, an image
or config update, a host move or a stop and start all restart the whole VM. At a boot dmesg, /proc/vmstat and the
cgroup counters start again from zero, so what the box looked like just before a death survives only if a pass wrote
it to /opt/data. These readers give procmgr.check_boot what it compares across boots: the platform (Fly's own
variables), the image, PID 1, and a memory snapshot.

Rules:
  - The environment is read by exact name from PLATFORM_VARS and PRIVATE_IP_VAR only, never iterated and never
    matched by a prefix: a Fly Machine can carry FLY_API_TOKEN. FLY_PRIVATE_IP is kept only as the first 8 hex
    characters of its sha256 (net6pn), enough to tell whether the Machine came up on another host.
  - From /etc/hermes/image-provenance.json only IMAGE_KEYS with short plain values are kept.
  - Read only, stdlib only, no subprocess and no network, cheap enough for a pass every minute (a few small /proc files
    and one /proc/*/statm per process). Nothing here raises: a fact that cannot be read is None (or {}).
  - Every reader takes its /proc or file path as an argument, so tests use fake trees.
"""
import hashlib
import json
import os
import re
import time

# Fly's own variables (https://fly.io/docs/machines/runtime-environment/), by exact name. None of them is a secret.
PLATFORM_VARS = ("FLY_APP_NAME", "FLY_MACHINE_ID", "FLY_REGION", "PRIMARY_REGION", "FLY_IMAGE_REF",
                 "FLY_MACHINE_VERSION", "FLY_VM_MEMORY_MB", "FLY_PROCESS_GROUP")
PRIVATE_IP_VAR = "FLY_PRIVATE_IP"  # hashed into net6pn; the address is never returned
# The image's provenance marker. The hermes-agent Dockerfile writes schema, deployment_kind, manager, image, version and
# revision (sort_keys, revision null for an all-zero commit); the rest are names other builds use for the same facts.
IMAGE_PROVENANCE = "/etc/hermes/image-provenance.json"
IMAGE_KEYS = ("version", "revision", "image", "schema", "deployment_kind", "manager", "commit", "build_time",
              "built_at", "created", "tag", "image_tag", "digest", "image_digest")
SAFE = re.compile(r"[^\w.:/@+=,-]")  # a value is kept with these characters only; anything else becomes '?'
KEY_NAME = re.compile(r"[A-Za-z_][\w.-]{0,40}")
MAX_ANCESTORS = 16


def _read(path, limit=1 << 16):
    try:
        with open(path, "rb") as f:
            return f.read(limit)
    except (OSError, ValueError):
        return None


def _text(path, limit=1 << 16):
    raw = _read(path, limit)
    return raw.decode("utf-8", errors="replace") if raw is not None else None


def short(value, n=160):
    """A value as one short plain token: other characters become '?', and it is cut at n."""
    return SAFE.sub("?", str(value).strip())[:n]


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


# ---------------------------------------------------------------- the platform, by name only
def env_value(raw, name):
    """The value of variable name in a /proc/PID/environ blob, looked up by its exact name; None when absent."""
    if not raw:
        return None
    m = re.search(rb"(?:^|\0)" + re.escape(name.encode()) + rb"=([^\0]*)", raw)
    return m.group(1).decode("utf-8", errors="replace") if m else None


def _uid(proc, pid):
    """The real uid of pid, from /proc/PID/status."""
    for line in (_text(os.path.join(proc, str(pid), "status"), 8192) or "").splitlines():
        if line.startswith("Uid:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _ppid(proc, pid):
    text = _text(os.path.join(proc, str(pid), "stat"), 4096)
    try:
        return int(text.rsplit(")", 1)[1].split()[1])
    except (AttributeError, IndexError, ValueError):
        return None


def net6pn(ip):
    """The first 8 hex characters of sha256(FLY_PRIVATE_IP): the 6PN address changes when a Machine moves host, and
    this tells same from changed without keeping the address."""
    return hashlib.sha256(ip.strip().encode()).hexdigest()[:8] if ip and ip.strip() else None


def platform(proc="/proc", environ=None, pid=None, uid=None):
    """({name: value} of the PLATFORM_VARS that are set, net6pn, source). source is 'env' when this process has any of
    them; else 'pid N', the nearest ancestor run by the same user whose environment has them (Hermes may run cron
    scripts with a filtered environment, while the gateway it forked them from has Fly's); else None and ({}, None)."""
    try:
        environ = os.environ if environ is None else environ
        found = {k: short(environ[k]) for k in PLATFORM_VARS if environ.get(k)}
        if found:
            return found, net6pn(environ.get(PRIVATE_IP_VAR)), "env"
        uid = os.getuid() if uid is None else uid
        pid, seen = (os.getppid() if pid is None else pid), set()
        while isinstance(pid, int) and pid > 1 and pid not in seen and len(seen) < MAX_ANCESTORS:
            seen.add(pid)
            if _uid(proc, pid) == uid:
                raw = _read(os.path.join(proc, str(pid), "environ"), 1 << 20)
                found = {k: short(v) for k in PLATFORM_VARS for v in [env_value(raw, k)] if v}
                if found:
                    return found, net6pn(env_value(raw, PRIVATE_IP_VAR)), f"pid {pid}"
            pid = _ppid(proc, pid)
    except Exception:  # noqa: BLE001 - a fact that cannot be read is absent, never a failed pass
        pass
    return {}, None, None


# ---------------------------------------------------------------- the image and PID 1
def image(path=IMAGE_PROVENANCE):
    """({key: value} of IMAGE_KEYS whose values are short strings or numbers, [every top-level key name found]).
    ({}, None) when the file is missing or unreadable. The key names are listed so the owner can extend IMAGE_KEYS;
    a name that does not look like one is left out."""
    try:
        d = json.loads((_read(path, 1 << 16) or b"").decode("utf-8", errors="replace"))
    except (ValueError, AttributeError):
        return {}, None
    if not isinstance(d, dict):
        return {}, None
    keep = {}
    for k in IMAGE_KEYS:
        v = d.get(k)
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            continue
        if isinstance(v, str) and (not v.strip() or len(v) > 100):
            continue
        keep[k] = short(v, 100)
    names = sorted(k for k in d if isinstance(k, str) and KEY_NAME.fullmatch(k))[:30]
    return keep, names


def pid1(proc="/proc"):
    """The first token of /proc/1/cmdline (Fly's /.fly/init, s6-overlay's /init, docker-init, ...), or None."""
    raw = _read(os.path.join(proc, "1", "cmdline"), 4096)
    first = next((p for p in (raw or b"").split(b"\0") if p), None)
    return short(first.decode("utf-8", errors="replace"), 80) if first else None


# ---------------------------------------------------------------- memory, the rolling snapshot
def _label(proc, pid):
    """comm of pid, or for an interpreter the script (.py) or module (-m) it runs, so the largest process says which
    daemon it is. Only that one name is taken from the command line, never the rest of it."""
    comm = (_text(os.path.join(proc, str(pid), "comm"), 256) or "").strip()
    if comm.startswith(("python", "node")):
        argv = [p.decode("utf-8", errors="replace") for p in (_read(os.path.join(proc, str(pid), "cmdline"), 4096)
                                                                  or b"").split(b"\0") if p]
        for i, arg in enumerate(argv[1:], 1):
            if arg.endswith((".py", ".js")):
                return short(os.path.basename(arg), 40)
            if arg == "-m" and i + 1 < len(argv):
                return short(argv[i + 1], 40)
    return short(comm, 40) if comm else None


def memory(proc="/proc", now=None):
    """The memory snapshot a pass leaves in ops/boot.json as 'last', overwritten each pass, so after a restart the
    previous boot's last minute is still on disk: ts, mem_total_mb, mem_available_mb, swap_free_mb (/proc/meminfo),
    oom_kill (/proc/vmstat: the VM kernel's OOM kills since boot), psi_full_avg60 (/proc/pressure/memory: the share of
    the last 60s in which every task waited on memory), loadavg, procs (processes counted), rss_total_mb, and the
    largest process by RSS (top and top_mb). Missing sources leave None."""
    snap = {"ts": iso(time.time() if now is None else now), "mem_total_mb": None, "mem_available_mb": None,
            "swap_free_mb": None, "oom_kill": None, "psi_full_avg60": None, "loadavg": None, "procs": None,
            "rss_total_mb": None, "top": None, "top_mb": None}
    try:
        names = {"MemTotal": "mem_total_mb", "MemAvailable": "mem_available_mb", "SwapFree": "swap_free_mb"}
        for line in (_text(os.path.join(proc, "meminfo")) or "").splitlines():
            key, _, value = line.partition(":")
            if key in names:
                try:
                    snap[names[key]] = int(value.split()[0]) // 1024
                except (IndexError, ValueError):
                    pass
        for line in (_text(os.path.join(proc, "vmstat"), 1 << 17) or "").splitlines():
            if line.startswith("oom_kill "):
                try:
                    snap["oom_kill"] = int(line.split()[1])
                except (IndexError, ValueError):
                    pass
        for line in (_text(os.path.join(proc, "pressure", "memory"), 4096) or "").splitlines():
            if line.startswith("full "):
                m = re.search(r"\bavg60=([\d.]+)", line)
                if m:
                    snap["psi_full_avg60"] = float(m.group(1))
        try:
            snap["loadavg"] = " ".join(f"{float(x):.2f}" for x in (_text(os.path.join(proc, "loadavg"), 4096) or "").split()[:3]) or None
        except ValueError:
            pass
        try:
            pids = [int(p) for p in os.listdir(proc) if p.isdigit()]
        except OSError:
            pids = []
        page, count, total, top = os.sysconf("SC_PAGE_SIZE"), 0, 0, (-1, None)
        for pid in pids:
            text = _text(os.path.join(proc, str(pid), "statm"), 256)
            try:
                rss = int(text.split()[1]) * page
            except (AttributeError, IndexError, ValueError):
                continue  # exited meanwhile, a kernel thread, or not a process
            count, total = count + 1, total + rss
            if rss > top[0]:
                top = (rss, pid)
        if count:
            snap.update(procs=count, rss_total_mb=total >> 20)
            if top[1] is not None:
                snap.update(top=_label(proc, top[1]) or f"pid{top[1]}", top_mb=top[0] >> 20)
    except Exception:  # noqa: BLE001 - what was read stays; the pass goes on
        pass
    return snap
