#!/usr/bin/env python
"""Keeps the deSEC record in step with the home IP.

When the IP changes the bot asks on Telegram. Yes updates at once, No leaves
the record alone, and without an answer it updates by itself after
ANSWER_SECONDS. Updating does not depend on Telegram being reachable.
"""

import asyncio
import ipaddress
import json
import logging
import os
import random
import signal
import time

import requests
from telegram import Update
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)
# httpx logs every request, including the bot token in the URL
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("desec")

TOKEN = os.environ.get('TELEGRAM_TOKEN')
CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')
DESEC_DOMAIN = os.environ.get('DESEC_DOMAIN')
DESEC_TOKEN = os.environ.get('DESEC_TOKEN')

TELEGRAM_API = "https://api.telegram.org"
ANSWER_SECONDS = 5 * 60  # how long to wait for Yes or No
CHECK_SECONDS = 5 * 60   # between checks when nothing is going on
RETRY_SECONDS = 60       # after an error, or while waiting for an answer


def get_wan_ip():
  urls = [
      'https://checkip.amazonaws.com/',
      'https://ifconfig.io/ip',
      'https://icanhazip.com/'
  ]
  # Randomising which endpoint is used to not abuse.
  random.shuffle(urls)
  for url in urls:
    try:
      response = requests.get(url, timeout=15)
      response.raise_for_status()
      ip = ipaddress.IPv4Address(response.text.strip())
      if ip.is_global:
        return str(ip)
      logger.warning(f"{url} returned a non-public IP")
    except (requests.exceptions.RequestException, ValueError) as e:
      logger.warning(f"No IP from {url}: {type(e).__name__}")
  return None


def get_desec_ip():
  url = f"https://desec.io/api/v1/domains/{DESEC_DOMAIN}/rrsets/"
  try:
    response = requests.get(
        url, headers={'Authorization': f"Token {DESEC_TOKEN}"}, timeout=30)
    response.raise_for_status()
    for item in response.json():
      if item['type'] == 'A' and item.get('subname', '') == '':
        return item['records'][0]
    logger.warning("deSEC has no A record for the domain")
  except (requests.exceptions.RequestException, ValueError) as e:
    logger.warning(f"Cannot read the deSEC IP: {type(e).__name__}")
  return None


def set_desec_ip(ip):
  url = f"https://update.dedyn.io/?hostname={DESEC_DOMAIN}&myipv4={ip}"
  try:
    response = requests.get(
        url, headers={'Authorization': f"Token {DESEC_TOKEN}"}, timeout=30)
    response.raise_for_status()
    return True
  except requests.exceptions.RequestException as e:
    logger.warning(f"deSEC update failed: {type(e).__name__}")
    return False


def telegram(method, data):
  """Calls Telegram directly, so it also works before the bot has connected."""
  try:
    response = requests.post(
        f"{TELEGRAM_API}/bot{TOKEN}/{method}", data=data, timeout=15)
    response.raise_for_status()
    return response.json()['result']
  except (requests.exceptions.RequestException, ValueError, KeyError) as e:
    # Only the error type: the full error contains the bot token.
    logger.warning(f"Telegram {method} failed: {type(e).__name__}")
    return None


class Updater:
  def __init__(self):
    self.lock = asyncio.Lock()  # a tap and the timer must not act together
    self.ip = None              # the new IP we are asking about
    self.deadline = 0
    self.message_id = None
    self.declined = None        # IP the user said No to
    self.failure_reported = False

  async def ask(self):
    minutes = ANSWER_SECONDS // 60
    buttons = {"inline_keyboard": [[
        {"text": "Yes", "callback_data": f"yes:{self.ip}"},
        {"text": "No", "callback_data": f"no:{self.ip}"}]]}
    message = await asyncio.to_thread(telegram, 'sendMessage', {
        'chat_id': CHAT_ID,
        'text': f"IP has changed to: {self.ip}. Change IP ?\n"
                f"Without an answer I will update it in about {minutes} minutes.",
        'reply_markup': json.dumps(buttons)})
    if message:
      self.message_id = message['message_id']

  async def finish(self, text):
    """Replaces the question (and its buttons) with the outcome."""
    if self.message_id:
      await asyncio.to_thread(telegram, 'editMessageText', {
          'chat_id': CHAT_ID, 'message_id': self.message_id, 'text': text})
    else:
      await asyncio.to_thread(
          telegram, 'sendMessage', {'chat_id': CHAT_ID, 'text': text})
    self.ip = self.message_id = None
    self.failure_reported = False

  async def apply(self, reason):
    ip = self.ip
    if await asyncio.to_thread(set_desec_ip, ip):
      logger.info(f"Updated deSEC IP to {ip} ({reason})")
      await self.finish(f"Updated deSEC IP! New IP: {ip} ({reason})")
      return True
    self.deadline = 0  # keep trying on every check
    if not self.failure_reported:
      self.failure_reported = True
      await asyncio.to_thread(telegram, 'sendMessage', {
          'chat_id': CHAT_ID,
          'text': f"Could not update deSEC to {ip}, I will keep trying."})
    return False

  async def check(self):
    """One round. Returns how many seconds to wait before the next one."""
    wan_ip = await asyncio.to_thread(get_wan_ip)
    desec_ip = await asyncio.to_thread(get_desec_ip) if wan_ip else None
    if not wan_ip or not desec_ip:
      return RETRY_SECONDS

    async with self.lock:
      if wan_ip == desec_ip:
        if self.ip:
          await self.finish(f"deSEC already has the right IP: {wan_ip}")
        self.declined = None
        return CHECK_SECONDS
      if wan_ip == self.declined:
        return CHECK_SECONDS

      if wan_ip != self.ip:
        if self.ip:
          await self.finish(f"{self.ip} is outdated, the IP changed again.")
        logger.info(f"IP changed from {desec_ip} to {wan_ip}, asking")
        self.ip = wan_ip
        self.deadline = time.monotonic() + ANSWER_SECONDS
      if time.monotonic() >= self.deadline:
        return CHECK_SECONDS if await self.apply("no answer") else RETRY_SECONDS
      if not self.message_id:
        await self.ask()
      return min(RETRY_SECONDS, max(1, self.deadline - time.monotonic()))

  async def run(self):
    while True:
      try:
        delay = await self.check()
      except Exception:
        logger.exception("Check failed")
        delay = RETRY_SECONDS
      await asyncio.sleep(delay)

  async def button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query.message or str(query.message.chat.id) != str(CHAT_ID):
      return
    try:
      await query.answer()
    except TelegramError:
      pass  # the tap is old, for example made while the bot was down

    answer, _, ip = (query.data or '').partition(':')
    async with self.lock:
      if not self.ip or ip != self.ip:
        try:
          await query.edit_message_text("This question is outdated.")
        except TelegramError:
          pass
      elif answer == 'yes':
        await self.apply("you said yes")
      elif answer == 'no':
        logger.info(f"Told not to update to {ip}")
        self.declined = ip
        await self.finish(f"Ok, not updating to {ip}.")


async def listen(application):
  """Connects to Telegram, waiting for the internet after a power cut."""
  while True:
    try:
      await application.initialize()
      break
    except TelegramError as e:
      logger.warning(f"Telegram not reachable ({type(e).__name__}), retrying")
      await asyncio.sleep(10)
  await application.start()
  await application.updater.start_polling(
      allowed_updates=[Update.CALLBACK_QUERY], bootstrap_retries=-1,
      error_callback=lambda e: logger.warning(
          f"Telegram connection problem: {type(e).__name__}"))
  logger.info("Connected to Telegram")
  await asyncio.Event().wait()


async def main():
  updater = Updater()
  application = (Application.builder().token(TOKEN)
                 .base_url(f"{TELEGRAM_API}/bot").build())
  application.add_handler(CallbackQueryHandler(updater.button))

  stop = asyncio.Event()
  for sig in (signal.SIGTERM, signal.SIGINT):
    asyncio.get_running_loop().add_signal_handler(sig, stop.set)

  tasks = [asyncio.create_task(t) for t in (
      updater.run(), listen(application), stop.wait())]
  done, pending = await asyncio.wait(
      tasks, return_when=asyncio.FIRST_COMPLETED)
  for task in pending:
    task.cancel()
  await asyncio.gather(*pending, return_exceptions=True)
  if application.updater.running:
    await application.updater.stop()
  if application.running:
    await application.stop()
  await application.shutdown()
  for task in done:
    task.result()  # an unexpected error ends the script, Docker restarts it


if __name__ == "__main__":
  asyncio.run(main())
