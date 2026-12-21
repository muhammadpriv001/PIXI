# PIXI

A local AI companion that lives inside your Windows PC. It hears only its owner,
remembers what matters, takes on a real personality, and can actually control the
machine — open apps, run PowerShell, read and write files, take screenshots,
send keys, and delegate bigger jobs to your local `opencode` agent.

Everything private stays local: the SQLite database, voiceprints, face templates
and screenshots live in `pixi/data` and `pixi/Voice profile`, all git-ignored.

```
pixi/
  app/            FastAPI backend
  static/         single-page UI (no build step)
  Voice profile/  your speaker package (git-ignored contents)
  data/           pixi.db + screenshots (git-ignored)
  models/         downloaded face ONNX models (git-ignored)
  skillset.md     what PIXI can do, injected into the persona prompt
  run.cmd         double-click launcher
  run.shell       the launcher itself (PowerShell)
  chunk_memory.shell
```

## Start it

Double-click **`run.cmd`**.

First run creates `.venv`, installs dependencies, starts the server on
`http://127.0.0.1:8765` and opens the browser. Later runs start in seconds.
Close the console window to stop PIXI.

Requirements: Windows 10/11, Python 3.11 or 3.12 (3.14 will not build NumPy from
source; if `run.cmd` can't find Python it tells you what to install).

## First-run flow

PIXI is **unlocked by default**. Speaker identification is a filter for spoken
commands, not an app lock: it keeps background voices out, while anything you
type always works.

1. The first launch opens a **setup wizard** (no data yet):
   - **You** — preferred name and language.
   - **Character** — pick Pixi / Atlas / Nova or write your own name, role,
     tagline, personality prompt and accent colour.
   - **Face** — optional: capture up to three angles with the webcam. Photos are
     saved to `pixi/data/uploads/face/` and enrolled immediately when the ONNX
     models are present, otherwise they wait for a later enrollment.
   - **Voice** — optional: record 3 samples, or build a package on
     <https://ai-speaker-identification.vercel.app/>, extract it, and paste the
     `models` folder into `pixi/Voice profile/` (it must contain
     `<name>.gmm`, `ubm.gmm`, `model_meta.json`). The wizard shows the exact
     path and can open the folder or copy the path for you.
   - **Ready** — summary plus an optional **privacy lock** and fallback PIN.
2. After that, launch goes straight to the bridge — no lock screen unless you
   turned the privacy lock on.
3. Legacy installs with a stored name skip the wizard. Run it again any time
   from **Settings → Setup → Run first-time setup again**.

## Voice, privacy lock and PIN

- **Voice filter (always on when enrolled).** Hold the mic and speak; the clip
  is checked against your MFCC+GMM voiceprint before the transcript is used, so
  another speaker in the room is ignored. Typed commands never need this check.
- **Privacy lock (optional, off by default).** *Settings → Privacy lock → Require
  PIN or voice to open PIXI* makes each launch start locked; unlock with voice,
  face or the inline PIN field. It is a privacy feature, not a prerequisite.
- **PIN fallback.** Set it in Settings or during setup. It is stored as a salted
  hash in the local database and only appears on the lock screen when a PIN
  exists.
- **Face (optional).** Download YuNet + SFace ONNX models to add face unlock on
  the lock screen or to enroll from the captured reference photos. Threshold is
  measured, not guessed (cosine, default 0.363).

## Using it

The unlocked screen is a three-column **bridge**:

- **Your World** (left) — a daily briefing of three cards picked from your
  memories and open follow-ups, with a live local-only globe.
- **Stage** (centre) — the orb you hold to speak, with Memory / Skills /
  Character / Setting nodes orbiting it, plus the character strip.
- **Voice / Notes** (right) — the transcript, live tool ticker, and a notes tab
  that saves notes as memories.
- **Visual Hub** (bottom) — ask for an idea and PIXI asks Grok for a structured
  layered spec, then draws it as an isometric scene. Drag to rotate, scroll to
  zoom. The **Gesture** tab uses the same direct-manipulation controls.

Top-bar toggles: **New mode / Classic** hides the bridge extras, **Floating**
gives a compact layout, and **Awareness** polls CPU/RAM/disk/time into the clock
pill and event log.

- **Hold the mic** anywhere to talk. The clip is verified before the transcript
  is accepted, so another voice in the room is ignored. Typing is never gated.
- **Type** if you prefer. Enter sends, Shift+Enter adds a line.
- **Characters** live in the strip under the orb. Double-click a character to
  edit its prompt, role, colour, language, or delete it. Each character keeps
  its own memories.
- **Memory panel** shows what PIXI knows; search it, add to it, delete entries.
- **Compress old history** (or `chunk_memory.shell`) distills older turns into a
  handful of durable memories and deletes the raw turns. The database stays small.
- **Approvals**: deleting files, installing software, stopping processes,
  changing system settings and handing work to `opencode` pop a live approval
  card. Read-only work and normal app launches run straight away.
- **Settings**: name, xAI key and model, voice/face thresholds, face
  enrollment, the optional privacy lock + PIN, memory tools, and *Run first-time
  setup again*. The API key is stored in the local database.

## AI engine

PIXI talks to xAI's OpenAI-compatible endpoint (Grok). Set `XAI_API_KEY` in
`pixi/.env` (copy `.env.example`) or paste a key in **Settings**. Default model
is `grok-3-mini`; override with `XAI_MODEL` or the Settings field.

Without a key PIXI still runs: a deterministic offline handler covers open/run/
screenshot/remember/recall/system-info and the voice gate still works.

## Voice engine

Reimplementation of the classic speaker-ID pipeline used by the provided
package, so existing `.gmm` files load as-is:

- 16 kHz mono, pre-emphasis 0.97, Hamming, 25 ms / 10 ms frames, `nfft=1200`
- 26 mel filters, DCT-II ortho, 20 cepstra + log energy, cepstral lifter 22
- per-utterance standardization, 20 deltas → 40-dim vectors
- diagonal-covariance GMM per speaker (16 components on enrollment)
- score = per-frame log-likelihood ratio against `ubm.gmm` (or the packaged
  `baseline` when a UBM is absent)

Both package shapes are supported: a raw scikit-learn `GaussianMixture` and the
newer `{"gmm": …, "baseline": …}` wrapper. If scikit-learn warns about a version
mismatch while unpickling, it is safe here — only `score()` is used.

Language support: English, Hindi, Urdu, and Roman Hindi/Urdu. Spoken replies use
the browser's speech synthesis; speech-to-text uses the browser's recognition
(Chrome/Edge give the best results).

## Safety model

- Tools are classified **allow / ask / deny** before execution.
- Hard denies: disk formatting/partitioning, boot configuration, credential
  dumping, registry-hive export, encoded or download-and-pipe shell code,
  credential stores (`Login Data`, cookies, SSH keys, wallets).
- File access is limited to your home folder and the PIXI folder.
- The app binds to `127.0.0.1` only.

PIXI is a personal companion with real system access, not a sandbox toy. Keep
the API key private and review approval cards before clicking.

## Memory

PIXI's memory layer (`app/memory.py`) stores five categories — facts, preferences,
episodic events, projects and prospective intentions/open promises — with provenance
(`explicit`, `extracted`, `inferred`, `imported`) and quality metadata. Recall is
hybrid: FTS5/keyword matching plus optional local semantic embeddings (no cloud
required), with explanations, deduplication, contradiction/supersede handling and a
compact context builder for prompts.

- **Offline embeddings with a built-in fallback.** `sentence-transformers` is
  optional for full semantic embeddings; when absent, disabled or a model fails to
  load, PIXI uses a dependency-free local hashing embedder (word stems, bigrams and
  character n-grams). FTS5 recall always works. Vectors are stored locally in
  `memory_embeddings` (model, dimension, float32 blob).
- **Modes (`PIXI_EMBEDDINGS`):** `auto` (default: Sentence Transformers if available,
  else hashing), `local`/`hash`/`builtin` (always hashing), `required`/`on`/`sentence`
  (require Sentence Transformers; fails soft if missing), `off` (FTS5-only).
- **Schema migrations are versioned.** `db.init()` backs up the SQLite database to
  `pixi/data/backups/` before structural changes, preserves existing memories, turns,
  FTS5 tables/triggers and never deletes memories during migration.
- **Quality controls.** Duplicate memories are consolidated; changed facts supersede
  older ones while keeping history (`superseded_by`); detection covers change cues,
  negation polarity flips and same-frame value changes (e.g. "favorite color is teal"
  → "... navy"), while avoiding additive extensions and different predicate frames.
  Archived memories are hidden but retained; inferred memories are capped and labelled
  unconfirmed; importance can be adjusted; expiring memories are supported.
- **Prospective memory.** Open promises/follow-ups live in `intentions` and appear in
  context until resolved.
- **Memory panel UI:** category/provenance/importance/confidence badges, category,
  archived and superseded filters, importance +/-, archive/restore/delete actions,
  and an embeddings status line with a Reindex button.

Relevant environment settings (see `.env.example`): `PIXI_EMBEDDINGS`,
`PIXI_EMBEDDING_MODEL`, `PIXI_EMBEDDING_DEVICE`, `PIXI_EMBEDDING_HASH_DIM`,
`PIXI_EMBEDDING_LOCAL_ONLY`, retrieval weight/threshold and
`MEMORY_CONTEXT_MAX_CHARS` options.

## Orchestrator tasks

Task snapshots are persisted locally in SQLite (`orchestrator_tasks`, schema migration
v2) on create/update/step/cancel/complete; the 200 most recent tasks are restored at
startup. Persistence is best-effort, and in-flight work is not automatically resumed
after a restart. Specialist execution still depends on the existing integrations.

## API surface

`GET /api/state`, `GET /api/health`,
`POST /api/onboarding`, `POST /api/onboarding/reset`, `POST /api/profile/face`,
`POST /api/voice/{verify,import,enroll,calibrate,open-folder}`,
`POST /api/face/{models,enroll,verify}`, `GET/POST/PUT/DELETE /api/personas…`,
`POST /api/chat`, `POST /api/chat/voice`, `GET /api/history`,
`POST /api/history` (clear), `POST /api/unlock/pin`, `GET /api/world`,
`GET /api/skills`, `POST /api/visual`, `GET /api/awareness`,
`GET/POST /api/memory`, `GET/PATCH/PUT/DELETE /api/memory/{id}`,
`GET /api/memory/recall`, `GET /api/memory/similar`,
`GET /api/memory/embeddings/status`, `POST /api/memory/embeddings/reindex`,
`POST /api/memory/{id}/archive`, `POST /api/memory/{id}/importance`,
`GET/POST /api/memory/intentions`, `POST /api/memory/intentions/{id}/resolve`,
`POST /api/memory/chunk`, `GET /api/tools/runs`,
`POST /api/approvals/{id}`, `POST /api/settings`, `POST /api/settings/test`,
`GET /api/screenshot/{name}`, `POST /api/route`,
`GET /api/orchestrator/tasks`, `POST /api/orchestrator/cancel`, `WS /ws`.

## Notes

- The existing AR map (`web/`, `speaker_recognition_gmm/`) was not modified;
  PIXI imports the voice package read-only when present.
- No paid software is cracked or bypassed. This is an independent
  implementation of the companion architecture.
