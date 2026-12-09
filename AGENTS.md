# Stream Clipper development rules

Users are streamers who may not know any coding. The app must be simple to install, set up and recover.

## Workflow
- Never commit to `main` or an existing feature branch. Work on a new branch. Do not merge or push without approval.
- Read the README, the code you will touch and its tests. Run the tests and note existing failures.
- Present a short plan and wait for approval.
- Small commits, one purpose each.

## Code
- Do only what is needed. No abstractions or frameworks without a current use.
- One clear responsibility per module.
- Reuse existing config, logging, queue database and error classification.
- Keep refactoring separate from behaviour changes.
- Existing user config and databases must keep working or be migrated.

## Reliability
- Persist queue state, attempts and next retry time so a restart resumes safely.
- Retry only temporary errors, with capped exponential backoff and jitter, honouring Retry-After. Do not retry permanent errors.
- Actions must be safe to repeat: no duplicate uploads or schedules.

## Logging
- Log every state change, external request, retry, delay and failure with time, video ID, step, source, attempt and reason.
- Rotate log files. Keep a separate failures log.
- Never log keys, tokens, cookies, client secrets or authorization headers.

## Tests
- Add tests with each change. For a bug, write the failing test first.
- Use fake YouTube, shortlark.in/AI clients, schtasks and clock. No real network calls or real waits.
- Run the full suite before every commit.

## External services
- Check current official documentation before relying on API behaviour, quotas, scopes or model names.
- During development, never change a real video without approval.
- In the app, every upload needs the user's approval of that one Short (title, description, tags, visibility, publish time). No automatic or bulk publishing.
- Request only the Google scopes in use (`youtube.upload`, `youtube.readonly`). Never edit or delete videos already on YouTube.
- Keep user data no longer than 30 days unless it is needed to run the app, and keep **Disconnect and delete my data** working.

## Secrets
- Never commit or bundle secrets. Run `scripts/secret_scan.py`.

## Non-coder experience
- Normal use needs no terminal or config file editing.
- Error messages say what happened and what to do next in plain English.

## Release and docs
- Build on the existing PyInstaller entry points, installer script and release workflow.
- The installer must work on a clean Windows PC without Python.
- Update the README, getting started guide and changelog with user-visible changes.

## Done means
Tests pass, secret scan is clean, docs match behaviour, and anything unverified is listed.
