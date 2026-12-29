"""Correctness + speed benchmark for quiver-cli against curl, across awkward server behaviours.

usage: python tests/bench.py SCRATCH_DIR [--quick]
Every download is checked by SHA-256. Times are wall-clock from process start to exit.
Split strategies are compared inside the same engine via QV_SPLIT:
  static = equal parts, no re-splitting (aria2's default)
  halve  = a free connection halves the largest segment (IDM's documented method)
  prop   = speed-proportional split of the slowest-to-finish segment (ours)
"""
import ast, hashlib, json, os, random, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "quiver-cli.exe")
SCRATCH = sys.argv[1]
QUICK = "--quick" in sys.argv
DATA, OUT = os.path.join(SCRATCH, "data"), os.path.join(SCRATCH, "out")
PORT = 8766


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def ensure_data():
    os.makedirs(DATA, exist_ok=True)
    hashes = {}
    for name, size in (("mid.bin", 40 * 1000 * 1000 + 777), ("small.bin", 3000)):
        path = os.path.join(DATA, name)
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(random.Random(2).randbytes(size))
        hashes[name] = sha(path)
    return hashes


class Server:
    def __init__(self, **kw):
        args = [sys.executable, os.path.join(ROOT, "tests", "server.py"), "--dir", DATA, "--port", str(PORT)]
        for k, v in kw.items():
            args += ["--" + k.replace("_", "-"), str(v)]
        self.p = subprocess.Popen(args, stderr=subprocess.DEVNULL)
        time.sleep(0.8)

    def stats(self):
        time.sleep(1.1)
        try:
            with open(os.path.join(DATA, "_stats.txt")) as f:
                return ast.literal_eval(f.read())
        except Exception:
            return {}

    def stop(self):
        self.p.kill()
        self.p.wait()


def clean():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        os.remove(os.path.join(OUT, f))


def run_quiver(name, args=(), split="prop", kill_after=None, route="f"):
    env = dict(os.environ, QV_SPLIT=split)
    cmd = [CLI, f"http://127.0.0.1:{PORT}/{route}/{name}", "-d", OUT, "-q", "--json", *args]
    t0 = time.perf_counter()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True)
    if kill_after:
        time.sleep(kill_after)
        p.kill()  # hard kill: simulates a crash / power loss
        p.wait()
        return None, None
    out, err = p.communicate(timeout=600)
    dt = time.perf_counter() - t0
    info = json.loads(out.strip().splitlines()[-1]) if out.strip() else {"error": err}
    return dt, info


def run_curl(name):
    t0 = time.perf_counter()
    subprocess.run(["curl", "-s", "-o", os.path.join(OUT, name), f"http://127.0.0.1:{PORT}/f/{name}"], check=True)
    return time.perf_counter() - t0, {}


results = []


def record(scenario, tool, dt, info, hashes, name):
    path = os.path.join(OUT, name)
    ok = os.path.exists(path) and sha(path) == hashes[name]
    mb = os.path.getsize(os.path.join(DATA, name)) / 1e6
    row = dict(scenario=scenario, tool=tool, seconds=round(dt, 2), mbps=round(mb / dt, 2), ok=ok,
               conns=info.get("conns"), steals=info.get("steals"), restarts=info.get("restarts"))
    results.append(row)
    print(f"  {tool:<22} {dt:7.2f}s  {mb/dt:7.2f} MB/s  hash {'OK' if ok else 'BAD'}  "
          f"conns={info.get('conns')} steals={info.get('steals')} takeovers={info.get('takeovers')}", flush=True)
    clean()


def scenario(title, server_kw, runs, name="mid.bin"):
    print(f"\n## {title}  {server_kw}", flush=True)
    hosts = os.path.join(SCRATCH, "hosts.txt")  # fresh per-host history for every scenario
    if os.path.exists(hosts):
        os.remove(hosts)
    os.environ["QV_HOSTS"] = hosts
    srv = Server(**server_kw)
    try:
        for tool, fn in runs:
            clean()
            dt, info = fn()
            record(title, tool, dt, info, H, name)
        return srv.stats()
    finally:
        srv.stop()


H = ensure_data()
clean()
fixed8 = ["-n", "8", "-N", "8"]

scenario("302 redirect to /f/mid.bin", {},
         [("quiver", lambda: run_quiver("mid.bin", route="r"))])

scenario("throttled server: 2 MB/s per connection, 30 ms latency",
         dict(rate=2e6, latency=0.03),
         ([] if QUICK else [("curl (1 conn)", lambda: run_curl("mid.bin"))]) + [
             ("static 8", lambda: run_quiver("mid.bin", fixed8, "static")),
             ("halve 8 (IDM)", lambda: run_quiver("mid.bin", fixed8, "halve")),
             ("prop 8 (ours)", lambda: run_quiver("mid.bin", fixed8, "prop")),
             ("prop auto 8..32", lambda: run_quiver("mid.bin", ["-n", "8", "-N", "32"], "prop")),
         ])

scenario("heavily throttled: 500 KB/s per connection (tuner has time to work)",
         dict(rate=5e5, latency=0.03),
         [("prop fixed 8", lambda: run_quiver("mid.bin", fixed8)),
          ("prop auto 8..32", lambda: run_quiver("mid.bin", ["-n", "8", "-N", "32"]))])

scenario("uneven connections: every 3rd connection 10x slower",
         dict(rate=4e6, slow_every=3, latency=0.03),
         [("static 8", lambda: run_quiver("mid.bin", fixed8, "static")),
          ("halve 8 (IDM)", lambda: run_quiver("mid.bin", fixed8, "halve")),
          ("prop 8 (ours)", lambda: run_quiver("mid.bin", fixed8, "prop"))])

st = scenario("stalling connections: every 4th connection freezes for 30 s after 1 MB",
              dict(rate=4e6, stall_every=4, latency=0.03),
              [("halve 8 (IDM, waits out the stall)", lambda: run_quiver("mid.bin", fixed8, "halve")),
               ("prop 8 + takeover (ours)", lambda: run_quiver("mid.bin", fixed8, "prop"))])
print(f"  server stalled {st.get('stalled')} connections")

st = scenario("saturated line: 30 MB/s line, 5 MB/s per connection",
              dict(rate=5e6, total_rate=30e6, latency=0.03),
              [("fixed 32", lambda: run_quiver("mid.bin", ["-n", "32", "-N", "32"])),
               ("auto 8..32 (Falcon)", lambda: run_quiver("mid.bin", ["-n", "8", "-N", "32"]))])

st = scenario("server allows 4 connections (503 beyond)", dict(rate=2e6, max_conns=4, latency=0.03),
              [("prop auto 8..32", lambda: run_quiver("mid.bin", ["-n", "8", "-N", "32"]))])
print(f"  server saw peak {st.get('peak')} simultaneous, rejected {st.get('rejected')}")

st = scenario("flaky server: 3% chance per MB of a dropped connection", dict(rate=4e6, drop=0.03),
              [("prop 8", lambda: run_quiver("mid.bin", fixed8))])
print(f"  server dropped {st.get('dropped')} connections")

print("\n## crash + resume: hard-kill after 4 s, then run again", flush=True)
srv = Server(rate=1e6, latency=0.03)
try:
    clean()
    run_quiver("mid.bin", fixed8, kill_after=4)
    parts = [f for f in os.listdir(OUT)]
    print(f"  after kill: {parts}")
    dt, info = run_quiver("mid.bin", fixed8)
    record("crash + resume", f"resume (resumed={info.get('resumed')})", dt, info, H, "mid.bin")
finally:
    srv.stop()

scenario("small file (3 KB), 50 ms latency: time to finish", dict(latency=0.05),
         [("curl", lambda: run_curl("small.bin")),
          ("quiver", lambda: run_quiver("small.bin"))], name="small.bin")

with open(os.path.join(SCRATCH, "bench.json"), "w") as f:
    json.dump(results, f, indent=1)
bad = [r for r in results if not r["ok"]]
print(f"\n{len(results)} downloads, {len(bad)} hash failures")
sys.exit(1 if bad else 0)
