# Contributing to Matchering Web

The tests make their own audio. You can leave your album out of Git.

## Where to start

- [Report a bug](https://github.com/sergree/matchering-web/issues/new?template=bug_report.yml) or [request a feature](https://github.com/sergree/matchering-web/issues/new?template=feature_request.yml).
- For larger changes, open an issue first so we can talk through the approach.
- Questions are welcome in [Issues](https://github.com/sergree/matchering-web/issues). For security issues, contact the [maintainer](pyproject.toml) privately.
- To change the sound of the mastering engine, see [Contributing to Matchering](https://github.com/sergree/matchering/blob/master/CONTRIBUTING.md).

## Set up your environment

Install [uv](https://docs.astral.sh/uv/) and [Node.js 24](https://nodejs.org/). Run these commands from a terminal.

```sh
git clone --branch develop https://github.com/sergree/matchering-web.git
cd matchering-web
uv sync --locked
npm --prefix frontend ci --ignore-scripts
npm --prefix frontend run build
uv run matchering-web
```

Local opens in your browser. Press Ctrl+C to stop the server. To see edits as you work, leave the server running on port 8360 and run this in a second terminal from the repository root.

```sh
npm --prefix frontend run dev
```

Open the URL Vite prints. It forwards API requests to Local.

## Run the checks

```sh
npm --prefix frontend run check
npm --prefix frontend run build:browser
npm --prefix frontend run build:pages
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest
```

For a quick frontend check, run just the first command. It runs Oxlint, the interface tests and TypeScript, then builds Local. The next two commands build Browser for self-hosting and GitHub Pages. On a clean checkout, pytest skips checks for missing builds.

[Serve Browser locally](LICENSES.md#serve-browser) to try it. Only the Pages build includes the official site's sharing card and sitemap. Keep generated files out of Git.

## Open a pull request

- Create a branch from `develop`. Push it to your fork and open a pull request against `develop`. Keep each pull request focused on one change.
- Follow [Conventional Commits](https://www.conventionalcommits.org/) for commit messages.
- Include a test for each bug fix or new feature. For shared UI changes, try both Browser and Local.
- For user-facing changes, add an entry under `Unreleased` in the [changelog](CHANGELOG.md).

You're responsible for the code you submit, including AI-generated code. Be ready to explain what changed, why, and how you tested it.

## License

By contributing, you agree to license your contributions under [GPL-3.0-or-later](LICENSE).
