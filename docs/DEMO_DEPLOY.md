# Deploying the public demo on Render (free plan)

This puts a public, read-and-try demo of the project online for a portfolio. It uses the
`demo-mode` branch only. Your `main` branch, `Dockerfile` and `docker-compose.yml` are not used
and not changed.

**Synthetic data only.** Every page says: *Demo with synthetic data. Do not enter real patient
information.*

## What the demo does differently

| | Normal (`main`) | Demo (`demo-mode`, `DEMO_MODE` on) |
|---|---|---|
| Sign-in | Accounts created by an admin | **Continue as guest**: coder role, own private workspace |
| File upload, OCR | On | Off (paste text instead) |
| FHIR push, break-glass, admin pages | On | Off (403) |
| Analyses | Unlimited | 20 per minute per visitor IP |
| Note length | 5 MB request limit | 5,000 characters |
| Storage | PostgreSQL in production | SQLite on the container's temporary disk |
| Data kept | Per retention policy | Deleted after 24 hours, and on every restart |
| Virus scanning | ClamAV required in production | Not needed (uploads are off) |

`DEMO_MODE` refuses to start together with `ENVIRONMENT=production`, FHIR push or external APIs.

## Before you start

- The project is on GitHub with the `demo-mode` branch pushed.
- A free Render account. Sign up at render.com with **Sign in with GitHub**, so Render can see
  your repositories. No credit card is needed for the free plan.

## Steps

1. **Open the Blueprint page.** In the Render dashboard, click **New +** and choose **Blueprint**.
   A Blueprint is Render's name for "deploy what `render.yaml` describes".
2. **Connect the repository.** Pick `Clinical-Coding-Agent`. If it is not listed, click
   **Configure account** and give Render access to that repository.
3. **Choose the branch `demo-mode`.** `render.yaml` only exists on that branch. Give the Blueprint a
   name, for example `clinical-demo`.
4. **Check the plan.** Render shows one service, `clinical-coding-agent-demo`, a **Free** web
   service built from `Dockerfile.render`. It also shows `CLINICAL_AGENT_JWT_SECRET`, which Render
   generates for you. You do not need to type any secret.
5. **Click Apply** (or **Deploy Blueprint**). The first build takes a while (see "How long it
   takes" below). Open the service and the **Logs** tab to watch it:
   - `[ok] data/raw/...` lines: the public ICD-10-CM (CDC) and RxNorm (NLM) files are downloaded
     and their checksums verified. None of them needs a licence or a login.
   - `[ok] ICD-10-CM FY2027 ...` and `[ok] RxNorm ...`: the code stores are built.
   - `Application startup complete`: the app is running.
6. **Open the URL** at the top of the service page, for example
   `https://clinical-coding-agent-demo.onrender.com`. If that name is taken, Render adds a suffix.
7. **Try it.** Click **Continue as guest**, click one of the three samples (T2DM + CKD,
   Warfarin + NSAID, Penicillin allergy) and click **Analyze document**.
8. **Put the link in your README.** Replace the placeholder in the "Live demo" section of
   `README.md` on the `demo-mode` branch, commit and push. Render redeploys automatically.

## How long it takes and what to expect

Measured locally with Render's free-plan limits (512 MB memory, 0.1 CPU):

| Step | Time at 0.1 CPU |
|---|---|
| Container start until `/health` answers | about 75 s |
| First analysis after a start (loads the code indexes) | about 2 minutes |
| Later analyses (the built-in samples) | about 5 to 10 s each |
| First **De-identify PHI** after a start (loads the NLP model) | about 2 minutes |

| Memory | Peak |
|---|---|
| Idle after start | about 80 MB |
| After analysing the three samples | about 150 MB |
| After **De-identify PHI** as well | about 250 MB |

All within the 512 MB limit. The image is about 1.2 GB; the first build on Render downloads about
170 MB of terminology files from CDC and NLM.

- **Sleeping.** A free service stops after about 15 minutes without visitors. The next visit wakes
  it, which takes about a minute (the page shows Render's loading screen meanwhile).
- **Data resets.** The free plan has no persistent disk. Every restart, sleep or redeploy starts
  with an empty database, so guest sessions and analysed notes disappear.
- **Slow CPU.** The free plan has a tenth of a CPU, so an analysis takes noticeably longer than on
  a laptop. Paid plans are faster.
- **Monthly limits.** Free web services share a monthly allowance of running hours and build
  minutes per workspace. A portfolio demo that sleeps when idle normally stays inside it. Check
  Render's pricing page for the current numbers.

## Updating the demo

Push to `demo-mode`. Render rebuilds and redeploys on its own (`autoDeploy: true`). To bring new
work from `main` into the demo, merge `main` into `demo-mode` (never the other way round).

## Running the demo image on your own computer

```
docker build -f Dockerfile.render -t clinical-agent-demo .
docker run --rm -p 10000:10000 -e CLINICAL_AGENT_JWT_SECRET=change-me-to-32-or-more-random-chars clinical-agent-demo
```

Then open http://localhost:10000/ui/.

## If something goes wrong

- **Build fails at `fetch_sources.py`.** CDC or NLM was unreachable, or a file changed upstream
  (checksum mismatch). Wait and click **Manual Deploy > Deploy latest commit**. If a file really
  changed, update its URL and SHA-256 in `deploy/render/fetch_sources.py`.
- **"Exited with status 137" or "Out of memory".** The service went over 512 MB. Avoid the
  **De-identify PHI** button, which loads the largest model, or move to a paid plan.
- **Health check fails right after a deploy.** On 0.1 CPU the app needs a little time to start.
  Render retries; if it keeps failing, check the Logs tab for a Python error.
- **"The public demo allows 20 analyses per minute".** Wait a minute. The limit is per IP address.

## Switching back to the normal code

The demo lives only on `demo-mode`. Your normal code is `main`, and the exact version from before
the demo work is tagged `current-version`.

```
git checkout main                 # normal code
git checkout current-version      # the exact pre-demo version (read-only "detached" checkout)
git checkout demo-mode            # back to the demo
```

To take the demo offline, delete the service (or the Blueprint) in the Render dashboard.
