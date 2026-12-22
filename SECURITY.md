# Security policy

## Reporting a vulnerability

Do not publish Telegram bot tokens, `.env` files, personal data or exploitable details in public issues. For a security report, use GitHub's private vulnerability reporting feature when enabled for the repository.

## Operator checklist

- Keep `TELEGRAM_BOT_TOKEN` in `.env` or a hosting secret manager.
- Never commit `.env` or paste the token into chat, screenshots or issue reports.
- Rotate the token through @BotFather immediately if it is exposed.
- Run the bot as an unprivileged user and keep Python dependencies updated.
- Restrict server access and avoid logging message contents or secrets.
