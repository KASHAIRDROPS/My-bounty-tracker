# Bounty & Contest Tracker

A personal tracker for bounties and contests. It runs as a local web app in your browser and saves every entry to `bounties.json` in this folder. Deadline alerts can be sent through Telegram's free Bot API. Nothing else leaves this machine.

## Requirements

- Python 3.10 or newer
- pip

## Run

Open a terminal in this folder.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

Streamlit prints a local URL, usually http://localhost:8501. Open that in your browser.

If PowerShell blocks the activate script, run this once in that window and try again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## What you can do

- Add a bounty from the sidebar: project name, handle, deadline, number of winners, prizes, content type (including Feedback), contest link, entry link, and notes. Contest and entry links open in a new tab.
- See every bounty on the main page, nearest deadline first.
- Read status at a glance:
  - Red: the deadline has passed
  - Orange: 0–3 days left
  - Yellow: 4–7 days left
  - Green: more than 7 days left
- Open an entry to see the full details, or delete it.
- Set **Progress Status** to In progress or Completed. Completed opens a **Result** of Won or Lost, and Won opens **Won Amount ($)**. Wins and losses in the statistics follow that result.
- Save a bot token and chat ID under **Telegram Settings**. **Send Deadline Reminders** messages you about bounties due today or within the next 3 days, including the contest link when one is saved.
- Turn on **Daily reminder while this app is open** to send that same check at most once a day. The app has to stay running for the daily check.

## Telegram setup

1. In Telegram, open [@BotFather](https://t.me/BotFather), create a bot, and copy the token.
2. Send any message to your bot.
3. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser and copy the `chat.id` number.
4. Paste both values in the sidebar and click **Save Telegram settings**.

## Data

Bounties are stored in `bounties.json`. Telegram settings, including the bot token, are stored in `config.json`. Copy those files if you want a backup. `config.json` is listed in `.gitignore` so the token is not committed. Deleting `bounties.json` clears the tracker; the app creates a new file the next time you add something.
