# Zero-click Google Takeout — `tools/google_takeout/`

Drive Google Takeout end to end without asking anyone to click through a website: sign the
profile in once, create the export, poll for the archive, download it, and validate it before
handing it to `tools/chat_import/`.

The tooling contract (runtime, I/O boundaries, secret paths) lives in
[`tools/README.md`](../README.md). This file owns the module detail.

## The one unavoidable human step

Google binds a signed-in session to the machine's hardware-backed key (DBSC), so a session
cannot be created on one machine and copied to another. The session must be created **on this
VM**, once, by hand:

```bash
google-chrome --user-data-dir="$HOME/.capy/work/google-profile" \
  --no-first-run --no-default-browser-check https://accounts.google.com
```

Sign in, close every Chrome window using that profile, then verify:

```bash
uv run --project tools/google_takeout python -m google_takeout.run --stage verify --verify-persistence
```

From a datacenter IP Google usually asks for a phone approval during that sign-in. Approve it
once. Later runs reuse the profile; the pipeline never types a password and never loops on a
challenge. If Google re-challenges from the VM's IP, the run stops with one sentence and a
screenshot, and refuses to retry for 24 hours (see [Failure classes](#failure-classes)).

The profile path must stay `~/.capy/work/google-profile` (or another path outside the repo and
outside `/tmp`): that directory survives machine sleep, `/tmp` does not.

## Quick start

```bash
# once per fresh machine: Chrome check, op install when missing, uv sync
bash tools/google_takeout/bootstrap.sh

# one screen: profile, session, auth block, last export, archive
uv run --project tools/google_takeout python -m google_takeout.run --stage status

# resumable stages
uv run --project tools/google_takeout python -m google_takeout.run --stage verify --resume
uv run --project tools/google_takeout python -m google_takeout.run --stage export --resume
uv run --project tools/google_takeout python -m google_takeout.run --stage fetch  --resume

# or all three in one process
uv run --project tools/google_takeout python -m google_takeout.run --stage all --resume
```

`--dry-run` prints the exact plan (paths, products, delivery settings, timeout horizons) and
touches nothing — no browser, no credentials, no Google call.

Outputs:

| Path | Contents |
| --- | --- |
| `~/.capy/work/google-profile/` | Persistent Chrome profile; the Google session. Owner-only. |
| `~/.capy/work/takeout/` | Downloaded archives and `downloads/`. Owner-only. |
| `~/.capy/work/takeout/.state/pipeline.json` | Resumable stage state. |
| `~/.capy/work/takeout/.state/google_auth_blocked.json` | Present for 24 h after a Google challenge. |
| `~/.capy/work/takeout/.state/screens/step-NN-slug.png` + `.txt` | Screenshot and accessibility-tree text from the failing step. |

## Stages

| `--stage` | Does | Leaves state |
| --- | --- | --- |
| `status` | One screen: profile exists/size, live session, auth block, last export request, archive, handoff command. `--no-live` skips the browser check. | nothing |
| `verify` | Opens the profile, loads `myaccount.google.com`, reports `ok` or `needs_human`. Never types. | `login` |
| `login` | Optional form login with `--credentials onepassword\|env\|file`; without it, same as `verify`. | `login` |
| `export` | Drives Takeout and submits the export. | `export` |
| `fetch` | Polls the downloads page (Gmail fallback), downloads, validates. | `fetch` |
| `all` | verify/login → export → fetch, sharing one browser session. | all |

`--resume` reads `<out-dir>/.state/pipeline.json` and skips a stage whose last status is
`ok`/`submitted`/`downloaded`. A killed run picks up where it stopped; the profile carries the
session in between.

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
`https://takeout.google.com/settings/takeout/downloads` in the same profile, with backoff
(2 min, growing to 5 min) for up to 6 hours. A row that is still being created is reported and
polled; only a row with a download control counts as ready. Takeout download links last about
seven days and allow roughly five downloads, so this is the durable path.

If the downloads page yields nothing, `--fetch-source auto` falls back to Gmail: open
`mail.google.com`, search `from:(google) subject:(Your Google data) newer_than:60d`, open the
newest message, click the download link. Use `--fetch-source downloads` or `gmail` to force one
path. `--ready-timeout`, `--email-wait-timeout`, `--poll-seconds`, `--poll-max-seconds`, and
`--download-timeout` tune the horizons.

The downloaded file is validated before it is accepted: zip/tar/gzip magic bytes, size, and a
readable first member. A truncated archive or an HTML sign-in page saved as `.zip` fails with a
readable message and is never handed to the parser.

## Credentials (optional)

Seeded-profile mode needs none. The form-login path exists for accounts where a full profile
cannot be seeded:

```bash
export OP_SERVICE_ACCOUNT_TOKEN=...       # 1Password service account
uv run --project tools/google_takeout python -m google_takeout.run --stage login \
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
| `ok` | `myaccount.google.com` opened in the profile. | 0 | continue |
| `bad_password` | Google rejected the email or password. | 3 | no; fix the source |
| `bad_otp` | Google rejected the one-time code. | 3 | no; fix the TOTP source |
| `needs_human` | Device/phone approval, passkey, captcha, or an unrecognized challenge. | 2 | no; one sentence + screenshot |
| `blocked_ip` | Unusual-traffic / blocked-network page. | 2 | no |
| — | Unexpected Takeout or Gmail page. | 4 | no; page dump names the step |
| — | Email or download timeout. | 5 | rerun `--stage fetch --resume` |
| — | Configuration (paths, Chrome, credentials). | 6 | fix and rerun |

On the first `needs_human` or `blocked_ip`, the run writes
`<out-dir>/.state/google_auth_blocked.json`:

```json
{"class": "needs_human", "url": "https://accounts.google.com/v3/signin/challenge",
 "screenshot_path": ".../step-01-needs-human.png", "at": "2026-12-09T22:10:00+00:00"}
```

For 24 hours every stage except `status` refuses to start (before Chromium launches) and says
so in one line. `--force` overrides once. A successful verification deletes the file. A profile
that was never seeded does **not** arm the block, so signing in once by hand remains possible.

`status` surfaces the block in one line.

## Profile persistence and backup

`--verify-persistence` records a cheap fingerprint (files, bytes, newest mtime, excluding
volatile caches) in the pipeline state and, on a later run, reports whether it changed while
confirming the session still resolves `myaccount.google.com`.

```bash
# after a successful verify
uv run --project tools/google_takeout python -m google_takeout.run \
  --backup-profile --backup-target ~/.capy/drive/captain-captain/handoffs/google-profile.tar.gz

# on this same VM after a crash
uv run --project tools/google_takeout python -m google_takeout.run \
  --restore-profile --force --backup-target ~/.capy/drive/captain-captain/handoffs/google-profile.tar.gz
```

The archive is written outside git (the Captain Drive `handoffs/` directory), excludes browser
caches, and is owner-only. **The session is VM-bound**: restoring it on a different machine will
not sign in, because Google's key lives in this VM's hardware-backed keystore. The backup helps
only after a crash on the same machine; otherwise seed a new profile by hand.

## Fresh machine setup

`bootstrap.sh` is idempotent: it verifies a real Chrome binary, installs the 1Password CLI only
when `op` is missing, and runs `uv sync` for this project. It deliberately does **not** download
Playwright's bundled Chromium, because automation must drive the same real Chrome that the
manual sign-in used.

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
  do not use it in normal operation).
- The pipeline state is written `0600`; screenshots and page dumps strip URL query strings so
  tokens in a `continue=` parameter never land on disk.
- Page dumps and screenshots may show the signed-in email address; treat the `.state/` directory
  as private.

## Tests

```bash
uv run --project tools/google_takeout pytest -v
```

All tests are stub-based: a synthetic accessibility tree for the Takeout sequence, fake pages for
login and Gmail, and real temporary files for archive validation. No live Google call, no
credential, no browser download.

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
