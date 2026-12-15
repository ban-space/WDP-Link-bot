# Web Design and Programming Assignment Bot

Telegram bot for Section A individual and group assignment repository submissions. Each Section A student can submit one individual repository; each of the 12 groups can submit one group repository. Links are accepted only after GitHub confirms the repository is public.

## Student flow

- **Individual:** enter a Section A student ID, then a public GitHub repository link.
- **Group:** choose one of the 12 groups, enter a member ID that belongs to that group, then provide a public repository link.
- **See Others:** choose individual or group submissions. Individual links are shown without student IDs or names; group links include the group number.
- **Edit My Link:** the original submitting Telegram account can replace its link after the new repository is verified public.

GitHub's API returns 404 both for private repositories and repositories it cannot find. In that case the bot asks the student to check the URL and make the repository public if it is private. If GitHub rate-limits or the API is unavailable, the bot falls back to checking the repository's public page. A `GITHUB_TOKEN` can be configured to avoid shared-IP API rate limits.

## Configuration and deployment

Set `BOT_TOKEN` and `DATABASE_URL` as environment variables. The project uses Python 3.11, python-telegram-bot, PostgreSQL, Docker, and Render. Locally it uses Telegram polling; on Render it uses webhook mode. See `deployment-guide.md`.
