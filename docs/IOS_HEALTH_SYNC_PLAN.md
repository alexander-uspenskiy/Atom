# Atom Health ⇄ Apple Health — iOS companion app plan

Status: proposal (nothing built). Date: 2026-11-14.

## 0. Key finding from the codebase

Atom has **no health data model today** (no tables, routes or tools for weight, nutrition or activity). The server is
FastAPI on `127.0.0.1:8787` with SQLite (`data/atom.db`), and a Host/Origin guard (`atom/server/app.py`, v0.9.1) that
rejects anything not loopback unless allow-listed (`ATOM_ALLOWED_HOSTS`, `--host`). So the work is three parts:

1. **Atom Health backend** (new): store, query and expose health measurements, with a sync API.
2. **iOS companion app** (new): HealthKit read/write + sync engine + minimal UI.
3. **Connectivity + auth** (new): a safe path from the phone to a Mac-hosted server.

Apple Health can only be accessed through HealthKit **on the device**; there is no cloud API. A native iOS app is the
only way to do two-way sync.

## 1. Goals / non-goals

**Goals**
- Two-way sync of core measurements between Atom and Apple Health, incremental, idempotent, loop-free.
- Works in the background (phone in pocket), with a manual "Sync now".
- Atom (agent, Telegram bot, dashboard) can log nutrition/weight and see activity; those entries appear in Apple Health.
- Private by default: data stays on the user's devices and Mac. No third-party cloud.

**Non-goals (v1)**: multi-user, App Store release, Apple Watch app, ECG/clinical records, sleep stages, GPS routes,
Android/Health Connect, cloud hosting.

## 2. Data scope and direction policy

Each type has one **source of truth** to prevent conflicts. Everything is also readable on both sides.

| Category | HealthKit type | Direction | Notes |
|---|---|---|---|
| Weight | `bodyMass` | Health → Atom (default); Atom → Health for manual entries | Smart scales write to Health |
| Body fat / BMI | `bodyFatPercentage`, `bodyMassIndex` | Health → Atom | |
| Height | `height` | Health → Atom | Rare change |
| Nutrition: energy | `dietaryEnergyConsumed` | **Atom → Health** (Atom logs meals, e.g. Telegram photo) | Also import other apps' entries (read) |
| Nutrition: macros | `dietaryProtein`, `dietaryCarbohydrates`, `dietaryFatTotal`, `dietaryFiber`, `dietarySugar` | Atom → Health | v1.1: sodium, caffeine |
| Water | `dietaryWater` | Both | |
| Active energy (kcal spent) | `activeEnergyBurned` | Health → Atom | Daily + hourly buckets |
| Resting energy | `basalEnergyBurned` | Health → Atom | Needed for TDEE/deficit math |
| Steps, distance, exercise min | `stepCount`, `distanceWalkingRunning`, `appleExerciseTime` | Health → Atom | |
| Workouts | `HKWorkout` | Health → Atom | Type, duration, kcal, avg HR |
| Heart | `restingHeartRate`, `heartRateVariabilitySDNN`, `heartRate` (daily min/avg/max only) | Health → Atom | Raw HR stream is **not** synced |
| Sleep | `sleepAnalysis` (asleep/in-bed totals) | Health → Atom | v1.1 |

Rules: write-back to Health only for samples Atom created (HealthKit only lets an app edit/delete its own samples).
Never write what originated in Health back into Health.

## 3. Functional requirements

**FR-1 Permissions.** Onboarding screen explains each type; requests read for the Health → Atom set and write for the
Atom → Health set. Note: iOS never tells an app whether *read* access was denied (privacy design) — UI must show
"no data yet" rather than "denied".

**FR-2 Health → Atom (pull from device).** Per type, `HKAnchoredObjectQuery` with a persisted anchor; send added samples
and deletions. High-volume types (steps, active energy) are aggregated with `HKStatisticsCollectionQuery` into hourly
buckets before upload. Backfill window on first run: 90 days (configurable), newest first.

**FR-3 Atom → Health (push to device).** App polls `GET /api/health/changes?since=<cursor>` and writes new/updated/deleted
Atom-origin records to HealthKit with `HKMetadataKeySyncIdentifier` = Atom record id and `HKMetadataKeySyncVersion` =
record version, so an edit in Atom replaces the earlier sample instead of duplicating it. Deletions in Atom delete the
sample (own samples only).

**FR-4 Idempotency & loop prevention.** Server dedups on `(source, external_id)`; client ignores samples whose
`sourceRevision.source.bundleIdentifier` is this app. Retrying any request is safe.

**FR-5 Triggers.** (a) `enableBackgroundDelivery` + `HKObserverQuery` for new Health data, (b) `BGAppRefreshTask` every
~hour for Atom → Health pulls, (c) foreground sync on launch, (d) manual button, (e) silent push is **out** of v1
(needs APNs infrastructure); the hourly refresh covers it.

**FR-6 Status UI.** Last sync time per type, counts in/out, error list, "Sync now", "Resync from scratch" (resets anchors),
per-type toggles and direction override, pause switch.

**FR-7 Atom dashboard + agent.** New Health page (trends: weight, kcal in vs. out, steps), agent tools `log_meal`,
`log_weight`, `get_health_summary`, and Telegram commands (`/weight 81.2`, photo → estimated nutrition → pending
approval → logged → synced to Health).

**FR-8 Server pairing.** QR code on the dashboard Settings page encodes `{url, device_token}`; app scans it. Tokens are
revocable per device.

## 4. Non-functional requirements

- **Privacy/security:** health data is special-category data; HTTPS only (Tailscale cert or local CA), bearer device
  token (hashed at rest), token in Keychain, no analytics SDKs, HealthKit data never logged, iOS Data Protection on local
  cache (`.completeUntilFirstUserAuthentication`). No health data in the LLM prompt unless the user asks the agent.
- **Reliability:** at-least-once delivery with idempotent upserts; resumable after kill; anchors only advance after the
  server acks. Handle locked device (HealthKit returns protected-data errors; retry on `protectedDataDidBecomeAvailable`).
- **Efficiency:** batches ≤ 500 samples, gzip, no wake-ups on unchanged data; budget < 2% daily battery.
- **Compatibility:** iOS 17+, iPhone only, Swift 6 / SwiftUI.
- **Testability:** HealthKit abstracted behind a protocol so the sync engine is unit-tested with fakes; server has pytest
  coverage per `tests/`.

## 5. Architecture

```
 ┌───────────── iPhone ──────────────┐            ┌──────────── Mac (Atom) ─────────────┐
 │ Apple Health (HealthKit store)    │            │ FastAPI  /api/health/*              │
 │      ▲ write      │ read          │   HTTPS    │   auth: device token middleware     │
 │ ┌────┴────────────▼───────────┐   │  (Tailscale│   ┌─────────────────────────────┐   │
 │ │ HealthStore (protocol)      │   │   or LAN)  │   │ health_samples / health_sync│   │
 │ │ SyncEngine (actor)          │◄──┼───────────►│   │ SQLite (data/atom.db)       │   │
 │ │  - PullPlanner (HK→Atom)    │   │            │   └─────────────────────────────┘   │
 │ │  - PushPlanner (Atom→HK)    │   │            │   dashboard Health page · agent tools│
 │ │ LocalStore (SQLite/SwiftData│   │            │   Telegram bot → log_meal/weight    │
 │ │  anchors, outbox, cursor)   │   │            └─────────────────────────────────────┘
 │ │ BackgroundCoordinator       │   │
 │ │ SwiftUI (Onboarding/Status) │   │
 │ └─────────────────────────────┘   │
 └───────────────────────────────────┘
```

### 5.1 Server (Python, in this repo)

New module `atom/health.py` + routes in `atom/server/app.py`; new tables via `atom/db.py` migrations.

```sql
health_samples(
  id TEXT PRIMARY KEY,            -- uuid
  type TEXT NOT NULL,             -- 'weight','dietary_energy','active_energy','steps',...
  start_ts REAL NOT NULL, end_ts REAL NOT NULL,
  value REAL NOT NULL, unit TEXT NOT NULL,        -- canonical: kg, kcal, count, g, ml, min, bpm
  source TEXT NOT NULL,           -- 'apple_health' | 'atom' | 'telegram' | 'manual'
  external_id TEXT,               -- HKSample UUID (apple_health) ; NULL for atom-origin
  meta JSON, version INTEGER DEFAULT 1,
  deleted INTEGER DEFAULT 0, updated_seq INTEGER NOT NULL   -- monotonically increasing change cursor
);
CREATE UNIQUE INDEX ON health_samples(source, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX ON health_samples(type, start_ts);
health_devices(id, name, token_hash, created_at, last_seen, revoked);
health_sync_state(device_id, type, last_pull_cursor, last_push_ts);
```

API (all under `/api/health`, device-token or dashboard session):

| Route | Purpose |
|---|---|
| `POST /devices/pair` / `DELETE /devices/{id}` | pairing, revoke |
| `POST /samples/batch` | upsert/delete Health-origin samples `{items:[{external_id,type,start,end,value,unit,meta,deleted}]}` → per-item ack |
| `GET /changes?since=<seq>&limit=` | Atom-origin changes (+ tombstones) for write-back, returns `next_cursor` |
| `GET /samples`, `/summary?range=` | dashboard + agent reads (daily rollups, TDEE, deficit) |
| `POST /samples` | log a meal/weight from dashboard/agent/Telegram |
| `GET /sync/status` | last sync times, counts |

Changes needed to existing code: allow the phone's host in the Host/Origin guard (`ATOM_ALLOWED_HOSTS`), exempt
`/api/health/*` native-client requests (no Origin header) via token auth only, add `health` agent tools to
`atom/tools.py` with approval for writes (reuse `atom/actions.py` pending-action flow), bump version + `docs/VERSIONS.md`
per project rules.

### 5.2 iOS app (SwiftUI, Swift 6, iOS 17+)

Modules: `HealthKitClient` (protocol + live impl), `SyncEngine` (actor; single-flight, per-type pipelines),
`AtomAPI` (URLSession, async/await, gzip, retry with jittered backoff), `LocalStore` (SwiftData/SQLite: anchors
as `Data`, outbox, push cursor, error log), `BackgroundCoordinator` (observer queries, `BGAppRefreshTask`), `UI`
(Onboarding, Status, Per-type settings, Pairing QR scanner via `AVCaptureSession`).

Sync algorithm per run:
1. **Pull**: for each enabled read type → anchored query → map to canonical units → outbox → `POST /samples/batch` →
   on ack, persist new anchor (transactionally with outbox clear).
2. **Push**: `GET /changes?since=cursor` → `HKHealthStore.save` with sync identifier/version (upsert) or
   `deleteObjects` for tombstones → advance cursor.
3. Report status, schedule next refresh.

Capabilities/entitlements: HealthKit (+ `background-delivery`), Background Modes (fetch, processing), Keychain.
`NSHealthShareUsageDescription` / `NSHealthUpdateUsageDescription`, local-network usage string if using LAN/Bonjour.

### 5.3 Connectivity

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **Tailscale** (`tailscale serve` HTTPS on Mac) | Works anywhere, real TLS cert, no router changes, free tier | Needs Tailscale on phone + Mac, Mac must be awake | **Recommended** |
| LAN only (Bonjour + self-signed/ATS exception) | No extra software | Only at home, cert pinning work | Fallback |
| Public tunnel / cloud relay | Always reachable | Exposes health data path; against privacy goal | Rejected |
| iCloud/CloudKit relay | No Mac exposure | Atom would need CloudKit web access; large scope | Future |

Mac must stay awake or server unavailable → app queues in outbox and retries; surfaced in UI. (Mac already runs
`ops` servers; `caffeinate`/launchd keep-alive is a one-liner.)

### 5.4 Conflict and edge cases
- Weight edited in Health: HealthKit emits deletion + new sample → server tombstones old, inserts new.
- Same meal logged in both: nutrition from other apps imported with `source=apple_health`; dashboard totals show
  per-source breakdown and a toggle to exclude duplicates.
- Time zones: store UTC timestamps + original offset in `meta`; daily rollups use Atom's `timezone` setting.
- Unit changes (lb/kg): canonical SI/kcal storage; display conversion only.
- Clock skew and backfill duplicates: external UUID uniqueness.
- Device locked: reads fail → retry on unlock.
- Large first sync: chunked, newest first, progress UI.

## 6. Delivery plan

| Phase | Scope | Est. effort (solo dev + Claude Code) |
|---|---|---|
| P0 Spike | HealthKit read weight/steps on device, `/api/health/samples/batch` stub, Tailscale TLS path proven | 1–2 days |
| P1 Server | schema, routes, token auth, rollups, tests, pairing QR, Health dashboard page | 4–5 days |
| P2 App core | permissions, pull sync (weight, energy, steps, workouts), outbox/anchors, status UI | 6–8 days |
| P3 Write-back | push nutrition/weight/water with sync identifiers, edit/delete semantics | 3–4 days |
| P4 Background | observer queries, BGTask, locked-device handling, battery tuning | 3–4 days |
| P5 Agent/Telegram | tools, `/weight`, meal photo → nutrition estimate → approval → log | 3–4 days |
| P6 Hardening | idempotency/fault tests, privacy review, 2-week dogfood, TestFlight | 4–5 days + 2 wks soak |
| **Total** | | **~25–32 working days (~5–6 weeks) + soak** |

Testing: unit tests with a fake `HealthKitClient`; server pytest for upsert/tombstone/cursor; device-only manual
matrix (HealthKit cannot run fully in the Simulator for background delivery; Simulator supports sample data for basic
reads/writes). Needs a **physical iPhone**.

## 7. Budget

Assumes a single user, personal use, TestFlight distribution. Estimates; verify current pricing.

**Cash (DIY with Claude Code)**

| Item | Cost |
|---|---|
| Apple Developer Program (required for TestFlight, stable signing, background-delivery entitlement) | $99 / year |
| Tailscale personal | $0 |
| Physical iPhone (assumed owned) | $0 |
| Mac / Xcode (owned) | $0 |
| Claude Code usage for ~6 weeks of part-time dev | ~$150–400 (varies with plan) |
| Domain / hosting | $0 |
| **Year-1 total** | **~$250–500** |
| Ongoing | ~$99/yr |

**Time cost** (if valuing own time): ~200–250 hours.

**Alternative: contractor** — 1 iOS dev, ~160–200 h at $60–120/h ≈ **$10k–24k**, plus ~25 h backend ≈ $1.5–3k.
Not recommended while the backend is changing fast and the user already works with Claude Code.

**Contingency:** +20% time for HealthKit background-delivery quirks and Apple review of TestFlight external builds
(not needed for internal testers).

## 8. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| iOS throttles background delivery; syncs are not instant | Staleness | Hourly BGTask + sync on open; show "last synced" |
| Mac asleep/offline | Missed pushes | Outbox + retry; keep-awake setup; surface in UI |
| Duplicate/looping samples | Corrupt totals | Sync identifiers, source filter, unique index, tests |
| Read permission invisible to app | Confusing empty states | Copy that explains, link to Health settings |
| Health data in LLM context | Privacy | Opt-in tools only; summaries not raw samples |
| Free provisioning expires every 7 days | Annoyance | Paid account (budgeted) |
| Scope creep (sleep, ECG, Watch) | Delay | Fixed v1 scope in §2 |

## 9. Open decisions (need the user)

1. Is Atom the source of truth for nutrition (meal logging via Telegram/dashboard), or will another app (e.g. MyFitnessPal)
   keep logging and Atom only read it?
2. Remote access: Tailscale acceptable, or home-LAN only?
3. Backfill depth (default 90 days) and whether raw heart-rate should ever sync.
4. App name/bundle ID and whether a Watch complication is wanted later.
5. Repo layout: monorepo `ios/` folder in this repo (recommended) vs. separate repo.

## 10. Definition of done (v1)

- A weight recorded by a smart scale appears in Atom within ~1 h without opening the app.
- A meal logged via Telegram appears in Apple Health (kcal + macros) after the next sync; editing it in Atom updates,
  not duplicates, the Health entry; deleting removes it.
- Active/resting kcal and steps show on the Atom Health page with daily totals matching Health within 1%.
- Killing the app or losing network mid-sync loses no data and creates no duplicates.
- `docs/VERSIONS.md` lists the version that introduced Health sync; tests pass.
