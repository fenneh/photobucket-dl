# photobucket-dl

Pulls your own photos and videos out of Photobucket so you can cancel the subscription without losing everything.

Photobucket made bulk export deliberately painful starting around 2017. They paywalled it, hid the option, and at one point were charging a $50 fee just to package up your own files into a zip. This is the workaround. It talks to the same private GraphQL API the web app uses, then grabs each file from the underlying S3 bucket. What lands on disk is byte-exact to what you uploaded, not the slightly recompressed copy the website serves.

## Status

Last verified late 2026 against `app.photobucket.com`. The API isn't public, so a single field rename on their end can break it. Open an issue or a PR if it stops working.

## Install

Requires Python 3.10+.

```bash
pip install photobucket-dl

# or run without installing:
uvx photobucket-dl --help

# optional extra to grab the auth cookie straight from your browser:
pip install 'photobucket-dl[browser]'
```

## Auth cookie

Every request needs the value of your `app_auth` cookie, which is a short-lived Firebase JWT. To grab it:

1. Sign in at <https://app.photobucket.com>.
2. Hit F12 for DevTools.
3. Open the Application or Storage tab (depends on the browser), then Cookies, then `https://app.photobucket.com`.
4. Find `app_auth` and copy its value (a long string starting with `eyJ`).

The cookie expires after about an hour. If a download dies halfway with an auth error, refresh the page in your browser, copy the new value, and run the same command again. Files already on disk with the expected size get skipped.

If you installed the `browser` extra, it tries to read `app_auth` directly from Firefox, Chrome, Chromium, Edge, or Brave so you can skip the DevTools dance.

## Use it

```bash
photobucket-dl --cookie 'eyJ...' -o ./my-photos

# or read the cookie from a one-line file
photobucket-dl --cookie-file ./auth.txt -o ./my-photos

# or via environment variable
PHOTOBUCKET_AUTH='eyJ...' photobucket-dl -o ./my-photos

# or with [browser] installed, no cookie argument needed
photobucket-dl -o ./my-photos
```

Other flags:

- `-o`, `--output` - destination directory (defaults to `./photobucket`)
- `-j`, `--workers` - parallel download workers (defaults to `6`)
- `-v`, `--verbose` - print every downloaded or skipped file
- `--version` - print the version and exit

Files land in `<output>/<bucket title>/<album path>/<filename>` (items not inside a named album go under `_root/`). It also writes a small `manifest.json` in the output directory with your user ID and each bucket's ID, title, and unique media count.

## A note on resolution

The obvious `imageUrl` field on each photo points at a CDN copy. Same pixel dimensions, but JPEGs come back silently recompressed, usually 10-25% smaller than what you originally uploaded. This tool ignores `imageUrl` and asks `BucketMediaByIds` for a presigned S3 URL (`signedUrl`) pointing at the real original instead.

## Caveats

Only works on accounts you can sign into. There's no path to anyone else's data, and that's intentional.

If your library is huge, the one-hour JWT may expire mid-run. You'll get an auth error, grab a fresh cookie, and re-run to pick up where it left off.

Videos download the same way as photos. If you have loads of them, the bandwidth bill is yours.

The GraphQL operations were lifted out of the compiled JS bundle on `app.photobucket.com`. If they rename a field, `photobucket_dl/queries.py` is what needs updating. PRs welcome.

## Legal-ish

Unofficial. Use it only on accounts you own. Doing this almost certainly violates Photobucket's terms of service. I don't work for them and I'm not responsible for what you do with this.

## Docs & links

- [`llms.txt`](llms.txt) - CLI flags, auth precedence, Python client API, and GraphQL queries (for agents integrating this, or if you just want the dry reference)
- [`AGENTS.md`](AGENTS.md) - repo layout, invariants, and dev commands for coding agents working in here

## License

MIT, see [LICENSE](LICENSE).
