"""Network recon transforms: DNS, crt.sh, Wayback, IP intel. Server-side, no CORS."""
import asyncio
import socket

import dns.resolver

from .httpcl import HTTP, rate_wait

QTYPES = ("A", "AAAA", "MX", "TXT", "NS")


async def dns_records(ctx, domain: str) -> list[str]:
    """Resolve A/AAAA/MX/TXT/NS. Returns discovered IPv4/IPv6 addresses."""
    domain = domain.strip().lower().rstrip(".")
    found_ips: list[str] = []
    counts: dict[str, int] = {}

    def _q(qt: str):
        try:
            r = dns.resolver.Resolver()
            r.lifetime = 6.0
            ans = r.resolve(domain, qt, raise_on_no_answer=False)
            return [x.to_text() for x in ans.rrset] if ans.rrset is not None else []
        except Exception:
            return []

    for qt in QTYPES:
        recs = await asyncio.to_thread(_q, qt)
        counts[qt] = len(recs)
        for rec in recs[:30]:
            if qt in ("A", "AAAA"):
                et = "IPv4" if qt == "A" else "IPv6"
                e = await ctx.entity(et, rec, rec, {"rr": qt})
                await ctx.finding("INFRA", et, rec, {"rr": qt}, e)
                d = await ctx.entity("Domain", domain, domain, {})
                await ctx.edge(d["id"], e["id"], "resolves_to", 0.95, None)
                if rec not in found_ips:
                    found_ips.append(rec)
            elif qt == "MX":
                host = rec.split()[-1].rstrip(".").lower()
                if not host:
                    await ctx.finding("INFRA", "Note",
                                      f"{domain}: null MX — explicitly rejects mail", {}, None)
                    continue
                e = await ctx.entity("Domain", host, host, {"rr": "MX"})
                await ctx.finding("INFRA", "Domain", host, {"rr": "MX", "priority": rec.split()[0]}, e)
                d = await ctx.entity("Domain", domain, domain, {})
                await ctx.edge(d["id"], e["id"], "mail_exchanges", 0.85, None)
            elif qt == "NS":
                host = rec.rstrip(".").lower()
                e = await ctx.entity("Domain", host, host, {"rr": "NS"})
                await ctx.finding("INFRA", "Domain", host, {"rr": "NS"}, e)
                d = await ctx.entity("Domain", domain, domain, {})
                await ctx.edge(d["id"], e["id"], "nameserver_for", 0.85, None)
            elif qt == "TXT":
                txt = rec.strip('"')[:250]
                await ctx.finding("INFRA", "Text", txt, {"rr": "TXT"}, None)
    d = await ctx.entity("Domain", domain, domain, {"dns": counts})
    await ctx.finding("INFRA", "Domain", domain,
                      {"records": {k: v for k, v in counts.items() if v}}, d)
    return found_ips


async def subdomains(ctx, domain: str) -> None:
    domain = domain.strip().lower().rstrip(".")
    try:
        resp = await HTTP.get("https://crt.sh/", params={"q": f"%.{domain}", "output": "json"},
                              timeout=28.0)
        if resp.status_code != 200:
            await ctx.finding("INFRA", "Note", f"crt.sh {resp.status_code} — retry later", {}, None)
            return
        rows = resp.json()
    except Exception as e:
        await ctx.finding("INFRA", "Note", f"crt.sh unavailable ({type(e).__name__})", {}, None)
        return
    if not isinstance(rows, list):
        await ctx.finding("INFRA", "Note", "crt.sh non-JSON — rate-limited", {}, None)
        return
    names: set[str] = set()
    for r in rows:
        for part in str(r.get("name_value", "")).splitlines():
            n = part.strip().lower().lstrip("*.").rstrip(".")
            if n and n != domain and n.endswith("." + domain):
                names.add(n)
    parent = await ctx.entity("Domain", domain, domain, {})
    for n in sorted(names)[:200]:
        s = await ctx.entity("Subdomain", n, n, {"via": "crt.sh"})
        await ctx.finding("INFRA", "Subdomain", n, {"via": "crt.sh"}, s)
        await ctx.edge(s["id"], parent["id"], "subdomain_of", 0.9, None)
    await ctx.finding("HISTORY", "Note", f"{len(names)} unique subdomains from {len(rows)} CT rows",
                      {"unique": len(names), "ct_rows": len(rows)}, None)


async def wayback(ctx, domain: str) -> None:
    domain = domain.strip().lower().rstrip(".")
    snaps = []
    try:
        r = await HTTP.get("https://web.archive.org/cdx/search/cdx",
                           params={"url": f"*.{domain}", "output": "json",
                                   "fl": "timestamp,original,statuscode",
                                   "filter": "statuscode:200", "collapse": "urlkey", "limit": "8"},
                           timeout=28.0)
        if r.status_code == 200 and r.text.strip():
            import json as _j
            rows = _j.loads(r.text)
            snaps = [{"ts": row[0], "url": str(row[1])[:150]} for row in rows[1:]]
    except Exception:
        snaps = []
    latest = None
    try:
        r2 = await HTTP.get("https://archive.org/wayback/available",
                            params={"url": domain}, timeout=12.0)
        if r2.status_code == 200:
            latest = r2.json().get("archived_snapshots", {}).get("closest", {})
    except Exception:
        pass
    if not snaps and not latest:
        await ctx.finding("HISTORY", "Note", "no wayback snapshots found", {}, None)
        return
    d = await ctx.entity("Domain", domain, domain,
                         {"wayback": {"latest": (latest or {}).get("timestamp"),
                                      "sample": snaps[:5]}})
    await ctx.finding("HISTORY", "Wayback", domain,
                      {"latest": (latest or {}).get("timestamp"), "samples": snaps[:5]}, d)


def _rdns(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0]
    except Exception:
        return ""


async def ip_intel(ctx, ip: str) -> None:
    data, via = {}, None
    await rate_wait("ipapi_com", 1.5)
    try:
        r = await HTTP.get(f"http://ip-api.com/json/{ip}",
                           params={"fields": "status,country,regionName,city,lat,lon,isp,org,as,reverse"},
                           timeout=10.0)
        if r.status_code == 200 and r.json().get("status") == "success":
            data, via = r.json(), "ip-api.com"
    except Exception:
        pass
    if not data:
        try:
            r = await HTTP.get(f"https://ipapi.co/{ip}/json/", timeout=10.0)
            if r.status_code == 200 and not r.json().get("error"):
                j = r.json()
                data = {"country": j.get("country_name"), "regionName": j.get("region"),
                        "city": j.get("city"), "lat": j.get("latitude"), "lon": j.get("longitude"),
                        "isp": j.get("isp"), "org": j.get("org"), "as": j.get("asn"),
                        "reverse": j.get("hostname")}
                via = "ipapi.co"
        except Exception:
            pass
    reverse = data.get("reverse") or await asyncio.to_thread(_rdns, ip)
    attrs = {"via": via or "unavailable"}
    e = await ctx.entity("IPv4" if ":" not in ip else "IPv6", ip, ip, attrs)
    if data:
        loc_bits = [str(data[k]) for k in ("city", "regionName", "country") if data.get(k)]
        attrs.update({k: data.get(k) for k in
                      ("city", "regionName", "country", "lat", "lon", "isp", "org", "as")})
        await ctx.entity("IPv4" if ":" not in ip else "IPv6", ip, ip, attrs)
        if loc_bits:
            loc = await ctx.entity("Location", ", ".join(loc_bits), ", ".join(loc_bits),
                                   {"lat": data.get("lat"), "lon": data.get("lon")})
            await ctx.edge(e["id"], loc["id"], "located_in", 0.8, None)
        host_org = data.get("isp") or data.get("org")
        if host_org:
            org = await ctx.entity("Org", host_org, host_org, {"asn": data.get("as")})
            await ctx.edge(e["id"], org["id"], "hosted_by", 0.75, None)
        await ctx.finding("INFRA", "IP Intel", ip,
                          {"location": ", ".join(loc_bits) or "unknown",
                           "isp": host_org, "asn": data.get("as"), "via": via}, e)
    else:
        await ctx.finding("INFRA", "IP Intel", ip, {"status": "geo lookup unavailable"}, e)
    if reverse:
        host = reverse.rstrip(".").lower()
        d = await ctx.entity("Domain", host, host, {"via": "rDNS"})
        await ctx.edge(e["id"], d["id"], "reverse_dns", 0.75, None)
        await ctx.finding("INFRA", "rDNS", host, {"ip": ip}, d)
