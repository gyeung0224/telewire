# Telewire
An open-source, self-hosted Telegram live wire and translation desk for journalists.

![Telewire live stream dashboard](screenshot.png)

## Security & OPSEC Notice

Because Telewire connects directly to Telegram via your personal user session (MTProto) rather than a restricted Bot API, please observe the following operational security practices:

* **Never commit sensitive files:** Keep `.env`, `*.session`, `*.db`, and your curated `tca/channels.csv` strictly local. Although `.gitignore` is configured to exclude them, double-check before pushing any fork or pull request—a leaked `.session` file grants full access to your Telegram account.

* **Use a dedicated research account:** Whenever possible, run Telewire with a secondary Telegram account dedicated to monitoring rather than your primary personal number, especially when tracking sensitive beats or high-risk regions.

* **Respect Telegram rate limits:** Avoid polling at overly aggressive intervals or rapidly joining/leaving large numbers of channels, as automated MTProto activity can trigger temporary flood waits or account restrictions from Telegram.

* **Protect source confidentiality:** Your `channels.csv` and local SQLite database reveal which sources and communities you monitor. Store them on an encrypted disk and avoid exposing the web UI directly to the public internet without authentication (e.g., behind a VPN, SSH tunnel, or zero-trust access proxy).

## Quick Start

### Prerequisites

* **A Telegram account** with your subscribed channels organised into the chat folders you want to monitor (for example, `HK`, `Ukraine`, `Russia`, `UK`).
  * *Tip:* If you do not use folders and simply want all your channels translated in one stream, group them into a single folder.
  * See Telegram's guide on [creating chat folders](https://telegram.org/tour/chat-folders#creating-chat-folders) for details.
* **An OpenAI API key** (required if you want automatic translation).
  * Note that OpenAI charges per usage for translation requests. You can generate a key at [platform.openai.com](https://platform.openai.com/).
* **Python 3.11 or higher**.

---

### Setup & Installation

1. **Get Telegram API credentials**
   * Go to [my.telegram.org/apps](https://my.telegram.org/apps).
   * Sign in with your phone number and the login code sent to your Telegram account.
   * Under **Create new application**, fill in the following details:
     * **App title:** `Telewire`
     * **Short name:** `Telewire`
     * **URL:** *(leave blank)*
     * **Platform:** `Web`
   * Click **Create application**, then copy your `App api_id` and `App api_hash`.

2. **Configure environment variables and channels**
   
   Open your terminal (e.g., Git Bash on Windows, or Terminal on macOS/Linux) in the project root directory. Copy the sample configuration files:
   
   ```bash
   cp .env.example .env
   cp ./tca/channels.example.csv ./tca/channels.csv
   ```

Open `.env` in your preferred editor (such as `nano .env`, VS Code or Note++) and fill in your credentials:

* `API_ID` and `API_HASH` (from Step 1)
* `OPENAI_API_KEY`
* `FOLDER_NAMES` (comma-separated list of the Telegram folders you want to track on Telewire)

3. **Create a virtual environment and install dependencies**
```bash
python -m venv .venv

# macOS / Linux:
source .venv/bin/activate
# Windows (Git Bash):
source .venv/Scripts/activate

pip install -e .

```

4. **Initialise your Telegram session**
Run the one-time login helper:

```bash
python ./bin/tca_init_session.py

```

Follow the prompts to enter your phone number, the login code from Telegram, and your 2FA password (if enabled).

5. **Start the web UI**
Database tables are created automatically on first run:

```bash
uvicorn tca.web.tca_web:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/` in your browser.

---

### Basic Usage

* **Monitoring feeds:** Click **Start** next to a folder to begin collecting and translating messages in real time, and click **Stop** when you are finished.

You can click on a message to mark it as read.

* **Customising channel display names:** Click **Channel names edit** in the top navigation to override how specific channel names appear in the stream. *(Note: Restart the application after saving changes for the updated names to take effect.)*