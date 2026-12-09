# Zero-click Google Takeout — `tools/google_takeout/`

Drive Google Takeout end to end without asking anyone to click through a website: attach to
the machine's signed-in Chrome, create the export, poll for the archive, download it, and
validate it before handing it to `tools/chat_import/`.

The tooling contract (runtime, I/O boundaries, secret paths) lives in
[`tools/README.md`](../README.md). This file owns the module detail.

## Two ways to reach the session

Google binds a signed-in session to the machine's hardware-backed key (DBSC), so a session
cannot be created on one machine and copied to another. The session must exist **on this
VM**, in a Chrome profile that stays put.

**Attach mode (default, first choice).** A Capy cloud machine already runs a managed Chrome
that never exits, with a persistent profile and a DevTools endpoint:

```bash
google-chrome-stable --user-data-dir="$HOME/.capy/browser/profile" \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=61100 ...
```

The pipeline connects to that browser with Playwright `connect_over_cdp`, reuses its default
browser context, and opens **its own tab per stage**. It never launches a browser, never
closes one, and closes only the tabs it opened. A separately launched Chrome dies with its
shell on this machine, so the managed browser is the only durable host for the session.

**Profile mode (fallback, second choice).** `--mode profile` launches its own real
`google-chrome` on `--profile-dir` (default `~/.capy/work/google-profile`) and closes it
afterwards. This needs a visible desktop or Xvfb, and on a cloud machine it only survives
while the launching shell lives. Use it when no managed browser is available, or on a local
workstation.

| | attach (default) | profile (`--mode profile`) |
| --- | --- | --- |
| Endpoint | `--cdp-url`, `DONNA_CDP_URL`, else `http://127.0.0.1:61100` | `--profile-dir` |
| Who owns the browser | the machine; this tool never closes it | this tool launches and closes it |
| Downloads | `page.expect_download()` + `download.save_as()` | context `downloads_path`, same save path |
| Sign-in | human signs in on the visible desktop | seed the profile by hand, or form login |
| Credentials typed | never | only with `--credentials onepassword\|env\|file` |

## Signing in once

In attach mode the human signs in **inside the managed Chrome**, on the visible desktop: open
`https://myaccount.google.com` there, sign in, and leave the browser running. Nothing is typed
by the pipeline, and the next `--stage verify` reports `ok` with the signed-in email. From a
datacenter IP Google usually asks for a phone approval during that sign-in; approve it once.

In profile mode, seed the profile by hand instead:

```bash
google-chrome --user-data-dir="$HOME/.capy/work/google-profile" \
  --no-first-run --no-default-browser-check https://accounts.google.com
```

Sign in, close every Chrome window using that profile, then verify with `--mode profile`.
The profile path must stay outside the repo and outside `/tmp`: that directory survives machine
sleep, `/tmp` does not.

## Quick start

```bash
# once per fresh machine: Chrome check, op install when missing, uv sync
bash tools/google_takeout/bootstrap.sh

# one screen: mode, CDP endpoint, session, auth block, last export, archive
uv run --project tools/google_takeout python -m google_takeout.run --stage status

# resumable stages against the managed Chrome
uv run --project tools/google_takeout python -m google_takeout.run --stage verify --resume
uv run --project tools/google_takeout python -m google_takeout.run --stage export --resume
uv run --project tools/google_takeout python -m google_takeout.run --stage fetch  --resume

# or all three in one process
uv run --project tools/google_takeout python -m google_takeout.run --stage all --resume
```

`--dry-run` prints the exact plan (mode, endpoint, paths, products, delivery settings,
timeout horizons) and touches nothing — no browser, no credentials, no Google call.

Outputs (identical in both modes; the profile belongs to the machine in attach mode):

| Path | Contents |
| --- | --- |
| `~/.capy/browser/profile/` | Managed Chrome profile in attach mode; the Google session. Never written by this tool. |
| `~/.capy/work/google-profile/` | Profile mode's own Chrome profile; the Google session. Owner-only. |
| `~/.capy/work/takeout/` | Downloaded archives and `downloads/`. Owner-only. |
| `~/.capy/work/takeout/.state/pipeline.json` | Resumable stage state, including the mode and the last verification. |
| `~/.capy/work/takeout/.state/google_auth_blocked.json` | Profile mode only: present for 24 h after a Google challenge. |
| `~/.capy/work/takeout/.state/screens/step-NN-slug.png` + `.txt` | Screenshot and accessibility-tree text from the failing step. |

## Stages

| `--stage` | Does | Leaves state |
| --- | --- | --- |
| `status` | One screen: mode, CDP reachability, session, auth block, last export, archive, handoff command. `--no-live` skips the browser check. | nothing |
| `verify` | Opens `myaccount.google.com` in a new tab and reports `ok` or `needs_human` (signed out, challenge, consent, wrong account) with the signed-in email when visible. Never types. | `login` |
| `login` | Profile mode: form login with `--credentials onepassword\|env\|file`; without it, same as `verify`. Attach mode: same as `verify` — the human signs in on the visible desktop. | `login` |
| `export` | Drives Takeout and submits the export. | `export` |
| `fetch` | Polls the downloads page (Gmail fallback), downloads, validates. | `fetch` |
| `all` | verify/login → export → fetch, each in its own tab of the same browser. | all |

`--resume` reads `<out-dir>/.state/pipeline.json` and skips a stage whose last status is
`ok`/`submitted`/`downloaded`. A killed run picks up where it stopped; the managed Chrome
carries the session in between.

## What the export contains

The export is intentionally narrow so the archive stays small and the parser has less to walk:

1. Deselect all products.
2. Select **My Activity**.
3. In its panel: **All activity data included** → **Deselect all** → **Gemini Apps** → **OK**.
4. Also select the standalone **Gemini** product when the account offers it (Gems).
5. Next step → **Send download link via email** → **Export once** → **.zip** → **2 GB**
   (or the largest size the account offers) → **Create export**.

Override the products or size with `--products "My Activity,Gemini Apps,Gemini"` and
`--size "50 GB"`.

## Fetch: downloads page first, Gmail fallback

After submission the pipeline polls
`https://takeout.google.com/settings/takeout/downloads` in the same browser, with backoff
(2 min, growing to 5 min) for up to 6 hours. A row that is still being created is reported and
polled; only a row with a download control counts as ready. Takeout download links last about
seven days and allow roughly five downloads, so this is the durable path.

If the downloads page yields nothing, `--fetch-source auto` falls back to Gmail: open
`mail.google.com`, search `from:(google) subject:(Your Google data) newer_than:60d`, open the
newest message, click the download link. Use `--fetch-source downloads` or `gmail` to force one
path. `--ready-timeout`, `--email-wait-timeout`, `--poll-seconds`, `--poll-max-seconds`, and
`--download-timeout` tune the horizons.

An attached context cannot be given a download path, so attach mode captures each click with
`page.expect_download()` and writes the file with `download.save_as()` into `<out-dir>/downloads`.
The saved file is validated before it is accepted: zip/tar/gzip magic bytes, a non-zero size,
and a readable first member. An HTML sign-in or error page saved under a `.zip` name, a
truncated archive, or an empty file fails with a readable message and is never handed to the
parser.

## Credentials (optional, profile mode only)

Attach mode needs none: the session belongs to the managed Chrome, and `--credentials` is
ignored with a one-line note. Profile mode's seeded profile needs none either; the form-login
path exists for accounts where a full profile cannot be seeded:

```bash
export OP_SERVICE_ACCOUNT_TOKEN=...       # 1Password service account
uv run --project tools/google_takeout python -m google_takeout.run --mode profile --stage login \
  --credentials onepassword --account val@example.com \
  --op-item "Google Takeout" --op-vault "Crew"
```

| Source | Flags | Reads |
| --- | --- | --- |
| `seeded` (default) | — | nothing; verifies the profile only |
| `onepassword` | `--op-item`, `--op-vault`, `--account` | `op item get <item> --fields password --reveal`, `op item get <item> --otp` |
| `env` | `--env-prefix` (default `DONNA_GOOGLE`) | `<PREFIX>_EMAIL`, `<PREFIX>_PASSWORD`, optional `<PREFIX>_TOTP_SECRET` |
| `file` | `--credentials-file` | JSON `{email, password, totp_secret}` |

Secrets are never written to the pipeline state or printed. Registered values are masked in
every log line, and inline `password=`/`token=`/`cookie=` forms are masked too. The TOTP secret
may be a base32 string or an `otpauth://` URI.

## Failure classes

Every login path returns exactly one class. The exit code is stable for automation; the state
file records the same class.

| Class | Meaning | Exit | Retry? |
| --- | --- | --- | --- |
| `ok` | `myaccount.google.com` opened with a signed-in session. | 0 | continue |
| `bad_password` | Google rejected the email or password. | 3 | no; fix the source |
| `bad_otp` | Google rejected the one-time code. | 3 | no; fix the TOTP source |
| `needs_human` | Device/phone approval, passkey, captcha, consent, or a signed-out browser. | 2 | no; one sentence + screenshot |
| `blocked_ip` | Unusual-traffic / blocked-network page. | 2 | no |
| — | Unexpected Takeout or Gmail page. | 4 | no; page dump names the step |
| — | Email or download timeout. | 5 | rerun `--stage fetch --resume` |
| — | Configuration (paths, CDP endpoint, Chrome, credentials). | 6 | fix and rerun |

Attach mode reports `needs_human` with a `kind` of `signed_out`, `challenge`, `consent`,
`wrong_account`, `blocked_ip`, or `unknown`, names the visible-desktop fix, and stops. It
**never arms the 24-hour block and never honors one**: nothing is typed, the human signs in on
the desktop, and the next `--stage verify` picks the session up immediately.

Profile mode still writes `<out-dir>/.state/google_auth_blocked.json` on the first
`needs_human` or `blocked_ip`:

```json
{"class": "needs_human", "url": "https://accounts.google.com/v3/signin/challenge",
 "screenshot_path": ".../step-01-needs-human.png", "at": "2026-12-09T22:10:00+00:00"}
```

For 24 hours every profile-mode stage except `status` refuses to start (before Chromium
launches) and says so in one line. `--force` overrides once. A successful verification deletes
the file. A profile that was never seeded does **not** arm the block, so signing in once by
hand remains possible. `status` surfaces the block in one line.

## Profile persistence and backup (profile mode)

`--verify-persistence` records a cheap fingerprint (files, bytes, newest mtime, excluding
volatile caches) in the pipeline state and, on a later run, reports whether it changed while
confirming the session still resolves `myaccount.google.com`. Attach mode skips it: the
managed profile is not ours to fingerprint.

```bash
# after a successful verify
uv run --project tools/google_takeout python -m google_takeout.run --mode profile \
  --backup-profile --backup-target ~/.capy/drive/captain-captain/handoffs/google-profile.tar.gz

# on this same VM after a crash
uv run --project tools/google_takeout python -m google_takeout.run --mode profile \
  --restore-profile --force --backup-target ~/.capy/drive/captain-captain/handoffs/google-profile.tar.gz
```

The archive is written outside git (the Captain Drive `handoffs/` directory), excludes browser
caches, and is owner-only. **The session is VM-bound**: restoring it on a different machine will
not sign in, because Google's key lives in this VM's hardware-backed keystore. The backup helps
only after a crash on the same machine; otherwise seed a new profile by hand.

## Fresh machine setup

`bootstrap.sh` is idempotent: it verifies a real Chrome binary, installs the 1Password CLI only
when `op` is missing, and runs `uv sync` for this project. It deliberately does **not** download
Playwright's bundled Chromium, because automation must drive the same real Chrome that holds the
session.

If the project Setup has no repository entry yet, either run the script once per machine or add
`bash tools/google_takeout/bootstrap.sh` as the repository's Setup `initialize` step.

Manual equivalent:

```bash
curl -fsSL https://downloads.1password.com/linux/debian/amd64/stable/1password-cli-amd64-latest.deb \
  -o /tmp/op.deb && sudo dpkg -i /tmp/op.deb && op --version
uv sync --project tools/google_takeout
```

## Security rules

- **Never** commit real credentials, cookies, browser profiles, or Takeout archives. They do not
  belong in git, in `briefs/`, or in issue comments.
- Keep `--profile-dir` and `--out-dir` outside the repository. The runner refuses to start if
  either path resolves inside the repo without being gitignored (`--allow-repo-paths` overrides;
  do not use it in normal operation). Attach mode checks only the output directory, since it
  never writes a profile.
- Attach mode treats the managed Chrome as read-only infrastructure: it opens tabs, reads pages,
  and saves downloads. It never closes the browser or the shared context, never changes profile
  settings, and never types into a credential field.
- The pipeline state is written `0600`; screenshots and page dumps strip URL query strings so
  tokens in a `continue=` parameter never land on disk.
- Page dumps and screenshots may show the signed-in email address; treat the `.state/` directory
  as private.

## Tests

```bash
uv run --project tools/google_takeout pytest -v
```

All tests are stub-based: a synthetic accessibility tree for the Takeout sequence, fake pages for
login, Gmail, and attach mode, a strict browser/context double that fails if anything closes the
shared Chrome, and real temporary files for archive validation. No live Google call, no
credential, no browser download, no CDP connection.

## Handoff

On success the runner prints the archive path and, when `tools/chat_import/` exists on the
branch, the exact handoff command (it detects `chat_import/takeout.py` and prints `uv run --project tools/chat_import python -m chat_import.takeout --zip <archive>`, or a `run.py`/`__main__.py` variant). It does
not depend on that tool being present.

## Known fragility

Takeout and Gmail markup change. Selectors are accessible-role/label first, with text and a few
CSS fallbacks; on a miss the run writes the accessibility tree and a screenshot under
`.state/screens/` and fails with that step's name. If the first live export stops at a step,
read the dump, adjust that step's candidate list, and keep the tests green. The pipeline never
guesses past an unrecognized page.

Attach mode adds one more dependency: the DevTools endpoint must be up. `--stage status` says
whether it is, without attaching; every other stage fails fast with exit 6 and a message naming
the endpoint rather than launching a second browser.
