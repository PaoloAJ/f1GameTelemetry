# Cloud Deployment & User Data — Architecture Plan

How to deploy this project to an **Oracle Cloud Ampere (ARM64)** instance with
**user authentication** and **persistent per-user data**, so users can log in
and review their progress over time.

Chosen approach (from the design discussion):

- **Data flow:** upload logged sessions after racing (no live cloud streaming).
- **Auth:** a managed auth service (recommended: Supabase Auth).
- **Everything stays local for live telemetry;** the cloud is for storage,
  auth, and progress analysis.

---

## 1. The core constraint (why the architecture looks the way it does)

F1 25 broadcasts UDP **only on your LAN**. A public cloud VM can never receive
that UDP directly. Therefore the Ampere instance is **not** a telemetry source —
it is an **auth + storage + analysis backend**. Live telemetry keeps flowing
locally (`server.py` on your PC); completed sessions are **uploaded** to the
cloud afterward.

This is why "upload after sessions" is the right call: it sidesteps the
UDP-in-the-cloud problem entirely and delivers exactly what you asked for
(accounts, saved data, progress).

---

## 2. Target architecture

```
  LOCAL (your PC)                         ORACLE AMPERE VM (Ubuntu ARM64)
 ┌──────────────────┐        HTTPS       ┌───────────────────────────────────┐
 │ F1 25 --UDP-->   │   upload session   │  Caddy/nginx  (TLS termination)   │
 │ server.py        │ ─────────────────► │        │                          │
 │  - decodes       │  (parquet + meta)  │        ▼                          │
 │  - logs locally  │                    │  FastAPI backend                  │
 │  - upload step   │                    │   - verifies auth token           │
 └──────────────────┘                    │   - parses parquet -> summaries   │
                                         │   - writes DB rows                │
                                         │   - serves progress API           │
                                         │        │              │           │
                                         │        ▼              ▼           │
                                         │   PostgreSQL      Object storage  │
                                         │  (users, laps,    (raw .parquet)  │
                                         │   sector bests)                   │
                                         └───────────────────────────────────┘
                                                     ▲            ▲
                                            HTTPS / wss│            │
                                        ┌──────────────┴┐   ┌───────┴────────┐
                                        │   web app      │   │   iOS app      │
                                        │ (progress UI)  │   │ (progress UI)  │
                                        └────────────────┘   └────────────────┘
```

Live dashboard (existing browser/iOS second-screen) stays LAN-only and
unchanged. The cloud stack is **additive**.

---

## 3. Component choices (with rationale + alternatives)

| Concern | Recommended | Why | Alternatives |
|---|---|---|---|
| Auth + DB | **Supabase** | Managed auth *and* Postgres in one; free tier; includes Sign in with Apple | Auth0/Clerk (auth only, bring your own DB); roll-your-own JWT |
| Backend API | **FastAPI** (Python) | You're already in Python; async; great for upload + parsing | Node/Express, Go |
| Web server / TLS | **Caddy** | Automatic HTTPS (Let's Encrypt), tiny config | nginx + certbot |
| Raw file storage | **Supabase Storage** or **Oracle Object Storage** | S3-compatible; keeps big parquet out of the DB | disk volume on the VM |
| Process mgmt | **systemd** + **Docker** | Standard, survives reboots | bare systemd, PM2 |

**On Supabase specifically:** it collapses three of your needs (auth, Postgres,
file storage) into one managed service with a free tier. You can self-host it on
the Ampere box later if you want everything on your own metal, but start hosted.

---

## 4. ARM64 / Ampere notes

Ampere instances are **ARM64 (aarch64)**. Almost everything here is first-class
on ARM now, but know the edges:

- ✅ Python, FastAPI, PostgreSQL, Caddy/nginx, Docker, systemd — all native ARM64.
- ✅ pandas / pyarrow / numpy — ship ARM64 wheels; fine.
- ⚠️ **ML libraries later** (XGBoost/LightGBM for the weak-point ranker): verify
  ARM64 wheels before assuming. Most exist now; scikit-learn is fine.
- ℹ️ **Oracle Always Free Ampere** gives up to 4 OCPU / 24 GB RAM — ample here.
  Idle free instances can occasionally be reclaimed; not a concern for an active
  app, but keep backups of the DB.

---

## 5. Database schema (the analytical core)

Big per-frame telemetry stays in **Parquet files** (object storage). The DB
holds **queryable summaries** that power progress views and, later, the ML
feature tables. This split keeps the DB fast and small.

```sql
-- Users come from the auth provider; we key everything to their id.
create table users (
  id            uuid primary key,            -- from Supabase auth.uid()
  display_name  text,
  created_at    timestamptz default now()
);

create table sessions (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid references users(id) not null,
  uploaded_at   timestamptz default now(),
  recorded_at   timestamptz,                 -- from the log filename/timestamp
  track_id      int,                         -- from log SESSION_COLS
  session_type  int,
  track_length  int,
  weather       int,
  air_temp      int,
  track_temp    int,
  parquet_path  text not null,               -- object-storage key for raw file
  frame_count   int,
  lap_count     int
);

create table laps (
  id            uuid primary key default gen_random_uuid(),
  session_id    uuid references sessions(id) on delete cascade not null,
  user_id       uuid references users(id) not null,   -- denormalized for fast queries
  lap_number    int,
  lap_time_ms   int,
  sector1_ms    int,
  sector2_ms    int,
  sector3_ms    int,                         -- derived (lastLap - s1 - s2)
  is_valid      boolean,
  tyre_compound int,
  lockup_count  int                          -- player only; from wheelSlip data
);

-- Per-user, per-track bests. This is what finally makes GREEN sectors real:
-- purple = beats your all-time PB (new record), green = matches PB but not beaten
-- this session, yellow = slower. (In-session logic stays in server.py; this
-- table is the cross-session reference.)
create table personal_bests (
  user_id       uuid references users(id) not null,
  track_id      int not null,
  best_lap_ms   int,
  best_s1_ms    int,
  best_s2_ms    int,
  best_s3_ms    int,
  updated_at    timestamptz default now(),
  primary key (user_id, track_id)
);
```

**Row-level security (RLS):** with Supabase, enable RLS so a user can only read
their own `sessions`/`laps`. This is a one-time policy setup and the main reason
managed auth is safer than rolling your own here.

---

## 6. Upload flow (local → cloud)

The logger already writes `logs/session_<UTC>.parquet` with these columns
(from `logger.py`): per-frame rows keyed by `(carIndex, currentLapNum,
lapDistance)`, including `lastLapTimeMS`, `sector1TimeMS`, `sector2TimeMS`,
`isPlayer`, the wheel arrays (incl. `lockup_*`), and `SESSION_COLS`
(`trackId`, `trackLength`, weather/temps, `sessionType`).

New local step (small script, e.g. `upload.py`):

1. Authenticate to the backend (store a token after login).
2. `POST /sessions` with the parquet file (multipart) + a little metadata.
3. Backend stores the raw file, then **parses it into summaries**:
   - Filter `isPlayer == true`.
   - Group by `currentLapNum`; for each completed lap capture
     `lastLapTimeMS`, and the `sector1TimeMS`/`sector2TimeMS` seen during the
     lap; derive `sector3 = lastLap - s1 - s2` (same logic as `server.py`'s
     `update_sector3`).
   - Count lockups per lap from `lockup_*` columns.
   - Insert `sessions` + `laps` rows; update `personal_bests`.

**Auto-upload option:** add a hook so `server.py` uploads on shutdown (when it
already flushes the log). Or keep it manual (`python3 upload.py`) for control.

---

## 7. Progress API + views ("look back at progress")

Endpoints the web/iOS apps call (all scoped to the logged-in user by RLS):

- `GET /sessions` — list past sessions (date, track, lap count, best lap).
- `GET /sessions/{id}/laps` — laps for one session, with colored sectors.
- `GET /progress/best-laps?track_id=` — best lap per track over time (trend line).
- `GET /progress/sector-trends?track_id=` — S1/S2/S3 trend across sessions.
- `GET /sessions/{id}/download` — signed URL to the raw parquet (for deep
  analysis / the future replay-from-cloud feature).

These queries are the same feature tables the **ML weak-point ranker** will
consume later — the cloud DB and the ML plan reinforce each other.

---

## 8. Deployment steps on the Ampere VM (high level)

1. **Provision** the Ampere instance (Ubuntu 22.04 ARM64). Open ports 80/443 in
   the OCI security list + `ufw`. **Do not** expose Postgres publicly.
2. **DNS**: point a domain/subdomain at the instance's public IP.
3. **TLS + proxy**: install Caddy; one-line reverse proxy to the FastAPI app on
   `localhost:8000`. Automatic HTTPS.
4. **Backend**: containerize FastAPI (ARM64 base image); run under systemd or
   `docker compose`. Env vars hold Supabase URL + service key.
5. **Supabase**: create the project, run the schema SQL, enable RLS policies,
   configure Sign in with Apple (needed for the iOS app).
6. **Storage**: bucket for parquet files; backend writes with signed URLs.
7. **Smoke test**: register a user → upload a real session → confirm laps parsed
   → hit `/progress/best-laps`.

---

## 9. Honest risks & sequencing

**Risks to plan for:**
- **Auth correctness** — the main reason to use managed auth. Sign in with Apple
  is effectively required if the iOS app offers any social login.
- **Parsing fidelity** — the sector-3 derivation and lockup counting must match
  `server.py` exactly, or cloud stats disagree with the live dashboard. Share the
  logic, don't reimplement from memory.
- **All of this is currently verified against synthetic packets only.** Validate
  the upload/parse pipeline on a **real** logged session before trusting stats.
- **Cost creep** — free tiers cover early use; watch storage growth (parquet is
  small but accumulates) and managed-auth MAU limits.

**Suggested order (each stage independently useful):**
1. Backend skeleton + managed auth (register/login working).
2. Upload endpoint + raw-file storage.
3. Parquet → `laps`/`sessions`/`personal_bests` parsing.
4. Progress API + a simple web view.
5. iOS progress screens (native, per the SwiftUI plan).
6. *(Optional, much later)* live cloud relay for remote real-time viewing.

Stages 1–4 fully deliver "auth + saved data + progress." Live streaming (6) is
the hard, optional 20% you did not ask for.

---

## 10. What does NOT change

`server.py`, `logger.py`, `replay.py`, and the local dashboard keep working
exactly as they do now. The cloud is a new, separate backend that consumes the
logs you already produce. You can build it incrementally without touching the
local pipeline.
```
