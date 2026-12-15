# Deployment guide

## Environment variables

| Name | Value |
|---|---|
| `BOT_TOKEN` | Telegram bot token from @BotFather |
| `DATABASE_URL` | Neon PostgreSQL connection string with SSL enabled |

Keep real secrets out of the repository. `section_a_groups.json` contains the class group roster and must be included in the deployment image.

## Render

1. Push this project folder to a private GitHub repository.
2. Create a Render Web Service connected to that repository.
3. Choose Docker and set the service root directory to this project folder.
4. Add `BOT_TOKEN` and `DATABASE_URL` in Render's Environment settings.
5. Deploy and inspect the service logs, then send `/start` to the bot.

The bot uses Render's `RENDER_EXTERNAL_URL` to start webhook mode. Local runs use polling. PostgreSQL stores the accepted links. GitHub's public repository endpoint checks visibility without a GitHub token.
