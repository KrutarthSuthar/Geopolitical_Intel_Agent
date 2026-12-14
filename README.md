# Geopolitical Intelligence Daily — Windows

Local-first Python agent. Collects geopolitical news from GDELT and publisher RSS feeds, extracts article text, deduplicates, summarises using Ollama locally, and sends two HTML emails daily through Gmail SMTP.

## Reporting schedule (Asia/Kolkata)
- Morning email: 06:00; covers previous day 17:30 through current day 06:00.
- Evening email: 17:30; covers current day 06:00 through 17:30.

## Install
1. Install Python 3.12+ from https://www.python.org/downloads/windows/ (enable Add Python to PATH).
2. Install Ollama from https://ollama.com/download/windows.
3. Open PowerShell in this folder and run:
   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\install.ps1
   ```
4. The installer downloads `qwen3.5:4b`. It is a current compact model option in the Ollama library. With 16 GB RAM and CPU-only inference, start with 4B; close memory-heavy applications. If it is too slow, test a smaller model. Model speed depends on the exact i7 generation.
5. Copy `.env.example` to `.env` (the installer creates this automatically) and fill in your Gmail sender, app password and recipient.

## Gmail setup
Use a dedicated sender account if possible. Enable Google 2-Step Verification and create an App Password if Google makes the option available: https://myaccount.google.com/apppasswords. App Passwords are not offered for every account. Do not use your normal Google password. Google recommends OAuth where available. See https://support.google.com/mail/answer/185833 and https://developers.google.com/workspace/gmail/imap/imap-smtp.

## Test
```powershell
.\.venv\Scripts\python.exe main.py --edition morning --dry-run
.\.venv\Scripts\python.exe main.py --test-email
```
Dry-run writes an HTML/text preview to `output` and does not send. After email test succeeds, send a real test edition with:
```powershell
.\.venv\Scripts\python.exe main.py --edition morning --force
```

## Schedule
```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\install_tasks.ps1
```
This registers daily 06:00 and 17:30 tasks for the current Windows user, with StartWhenAvailable enabled. Inspect them with `taskschd.msc`. To remove:
```powershell
.\remove_tasks.ps1
```

Laptop must be powered on, awake, connected to the internet and able to reach Ollama. A shut-down laptop cannot run a scheduled task. Logs: `logs/agent.log`. Previews: `output/`. Change recipient in `.env` (`EMAIL_TO`) or `config/settings.yaml` (`email.recipient`). Edit sources in `config/sources.yaml`.

## Safeguards and limitations
- GDELT is a discovery index, not a guarantee of complete coverage. RSS feeds are best-effort.
- Some sites block extraction or paywall content. The email identifies whether it used extracted article text or an available excerpt.
- The model must use supplied text only, attribute claims, and avoid inventing details. Always verify material claims against the source.
- A 4B local model can be slower than cloud AI, especially on CPU-only laptops. The app processes up to 20 stories by default; reduce `report.max_stories` and `news.max_to_summarise` if runs take too long.
- Zero-cost means no paid APIs or subscriptions; it does not eliminate electricity, internet or hardware costs. Free services may change availability or limits.
