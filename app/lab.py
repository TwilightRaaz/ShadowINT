"""Image forensics — pure math, no AI, no crawling: EXIF, ELA, grid, hashes, stego, PRNU, sun."""
import io
import re
from datetime import datetime, timezone
from pathlib import Path

try:  # feature-tier deps: if missing, image LAB disables itself, rest of app runs
    import numpy as np
    from PIL import Image, ImageChops, ImageFilter, ImageOps
    LAB_OK = True
except Exception:  # pragma: no cover
    np = None
    Image = ImageChops = ImageFilter = ImageOps = None
    LAB_OK = False

from . import solar

ELA_Q = 90
ELA_AMPLIFY = 15


def _need_lab():
    if not LAB_OK:
        raise RuntimeError("image lab deps missing (numpy/pillow) — install: pkg install python-numpy python-pillow")


def _open(path: str) -> Image.Image:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(path)
    return Image.open(p)


def _dms_to_deg(values, ref):
    try:
        d = float(values[0]) + float(values[1]) / 60 + float(values[2]) / 3600
        if ref in ("S", "W"):
            d = -d
        return round(d, 6)
    except Exception:
        return None


def exif_readout(path: str) -> dict:
    img = _open(path)
    out: dict = {"size": list(img.size), "format": img.format}
    try:
        exif = img.getexif()
    except Exception:
        exif = {}
    tags: dict = {}
    if exif:
        from PIL.ExifTags import TAGS
        for k, v in exif.items():
            name = TAGS.get(k, str(k))
            if name in ("Make", "Model", "DateTime", "Software", "Artist", "LensModel"):
                tags[name] = str(v)[:100]
        try:
            ifd = exif.get_ifd(0x8769)
            from PIL.ExifTags import TAGS as T2
            for k, v in ifd.items():
                name = T2.get(k, str(k))
                if name in ("DateTimeOriginal", "DateTimeDigitized", "FNumber",
                            "ExposureTime", "ISO", "FocalLength", "LensModel"):
                    tags[name] = str(v)[:100]
        except Exception:
            pass
        gps = {}
        try:
            from PIL.ExifTags import GPSTAGS
            g = exif.get_ifd(0x8825)
            for k, v in g.items():
                gps[GPSTAGS.get(k, str(k))] = v
        except Exception:
            pass
        lat = _dms_to_deg(gps.get("GPSLatitude"), gps.get("GPSLatitudeRef"))
        lon = _dms_to_deg(gps.get("GPSLongitude"), gps.get("GPSLongitudeRef"))
        if lat is not None and lon is not None:
            out["gps"] = {"lat": lat, "lon": lon}
    out["exif"] = tags
    out["metadata_free"] = not bool(tags) and "gps" not in out
    return out


def sun_check(readout: dict) -> dict | None:
    """Sun/shadow sanity check from EXIF time + GPS. Manual eyeball verdict."""
    gps = readout.get("gps")
    if not gps:
        return None
    dt_str = (readout.get("exif") or {}).get("DateTimeOriginal") or \
             (readout.get("exif") or {}).get("DateTime")
    if not dt_str:
        return None
    try:
        dt = datetime.strptime(str(dt_str)[:19], "%Y:%m:%d %H:%M:%S")
        dt = dt.replace(tzinfo=timezone.utc)  # EXIF carries no timezone — assumed UTC, noted
    except Exception:
        return None
    rep = solar.shadow_report(gps["lat"], gps["lon"], dt)
    rep["exif_time_assumed"] = str(dt_str)[:19] + " UTC (EXIF has no timezone)"
    return rep


def ela(path: str, out_path: str) -> dict:
    img = _open(path).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=ELA_Q)
    buf.seek(0)
    reimg = Image.open(buf)
    diff = ImageChops.difference(img, reimg)
    amp = ImageOps.autocontrast(diff.point(lambda x: min(255, x * ELA_AMPLIFY)))
    amp.save(out_path, format="PNG")
    px = np.asarray(diff.convert("L"), dtype=np.float32)
    return {"mean": round(float(px.mean()), 2), "peak": int(px.max()),
            "ela_path": out_path, "quality": ELA_Q,
            "note": "heuristic — compression anomalies, not proof of editing"}


def grid_analysis(path: str) -> dict:
    """JPEG 8x8 DCT grid phase + left/right mismatch → splice hint. Pure pixel math."""
    g = np.asarray(_open(path).convert("L"), dtype=np.float32)
    h, w = g.shape
    if h < 32 or w < 32:
        return {"verdict": "too small for grid analysis"}
    if _open(path).format != "JPEG":
        return {"verdict": "not JPEG — grid analysis n/a", "format": _open(path).format}

    def best_phase(arr):
        scores = []
        for p in range(8):
            dx = np.abs(np.diff(arr, axis=1))
            mask = (np.arange(arr.shape[1] - 1) % 8) == p
            scores.append(float(dx[:, mask].mean()) if mask.any() else 0.0)
        best = int(np.argmax(scores))
        med = float(np.median(scores)) or 1e-6
        return best, scores[best] / med

    px_l, rl = best_phase(g[:, : w // 2])
    px_r, rr = best_phase(g[:, w // 2:])
    px_all, strength = best_phase(g)
    strong = strength > 1.35
    mismatch = strong and (px_l != px_r) and abs(rl - rr) > 0.15
    if mismatch:
        verdict = f"possible splice — grid phase differs L={px_l} R={px_r} (heuristic)"
    elif strong:
        verdict = f"grid phase consistent (x={px_all}, strength {strength:.2f})"
    else:
        verdict = "weak/no periodic grid — inconclusive"
    return {"phase_x": px_all, "strength": round(strength, 2),
            "left_phase": px_l, "right_phase": px_r, "verdict": verdict}


# ---------- hashes ----------
def _dct8(vec: np.ndarray) -> np.ndarray:
    N = len(vec)
    out = np.zeros(N)
    for k in range(N):
        s = 0.0
        for n in range(N):
            s += vec[n] * np.cos(np.pi * (2 * n + 1) * k / (2 * N))
        out[k] = s * (np.sqrt(1 / N) if k == 0 else np.sqrt(2 / N))
    return out


def phash(path: str) -> str:
    img = _open(path).convert("L").resize((32, 32), Image.LANCZOS)
    a = np.asarray(img, dtype=np.float32)
    rows = np.stack([_dct8(r) for r in a])
    blocks = np.stack([_dct8(rows[:, c]) for c in range(32)]).T
    low = blocks[:8, :8].flatten()
    med = np.median(low[1:])  # exclude DC
    bits = (low > med).astype(np.uint8)
    return "".join(map(str, bits))


def dhash(path: str) -> str:
    img = _open(path).convert("L").resize((9, 8), Image.LANCZOS)
    a = np.asarray(img, dtype=np.uint8)
    bits = (a[:, 1:] > a[:, :-1]).astype(np.uint8).flatten()
    return "".join(map(str, bits))


def hamming(a: str, b: str) -> int:
    return sum(1 for x, y in zip(a, b) if x != y)


# ---------- stego / hidden data ----------
def stego_scan(path: str) -> dict:
    raw = Path(path).read_bytes()
    out: dict = {}
    # data appended after JPEG EOI / PNG IEND
    if raw[:2] == b"\xff\xd8":
        idx = raw.rfind(b"\xff\xd9")
        if idx != -1 and idx + 2 < len(raw):
            tail = raw[idx + 2:]
            out["appended_bytes"] = len(tail)
    elif raw[:8] == b"\x89PNG\r\n\x1a\n":
        idx = raw.rfind(b"IEND")
        if idx != -1 and idx + 8 < len(raw):
            out["appended_bytes"] = len(raw) - idx - 8
        # text chunks
        chunks = []
        pos = 8
        while pos + 8 < len(raw):
            try:
                ln = int.from_bytes(raw[pos:pos + 4], "big")
                typ = raw[pos + 4:pos + 8]
                if typ in (b"tEXt", b"zTXt") and 0 < ln < 4096:
                    chunks.append(raw[pos + 8:pos + 8 + ln][:200].decode("latin1", errors="replace"))
                pos += 12 + ln
                if typ == b"IEND":
                    break
            except Exception:
                break
        if chunks:
            out["text_chunks"] = chunks[:5]
    strings = [s.decode() for s in re.findall(rb"[\x20-\x7e]{12,}", raw[-65536:])]
    interesting = [s for s in strings if not s.startswith(("/","http","JFIF","Exif","Adobe"))
                   ][:8]
    if interesting:
        out["strings"] = interesting
    out["verdict"] = ("hidden data signatures found — inspect" if
                      out.get("appended_bytes", 0) > 64 or out.get("text_chunks") or out.get("strings")
                      else "no hidden-data signatures found")
    return out


# ---------- PRNU (camera sensor fingerprint) ----------
def _residual(path: str) -> np.ndarray:
    img = _open(path).convert("L")
    img = img.resize((min(img.size[0], 512), min(img.size[1], 512))) if False else img
    a = np.asarray(img, dtype=np.float32)
    blur = np.asarray(img.filter(ImageFilter.GaussianBlur(2)), dtype=np.float32)
    return a - blur


def register_prnu(paths: list[str]) -> dict:
    _need_lab()
    if len(paths) < 2:
        raise ValueError("need at least 2 reference images")
    res = []
    h = min(Image.open(p).size[1] for p in paths)
    w = min(Image.open(p).size[0] for p in paths)
    for p in paths:
        r = _residual(p)
        r = r[:h, :w]
        res.append(r)
    fp = np.mean(np.stack(res), axis=0)
    fp = fp - fp.mean()
    np.save(str(config_fp()), fp)
    return {"images": len(paths), "shape": list(fp.shape)}


def config_fp():
    from . import config
    return config.FP_PATH


def prnu_status() -> dict:
    from . import config
    if not LAB_OK:
        return {"registered": False, "available": False}
    p = config.FP_PATH
    if not p.is_file():
        return {"registered": False, "available": True}
    fp = np.load(str(p))
    return {"registered": True, "available": True, "shape": list(fp.shape)}


def prnu_compare(path: str) -> dict | None:
    from . import config
    if not LAB_OK:
        return None
    p = config.FP_PATH
    if not p.is_file():
        return None
    fp = np.load(str(p))
    r = _residual(path)
    h, w = fp.shape
    r = r[:h, :w]
    if r.shape != fp.shape:
        return None
    a, b = r - r.mean(), fp
    denom = float(np.linalg.norm(a) * np.linalg.norm(b)) or 1e-9
    score = float((a * b).sum() / denom)
    label = "strong" if score > 0.10 else ("weak" if score > 0.03 else "none")
    return {"score": round(score, 4), "match": label,
            "note": "normalized correlation vs registered camera fingerprint (heuristic)"}


def full_readout(path: str, ela_out: str) -> dict:
    r = exif_readout(path)
    r["ela"] = ela(path, ela_out)
    r["grid"] = grid_analysis(path)
    r["hashes"] = {"phash": phash(path), "dhash": dhash(path)}
    r["stego"] = stego_scan(path)
    r["sun"] = sun_check(r)
    r["prnu"] = prnu_compare(path)
    return r
