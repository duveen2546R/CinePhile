# Cinephile

Get an email the moment tickets open for a movie in an Indian city. You can narrow
it to particular theatres, formats (IMAX, 4DX, Dolby, ScreenX…), a language, and a
date range.

React (Vite + TypeScript) frontend, FastAPI backend, Supabase Postgres, Brevo for email.

## Quick start

```bash
make install            # Python venv + npm packages
cp .env.example .env    # then fill in DATABASE_URL (Supabase) and the Brevo settings
make db-schema          # create the tables in Supabase (safe to re-run)
make dev                # backend on :8000, UI on http://localhost:5173
```

### Database (Supabase)

Cinephile stores everything in your Supabase project's Postgres database.

1. In the Supabase dashboard open your project → **Connect** → **Session pooler** and copy
   the connection string (`postgresql://postgres.<ref>:[YOUR-PASSWORD]@aws-…pooler.supabase.com:5432/postgres`).
2. Put it in `.env` as `DATABASE_URL=…` with your database password filled in.
3. Run `make db-schema`. It creates the tables from
   [`supabase/migrations/20261205000000_initial_schema.sql`](supabase/migrations/20261205000000_initial_schema.sql)
   and prints a check of each table. You can also paste that file into the Supabase
   **SQL Editor** and press Run.

| Table | What it holds |
|---|---|
| `users` | Accounts: email (lower-cased), name, scrypt password hash |
| `auth_sessions` | Signed-in browsers: SHA-256 of the session token, expiry |
| `watches` | Movie + city + optional theatres, formats, language, dates; last check status |
| `snapshots` | The last 3 results per watch, used to spot new shows |
| `show_events` | Every alert raised; a unique key stops duplicate alerts per user |
| `notification_logs` | Every email attempt and whether it was sent |
| `source_health` | Per ticketing site: last success, last error, backoff |

Deleting a user deletes their sessions, watches, snapshots and alerts. Deleting a watch
keeps its past alerts.

**Certificate:** the connection to Supabase is fully verified (`sslmode=verify-full`) against
Supabase's own certificate authority, `backend/certs/prod-ca-2021.crt`. That file came from
Supabase and matches the root certificate Supabase's pooler presents. Without it, the
app falls back to an encrypted but unverified connection.

**Security:** only the backend uses these tables, over a direct Postgres connection.
Row Level Security is on with no policies, and Supabase's `anon` and `authenticated`
API roles have no access. So the public REST API can't read anything, including
password hashes, even with your project's anon key. Keep `DATABASE_URL` secret: it
contains your database password.

Leave `DATABASE_URL` empty to run on a local SQLite file instead.

Or run everything from one process: `make build`, then `make backend`, and open
http://127.0.0.1:8000.

Run the tests with `make test` (SQLite). To run them against the real schema on a
**throwaway** Postgres database (they drop Cinephile's tables there, so never your
Supabase project): `TEST_DATABASE_URL=postgresql://… make test`.

### Accounts

Open the app and choose **Create account**. Registering signs you in and sends a
welcome email to your address. After that, your ticket alerts go to the same address.
Each person sees only their own watches, alerts and live feed.

* Passwords are hashed with scrypt, and never stored or logged in plain text.
* Sessions use a random token in an httpOnly, SameSite=Lax cookie, valid for 30 days.
  The database stores only a SHA-256 of the token.
* After 8 wrong passwords for an email, sign-in for that email is paused for 15 minutes.
* If you serve the app over HTTPS, set `COOKIE_SECURE=true`.

If you ran an older version with SQLite, delete `backend/cinephile.db` before starting.
The backend tells you if you need to.

### Email (Brevo)

1. Create a [Brevo account](https://app.brevo.com) and complete any account or
   transactional email activation requested under **Transactional → Email**.
   If sending is disabled, open a support ticket asking Brevo to activate the
   transactional platform. Explain that Cinephile sends welcome emails and
   movie-booking alerts requested by registered users. An API key and verified
   sender alone do not activate transactional sending. See
   [Brevo's activation troubleshooting guide](https://help.brevo.com/hc/en-us/articles/115000188150-Troubleshooting-Issues-with-Brevo-SMTP).
2. Open **SMTP & API → API keys → Generate a new API key**, name it `Cinephile`,
   and copy the key. Use an **API key**, not an SMTP key. Brevo only displays the
   key once. See [Brevo's API key guide](https://developers.brevo.com/docs/api-key-authentication).
3. Open **Settings → Senders, Domains, IPs → Senders → Add a sender**. Enter
   `Cinephile Alerts` and the email address you want to send from. Complete the
   verification code sent to that inbox. For production delivery, authenticate
   your own domain under **Domains** using the DNS records Brevo supplies.
   See [Brevo's sender guide](https://help.brevo.com/hc/en-us/articles/208836149-Create-a-new-sender-From-name-and-From-email).
4. Set these values in the existing root `.env` (keep your other settings):

   ```dotenv
   BREVO_API_KEY=your_brevo_api_key
   ALERT_EMAIL_FROM=your_verified_sender@example.com
   ALERT_EMAIL_FROM_NAME=Cinephile Alerts
   ```

   `ALERT_EMAIL_FROM` must match a verified Brevo sender. The old Resend testing
   address is not usable with Brevo. `ALERT_EMAIL_TO` is optional: it receives
   admin warnings; ticket alerts go to each signed-in user's account address.
5. Restart the backend with `make backend` (stop the running process first).
   Sign in, open **Alerts**, and click **Send test email**. The log shows whether
   Brevo accepted the request, or an explanation for a failure. Check the inbox
   and spam folder, then **Brevo → Transactional → Logs** for delivery or bounce
   events. API acceptance does not confirm inbox delivery.
6. For Render, set `BREVO_API_KEY`, `ALERT_EMAIL_FROM`, and
   `ALERT_EMAIL_FROM_NAME` in the service's **Environment** and redeploy. If Brevo
   blocks an unknown server IP, authorize its outbound IP in **Security →
   Authorized IPs**. See [Brevo's IP security guide](https://developers.brevo.com/docs/ip-security).

The app sends through `POST https://api.brevo.com/v3/smtp/email` with the `api-key`
header, preserves the existing HTML templates, and sends separately to each
recipient. Transient network/server/rate-limit errors are retried; invalid keys,
senders and inactive accounts fail with actionable messages. A successful response
must contain Brevo's `messageId`. See the [transactional email API](https://developers.brevo.com/reference/send-transac-email).

The Brevo Free plan currently includes 300 emails/day. Without a key or verified
sender configuration, alerts remain visible on the website and emails are logged
as "Not sent, email is off" with the reason shown.

## How it works

```
React ──REST──▶ FastAPI ──▶ SQLite
  ▲               │
  └── SSE ────────┤  APScheduler: one job per active watch (target every 15 s + up to 20 % jitter)
                  │  source adapter → snapshot → diff against last snapshot → new events
                  └▶ Brevo digest email + live push to the browser
```

* **Polling, not push.** Active watches target a check every 15 seconds, with up to
  20% additional jitter. Each site gets at most one request every 4 seconds across
  all watches. Network time, multiple requests per check, queued watches, site
  caching and backoff can add delays. This is not a guaranteed 1–5 second alert.
  The browser receives an SSE update after detection; email delivery can take longer.
* **Stop when open.** A watch automatically finishes once bookings matching its
  selected dates, theatres, language and format are confirmed open. Its card stays
  visible as "Booking open"; no further automatic checks run. District's "Probably
  open" evidence does not finish the watch, nor do theatre dates alone when a
  language or format filter still needs confirmation. "Watch again" restarts it;
  changing filters through the API also restarts it unless explicitly paused.
* **No duplicate alerts.** An already-open watch gets one booking-open alert on its
  first check. Each show is identified by (site, theatre, movie, date-time, format)
  and alerts only once. Shows found in the same check arrive in one email.
* **Two kinds of alert:** *bookings opened* (a movie goes from "coming soon" to
  bookable in your city) and *new show* (a show that matches your filters appears).
* **Changing a watch's filters** starts a fresh baseline, so widening a filter doesn't
  report old shows as new.
* **When a site refuses requests** (403/429), the app backs off (doubling, up to 30 min),
  marks the site "Not responding" in the UI, and sends one email about it. It does not
  try to get around bot protection.
* All times are IST.

### Demo source

`ENABLE_FAKE_SOURCE=true` adds a "Demo source (no real site)" option. Watch
*Dune: Part Three* with the IMAX filter, wait for its first check, then click
**Release a demo IMAX show** to see an alert end to end.

## Ticketing sites

### BookMyShow: requires access from the hosting network

`backend/app/sources/bookmyshow.py` reads the same JSON the in.bookmyshow.com website
loads, mapped in December 2026:

| What | Endpoint |
|---|---|
| Movie status, plus language and format event codes | `/api/movies/v1/synopsis/init/dynamic?eventcode=ET…&regionCode=…` |
| Showtimes, all theatres, one language and one date | `/api/movies-data/v5/showtimes-by-event/primary-dynamic?etCodes=*&dateCode=…&language=…` |
| Movie lists (search) | `/explore/movies-<city>` and `/explore/upcoming-movies-<city>` HTML, including embedded titles and languages (cached 15 min) |
| Cities | `/api/explore/v1/discover/regions` |
| Theatres | `/<city>/cinemas`, from embedded directory data, with addresses and formats (cached 6 h) |

BookMyShow rejects the default Python HTTPS client. Its adapter uses `curl_cffi`
with a Chrome TLS/HTTP2 profile and a reusable visitor session for public pages and
JSON APIs. No browser installation or BookMyShow account is needed. Install the
updated backend requirements, then restart the backend. District remains the default.

The city directory is cached for 24 hours and includes popular-city flags and the
site's actual URL slugs (for example, `BANG` maps to `bengaluru`). If it is temporarily
unavailable, a bundled snapshot of all 2,071 cities is used and the directory is retried after
5 minutes. Live verification on 5 December 2026 loaded 2,071 cities, 113 Mumbai
theatres, 13 Tirupati theatres, and movie showtimes.

Polling checks each available language, or just the chosen one, and follows the
advertised dates within your date range, up to 10 requests per language per poll.
It stops fetching further dates and languages as soon as it confirms a matching booking.
Theatre, format, language, and date filters feed the same alert and deduplication
pipeline as District. If BookMyShow refuses a request (403/429) or returns a challenge,
the adapter reports it and backs off; it does not solve challenges or rotate proxies.
Access can vary by deployment network, so verify the source after deploying.

The dropdown includes movies embedded in the public now-showing and upcoming pages.
For a movie outside those initial listings, paste its BookMyShow link (or `ET…` code).

**Render HTTP 403 / Cloudflare:** BookMyShow can reject Render's outbound IPs even
when the same code succeeds from another network. This affects movies, theatres
and show polling; pasting a movie link does not fix it. The bundled city directory
keeps city search available, but does not supply live movie or show data.

For a hosted connection, configure `BOOKMYSHOW_PROXY_URL` on the **CinePhile Python
web service**, not the static frontend. Only BookMyShow traffic uses this proxy;
District, the database and email keep their existing connections.

1. Obtain an authenticated HTTP/HTTPS or SOCKS5 proxy from a provider you are
   authorized to use. For this site, try an India endpoint with a sticky session
   to retain the same exit IP across related requests. A provider's availability
   or country selection does not guarantee BookMyShow access: test it first.
2. In **Render → CinePhile → Environment**, add the provider's complete URL as a
   secret value, in this format (substitute real dashboard credentials):

   ```dotenv
   BOOKMYSHOW_PROXY_URL=http://username:password@proxy-host:port
   ```

   URL-encode special characters in the username/password. Do not put credentials
   in frontend variables or commit them. Leave the variable empty for direct access.
3. Deploy the updated backend. Allow the normal source backoff to expire, or use
   one manual check after the connection is restored.
4. Verify cities, movies and theatres, then an actual watch. A useful diagnostic
   from any host with the backend requirements and environment is:

   ```bash
   cd backend
   .venv/bin/python scripts/check_bookmyshow.py --city TIRU --movie-id ET00439706
   ```

   The check explicitly probes the live city API so fallback data cannot produce
   a false success. It sends no emails and changes no watches. On Render, use the
   service's Python executable instead of `.venv/bin/python` if no venv is present.
   A 403 through the proxy means BookMyShow still refuses that connection.

No Mac or local relay is required for this hosted setup. A proxy can still be
blocked or rate-limited; normal throttling and backoff remain enabled.

### District: working (the default)

`backend/app/sources/district.py` uses only ordinary public pages that district.in's
robots.txt allows. It never sends URLs with query strings, which robots.txt forbids.

| What | Where it comes from |
|---|---|
| All cities (~780, incl. Tirupati) | District's sitemap for search engines, `sitemap-cinema-city.xml` (cached 24 h) |
| Theatres in a city, with amenities | `/movies/cinemas-in-<city>` (cached 6 h) |
| Movies in a city (dropdown) | `/movies/<city>-movie-tickets` and `/movies/upcoming-movies-in-<city>`, from the pages' embedded data (titles, languages, release dates). Cached 15 min; a background job refreshes cities with active watches every 15 min, and the open page re-fetches every 10 min |
| Shows | `/movies/<movie>-movie-tickets-in-<city>-MV<id>`, from the page's embedded JSON |

The app's **Theatres** section lists every theatre in any city, with search, and the
add-watch form lets you tick the theatres you want.

| Dates on sale at a watched theatre | `/movies/cinema-CD<id>`, the theatre's own page (re-read at most every 90 s, up to 5 theatres per watch) |

**Theatre watches:** a movie page only shows times for the first open date, but each
theatre's own page lists every date on sale there. A watch with a theatre filter counts
your date as open ("Booking open … at your theatre") when that date is on sale at your
theatre, the movie is on sale in the city that day, and the theatre plays the movie.
Your alert is sent then, even before the times are visible.

**Language versions:** a movie page shows only one language version (e.g. English in
Hyderabad, Tamil in Chennai). A theatre screening another version (Telugu, Hindi…) doesn't
appear there, and the other versions sit behind query-string URLs. If such a theatre opens
your date on or after the movie's first open date, the watch shows **"Probably open"** and
alerts you with that wording, rather than staying silent.

**Migrations:** `make db-schema` records applied migrations in `public.schema_migrations`
and only runs new ones.

**Limits of District's public pages:**
* A movie page shows sessions only for the **first open date**, in the city's
  **default language**. Other dates and languages need query-string URLs, which
  robots.txt disallows. District alerts therefore cover *bookings opened* and *new
  shows on the first open date*, not later dates or other languages.
* A city's cinemas page lists at most 100 theatres. Delhi / NCR reaches that limit.
  Theatres seen in your watches' showtimes are added to the list.

## Deploying on Render

Create a **Web Service** from the GitHub repo, with no deployment files needed:

| Setting | Value |
|---|---|
| Language | Python 3 |
| Region | Singapore |
| Build command | `pip install -r backend/requirements.txt && cd frontend && npm ci && npm run build` |
| Start command | `cd backend && uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1` |
| Health check path | `/api/health` |

* The backend serves the built UI itself, so it's one service on one URL.
* Keep `--workers 1`: the alert scheduler runs inside the process, so two workers would
  check every watch twice and send duplicate emails.
* Environment variables: the same as `.env` (`DATABASE_URL`, `BREVO_API_KEY`,
  `ALERT_EMAIL_FROM`), plus `APP_URL=https://<your-service>.onrender.com`,
  `COOKIE_SECURE=true` and `ENABLE_FAKE_SOURCE=false`. Never commit `.env`.
* `backend/certs/prod-ca-2021.crt` must be committed; the Supabase connection is
  verified against it.
* **Staying awake:** the free plan stops an instance after ~15 minutes without incoming
  traffic, and that also stops polling and alerts. The app pings its own public
  `RENDER_EXTERNAL_URL/api/health` every 5 minutes, which counts as incoming traffic.
  Render sets that variable for you. This uses about 744 of the free plan's 750
  instance hours a month, so run only this one free service, or use a paid instance,
  which never sleeps.
* Run `make db-schema` from your machine whenever there's a new migration.

## Running it continuously on a Mac

Alerts only arrive while the backend runs and the Mac is awake. To stop it sleeping
while plugged in:

```bash
caffeinate -s make backend
```

## Layout

```
backend/app/
  main.py          FastAPI app; starts the scheduler; serves frontend/dist if built
  config.py        settings from .env
  db.py            Supabase/Postgres or SQLite engine; checks the schema at startup
  auth.py          password hashing, session cookies, current_user
  models.py        User, AuthSession, Watch, Snapshot, ShowEvent, NotificationLog, SourceHealth
  diff.py          filters + snapshot diff (pure functions)
  scheduler.py     polling, dedupe, backoff, source health
  sources/         base.py (contract), district.py, bookmyshow.py, fake.py
  notify/          email.py (Brevo + templates), bus.py (SSE pub/sub), service.py
  api/             auth, watches, events (+ /events/stream SSE), sources, settings
backend/scripts/apply_schema.py   make db-schema / make db-check
supabase/migrations/              the database schema (source of truth on Supabase)
backend/tests/     diff, BookMyShow parsing, accounts, schema, full pipeline with the demo source
frontend/src/      App.tsx, api.ts, components/Type.tsx (wordmark, slab type), Pickers.tsx,
                   pages/Auth.tsx, Watches.tsx, Shows.tsx, Theatres.tsx, Alerts.tsx, styles.css
```
