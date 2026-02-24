# IMAP PDF Fetcher

Connects to an IMAP mail server, fetches PDF attachments from emails, and saves them to a local directory. Can run as a one-shot command or poll continuously in blocking mode.

- **No third-party dependencies** — stdlib only (Python 3.7+)
- **Cross-platform** — works on macOS, Linux, and Windows
- **Resumable** — tracks the last seen email UID so it picks up where it left off
- **Safe shutdown** — Ctrl+C stops gracefully after the current file is saved

## Usage

```bash
python imap_pdf_fetcher.py \
  --user you@example.com \
  --password "your-password" \
  --output-dir ./out
```

The host is auto-derived from the email domain (e.g. `you@gmail.com` → `imap.gmail.com`), or specify it explicitly with `--host`.

### Blocking mode

Poll for new emails continuously:

```bash
python imap_pdf_fetcher.py \
  --user you@example.com \
  --password "your-password" \
  --output-dir ./out \
  --blocking \
  --interval 30
```

Press **Ctrl+C** to stop. The script finishes writing the current file and exits.

### All options

| Flag             | Env variable    | Default        | Description                          |
|------------------|-----------------|----------------|--------------------------------------|
| `--host`         | `IMAP_HOST`     | *(from user)*  | IMAP server hostname                 |
| `--port`         | `IMAP_PORT`     | `993`          | IMAP server port                     |
| `--user`         | `IMAP_USER`     | —              | IMAP username / email                |
| `--password`     | `IMAP_PASS`     | —              | IMAP password                        |
| `--folder`       | `IMAP_FOLDER`   | `INBOX`        | Mailbox folder to monitor            |
| `--output-dir`   | `PDF_OUTPUT_DIR`| —              | Directory to save PDFs               |
| `--blocking`     | —               | off            | Run continuously                     |
| `--interval`     | —               | `30`           | Polling interval in seconds          |

All flags fall back to environment variables, so you can configure via a `.env` file or system environment instead.

## How it works

1. Connects to the IMAP server over SSL.
2. Searches for emails newer than the last processed UID (stored in `.last_seen_uid.json`).
3. Downloads PDF attachments, prefixing each filename with a short hash of the email's `Message-ID` for uniqueness.
4. Skips files that already exist on disk.
5. Updates the last-seen UID after each email is processed.

## License

[MIT](LICENSE)
