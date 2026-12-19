"""ShadowINT engine: WS hub, shared HTTP, bounded parallel queue, job runners, JobCtx."""
import asyncio
import json
import re
import time
from typing import Optional

from starlette.websockets import WebSocket

from . import config, db, ident, lab, net
from .httpcl import HTTP, rate_wait  # re-export for convenience

# ---------------- WS hub ----------------
class Hub:
    def __init__(self):
        self.clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket):
        await ws.accept()
        async with self._lock:
            self.clients.add(ws)
        await self.safe_send(ws, {"op": "hello", "app": config.APP_NAME, "version": config.APP_VERSION})

    async def disconnect(self, ws: WebSocket):
        async with self._lock:
            self.clients.discard(ws)

    async def safe_send(self, ws: WebSocket, msg: dict):
        try:
            await ws.send_text(json.dumps(msg, ensure_ascii=False, default=str))
        except Exception:
            await self.disconnect(ws)

    async def broadcast(self, msg: dict):
        async with self._lock:
            targets = list(self.clients)
        for ws in targets:
            await self.safe_send(ws, msg)


# ---------------- tool probes ----------------
_probe_cache = {"t": 0.0, "data": None}


async def tools_status(ttl: float = 30.0) -> dict:
    if _probe_cache["data"] and time.monotonic() - _probe_cache["t"] < ttl:
        return _probe_cache["data"]
    spf = False
    try:
        r = await HTTP.get(config.SPIDERFOOT + "/", timeout=0.7)
        spf = r.status_code < 400
    except Exception:
        spf = False
    data = {
        "maigret": ident.probe("maigret"),
        "holehe": ident.probe("holehe"),
        "subfinder": ident.probe("subfinder"),
        "spiderfoot": spf,
        "spiderfoot_url": config.SPIDERFOOT,
    }
    _probe_cache.update({"t": time.monotonic(), "data": data})
    return data


# ---------------- target parsing ----------------
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$", re.I)


def infer_kind(line: str) -> Optional[tuple[str, str]]:
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    if s.lower().startswith(("http://", "https://")):
        s = re.sub(r"^https?://", "", s).split("/")[0].split(":")[0]
    if s.startswith("@") and len(s) > 3:
        return ("user", s[1:])
    if EMAIL_RE.match(s):
        return ("email", s.lower())
    if IPV4_RE.match(s) and all(0 <= int(o) <= 255 for o in s.split(".")):
        return ("ip", s)
    if DOMAIN_RE.match(s):
        return ("domain", s.lower().rstrip("."))
    if re.match(r"^[A-Za-z0-9_-]{3,40}$", s):
        return ("user", s)
    return None


def base_mods(kind: str) -> int:
    """Honest module counts: one per real step the runner will take."""
    if kind == "domain":
        return 3  # dns, crt.sh, wayback (+ dynamic per-IP)
    if kind == "user":
        return 1 + (1 if ident.probe("maigret") else 0)
    if kind == "email":
        return 2 + (1 if ident.probe("holehe") else 0)  # mx, sweep, holehe?
    if kind == "image":
        return 5 + (1 if lab.prnu_status().get("registered") else 0)
    return 1


# ---------------- JobCtx ----------------
class JobCtx:
    def __init__(self, hub: Hub, job: dict):
        self.hub = hub
        self.job = job

    async def entity(self, type_: str, value: str, label: Optional[str], attrs: dict) -> dict:
        row = await db.upsert_entity(type_, value, label, attrs or {})
        await self.hub.broadcast({"op": "entity", "entity": row})
        return row

    async def edge(self, src: int, dst: int, rel: str, conf: float, flag: Optional[str]) -> None:
        row = await db.upsert_edge(src, dst, rel, conf, flag)
        await self.hub.broadcast({"op": "edge", "edge": row})

    async def finding(self, cat: str, type_: str, value: str, attrs: dict,
                      entity: Optional[dict]) -> dict:
        row = await db.add_finding(self.job["id"], cat, type_, value, attrs or {},
                                   entity["id"] if entity else None)
        await self.hub.broadcast({"op": "finding", "job_id": self.job["id"], "finding": row})
        return row

    async def module(self, note: str = "") -> None:
        self.job["mods_done"] = min(self.job["mods_done"] + 1, self.job["mods_total"])
        if note:
            self.job["last_note"] = note[:160]
        await db.update_job(self.job["id"], mods_done=self.job["mods_done"],
                            mods_total=self.job["mods_total"], last_note=self.job["last_note"])
        await self.hub.broadcast({"op": "job", "job": self.job})

    def grow(self, n: int) -> None:
        if n > 0:
            self.job["mods_total"] += n

    async def note(self, text: str) -> None:
        self.job["last_note"] = text[:160]
        await db.update_job(self.job["id"], last_note=self.job["last_note"])
        await self.hub.broadcast({"op": "job", "job": self.job})


# ---------------- runners ----------------
async def _run_domain(ctx: JobCtx, target: str):
    ips = await net.dns_records(ctx, target)
    await ctx.module("dns")
    await net.subdomains(ctx, target)
    await ctx.module("crt.sh")
    await net.wayback(ctx, target)
    await ctx.module("wayback")
    uniq = list(dict.fromkeys(ips))[:8]
    ctx.grow(len(uniq))
    await ctx.hub.broadcast({"op": "job", "job": ctx.job})
    for ip in uniq:
        await net.ip_intel(ctx, ip)
        await ctx.module(f"ip {ip}")


async def _run_user(ctx: JobCtx, target: str):
    await ident.sweep_handle(ctx, target)
    await ctx.module("platform sweep")
    if ident.probe("maigret"):
        await ident.try_maigret(ctx, target)
        await ctx.module("maigret")
    else:
        await ctx.module("maigret not installed")


async def _run_email(ctx: JobCtx, target: str):
    domain = await ident.email_mx(ctx, target)
    await ctx.module("mx check")
    local = target.split("@", 1)[0]
    if domain:
        await ident.sweep_handle(ctx, local)
        await ctx.module("handle sweep")
    else:
        await ctx.module("no mx — sweep skipped")
    if ident.probe("holehe"):
        await ident.try_holehe(ctx, target)
        await ctx.module("holehe")
    else:
        await ctx.module("holehe not installed")


async def _run_ip(ctx: JobCtx, target: str):
    await net.ip_intel(ctx, target)
    await ctx.module("ip intel")


async def _run_image(ctx: JobCtx, target: str):
    """target = artifact id as str."""
    if not lab.LAB_OK:
        raise RuntimeError("image lab deps missing (numpy/pillow) — run: pkg install python-numpy python-pillow")
    art = await db.get_artifact(int(target))
    if not art:
        raise FileNotFoundError("artifact gone")
    path = art["path"]
    meta = dict(art.get("meta") or {})

    # 1) metadata + sun
    r = lab.exif_readout(path)
    e = await ctx.entity("Image", art["meta"].get("name") or path.split("/")[-1],
                         None, {"path": path, "sha256": meta.get("sha256"), **r})
    cam = (r.get("exif") or {}).get("Make"), (r.get("exif") or {}).get("Model")
    if any(cam):
        dev = await ctx.entity("Device", " ".join(str(c) for c in cam if c),
                               " ".join(str(c) for c in cam if c), {})
        await ctx.edge(e["id"], dev["id"], "captured_with", 0.8, None)
        await ctx.finding("CLUES", "Camera", str(dev["value"]), r.get("exif"), e)
    if r.get("gps"):
        loc = await ctx.entity("Location", f"{r['gps']['lat']}, {r['gps']['lon']}", None, r["gps"])
        await ctx.edge(e["id"], loc["id"], "geo_tagged", 0.9, None)
        await ctx.finding("CLUES", "GPS", f"{r['gps']['lat']}, {r['gps']['lon']}", {}, e)
    sun = lab.sun_check(r)
    if sun:
        meta["sun"] = sun
        await ctx.finding("CLUES", "Sun/Shadow", sun["note"],
                          {k: sun[k] for k in ("sun_azimuth", "sun_altitude", "shadow_toward",
                                              "exif_time_assumed")}, e)
    if r.get("metadata_free"):
        await ctx.finding("CLUES", "Note", "metadata-free image (no surviving EXIF)", {}, e)
    meta["exif"] = r
    await db.update_artifact_meta(art["id"], meta)
    await ctx.module("metadata")

    # 2) ELA
    ela_path = str(Path_imgs() / f"ela_{art['id']}.png")
    ela_res = lab.ela(path, ela_path)
    meta["ela"] = {**ela_res, "ela_path": ela_path}
    await db.update_artifact_meta(art["id"], meta)
    await ctx.finding("FILES", "ELA",
                      f"mean {ela_res['mean']} / peak {ela_res['peak']} — inspect heatmap",
                      ela_res, e)
    if ela_res["mean"] > 6.5:
        await ctx.finding("FILES", "Note", "elevated ELA mean — inspect heatmap (heuristic)", {}, e)
    await ctx.module("ela")

    # 3) grid
    grid = lab.grid_analysis(path)
    meta["grid"] = grid
    await db.update_artifact_meta(art["id"], meta)
    await ctx.finding("FILES", "Grid", grid["verdict"], grid, e)
    await ctx.module("grid")

    # 4) hashes + near-dup links
    hh = {"phash": lab.phash(path), "dhash": lab.dhash(path)}
    meta["hashes"] = hh
    await db.update_artifact_meta(art["id"], meta)
    e = await ctx.entity("Image", e["value"], e.get("label"),
                         {"phash": hh["phash"], "dhash": hh["dhash"]})
    await ctx.finding("FILES", "Hash", f"pHash {hh['phash'][:16]}… dHash {hh['dhash'][:16]}…",
                      hh, e)
    dups = await _find_near_dups(hh["phash"], e["id"])
    for other, dist in dups:
        await ctx.edge(e["id"], other["id"], "near_duplicate", 0.85, "correlation")
        await ctx.finding("CLUES", "Near-duplicate",
                          f"~{other['value']} (hamming {dist})", {"distance": dist}, e)
    await ctx.module("hashes")

    # 5) stego
    st = lab.stego_scan(path)
    meta["stego"] = st
    await db.update_artifact_meta(art["id"], meta)
    await ctx.finding("FILES", "Stego", st["verdict"], st, e)
    await ctx.module("stego")

    # 6) PRNU if registered
    if lab.prnu_status().get("registered"):
        pr = lab.prnu_compare(path)
        meta["prnu"] = pr
        await db.update_artifact_meta(art["id"], meta)
        if pr:
            await ctx.finding("CLUES", "PRNU",
                              f"sensor correlation {pr['score']} → {pr['match']}", pr, e)
        await ctx.module("prnu")
        ctx.job["mods_total"] = max(ctx.job["mods_total"], ctx.job["mods_done"])
        await db.update_job(ctx.job["id"], mods_total=ctx.job["mods_total"])


def Path_imgs():
    from . import config as _c
    return _c.IMAGES_DIR


async def _find_near_dups(phash: str, exclude_id: int) -> list[tuple[dict, int]]:
    cur = await db.conn().execute(
        "SELECT id, type, value, attrs FROM entities WHERE type='Image' AND id!=?", (exclude_id,))
    out = []
    for r in await cur.fetchall():
        d = dict(r)
        try:
            attrs = json.loads(d.get("attrs") or "{}")
        except Exception:
            attrs = {}
        other = attrs.get("hashes", {}).get("phash") if isinstance(attrs.get("hashes"), dict) else None
        if not other:
            # hashes stored at top-level in entity attrs? runner stores in artifact meta only —
            # also mirror onto entity attrs below
            other = attrs.get("phash")
        if other and len(other) == len(phash):
            dist = lab.hamming(phash, other)
            if dist <= 6:
                out.append(({"id": d["id"], "value": d["value"]}, dist))
    return out


RUNNERS = {"domain": _run_domain, "user": _run_user, "email": _run_email,
           "ip": _run_ip, "image": _run_image}


# ---------------- queue ----------------
_q: asyncio.Queue = asyncio.Queue()
_active: set[int] = set()
_workers: list[asyncio.Task] = []


async def _worker(hub: Hub):
    while True:
        jid = await _q.get()
        try:
            job = await db.get_job(jid)
            if not job or job["state"] != "queued":
                continue
            _active.add(jid)
            job = await db.update_job(jid, state="running", t0=time.time())
            await hub.broadcast({"op": "job", "job": job})
            ctx = JobCtx(hub, job)
            try:
                await RUNNERS[job["kind"]](ctx, job["target"])
                if job["mods_done"] != job["mods_total"]:
                    job = await db.update_job(jid, mods_total=job["mods_done"])
                job = await db.update_job(jid, state="done", t1=time.time())
            except Exception as e:
                job = await db.update_job(jid, state="error", t1=time.time(),
                                          error=f"{type(e).__name__}: {str(e)[:200]}")
                await ctx.finding("FILES", "Error", job["error"] or "failed", {}, None)
            await hub.broadcast({"op": "job", "job": job})
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            _active.discard(jid)
            _q.task_done()
            await hub.broadcast({"op": "queue", "running": len(_active), "depth": _q.qsize()})


async def start_workers(hub: Hub, n: int | None = None):
    for _ in range(n or config.CONCURRENCY):
        _workers.append(asyncio.create_task(_worker(hub)))


async def stop_workers():
    for t in _workers:
        t.cancel()
    _workers.clear()


async def submit(hub: Hub, kind: str, target: str) -> dict:
    job = await db.create_job(kind, target, base_mods(kind))
    await _q.put(job["id"])
    await hub.broadcast({"op": "job", "job": job})
    await hub.broadcast({"op": "queue", "running": len(_active), "depth": _q.qsize()})
    return job
