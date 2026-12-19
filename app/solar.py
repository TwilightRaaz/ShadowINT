"""NOAA solar position — sun azimuth/altitude for shadow sanity-checks. Pure math, no AI."""
import math
from datetime import datetime, timezone


def sun_az_alt(lat: float, lon: float, dt: datetime) -> tuple[float, float]:
    """Return (azimuth_deg_from_north, altitude_deg) for an aware UTC datetime."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    start = datetime(dt.year, 1, 1, tzinfo=timezone.utc)
    frac_day = (dt - start).total_seconds() / 86400.0 + (dt.hour - 12) / 24.0
    gamma = 2 * math.pi / 365.0 * frac_day

    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                       - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))
    decl = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
            - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
            - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma))

    tst = dt.hour * 60 + dt.minute + dt.second / 60.0 + eqtime + 4 * lon
    ha = math.radians(tst / 4.0 - 180.0)
    lat_r = math.radians(lat)

    cos_zen = math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)
    cos_zen = max(-1.0, min(1.0, cos_zen))
    zen = math.acos(cos_zen)
    alt = 90.0 - math.degrees(zen)

    denom = math.cos(lat_r) * math.sin(zen)
    if abs(denom) < 1e-7:
        az = 180.0 if lat > 0 else 0.0
    else:
        cos_az = (math.sin(decl) - math.sin(lat_r) * math.cos(zen)) / denom
        az = math.degrees(math.acos(max(-1.0, min(1.0, cos_az))))
        if ha > 0:
            az = 360.0 - az
    return round(az, 1), round(alt, 1)


def compass(deg: float) -> str:
    pts = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return pts[int((deg % 360) + 22.5) // 45 % 8]


def shadow_report(lat: float, lon: float, dt: datetime) -> dict:
    az, alt = sun_az_alt(lat, lon, dt)
    shadow_dir = (az + 180.0) % 360.0
    return {
        "sun_azimuth": az, "sun_altitude": alt, "sun_compass": compass(az),
        "shadow_toward": round(shadow_dir, 1), "shadow_compass": compass(shadow_dir),
        "note": ("sun below horizon — no shadow expected" if alt <= 0
                 else f"shadows should point {compass(shadow_dir)} (manual check against image)"),
    }
