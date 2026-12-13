# Fruit Lens

Fruit ripeness scanner: Flask + Teachable Machine models + Supabase (accounts and database), with user accounts
(email/password and Google Sign-In). Every user only sees their own scans.

## Requirements
- **Python 3.11, 64-bit.** TensorFlow 2.15.1 runs on Python 3.9-3.11 only: **3.12 / 3.13 / 3.14 will NOT work**
  (`No matching distribution found for tensorflow==2.15.1`).
- Windows only: Microsoft Visual C++ Redistributable 2015-2022 x64 (https://aka.ms/vs/17/release/vc_redist.x64.exe).
- About 3 GB free disk space and internet for the first install.
- Extract the zip to a short path such as `C:\FruitLens` (do not run it from inside the zip).

## Run
Requires **Python 3.10 or 3.11, 64-bit**. Python 3.12 or newer will NOT work (TensorFlow 2.15.1 does not support it).
Windows (use `py -3.11` if you have several Pythons installed):

    py -3.11 -m venv .venv
    .venv\Scripts\python -m pip install --upgrade pip
    .venv\Scripts\python -m pip install -r requirements.txt
    .venv\Scripts\python app.py

macOS / Linux: the same with `python3.11` and `.venv/bin/python`.
Then open **http://localhost:5000**. Next time you only need the last command.
(Calling `.venv\Scripts\python` directly means you never have to "activate" the environment.)

Port 5000 busy (macOS AirPlay uses it)? Put `PORT=5001` in a `.env` file and open `http://localhost:5001`.
The red TensorFlow lines about CUDA / cuDNN / TensorRT in the terminal are harmless.
Optional: `pip install opencv-python` is only needed for the webcam scripts in `models/`.

Your data lives in the **Supabase database** (see *Database* below). On first run only `uploads/` (scan photos) and
`instance/secret.key` are created next to the code.
You are sent to the login page first; the app itself is only available after signing in.

## Accounts (Supabase)
Accounts are handled by **Supabase Auth** (https://supabase.com): sign-up, passwords, e-mail verification,
password reset and "Continue with Google". Flask talks to Supabase on the server, so no key ever reaches the browser.

### One-time setup
1. Create a free account at https://supabase.com, click **New project**, pick the region closest to you (e.g. Singapore),
   set a database password (save it) and wait about two minutes.
2. **Project Settings > API Keys**: copy the **Project URL** (Settings > Data API) and the **Publishable key**
   (`sb_publishable_...`; older projects: the `anon` key, a long text starting with `eyJ`).
   Never use the **secret** key (`sb_secret_...` or `service_role`): it bypasses all security and the app refuses it.
3. `copy .env.example .env` (macOS/Linux: `cp`) and paste both values into `.env`.
4. **Authentication > URL Configuration**: set **Site URL** to `http://localhost:5000` and add the **Redirect URLs**
   `http://localhost:5000/auth/callback` and `http://localhost:5000/login` (use your own address/port if different).
5. **Authentication > Sign In / Providers > Email**: keep **Confirm email** on and set **Email OTP Length** to **6**.
6. **Authentication > Emails > Templates**: in **Confirm sign up** and **Reset password** show the code with `{{ .Token }}`
   (for example: `Your Fruit Lens code is {{ .Token }}`). Without this Supabase sends links, not codes.
   (Editing templates needs custom SMTP, next step.)
7. **Authentication > Emails > SMTP Settings**: set up custom SMTP (e.g. Brevo or a Gmail app password).
   Supabase's built-in e-mail only delivers to your own team members and is limited to a few e-mails per hour.
8. **Authentication > Sign In / Providers > Google**: switch it on and paste the Client ID and Secret of your own Google OAuth
   client (Google Cloud Console > APIs & Services > Credentials > OAuth client ID, type *Web application*). In Google, add the
   **Authorized redirect URI** shown by Supabase: `https://<project-ref>.supabase.co/auth/v1/callback`.
9. `python app.py`, open http://localhost:5000 and create an account.

Moving from InsForge? Use `tools/migrate_insforge_to_supabase.py` with your InsForge backup (see the top of that file).

## Database (Supabase)
Scans, the fruit guide texts and the tips live in your Supabase project's PostgreSQL database, no local database file.
The app talks to it **as the signed-in user** (their own Supabase token), and Row Level Security makes every user see
only their own scans, even if the app had a bug. Scan photos are stored inside the scan row (small thumbnails);
older scans may still have a file in `uploads/<user id>/`.

One-time setup:
1. Supabase dashboard > **SQL Editor** > New query, paste the whole file `supabase_setup.sql`, click **Run**.
   It creates the tables `scans`, `fruits`, `conditions`, `tips`, `app_ping`, switches Row Level Security on, adds the
   explicit GRANTs Supabase now requires, adds the `scan_stats()` function and fills the fruit guide.
   Safe to run again (it never deletes your scans or your edits).
2. Check in **Table Editor** (5 tables, each with RLS on) and **Authentication > Policies**.
3. Restart the app, sign in again (old sessions have no database token), scan something and look at **Table Editor > scans**.

Good to know:
- Edit the fruit guide texts right in **Table Editor** (fruits / conditions / tips); the app picks changes up within 5 minutes.
- If the tables are missing the app says so (*"The Supabase database is not set up yet..."*) instead of failing silently.
- **Free projects are paused after about a week without activity** (you can resume them in the dashboard). The weekly
  workflow `.github/workflows/keepalive.yml` reads one row so that does not happen. The free plan has **no automatic
  backups**: export your data regularly (Table Editor > Export, or `pg_dump`).

## Deploy (put it on the internet)
The project ships with everything a server needs: `Dockerfile`, `gunicorn.conf.py`, `railway.json` (Railway),
`docker-compose.yml` + `Caddyfile` (your own VPS with automatic HTTPS).

Needs (with the small TensorFlow Lite models, see below): about **0.5 GB RAM** is enough (measured ~120 MB after
loading, ~155 MB under load), a **persistent disk** mounted at `/data` (only for old scan photos; the data itself lives in Supabase) and **HTTPS**
(Google sign-in requires it). With the original TensorFlow instead, count on ~550-700 MB RAM and a 1.3 GB install.

Variables to set on the host (never put them in Git):

| Variable | Value |
|---|---|
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | same as in your `.env` (the publishable key, never the secret key) |
| `SECRET_KEY` | long random text (`python -c "import secrets; print(secrets.token_hex(32))"`) |
| `DATA_DIR` | `/data` (already the default inside the Docker image) |
| `APP_URL` | `https://your-domain` (Railway: filled automatically from `RAILWAY_PUBLIC_DOMAIN`) |
| `COOKIE_SECURE` | `1` on hosts that do not set `APP_URL` with https (for example Render) |

Then in Supabase: **Authentication > URL Configuration**: set the **Site URL** to `https://your-domain` and add
`https://your-domain/auth/callback` and `https://your-domain/login` to the **Redirect URLs**.

## Small and fast: TensorFlow Lite
The five models are also stored as `models/<fruit>_model/model.tflite` (made by `python tools/convert_models.py`).
The app uses them automatically and only needs the tiny TensorFlow Lite runtime instead of the whole TensorFlow:

| | TensorFlow + .h5 | TFLite runtime + .tflite |
|---|---|---|
| Python environment on disk | ~1.3 GB (your Windows `.venv`: ~2 GB) | ~180 MB |
| RAM of the running app | ~550-700 MB | ~120-155 MB |
| Predictions | original | identical (checked on 180 predictions: same class every time, max difference 0.003 percentage points) |

- Small local environment: `pip install -r requirements-lite.txt` (Python 3.10-3.12, no TensorFlow needed).
- Retrained a model in Teachable Machine? Replace its `keras_model.h5`/`labels.txt`, then run
  `python tools/convert_models.py` (needs TensorFlow) to refresh the `.tflite` files.
- `MODEL_BACKEND=keras` forces the original .h5 models (needs TensorFlow), `MODEL_BACKEND=tflite` allows only TFLite.

## Structure
- `tools/convert_models.py`   Converts the .h5 models to .tflite and checks the predictions are the same
- `app.py`     Flask API: predict, scan history, stats, fruit guides, recommendations, CSV export (all scoped to the logged-in user)
- `auth.py`    Accounts through Supabase: sign-up, sign-in, e-mail codes, password reset, Google (OAuth + PKCE), Flask sessions
- `store.py`   All data access through the Supabase database (as the user), token renewal, cached fruit guide
- `supa.py`    Small shared client for Supabase's Auth and Data API (REST)
- `legacy.py`  One-time import of old local scans (fruitlens.db) into Supabase
- `supabase_setup.sql`   Run once in Supabase's SQL Editor: tables, Row Level Security, GRANTs, scan_stats(), fruit guide
- `tools/migrate_insforge_to_supabase.py`   One-off move of accounts and scans from an InsForge backup
- `db.py`      Built-in fruit guide content (fallback + source of supabase_setup.sql) and the reader for the old local database
- `login.html` Sign in / Create account / verify code / forgot password page
- `fruit lens2.html`   Main single-page UI (requires login)
- `models/<fruit>_model/`   Teachable Machine `keras_model.h5` + `labels.txt`
- `.env`       Your Supabase URL + publishable key (not shared; see `.env.example`)

## Security notes
- Passwords never touch this app's database: Supabase stores and checks them. Flask opens a signed HttpOnly cookie
  session (SameSite=Lax); state-changing requests also need an `X-Requested-With` header (CSRF defence).
- Google sign-in uses PKCE: the secret verifier stays in the browser's session cookie that started the flow.
- 8 wrong passwords/codes per 10 minutes lock that e-mail on this server; Supabase adds its own rate limits
  (shared by everyone behind one server, fine for a laptop or small demo).
- Scan data is protected by Row Level Security inside Supabase; scan photos are served only to the account that took them.
- Deploying publicly? Use HTTPS, set `COOKIE_SECURE=1` and `APP_URL`, add your real URLs to Supabase's *Redirect URLs*.

## Add a new fruit
1. Put `keras_model.h5` and `labels.txt` in `models/<fruit>_model/`
2. Add the slug to `FRUITS` in `app.py`, and to `FRUITS` / `CONDITIONS` in `db.py`
3. Add an `<option>` to the fruit selects in the HTML
Labels must contain *ripe* / *unripe* / *rotten* words (English or Indonesian: matang / mentah / busuk).
