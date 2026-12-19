# ShadowINT

Free, phone-only OSINT workstation for Termux. One command, one session, no tmux, no Docker, no AI, no paid APIs.

## Install (once)

```bash
cd <wherever you cloned this>
bash setup/install.sh      # copies to ~/shadowint + registers the command
```

Open a **new** Termux session, then:

```
shadowstart:8000
```

- port is yours: `shadowstart:9000`, `shadowstart:5555` — any port, any folder, any session
- plain `shadowstart` → port 8000
- **first run installs every tool** (verifies each one, logs to `data/install.log`)
- later runs: quick check → start (seconds)
- **foreground** — logs stream in the terminal, `Ctrl+C` stops it
- every start clears the screen and boots with the steel-blue **ShadowINT** ASCII banner (width-aware, fits phone terminals) → `made by TwilightRaaz` → staged progress: *Initialising Shadow. → Jumpstarting Server. → Creating Environment. → Ready.*
- session dies / Android kills Termux → open a new session, type the command again. Nothing is lost (SQLite saves everything live).

## When a tool fails to install (it happens — you don't need me)

Every start runs a **dependency doctor** with three tiers:

| Tier | Tools | If install fails |
|---|---|---|
| core | starlette, uvicorn, websockets, httpx, dnspython, aiosqlite | auto-repair retried every start; app refuses to start only if these are truly gone (details in `data/install.log`) |
| lab | numpy, pillow | image LAB turns off, everything else works |
| extras | maigret, holehe | built-in native sweep keeps working (that's the backup) |

So: a failed tool = a reported line + a working backup, never a broken product. Later starts keep retrying just the missing piece until it succeeds.

## Use it

1. Type targets, one per line: `target.com` · `@handle` · `name@mail.com` · `1.2.3.4`
2. **RUN** — up to 4 jobs in parallel, rest queue
3. Tap a job → findings grouped `IDENTITIES / INFRA / HISTORY / FILES / CLUES`
4. **GRAPH** → merged link graph → **EXPORT** → Gephi JSON / CSV
5. **LAB** → image forensics: EXIF/GPS, ELA, grid-splice check, hashes + auto near-dup links, stego scan, sun/shadow check, PRNU camera fingerprint — all pure math, offline

## What runs

- **domain** → DNS (A/AAAA/MX/TXT/NS) → crt.sh → Wayback → IP geo/ASN/rDNS
- **user** → 6-platform sweep (GitHub/Reddit/GitLab/HN/Dev.to/Keybase) + maigret if present
- **email** → MX check → local-part sweep + holehe if present
- **image** → metadata+sun → ELA → grid → hashes → stego → PRNU if registered
- **ip** → geo/ASN/rDNS

## Files

- code: `~/shadowint/` (moved here by `install.sh`, works from any directory)
- data: `~/shadowint/data/shadowint.db` (WAL, survives kills; `data/images/` artifacts)
- install log: `~/shadowint/data/install.log`

## Config (env)

`SHADOWINT_HOME` `SHADOWINT_PORT` `SHADOWINT_CONCURRENCY` (default 4) `SHADOWINT_NODE_CAP` (1500) `SHADOWINT_SPIDERFOOT`

## Design decisions

- **Starlette, not FastAPI** — no pydantic/Rust builds on your phone; the entire web stack is pure Python
- **numpy/pillow from Termux `pkg` first** (prebuilt, seconds), pip only as fallback
- **Foreground by design** — you see every error live; zero daemon/PID machinery to break
- ELA / grid / PRNU are labeled heuristics — indicators, not proof
- Sun check: EXIF time has no timezone → assumed UTC, stated in the readout
- Binds `0.0.0.0:<port>`, no auth — local single-user tool, don't expose the port off-device
