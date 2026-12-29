# ShadowMail

Read your email without leaving a trace. ShadowMail runs on your own computer and shows your mailbox in the browser. It is read-only: it never sends, changes or deletes email, and opening an email here doesn't mark it as read.

**Status:** public beta.

## Install

You need Python 3 (developed on 3.14) and a mailbox with IMAP. There is nothing else to install.

1. Get the code and open its folder:
   ```bash
   git clone https://github.com/Amrit-D-V/shadowmail.git
   cd shadowmail
   ```
2. Make your settings file:
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
3. Create an app password. For Gmail, turn on 2-Step Verification, then make one at https://myaccount.google.com/apppasswords. Some work accounts don't allow this, and you should check your employer's policy before connecting one.
4. Put your address and the app password in `.env`:
   ```env
   EMAIL_ADDRESS=your_email@gmail.com
   EMAIL_APP_PASSWORD=your_16_character_app_password
   ```
5. Start it:
   ```bash
   python3 web_app.py
   ```

Then open http://127.0.0.1:8765. Press Ctrl+C in the terminal to stop it. Use `--port 8766` if that port is taken.

An app password gives full access to your mailbox, so keep `.env` private. ShadowMail only ever opens folders read-only. To cut off its access, delete the app password in your Google account.

## Good to know

- Searching from the Inbox covers all mail except Spam and Trash. In any other folder, it searches that folder.
- With a Gmail account, the Inbox starts on "People", which hides promotions, updates, social and forum mail using Gmail's own categories. Those can include receipts, bank alerts and sign-in codes; switch to "Everything" to see them. Nothing is moved or deleted.
- The page checks for new email every minute while it is visible.
- Outside images are off for every email until you tick "Show images in this email", because loading them can tell the sender you opened it.
- Trackers are removed from every email, even when you show images. These are hidden or 1-pixel images, and images from known tracking services. The email's header says how many were blocked and whose they were.
- Tracker blocking can't catch everything: an ordinary, visible picture can also have an address unique to you. To be sure the sender learns nothing, leave images off.

## Insights

These need one scan of your inbox, which you start from any Insights page. ShadowMail then checks for changes every 10 minutes while it runs.

- **Who has my email** maps every company and person who has written to you. Click one for its history and an evidence report with a privacy request letter.
- **Burner addresses** makes a separate `you+site-x7k2@gmail.com` address for each website, and warns you when someone else writes to it.
- **Timeline** shows your inbox as it was at any moment. Emails removed before the first scan can't be shown, and for deleted emails only the sender, subject and date are kept.
- **Trust score** (on every email) says how sure ShadowMail is that a sender is who they claim to be, and why. It uses your mail provider's own check, your history with the sender and signs of imitation. It is a guide, not a guarantee, and it does not check links or attachments.

Every email you open also has two reports, which need no scan:

- **Real sender** shows whether the sender is genuine, from your mail provider's checks (DMARC, DKIM and SPF), the reply address and encryption. Results that a sender wrote themselves are ignored.
- **Opened privately** lists what was kept from the sender when you opened the email. If you turn images on, it says what that gave away.

The index is `shadowmail.db`: senders, subjects, dates and who you have written to, never the text of emails. It stays on this computer, only your user account can read it, and "Delete this index" removes it.

## How the code is organised

| File | What it does |
|---|---|
| `web_app.py` | **Start here.** Starts the app and answers the page's requests |
| `email_client.py` | Reads your settings from `.env`, signs in to the mail server, decodes names and subjects |
| `mailbox_reader.py` | Lists folders and emails, searches, and fetches an email, always read-only |
| `message.py` | Turns one raw email into its details, attachments and a safe copy to show |
| `trackers.py` | Finds and removes hidden trackers |
| `checks.py` | Writes the "Real sender" and "Opened privately" reports |
| `insights.py` | The private index: who has your email, burner addresses, timeline and trust score |
| `web/index.html` | The page: layout, colours and the inbox |
| `web/insights.js`, `web/insights.css` | The Insights pages |
| `tests/` | Automatic checks, one file for each main part |

When you open an email: `web_app.py` gets the request, `mailbox_reader.py` fetches the email, `message.py` takes it apart, `trackers.py` removes the trackers, `checks.py` writes the two reports, and `web/index.html` shows the result.

## Tests

```bash
python3 -m unittest
```

## License

[MIT](LICENSE): use it, change it and share it, as long as you keep the copyright notice.
