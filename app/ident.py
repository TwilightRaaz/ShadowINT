"""Identity transforms: 6-platform handle sweep + email MX + optional maigret/holehe."""
import asyncio
import importlib.util
import re
import shutil
import subprocess
from typing import Optional

from .httpcl import HTTP, rate_wait

SEMI = asyncio.Semaphore(4)

# ---------- availability probes (cached by caller) ----------
def probe(name: str) -> bool:
    if name == "subfinder":
        return shutil.which("subfinder") is not None
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


async def _gh(u: str) -> Optional[dict]:
    r = await HTTP.get(f"https://api.github.com/users/{u}", timeout=8.0)
    if r.status_code != 200:
        return None
    j = r.json()
    return {"url": j.get("html_url"), "bio": (j.get("bio") or "")[:160],
            "created": j.get("created_at"), "followers": j.get("followers")}


async def _reddit(u: str) -> Optional[dict]:
    r = await HTTP.get(f"https://www.reddit.com/user/{u}/about.json", timeout=8.0)
    if r.status_code != 200:
        return None
    d = r.json().get("data", {})
    if not d.get("id"):
        return None
    return {"url": f"https://www.reddit.com/user/{u}",
            "bio": (d.get("subreddit", {}).get("public_description") or "")[:160],
            "karma": d.get("total_karma")}


async def _gitlab(u: str) -> Optional[dict]:
    r = await HTTP.get("https://gitlab.com/api/v4/users", params={"username": u}, timeout=8.0)
    if r.status_code != 200 or not r.json():
        return None
    j = r.json()[0]
    return {"url": f"https://gitlab.com/{u}", "name": j.get("name"),
            "bio": (j.get("bio") or "")[:160]}


async def _hn(u: str) -> Optional[dict]:
    r = await HTTP.get(f"https://hn.algolia.com/api/v1/users/{u}", timeout=8.0)
    if r.status_code != 200 or not r.json().get("username"):
        return None
    return {"url": f"https://news.ycombinator.com/user?id={u}",
            "karma": r.json().get("karma")}


async def _devto(u: str) -> Optional[dict]:
    r = await HTTP.get(f"https://dev.to/api/users/by_username?url={u}", timeout=8.0)
    if r.status_code == 200:
        j = r.json()
        return {"url": f"https://dev.to/{u}", "name": j.get("name")}
    r2 = await HTTP.head(f"https://dev.to/{u}", timeout=6.0)
    return {"url": f"https://dev.to/{u}"} if r2.status_code == 200 else None


async def _keybase(u: str) -> Optional[dict]:
    r = await HTTP.get("https://keybase.io/_/api/1.0/user/lookup.json",
                       params={"username": u}, timeout=8.0)
    if r.status_code != 200 or not r.json().get("them"):
        return None
    return {"url": f"https://keybase.io/{u}"}


_CHECKS = {"github": _gh, "reddit": _reddit, "gitlab": _gitlab,
           "hackernews": _hn, "devto": _devto, "keybase": _keybase}


async def _one(platform: str, u: str):
    async with SEMI:
        await rate_wait(f"pl_{platform}", 0.4)
        try:
            return platform, await _CHECKS[platform](u)
        except Exception:
            return platform, None


async def sweep_handle(ctx, username: str) -> None:
    username = username.lstrip("@")[:40]
    h = await ctx.entity("Handle", username, f"@{username}", {})
    await ctx.finding("IDENTITIES", "Handle", f"@{username}", {"seed": True}, h)
    results = await asyncio.gather(*[_one(p, username) for p in _CHECKS])
    found = 0
    for platform, info in results:
        if not info:
            continue
        found += 1
        org = await ctx.entity("Org", platform.capitalize() if platform != "hackernews" else "HackerNews",
                               None, {"platform": platform})
        await ctx.finding("IDENTITIES", "Profile", f"@{username} → {platform}",
                          {"profile": info.get("url"), **{k: v for k, v in info.items() if k != "url"}}, h)
        await ctx.edge(h["id"], org["id"], "active_on", 0.85, None)
    if found == 0:
        await ctx.finding("IDENTITIES", "Note", f"@{username}: no profiles on 6 platforms", {}, h)
    else:
        await ctx.finding("IDENTITIES", "Note", f"@{username}: found on {found}/6 platforms", {}, h)


async def email_mx(ctx, email: str) -> Optional[str]:
    """Check MX for the email's domain; returns domain if it accepts mail."""
    domain = email.split("@", 1)[1].lower()
    mx = []

    def _q():
        try:
            r = dns_resolver()
            ans = r.resolve(domain, "MX", raise_on_no_answer=False)
            return [x.to_text() for x in ans.rrset] if ans.rrset is not None else []
        except Exception:
            return []

    mx = await asyncio.to_thread(_q)
    d = await ctx.entity("Domain", domain, domain, {})
    e = await ctx.entity("Email", email.lower(), email.lower(), {})
    await ctx.edge(e["id"], d["id"], "belongs_to", 0.85, None)
    if not mx:
        await ctx.finding("IDENTITIES", "Note", f"{domain}: no MX — mail likely not accepted", {}, e)
        return None
    await ctx.finding("IDENTITIES", "MX", domain, {"records": [m.split()[-1] for m in mx][:5]}, e)
    return domain


def dns_resolver():
    import dns.resolver
    r = dns.resolver.Resolver()
    r.lifetime = 6.0
    return r


# ---------- optional heavyweight tools (best-effort, never blocking) ----------
async def try_maigret(ctx, username: str) -> bool:
    if not probe("maigret"):
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            "python3", "-m", "maigret", username, "--timeout", "8", "--disable-images",
            "--no-progressbar",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=75)
        text = out.decode(errors="replace")
        urls = re.findall(r"https?://\S+", text)[:40]
        h = await ctx.entity("Handle", username.lstrip("@"), None, {})
        if urls:
            await ctx.finding("IDENTITIES", "Maigret", f"{len(urls)} extra hits for @{username}",
                              {"sample": urls[:10]}, h)
        else:
            await ctx.finding("IDENTITIES", "Maigret", f"no extra hits for @{username}", {}, h)
        return True
    except Exception:
        await ctx.finding("IDENTITIES", "Maigret", "runtime failed — skipped", {}, None)
        return False


async def try_holehe(ctx, email: str) -> bool:
    if not probe("holehe"):
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            "python3", "-m", "holehe", email, "--no-progressbar",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=75)
        text = out.decode(errors="replace")
        hits = re.findall(r"([A-Za-z0-9_.-]+):\s*(True|False)", text)
        sites = [s for s, v in hits if v == "True"]
        e = await ctx.entity("Email", email.lower(), email.lower(), {})
        if sites:
            await ctx.finding("IDENTITIES", "Holehe", f"registered on {len(sites)} sites",
                              {"sites": sites[:20]}, e)
        else:
            await ctx.finding("IDENTITIES", "Holehe", "no registered sites found", {}, e)
        return True
    except Exception:
        await ctx.finding("IDENTITIES", "Holehe", "runtime failed — skipped", {}, None)
        return False
