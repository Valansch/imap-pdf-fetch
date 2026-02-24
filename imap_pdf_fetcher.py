"""
IMAP PDF Attachment Fetcher

Connects to an IMAP mail server, monitors for new emails with PDF attachments,
downloads them to a specified folder. Can run once or block continuously.

All configuration via command-line arguments or environment variables.
No third-party dependencies required (stdlib only).
"""

import argparse
import email
import hashlib
import imaplib
import json
import os
import signal
import time
from email.header import decode_header
from pathlib import Path

# Module-level shutdown flag, set by signal handler
_shutdown = False


def parse_args():
    parser = argparse.ArgumentParser(
        description="Fetch PDF attachments from an IMAP mailbox.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Environment variables (used as fallbacks):\n"
            "  IMAP_HOST       IMAP server hostname\n"
            "  IMAP_PORT       IMAP server port (default: 993)\n"
            "  IMAP_USER       IMAP username\n"
            "  IMAP_PASS       IMAP password\n"
            "  IMAP_FOLDER     Mailbox folder to monitor (default: INBOX)\n"
            "  PDF_OUTPUT_DIR  Directory to save PDF attachments\n"
        ),
    )
    parser.add_argument("--host", default=os.environ.get("IMAP_HOST"),
                        help="IMAP server hostname (env: IMAP_HOST)")
    parser.add_argument("--port", type=int, default=None,
                        help="IMAP server port (env: IMAP_PORT, default: 993)")
    parser.add_argument("--user", default=os.environ.get("IMAP_USER"),
                        help="IMAP username (env: IMAP_USER)")
    parser.add_argument("--password", default=os.environ.get("IMAP_PASS"),
                        help="IMAP password (env: IMAP_PASS)")
    parser.add_argument("--folder", default=os.environ.get("IMAP_FOLDER", "INBOX"),
                        help="Mailbox folder to monitor (default: INBOX)")
    parser.add_argument("--output-dir", default=os.environ.get("PDF_OUTPUT_DIR"),
                        help="Directory to save PDFs (env: PDF_OUTPUT_DIR)")
    parser.add_argument("--blocking", action="store_true",
                        help="Run continuously, polling for new emails")
    parser.add_argument("--interval", type=int, default=30,
                        help="Polling interval in seconds when --blocking (default: 30)")

    args = parser.parse_args()

    # Resolve port default
    if args.port is None:
        env_port = os.environ.get("IMAP_PORT")
        args.port = int(env_port) if env_port else 993

    # Derive host from username domain if not provided (e.g. user@gmail.com → imap.gmail.com)
    if not args.host and args.user and "@" in args.user:
        domain = args.user.rsplit("@", 1)[1]
        args.host = f"imap.{domain}"
        print(f"[*] No host specified, using imap.{domain}")

    # Validate required fields
    missing = []
    if not args.host:
        missing.append("--host / IMAP_HOST (or use an email address as --user)")
    if not args.user:
        missing.append("--user / IMAP_USER")
    if not args.password:
        missing.append("--password / IMAP_PASS")
    if not args.output_dir:
        missing.append("--output-dir / PDF_OUTPUT_DIR")
    if missing:
        parser.error("Missing required arguments: " + ", ".join(missing))

    return args


def connect(host, port, user, password):
    """Establish an IMAP connection and log in."""
    mail = imaplib.IMAP4_SSL(host, port)
    mail.login(user, password)
    return mail


def decode_mime_words(s):
    """Decode a MIME-encoded header string into plain text."""
    if s is None:
        return ""
    decoded_parts = decode_header(s)
    parts = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            try:
                parts.append(part.decode(charset or "utf-8", errors="replace"))
            except (LookupError, UnicodeDecodeError):
                parts.append(part.decode("utf-8", errors="replace"))
        else:
            parts.append(part)
    return "".join(parts)


def safe_filename(name):
    """Sanitise a filename so it is safe on both macOS and Windows."""
    # Use only the basename to strip any directory components
    name = Path(name).name
    # Replace characters illegal on Windows
    for ch in r'<>:"/\|?*':
        name = name.replace(ch, "_")
    # Strip leading/trailing whitespace and dots (Windows restriction)
    name = name.strip(" .")
    # Guard against Windows reserved device names (CON, PRN, NUL, COM1, etc.)
    _RESERVED = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    stem = Path(name).stem.upper()
    if stem in _RESERVED:
        name = f"_{name}"
    return name or "attachment.pdf"


def unique_path(directory, filename):
    """Return a path in *directory* that doesn't collide with existing files."""
    dest = directory / filename
    if not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    counter = 1
    while counter < 20:
        candidate = directory / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


# -- State file helpers -------------------------------------------------------

STATE_FILENAME = ".last_seen_uid.json"


def load_last_uid():
    """Load the last-seen IMAP UID from the state file."""
    state_path = Path(STATE_FILENAME)
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            return int(data.get("last_uid", 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            print(f"[!] Corrupted state file {state_path}, starting fresh.")
    return 0


def save_last_uid(uid):
    """Persist the last-seen IMAP UID to disk."""
    state_path = Path(STATE_FILENAME)
    state_path.write_text(
        json.dumps({"last_uid": uid}) + "\n",
        encoding="utf-8",
    )


# -- Core logic ---------------------------------------------------------------


def fetch_pdf_attachments(mail, folder, output_dir):
    """Search for messages with PDF attachments and download them."""
    last_uid = load_last_uid()

    mail.select(folder)

    # Only look at messages newer than what we've already seen
    if last_uid > 0:
        search_range = f"{last_uid + 1}:*"
        status, data = mail.uid("search", None, f"UID {search_range}")
    else:
        status, data = mail.uid("search", None, "ALL")

    if status != "OK":
        print(f"[!] Search failed: {status}")
        return 0

    msg_uids = data[0].split()
    if not msg_uids:
        return 0

    # Filter out UIDs we've already processed (IMAP may return last_uid itself
    # when using uid+1:* and there are no newer messages)
    msg_uids = [u for u in msg_uids if int(u) > last_uid]
    if not msg_uids:
        return 0

    # Sort ascending so we process oldest first — ensures last_uid advances
    # monotonically and we never skip an older unseen email.
    msg_uids.sort(key=lambda u: int(u))

    saved = 0
    for uid in msg_uids:
        if _shutdown:
            print("[*] Interrupt received, stopping after last saved file.")
            break

        uid_int = int(uid)

        # Fetch full message by UID
        status, msg_data = mail.uid("fetch", uid, "(RFC822)")
        if status != "OK":
            print(f"[!] Failed to fetch message UID {uid.decode()}")
            continue

        raw_email = msg_data[0][1]
        msg = email.message_from_bytes(raw_email)

        message_id = (msg.get("Message-ID") or "").strip()
        subject = decode_mime_words(msg.get("Subject"))
        sender = decode_mime_words(msg.get("From"))

        has_pdf = False
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disp = str(part.get("Content-Disposition") or "")

            if content_type == "application/pdf" or (
                "attachment" in content_disp
                and (part.get_filename() or "").lower().endswith(".pdf")
            ):
                filename = decode_mime_words(part.get_filename())
                if not filename:
                    filename = "attachment.pdf"
                filename = safe_filename(filename)

                # Prepend short Message-ID hash for unique identification
                mid = message_id or uid.decode()
                prefix = hashlib.sha256(mid.encode()).hexdigest()[:8]
                filename = f"{prefix}_{filename}"

                payload = part.get_payload(decode=True)
                if payload is None:
                    continue

                dest = output_dir / filename
                if dest.exists():
                    print(f"[-] Skipped (duplicate): {dest.name}")
                    has_pdf = True
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload)
                print(f"[+] Saved: {dest.name}  (from: {sender}, subject: {subject})")
                saved += 1
                has_pdf = True

        # Update last seen UID after successfully processing this message
        if uid_int > last_uid:
            last_uid = uid_int
            save_last_uid(last_uid)

    return saved


def run_once(args):
    """Single pass: connect, fetch, disconnect."""
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"[*] Connecting to {args.host}:{args.port} as {args.user} ...")
    mail = connect(args.host, args.port, args.user, args.password)
    try:
        count = fetch_pdf_attachments(mail, args.folder, output_dir)
        print(f"[*] Done. {count} PDF(s) saved to {output_dir}")
    finally:
        try:
            mail.close()
        except Exception:
            pass
        mail.logout()


def run_blocking(args):
    """Poll continuously until interrupted."""
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    global _shutdown
    _shutdown = False

    def handle_signal(signum, frame):
        global _shutdown
        print("\n[*] Shutdown requested, aborting after current file ...")
        _shutdown = True

    signal.signal(signal.SIGINT, handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_signal)

    print(f"[*] Blocking mode — polling every {args.interval}s. Press Ctrl+C to stop.")

    while not _shutdown:
        try:
            mail = connect(args.host, args.port, args.user, args.password)
            count = fetch_pdf_attachments(mail, args.folder, output_dir)
            if count:
                print(f"[*] {count} PDF(s) saved to {output_dir}")
            try:
                mail.close()
            except Exception:
                pass
            mail.logout()
        except (imaplib.IMAP4.error, OSError) as exc:
            print(f"[!] Connection error: {exc}  — retrying in {args.interval}s")

        # Sleep in small increments so we can react to signals quickly
        for _ in range(args.interval):
            if _shutdown:
                break
            time.sleep(1)

    print("[*] Stopped.")


def main():
    args = parse_args()
    if args.blocking:
        run_blocking(args)
    else:
        run_once(args)


if __name__ == "__main__":
    main()
