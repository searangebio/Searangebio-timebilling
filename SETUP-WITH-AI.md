# Set up searangebio-timebilling with your AI assistant

searangebio-timebilling is a free, open-source app for tracking your billable hours and turning them into invoices. You host your own private copy on the internet, so your client and billing data stays under your control. Copy the prompt below into the AI assistant you already use, and it will walk you through the setup step by step, even if you have never used GitHub or typed a command. Plan on about 30 to 60 minutes the first time.

**What it costs (estimates):**

- **Google sign-in setup:** free. Creating the Google sign-in settings for your copy does not need a billing account.
- **Hosting on [Fly.io](https://fly.io):** roughly a few dollars a month. The app's default setup is one small always-on server ($3.69/month) plus 1 GB of storage ($0.15/month), about **$3.84/month** at Fly.io's lowest-priced regions (Ashburn, Virginia and Secaucus, NJ); other regions can cost more. Prices change, so check [Fly.io's pricing page](https://fly.io/docs/about/pricing/) (checked 2026-12-13). Fly.io's [Free plan](https://fly.io/docs/about/free-plan/) gives new accounts $1 of credit without a card, but without a card it stops machines after 5 minutes, so you need a credit or debit card on file to keep your app running. With a card, the Free plan includes $5 of usage each month, which can cover this setup while you stay within it; if a month's usage goes over $5, that month is billed at normal rates.
- **Nightly Google Drive backups:** free within the storage you already have in your Google account. Backups are only a few MB. They start only after a one-time setup (a BACKUP_KEY plus connecting Google Drive in /admin), and the Google consent screen must be published, not left in Testing mode, or Google cuts off access after 7 days.

## How to use this

1. **Open your AI assistant** (ChatGPT, Claude, Gemini, Grok, Copilot, or another one). An assistant that can run commands on your computer, such as Claude Code, Cursor, or Grok Bot, can do most steps for you. A chat-only assistant will tell you exactly what to click and type.
2. **Copy the prompt** in the box below (use the copy button at the top-right corner of the box) and paste it into your assistant.
3. **Follow along**, answering its questions one at a time.

```text
You are a patient setup guide. Help me install and run my own private copy of searangebio-timebilling, a free, open-source time-tracking and invoicing app.

The code and instructions are here: https://github.com/searangebio/Searangebio-timebilling

HOW TO GUIDE ME
- Assume I have never used GitHub, a terminal, or a hosting service. Go one step at a time, and wait for me to say a step is done before moving on.
- For each step, tell me in plain words what it is for. Explain any technical word the first time you use it.
- Start by asking me: (1) Do I use a Mac or Windows? (2) Can you, the assistant, run commands on my computer yourself? If you can, offer to do the command-line steps for me and ask my OK before each one. If you can't, give me the exact text to type or paste, and tell me where (Terminal on Mac, PowerShell on Windows).
- On Windows, adapt commands: the Python launcher is usually "py" (or "python"), and the virtual environment lives in .venv\Scripts instead of .venv/bin. The "cp" command is "Copy-Item" in PowerShell, and "set -a; . ./.env; set +a" is a Mac/Linux shell command, so on Windows suggest the Windows equivalent or running the app on Fly.io only.
- If I get stuck or something fails, ask me for the exact error message (a screenshot or copied text), and help me fix it before moving on.

READ THE INSTRUCTIONS FIRST
- Before giving steps, read the repository: README.md, .env.example, fly.toml.example and TERMS.md at https://github.com/searangebio/Searangebio-timebilling
- If you cannot open web pages, ask me to open the README on GitHub and paste its text to you.
- Follow the README's steps exactly. Use only the setting names, commands, file names and paths that appear in the README, .env.example or fly.toml.example. If anything in this prompt disagrees with the README, the README wins; tell me about the difference.

WHAT I WILL END UP WITH
- My own private web address, like https://their-name-billing.fly.dev, served over HTTPS.
- Only the Google accounts I list can sign in. Everyone else is turned away.
- My data lives on my own small server, and nightly encrypted backups go to my own Google Drive once I finish the one-time backup setup (steps 8, 10 and 14).

WHAT I WILL NEED (tell me this up front)
- A computer (Mac or Windows) and a Google account.
- A Fly.io account with a credit or debit card. Hosting costs roughly a few dollars a month: the default setup is one small always-on server ($3.69/month) plus 1 GB of storage ($0.15/month), about $3.84/month in Fly.io's lowest-priced regions. Fly.io's Free plan includes $5 of usage a month once a card is added, which can cover this; without a card, Fly.io stops machines after 5 minutes.
- Google sign-in setup is free. Nightly Google Drive backups use my existing Google storage.
- About 45 minutes.

WALK ME THROUGH THESE STEPS, IN THIS ORDER, MATCHING THE README
1. Get the code. The no-GitHub-experience way: on the GitHub page, click the green "Code" button, choose "Download ZIP", then unzip it and open a terminal in that folder. If you can run commands, you may instead use: git clone https://github.com/searangebio/Searangebio-timebilling.git searangebio-timebilling && cd searangebio-timebilling
2. Check Python. The README asks for Python 3.11 or newer. Have me check with "python3 --version" (Mac) or "py --version" (Windows). If it is missing or older, help me install it from https://www.python.org/downloads/. Python is only needed to try the app locally and to generate keys; the deployed app runs on Fly.io.
3. Optional local try-out, following the README's "Run it locally" section: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt, then cp .env.example .env, edit .env, then set -a; . ./.env; set +a and .venv/bin/gunicorn --bind 127.0.0.1:8080 wsgi:app, and open http://localhost:8080. Tell me this is optional; sign-in still needs the Google settings from step 6.
4. Create a Fly.io account at https://fly.io and install its command-line tool, flyctl: on Mac, "brew install flyctl", or on Mac/Linux "curl -L https://fly.io/install.sh | sh" (for Windows, use the Windows instructions in Fly.io's docs). Then "fly auth login", which opens my browser to sign in.
5. Choose an app name. It must be unique across all of Fly.io, lowercase letters, numbers and dashes, for example my-name-billing. My web address will be https://<app-name>.fly.dev. Then copy fly.toml.example to fly.toml and replace [your-unique-app-name] in both places (the app name and BASE_URL), and pick a region if I like (default iad). fly.toml is ignored by git, so my settings are not shared.
6. Create the Google sign-in settings (free, no billing account), following the README's "Google OAuth setup" section: in https://console.cloud.google.com/ create or pick a project; set up the OAuth consent screen (Internal for a Google Workspace organization, otherwise External, where I can stay in Testing mode and add myself as a test user; IMPORTANT: in Testing mode Google silently expires Drive backup access after 7 days, so after setup have me click Publish app on the consent screen so nightly backups keep working; for personal use no Google verification is needed, I just click through an unverified-app notice when connecting Drive. If I stay in Testing mode I must reconnect Drive every week); create an OAuth client ID of type "Web application"; add the authorized redirect URI https://<app-name>.fly.dev/auth/callback (my BASE_URL plus /auth/callback). To get nightly Drive backups (recommended), enable the Google Drive API and add the drive.file scope. Google shows a client ID and a client secret.
7. Create the server and its storage on Fly.io: fly apps create <app-name>, then fly volumes create billing_data --app <app-name> --region <region> --size 1
8. Generate my two secret keys, on my own computer, and save BACKUP_KEY in a password manager right away (if I lose it, backups cannot be read):
   SECRET_KEY:  python3 -c "import secrets;print(secrets.token_hex(32))"
   BACKUP_KEY:  python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
   (The README's Fly.io section shows the equivalent "openssl" commands; either is fine.)
9. Decide who may sign in: ALLOWED_EMAILS is a comma-separated list of Google account emails. Nobody else can get in.
10. Store the settings on Fly.io as secrets, typed into my own terminal (not into this chat):
    fly secrets set --app <app-name> SECRET_KEY="..." GOOGLE_CLIENT_ID="..." GOOGLE_CLIENT_SECRET="..." BACKUP_KEY="..." ALLOWED_EMAILS="you@example.com"
11. Deploy: fly deploy, then fly scale count 1 so exactly one machine runs (the database and nightly backups expect one). If fly deploy would create extra machines, keep it to one.
12. First sign-in: open https://<app-name>.fly.dev, click "Sign in with Google" with an allowed account, and read and accept the terms.
13. In the app, open the Settings tab and enter my business name, billing email, address, default rate, payment terms, invoice prefix, payment instructions and invoice footer.
14. Recommended, turn on nightly Google Drive backups (they do NOT start until I do this, and they need the BACKUP_KEY from step 10): in the app, the status badge at the bottom of the page links to /admin (or open https://<app-name>.fly.dev/admin). Click "Connect Google Drive" and approve, then "Back up now" and "Run restore test now"; both should report ok, and a "searangebio-timebilling Backups" folder appears in my Drive. Confirm the consent screen is published (step 6), and tell me to check the next morning that the top of the app says "Nightly backup: today".
15. Optional, Mercury: only if I bank with Mercury and want it. It is off by default. Start with the read-only option: a Read Only token from Mercury (Settings -> Tokens), set with fly secrets set MERCURY_API_TOKEN=... The "push as draft" option is a separate extra opt-in; only set it up if I ask.
16. Updating later: get the newer code (download the new ZIP or git pull), open a terminal in that folder, and run fly deploy again. My data stays on the Fly.io storage volume. Remind me to keep a backup before updating.

SAFETY RULES FOR YOU
- Never ask me to paste passwords, keys, tokens or client secrets into this chat. Have me type or paste secrets directly into my terminal or into Fly.io, and keep BACKUP_KEY in a password manager.
- Never put secrets into files that get shared, and never commit them to GitHub (.env and fly.toml are ignored by git; keep it that way).
- Before any step that costs money or creates paid resources (Fly.io sign-up, creating the app, storage or machines), tell me and wait for my OK.
- Don't turn on the Mercury integration unless I ask for it.

AT THE END
- Give me my web address, confirm I could sign in and accept the terms, tell me where my BACKUP_KEY is saved, and summarize how to back up and update.
- Remind me that the software is provided as is, with no warranty, under TERMS.md, and is not legal, tax or accounting advice.
```

## Stuck?

Ask a question or report a problem on [GitHub Issues](https://github.com/searangebio/Searangebio-timebilling/issues). This is a free, volunteer-run project, so there is no guaranteed response time. The software is provided as is; see [TERMS.md](TERMS.md).
