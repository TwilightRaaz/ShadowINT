"""ShadowINT API — Starlette only (no FastAPI/pydantic: nothing on the phone
needs a Rust/C compiler for the web stack; installs stay pure-Python)."""
import hashlib
import json
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import config, db, engine, lab
from .engine import Hub

WEB_DIR = Path(__file__).parent / "web"
hub = Hub()


@asynccontextmanager
async def lifespan(app):
    await db.init()
    await engine.start_workers(hub)
    yield
    await engine.stop_workers()
    await db.close()
    await engine.HTTP.aclose()


async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


# ---------------- pages / status ----------------
async def index(request: Request):
    return FileResponse(WEB_DIR / "index.html")


async def api_status(request: Request):
    jobs = await db.list_jobs(500)
    running = sum(1 for j in jobs if j["state"] == "running")
    queued = sum(1 for j in jobs if j["state"] == "queued")
    try:
        free = shutil.disk_usage(str(config.DATA_DIR)).free
    except Exception:
        free = 0
    cur = await db.conn().execute("SELECT COUNT(*) c FROM entities")
    entities = (await cur.fetchone())["c"]
    cur = await db.conn().execute("SELECT COUNT(*) c FROM findings")
    findings = (await cur.fetchone())["c"]
    return JSONResponse({
        "app": config.APP_NAME, "version": config.APP_VERSION,
        "running": running, "queued": queued, "concurrency": config.CONCURRENCY,
        "storage_free": free, "entities": entities, "findings": findings,
        "jobs_total": len(jobs), "tools": await engine.tools_status(),
        "prnu": lab.prnu_status(),
    })


# ---------------- run / queue ----------------
async def api_run(request: Request):
    body = await request.json()
    text = body.get("text") or ""
    targets = body.get("targets") or []
    mode = body.get("mode") or "auto"
    lines = [l for l in text.splitlines() if l.strip()] if text else [str(t) for t in targets]
    submitted, skipped = [], []
    forced = mode if mode in ("domain", "user", "email", "ip") else None
    for line in lines[:24]:
        parsed = engine.infer_kind(line)
        if forced and parsed:
            cleaned = line.strip()
            if forced == "user":
                cleaned = cleaned.lstrip("@")
            elif forced in ("domain", "email"):
                cleaned = re.sub(r"^https?://", "", cleaned).split("/")[0].lower()
            parsed = (forced, cleaned)
        if not parsed:
            skipped.append(line.strip()[:60])
            continue
        kind, target = parsed
        job = await engine.submit(hub, kind, target)
        submitted.append({"id": job["id"], "kind": kind, "target": target})
    if not submitted and skipped:
        raise HTTPException(400, f"no valid targets — check: {', '.join(skipped[:3])}")
    return JSONResponse({"submitted": submitted, "skipped": skipped})


async def api_jobs(request: Request):
    return JSONResponse(await db.list_jobs(150))


async def api_job_detail(request: Request):
    jid = int(request.path_params["jid"])
    job = await db.get_job(jid)
    if not job:
        raise HTTPException(404, "no job")
    return JSONResponse({"job": job, "findings": await db.job_findings(jid)})


async def api_job_delete(request: Request):
    jid = int(request.path_params["jid"])
    job = await db.get_job(jid)
    if not job:
        raise HTTPException(404, "no job")
    if job["state"] == "running":
        raise HTTPException(409, "job is running — wait for it to finish")
    await db.delete_job(jid)
    await hub.broadcast({"op": "job_deleted", "job_id": jid})
    return JSONResponse({"ok": True})


async def api_deeper(request: Request):
    body = await request.json()
    t, v = str(body.get("type") or ""), str(body.get("value") or "")
    if t in ("Domain", "Subdomain"):
        kind = "domain"
    elif t == "Handle":
        kind = "user"
    elif t == "Email":
        kind = "email"
    elif t in ("IPv4", "IPv6"):
        kind = "ip"
    else:
        raise HTTPException(400, f"no deeper transform for {t or '?'}")
    job = await engine.submit(hub, kind, v)
    return JSONResponse({"job": job})


# ---------------- graph / export ----------------
async def api_graph(request: Request):
    return JSONResponse(await db.graph())


def _gephi(g: dict) -> dict:
    return {
        "nodes": [{"id": str(n["id"]), "label": n["value"], "group": n["type"]}
                  for n in g["nodes"]],
        "edges": [{"id": str(e["id"]), "source": str(e["src"]), "target": str(e["dst"]),
                   "label": e["rel"], "flag": e.get("flag") or ""}
                  for e in g["edges"]],
    }


async def api_export(request: Request):
    fmt = request.query_params.get("fmt", "gephi")
    g = await db.graph()
    if fmt == "gephi":
        return JSONResponse(_gephi(g), headers={
            "Content-Disposition": 'attachment; filename="shadowint-graph.json"'})
    if fmt == "nodes":
        rows = ["id,label,type"] + [
            f"{n['id']},\"{str(n['value']).replace(chr(34), chr(39))}\",{n['type']}"
            for n in g["nodes"]]
        return Response("\n".join(rows), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="shadowint-nodes.csv"'})
    if fmt == "edges":
        rows = ["source,target,rel,confidence,flag"] + [
            f"{e['src']},{e['dst']},{e['rel']},{e['conf']},{e.get('flag') or ''}"
            for e in g["edges"]]
        return Response("\n".join(rows), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="shadowint-edges.csv"'})
    if fmt == "findings":
        cur = await db.conn().execute(
            "SELECT f.*, j.target, j.kind FROM findings f "
            "JOIN jobs j ON j.id=f.job_id ORDER BY f.id")
        out = []
        for r in await cur.fetchall():
            d = dict(r)
            try:
                d["attrs"] = json.loads(d.get("attrs") or "{}")
            except Exception:
                pass
            out.append(d)
        return JSONResponse({"findings": out}, headers={
            "Content-Disposition": 'attachment; filename="shadowint-findings.json"'})
    raise HTTPException(400, "fmt=gephi|nodes|edges|findings")


# ---------------- image lab ----------------
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


async def api_upload_image(request: Request):
    if not lab.LAB_OK:
        raise HTTPException(503, "image lab deps missing (numpy/pillow) — "
                                "run: pkg install python-numpy python-pillow")
    form = await request.form()
    f = form.get("file")
    if f is None:
        raise HTTPException(400, "file field required")
    raw = await f.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "image > 12MB")
    if not (raw[:4].startswith(b"\xff\xd8") or raw[:8].startswith(b"\x89PNG")):
        raise HTTPException(400, "JPEG or PNG only")
    name = _SAFE.sub("_", (f.filename or "image.jpg"))[:60] or "image.jpg"
    sha = hashlib.sha256(raw).hexdigest()
    path = config.IMAGES_DIR / f"{sha[:10]}_{name}"
    path.write_bytes(raw)
    art = await db.add_artifact("image", str(path),
                                {"name": name, "sha256": sha, "bytes": len(raw)}, None)
    job = await engine.submit(hub, "image", str(art["id"]))
    await db.conn().execute("UPDATE artifacts SET job_id=? WHERE id=?",
                            (job["id"], art["id"]))
    await db.conn().commit()
    return JSONResponse({"ok": True, "artifact": art, "job": job})


async def api_lab_images(request: Request):
    return JSONResponse(await db.list_artifacts(80))


async def api_lab_file(request: Request):
    aid = int(request.path_params["aid"])
    kind = request.query_params.get("kind", "orig")
    art = await db.get_artifact(aid)
    if not art:
        raise HTTPException(404, "no image")
    path = art["path"]
    if kind == "ela":
        ela = (art.get("meta") or {}).get("ela") or {}
        path = ela.get("ela_path") or ""
    p = Path(path)
    if not p.is_file():
        raise HTTPException(404, "file missing")
    media = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    return FileResponse(p, media_type=media)


async def api_lab_readout(request: Request):
    aid = int(request.path_params["aid"])
    art = await db.get_artifact(aid)
    if not art:
        raise HTTPException(404, "no image")
    return JSONResponse({"artifact": art, "readout": art.get("meta") or {}})


async def api_prnu_register(request: Request):
    body = await request.json()
    ids = body.get("ids") or []
    paths = []
    for i in [int(x) for x in ids[:10]]:
        art = await db.get_artifact(i)
        if art and Path(art["path"]).is_file():
            paths.append(art["path"])
    if len(paths) < 2:
        raise HTTPException(400, "need ≥2 existing images")
    try:
        res = lab.register_prnu(paths)
    except Exception as e:
        raise HTTPException(400, str(e))
    await hub.broadcast({"op": "status_refresh"})
    return JSONResponse({"ok": True, **res})


async def api_prnu_status(request: Request):
    return JSONResponse(lab.prnu_status())


async def api_prnu_compare(request: Request):
    body = await request.json()
    try:
        aid = int(body.get("image_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "image_id required")
    art = await db.get_artifact(aid)
    if not art or not Path(art["path"]).is_file():
        raise HTTPException(404, "no image")
    res = lab.prnu_compare(art["path"])
    if res is None:
        raise HTTPException(404, "fingerprint not registered or image not comparable")
    return JSONResponse({"image_id": aid, **res})


# ---------------- websocket ----------------
async def ws_endpoint(ws: WebSocket):
    await hub.connect(ws)
    try:
        while True:
            data = await ws.receive_text()
            try:
                msg = json.loads(data)
            except Exception:
                continue
            if msg.get("op") == "ping":
                await hub.safe_send(ws, {"op": "pong"})
    except WebSocketDisconnect:
        await hub.disconnect(ws)
    except Exception:
        await hub.disconnect(ws)


app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/status", api_status),
        Route("/api/run", api_run, methods=["POST"]),
        Route("/api/jobs", api_jobs),
        Route("/api/jobs/{jid:int}", api_job_detail),
        Route("/api/jobs/{jid:int}", api_job_delete, methods=["DELETE"]),
        Route("/api/deeper", api_deeper, methods=["POST"]),
        Route("/api/graph", api_graph),
        Route("/api/export", api_export),
        Route("/api/lab/images", api_lab_images),
        Route("/api/lab/images", api_upload_image, methods=["POST"]),
        Route("/api/lab/prnu/register", api_prnu_register, methods=["POST"]),
        Route("/api/lab/prnu/compare", api_prnu_compare, methods=["POST"]),
        Route("/api/lab/prnu", api_prnu_status),
        Route("/api/lab/{aid:int}/file", api_lab_file),
        Route("/api/lab/{aid:int}/readout", api_lab_readout),
        WebSocketRoute("/ws", ws_endpoint),
    ],
    middleware=[
        Middleware(CORSMiddleware, allow_origins=["*"],
                  allow_methods=["*"], allow_headers=["*"]),
    ],
    lifespan=lifespan,
    exception_handlers={HTTPException: http_exception_handler},
)

app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
