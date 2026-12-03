# Web story window (card #394)

Distortia is a reality simulation. This page lets Master Frank watch it and
type actions from a phone or laptop at `https://dev.subrealiti.es`.

The page copies the original "Realitas Neo — Narrative" window
(`pygame_narrative_display.py`):

- the map strip at the top;
- the story stream, where every message type keeps its window colour, accent
  bar, tint, label and order;
- the typing box at the bottom, with the same "Your turn, <vessel>." header.

Beside the story sits Frank's private box. It shows:

- every AI call of the current run, read from the private thinking log: the
  full request (collapsible), the thinking, the answer, the finish reason, the
  seconds the call took, the time stamp and the cost;
- the end of the simulation's terminal output, masked and without colour
  codes. Choices that the simulation prints only to the terminal, such as the
  vessel list, are visible there.

The big map window (`pygame_spatial_map.py`) is not part of this page. It is
card #395.

## How it fits together

```
browser ──https──> Cloudflare tunnel ──> nginx :80 ──> python -m web (127.0.0.1:3001)
                                                        │  FastAPI app (web/app.py)
                                                        │  Bridge: 127.0.0.1:<OS port> (web/bridge.py)
                                                        └─ one simulation process (web/sim_child.py
                                                           running MAIN/redesigned_main.py)
```

- **The same display protocol.** The simulation does not know about the web.
  `pygame_narrative_display.py` already sends everything as newline-delimited
  JSON over a loopback TCP socket to a display server. The Bridge is a display
  server for that same protocol.
- **How the simulation is attached.** `web/sim_child.py` points the module's
  own display client at the Bridge, then runs `MAIN/redesigned_main.py`
  unchanged:
  - `send_scene()`, `send_narrator()`, `send_perceptual()`,
    `send_internal_voice()`, `send_iv_exchange_iv()`, `send_iv_exchange_ua()`,
    `send_system()`, `send_separator()` and `send_map_state()` reach the page
    unchanged.
  - `get_input_from_display()`, `make_input_func()` and plain `input()` all
    become input requests that the typing box answers.
  - It follows the replay tool's headless start path (`replay/_child.py`),
    without the pins.
- **The pygame window still works.** Neither the simulation nor
  `pygame_narrative_display.py` was changed for the page. A normal
  `python MAIN/redesigned_main.py` on a desktop still opens the pygame window.
- **The map strip.** The spatial map runs headless
  (`start_pygame_map(suppress_own_window=True)`), its existing mode for
  feeding the narrative display. In that mode `auto_sync_map()` sends
  `map_state` to the Bridge. pygame must be installed for this (it is pinned
  in `requirements.txt`). Without it, the strip shows "[ Awaiting map data... ]".
- **Colours.** They are read from the window's own constants by `/api/theme`,
  so the page cannot drift from the window.

## Money safety

- Loading or refreshing the page never starts anything. Every GET only reads.
- **Starting a run.** A run starts only when Frank types the word `start` into
  the typing box while nothing runs. Start-up alone makes AI calls.
- **One run at a time.** Only one simulation runs at a time. This is enforced
  by a lock in the web server and the lock file `web_data/simulation.lock`.
- **Turns.** A turn moves on only when typed text answers the input request the
  simulation is waiting on, once. A second answer to the same request is
  refused.
- **Stopping.** **Stop** in the header ends the run. Typing `quit` also works.
- **Waiting is free.** A waiting simulation makes no AI calls, so leaving the
  page open costs nothing.
- **Extra services are off.** Image, video and viewer features are switched off
  in web runs (`VIS_*_ENABLED=0`), as in the replay tool.

## Sign-in

The sign-in follows the design of Frank's Canon Pass Board:

| Part | How it works |
| --- | --- |
| Password | argon2id hash |
| Session | random token; only its sha256 is stored, in `sessions` with `revoked_at` |
| Cookie | `realitas_session`, HttpOnly, Secure, SameSite=Strict, Path=/; about 10 years (`Max-Age=315360000`) with "stay signed in", otherwise a browser-session cookie whose session ends on the server after 12 hours |
| CSRF | one `csrf_token` per session, required in `X-CSRF-Token` on every request that is not a GET (login itself has none) |
| Sign out | revokes the session |
| Throttling | after 5 wrong passwords within 15 minutes for an email or for a client address, sign-in is refused (HTTP 429) for 15 minutes |
| Client address | the rightmost non-loopback entry of `X-Forwarded-For`, which is what nginx and the tunnel add |

There is no sign-up page, no other user and no email. The database is
`$REALITAS_WEB_DB` (default `web_data/realitas_web.sqlite3`, gitignored).

## The private thinking log

Since this card, every entry in `logs/ai_thinking/<day>.jsonl` also holds:

- `request.messages`: the messages sent to the AI;
- `duration_s`: the wall-clock seconds around the request.

Every string is masked with the replay tool's `SecretScanner` before it is
written, so the API key never reaches the log. `AI_THINKING` stays `None`, and
nothing the simulation sends or receives changed.

**Which entries the private box shows.** An entry belongs to the current run
when all of these hold:

- its `pid` is the run's simulation process;
- its `run_mode` is `normal`;
- its time lies between the run's start and end, plus or minus 60 seconds.

Cost comes from `usage.cost`, else `replay/prices.json`, else it is shown as
unknown. The "turn" of a call is approximate, because the log's time is the
provider's stamp, to the second.

## Run it locally

```bash
python3 -m pip install -r requirements.txt
printf '%s' "$PASSWORD" | python3 -m web.admin set-password --email <frank-email> --password-stdin
export REALITAS_AI_API_KEY=...        # only needed to start a run
python3 -m web                        # open http://localhost:3001
```

Browsers accept Secure cookies on `http://localhost`, so sign-in works locally
too.

## Tests

```bash
python3 -m pytest -p no:cacheprovider -q tests/test_web_story_window.py
```

No key, no network, no model: the simulation is a fake process or a small
stand-in script, and the AI is a fake HTTP transport. The tests are part of
`scripts/smoke-test.sh`.

## Deploy (Carmack)

The coder wrote files only; nothing was deployed.

The server today (checked by Carmack):

- Python 3.12.3;
- the venv lacks openai, pygame and fastapi;
- `/etc/realitas/realitas.env` does not exist yet;
- nginx on :80 sends `/` to 3000 (`server.js`) and `/webhook/` to 7842, and the
  Cloudflare tunnel reaches nginx;
- the deploy checkout is at `e88a8bc`.

1. **Code.** Update `/home/deploy/realitas` to the merged main (for example
   `git fetch && git reset --hard origin/main` as the deploy user).
2. **Packages.** As `deploy`, in `/home/deploy/realitas`:
   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install --upgrade pip
   .venv/bin/python -m pip install -r requirements.txt pytest
   SDL_VIDEODRIVER=dummy .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_web_story_window.py
   ```
3. **Lore database.** The simulation needs it at
   `simulation_data/worldbuilding_rag/worldbuilding/worldbuilding_database.json`
   (see `docs/replay.md`).
4. **AI key.** Create the root-only env file. Type the key into an editor; never
   echo it and never put it in shell history:
   ```bash
   sudo install -d -m 0755 /etc/realitas
   sudo install -m 0600 -o root -g root /dev/null /etc/realitas/realitas.env
   sudoedit /etc/realitas/realitas.env      # REALITAS_AI_API_KEY=<key>
   ```
   systemd reads the file as root before it starts the service as `deploy`.
   The web server hands the key to the simulation process through the
   environment only. Do not put `PORT=` in this file: `server.js` reads it.
5. **Frank's sign-in.** Pipe the password from Bitwarden; it is read from stdin
   only:
   ```bash
   bw get password <item> | sudo -u deploy env REALITAS_WEB_DB=/home/deploy/realitas/web_data/realitas_web.sqlite3 \
     /home/deploy/realitas/.venv/bin/python -m web.admin set-password --email <frank-email> --password-stdin
   ```
   To sign every device out later, run `python -m web.admin revoke-all`.
   The app creates `web_data/` as 0700 and the database as 0600. If either
   already existed, set the modes by hand:
   `sudo -u deploy chmod 700 /home/deploy/realitas/web_data && sudo -u deploy chmod 600 /home/deploy/realitas/web_data/realitas_web.sqlite3`
6. **Service.** Copy `deploy/systemd/realitas-web.service.example` to
   `/etc/systemd/system/realitas-web.service`, then run
   `systemctl daemon-reload && systemctl enable --now realitas-web`.
   - It listens on 127.0.0.1:3001 only.
   - Check it with `curl -fsS http://127.0.0.1:3001/health`, which gives
     `{"ok":true,"service":"realitas",...}`.
   - Keep `realitas.service` (`node server.js`, port 3000) running.
     `.github/workflows/deploy.yml` rewrites and restarts that unit and probes
     3000 on every deploy.
7. **nginx.** Send `/` to 3001 and keep `/webhook/`:
   ```nginx
   location /webhook/ {
       proxy_pass http://127.0.0.1:7842;
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
   }

   location / {
       proxy_pass http://127.0.0.1:3001;
       proxy_http_version 1.1;
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_read_timeout 90s;      # the page waits up to 25 s for news
   }
   ```
   Then run `nginx -t && systemctl reload nginx`, and
   `scripts/public-smoke-test.sh`. The page contains "Realitas" and
   "Pipeline online", so the public smoke check stays green.

**After every later deploy:**

- Run `systemctl restart realitas-web`. The deploy workflow restarts only
  `realitas.service`. A restart ends a running simulation.
- Do not run the deploy workflow with `enable_nginx`: it rewrites nginx to send
  `/` back to 3000.

### Rollback

- **Page only:** point nginx `location /` back to `http://127.0.0.1:3000`,
  `nginx -t && systemctl reload nginx`, then
  `systemctl disable --now realitas-web`. `server.js` was never stopped.
- **Code:** `git revert` the merge commit. Before merge, delete the branch
  `feature/web-story-window`.

### Server premises

- The key lives only in `/etc/realitas/realitas.env`, which is root-only
  (approved by Frank on 2026-12-03).
- **The Bridge port is not authenticated**, the same as the pygame window's
  protocol today. It is bound to 127.0.0.1 on a port the OS chooses, so only
  processes on this server can reach it.
- **Bridge port and dropped requests.** The Bridge port is loopback-only and has
  no login. If an input request is dropped (for example when a new request
  replaces it), the simulation receives an empty action.
- **One web server process (`workers=1`).** It holds the one Bridge and runs at
  most one simulation.
- **Storage under the checkout.** The sign-in database, the lock file and
  `logs/ai_thinking/` live in the checkout, outside git. The deploy backup
  (`cp -a`) copies them along. The database holds only hashes and per-session
  CSRF tokens.
