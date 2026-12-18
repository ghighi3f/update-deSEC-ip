
# Update deSEC IP
Telegram bot in a docker container that keeps a deSEC domain pointing at your home IP.

It checks the WAN IP every 5 minutes. When the IP changes, it asks in a Telegram chat whether to update the domain:

- **Yes**: updates right away
- **No**: leaves the domain alone until the IP changes again or the bot restarts
- **no answer**: updates by itself after about 5 minutes, even if Telegram is unreachable

It keeps retrying when the internet, Telegram or deSEC is down, for example after a power cut. The timings are constants at the top of `app/bot.py`.

## Environment Variables

To run this project, you will need to add the following environment variables to your .env file in the root folder

`TELEGRAM_TOKEN`

`TELEGRAM_CHAT_ID`

`DESEC_TOKEN`

`DESEC_DOMAIN`



## Run

Made to work with docker compose

```bash
  docker compose up -d --build
```
    
## Documentation

How to get Telegram Bot Token - [Documentation](https://core.telegram.org/bots/tutorial#introduction)

How to get Telegram Chat ID - [Stack Overflow answer](https://stackoverflow.com/a/32572159/10412138)
