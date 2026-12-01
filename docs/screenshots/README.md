# UI screenshots

These PNGs are **generated, not hand-authored** — don't edit them by hand.

They're captured by [shot-scraper](https://shot-scraper.datasette.io) against a
locally-served instance seeded with a demo set of servers, so the dashboard shows
the running bridges, stopped server, and real tool traffic. A separate empty instance supplies the first-client capture.

| Capture | Page |
| --- | --- |
| [First client](first-client.png) | Fresh administrator checklist on the second instance |
| [Servers](servers.png), [dark](servers-dark.png), [phone](servers-mobile.png) | Fleet Overview and server rows |
| [Server Overview](server-detail.png) | Memory's Ready strip, sections and client recipes |
| [Add server](add-server.png) | Create a server |
| [Catalog](catalog-browse.png), [search](catalog-search.png) | Browse the directory and search for GitHub |
| [Groups](groups.png) | A group with its members expanded |
| [Activity](activity.png), [Usage](usage.png) | Lifecycle events and measured tool traffic |
| [Tokens](tokens.png), [Users](users.png), [Single sign-on](sso.png) | Access pages |
| [Network](settings.png), [Server auth](instance-server-auth.png), [Runtime](instance-runtime.png), [Plugins](settings-plugins.png) | Instance settings |
| [Help](settings-help.png), [About](settings-about.png) | Operator guidance and instance details |

## Regenerating

Automatically, via [`.github/workflows/screenshots.yml`](../../.github/workflows/screenshots.yml)
— on demand (**Actions → Screenshots → Run workflow**) or on a push to `main` that
touches `frontend/`, `backend/`, or the screenshot config. It builds the SPA, boots
the backend, seeds the demo servers, runs shot-scraper, compresses the PNGs with
[Oxipng](https://github.com/shssoichiro/oxipng), and commits the result back.

Locally:

```bash
make build                              # -> frontend/build
cd backend && uv sync && cd ..
bash scripts/screenshots-serve.sh       # populated demo on :8080, fresh install on :8081
shot-scraper multi shots.yml --retina
bash scripts/screenshots-serve.sh --stop # stops both backends and removes their fixture data
```

The shot definitions live in [`shots.yml`](../../shots.yml); the seed/serve logic
in [`scripts/screenshots-serve.sh`](../../scripts/screenshots-serve.sh).
