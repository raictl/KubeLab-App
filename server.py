#!/usr/bin/env python3
"""KubeLab backend: serves the UI and a tiny load API (CPU, memory, PIDs). Stdlib only."""
import json, os, signal, threading, time, multiprocessing as mp
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
ENABLED = os.environ.get("LAB_LOAD") == "on"
LIM = {"cpu": 8, "mem": 1024, "pids": 500, "dur": 600}   # hard caps for safety
lock = threading.Lock()
ctx = mp.get_context("fork")
procs, threads, mem, mem_mb, timer = [], [], [None], [0], [None]


def burn():
    while True:
        pass


def rd(name):
    try:
        with open("/sys/fs/cgroup/" + name) as f:
            return f.read().strip()
    except OSError:
        return None


def num(v):
    return int(v) if v and v.isdigit() else None   # "max" -> None


def stat_kv(name):
    d = {}
    for line in (rd(name) or "").splitlines():
        k, _, v = line.partition(" ")
        if v.isdigit():
            d[k] = int(v)
    return d


def stats():
    cs = stat_kv("cpu.stat")
    cm = (rd("cpu.max") or "max").split()
    quota = num(cm[0])
    period = int(cm[1]) if len(cm) > 1 else 100000
    return {
        "ts": time.time(), "ncpu": os.cpu_count(),
        "cpu_usec": cs.get("usage_usec"), "throttled": cs.get("nr_throttled"),
        "throttled_usec": cs.get("throttled_usec"),
        "cpu_limit": (quota / period) if quota else None,
        "mem": num(rd("memory.current")), "mem_max": num(rd("memory.max")),
        "pids": num(rd("pids.current")), "pids_max": num(rd("pids.max")),
        "load": {"cpu": sum(p.is_alive() for p in procs), "mem": mem_mb[0],
                 "pids": len(threads), "enabled": ENABLED},
    }


def apply(cpu, m, n, dur):
    """Move each load to the requested level (up or down). Caller holds the lock."""
    err = None
    while len(procs) > cpu:
        p = procs.pop(); p.terminate(); p.join(2)
    while len(procs) < cpu:
        p = ctx.Process(target=burn, daemon=True); p.start(); procs.append(p)
    mem[0] = None; mem_mb[0] = 0
    if m:
        try:
            mem[0] = bytearray(b"\x01") * (m << 20)   # filled, so pages are really used
            mem_mb[0] = m
        except MemoryError:
            err = "memory allocation failed"
    while len(threads) > n:
        _, e = threads.pop(); e.set()
    try:
        while len(threads) < n:
            e = threading.Event()
            t = threading.Thread(target=e.wait, daemon=True)
            t.start(); threads.append((t, e))
    except RuntimeError as x:
        err = "cannot start thread: %s" % x
    if timer[0]:
        timer[0].cancel()
    if cpu or m or n:
        timer[0] = threading.Timer(dur, stop_all); timer[0].daemon = True; timer[0].start()
    return err


def stop_all():
    with lock:
        apply(0, 0, 0, 0)


def clamp(v, hi):
    try:
        return max(0, min(int(v or 0), hi))
    except (TypeError, ValueError):
        return 0


def metrics():
    s = stats(); L = s["load"]
    g = [("kubelab_cpu_usage_seconds_total", "counter", None if s["cpu_usec"] is None else s["cpu_usec"] / 1e6),
         ("kubelab_cpu_throttled_periods_total", "counter", s["throttled"]),
         ("kubelab_memory_bytes", "gauge", s["mem"]), ("kubelab_memory_limit_bytes", "gauge", s["mem_max"]),
         ("kubelab_pids", "gauge", s["pids"]), ("kubelab_pids_limit", "gauge", s["pids_max"]),
         ("kubelab_load_cpu_workers", "gauge", L["cpu"]), ("kubelab_load_memory_mb", "gauge", L["mem"]),
         ("kubelab_load_pids", "gauge", L["pids"])]
    return "".join("# TYPE %s %s\n%s %s\n" % (n, t, n, v) for n, t, v in g if v is not None).encode()


PAGE = open(os.path.join(HERE, "index.html"), "rb").read().replace(b"__VERSION__", os.environ.get("VERSION", "dev").encode())   # Docker build already stamps it
HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
           "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
           "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"}


class H(BaseHTTPRequestHandler):
    server_version = "kubelab"
    sys_version = ""

    def reply(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, b"ok\n", "text/plain")
        if self.path == "/metrics":
            return self.reply(200, metrics(), "text/plain; version=0.0.4")
        if self.path == "/api/stats":
            return self.reply(200, stats())
        if self.path in ("/", "/index.html"):
            return self.reply(200, PAGE, "text/html; charset=utf-8")
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not ENABLED:
            return self.reply(403, {"error": "load API is off; start with LAB_LOAD=on"})
        if self.headers.get("X-Lab") != "1":      # blocks cross-site form posts
            return self.reply(403, {"error": "missing X-Lab header"})
        if self.path not in ("/api/load", "/api/stop"):
            return self.reply(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1024)) or b"{}")
        except ValueError:
            return self.reply(400, {"error": "bad json"})
        if self.path == "/api/stop":
            req = {}
        with lock:
            err = apply(clamp(req.get("cpu"), LIM["cpu"]), clamp(req.get("mem"), LIM["mem"]),
                        clamp(req.get("pids"), LIM["pids"]), clamp(req.get("dur") or 120, LIM["dur"]) or 120)
        out = stats(); out["error"] = err
        self.reply(200, out)

    def log_message(self, fmt, *a):
        print("%s %s" % (self.address_string(), fmt % a), flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(SystemExit(0)))   # PID 1 needs this
    srv = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), H)
    print("kubelab on :%s load=%s" % (srv.server_address[1], "on" if ENABLED else "off"), flush=True)
    try:
        srv.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
