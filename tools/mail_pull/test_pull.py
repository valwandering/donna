import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pull import (
    DEFAULT_CONFIG_PATH,
    ReadOnlyIMAPGuard,
    classify_message,
    collect_local_eml,
    fetch_imap_readonly,
    ingest_raw_messages,
    load_config,
    main,
    normalize_raw_email,
)


def _make_eml(
    subject: str,
    sender: str,
    body: str,
    message_id: str,
    content_type: str = "text/plain; charset=utf-8",
    date: str = "Wed, 09 Dec 2026 15:00:00 +0000",
) -> bytes:
    raw = (
        f"From: {sender}\r\n"
        "To: owner@example.com\r\n"
        f"Subject: {subject}\r\n"
        f"Message-ID: {message_id}\r\n"
        f"Date: {date}\r\n"
        "MIME-Version: 1.0\r\n"
        f"Content-Type: {content_type}\r\n"
        "\r\n"
        f"{body}\r\n"
    )
    return raw.encode("utf-8")


class FakeReadOnlyIMAP:
    def __init__(self, messages_by_uid: dict[str, bytes]) -> None:
        self.messages_by_uid = messages_by_uid
        self.calls: list[tuple] = []

    def login(self, user: str, password: str):
        self.calls.append(("login", user))
        return ("OK", [b"Logged in"])

    def select(self, mailbox: str = "INBOX", readonly: bool = False):
        self.calls.append(("select", mailbox, readonly))
        return ("OK", [b"1"])

    def uid(self, command: str, *args: str):
        self.calls.append(("uid", command, *args))
        if command.upper() == "SEARCH":
            uids = " ".join(self.messages_by_uid.keys()).encode("ascii")
            return ("OK", [uids])
        if command.upper() == "FETCH":
            uid = args[0]
            raw = self.messages_by_uid[uid]
            return ("OK", [(b"1 (BODY[] {123})", raw), b")"])
        return ("BAD", [])

    def store(self, *args):
        raise AssertionError("store should have been blocked by ReadOnlyIMAPGuard")

    def copy(self, *args):
        raise AssertionError("copy should have been blocked by ReadOnlyIMAPGuard")

    def expunge(self):
        raise AssertionError("expunge should have been blocked by ReadOnlyIMAPGuard")

    def close(self):
        self.calls.append(("close",))
        return ("OK", [])

    def logout(self):
        self.calls.append(("logout",))
        return ("OK", [])


class MailPullTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(DEFAULT_CONFIG_PATH)

    def test_all_six_rental_categories_classify_accurately(self) -> None:
        rules = self.config["categories"]
        cases = [
            ("pm@oakmgmt.com", "Monthly owner statement", "Trust account draw ready.", "property_manager"),
            ("alex@example.com", "Lease signing & security deposit", "Sent deposit via portal.", "tenant"),
            ("billing@acepainting.com", "Turn repair invoice #402", "Touch-up paint and re-key labor.", "contractor"),
            ("noreply@citywater.gov", "Utility service transfer", "Final meter reading scheduled.", "utility"),
            ("alerts@enphase.com", "Inverter monitoring offline", "Update new Wi-Fi password and SSID.", "solar_wifi"),
            ("clerk@county-court.gov", "Small claims filing & early termination", "Hearing notice.", "small_claims"),
        ]
        for sender, subject, body, expected in cases:
            cats = classify_message(sender, subject, body, [], rules)
            self.assertIn(expected, cats, f"Expected {expected} in {cats} for subject={subject!r}")

    def test_html_email_strips_tags_and_reply_chains(self) -> None:
        raw = _make_eml(
            subject="Contractor punch list quote",
            sender="jobs@handyman.example.com",
            body="<html><body><style>.x{}</style><p>Deep clean + HVAC filter: $340.</p><p>&gt; prior quote</p></body></html>",
            message_id="<html-01@example.com>",
            content_type="text/html; charset=utf-8",
        )
        item = normalize_raw_email(raw, source="local:html.eml", config=self.config)
        self.assertIn("Deep clean + HVAC filter: $340.", item.excerpt)
        self.assertNotIn("<html>", item.excerpt)
        self.assertNotIn("prior quote", item.excerpt)
        self.assertIn("contractor", item.categories)

    def test_local_eml_cli_normalization_and_cursor_deduplication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eml_dir = root / "eml_drop"
            inbox_dir = root / "inbox"
            state_file = root / ".state" / "mail_pull_cursor.json"
            eml_dir.mkdir(parents=True)

            (eml_dir / "01-solar.eml").write_bytes(
                _make_eml(
                    subject="Solar inverter monitoring offline - need new Wi-Fi password",
                    sender="support@enphase-solar.example.com",
                    body=(
                        "Gateway lost connection after move-out. Please share the new house "
                        "Wi-Fi password and SSID so solar telemetry reconnects.\n"
                        "> Quoted prior thread that should be stripped"
                    ),
                    message_id="<solar-001@example.com>",
                )
            )
            (eml_dir / "02-dispute.eml").write_bytes(
                _make_eml(
                    subject="Notice of vacating early and small claims demand schedule",
                    sender="pm@oakpropertymanagement.example.com",
                    body=(
                        "Prior tenant confirmed early termination surrender on Dec 5. "
                        "Preparing itemized deduction ledger and showing log for mitigation."
                    ),
                    message_id="<dispute-002@example.com>",
                )
            )

            # CLI --dry-run writes nothing
            rc_dry = main([
                "--local-dir", str(eml_dir),
                "--inbox-dir", str(inbox_dir),
                "--state-file", str(state_file),
                "--dry-run",
            ])
            self.assertEqual(rc_dry, 0)
            self.assertFalse(inbox_dir.exists())
            self.assertFalse(state_file.exists())

            # CLI real run writes 2 normalized Markdown items + cursor state
            rc_first = main([
                "--local-dir", str(eml_dir),
                "--inbox-dir", str(inbox_dir),
                "--state-file", str(state_file),
            ])
            self.assertEqual(rc_first, 0)
            self.assertTrue(state_file.exists())

            written_files = sorted(inbox_dir.glob("*.md"))
            self.assertEqual(len(written_files), 2)

            solar_md = next(f.read_text(encoding="utf-8") for f in written_files if "solar" in f.name)
            self.assertIn('"solar_wifi"', solar_md)
            self.assertNotIn("Quoted prior thread", solar_md)

            dispute_md = next(f.read_text(encoding="utf-8") for f in written_files if "vacating-early" in f.name)
            self.assertIn('"small_claims"', dispute_md)
            self.assertIn('"property_manager"', dispute_md)

            # Second run deduplicates via .state/mail_pull_cursor.json
            raw_items = collect_local_eml(eml_dir)
            second_run = ingest_raw_messages(
                raw_items=raw_items,
                config=self.config,
                inbox_dir=inbox_dir,
                state_file=state_file,
                dry_run=False,
            )
            self.assertEqual(second_run["ingested"], 0)
            self.assertEqual(second_run["skipped_duplicates"], 2)
            self.assertEqual(len(list(inbox_dir.glob("*.md"))), 2)

            cursor_data = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertIn("msgid:<solar-001@example.com>", cursor_data["seen_keys"])

    def test_readonly_imap_guard_blocks_all_mutations_and_uses_body_peek(self) -> None:
        fake = FakeReadOnlyIMAP({
            "101": _make_eml(
                subject="Electric utility service transfer confirmation",
                sender="alerts@grid-energy.example.com",
                body="Meter reading scheduled and account transfer active Dec 15.",
                message_id="<utility-101@example.com>",
            )
        })
        guard = ReadOnlyIMAPGuard(fake)

        with self.assertRaises(PermissionError):
            guard.select("INBOX", readonly=False)
        with self.assertRaises(PermissionError):
            guard.store("1", "+FLAGS", "\\Deleted")
        with self.assertRaises(PermissionError):
            guard.copy("1", "Archive")
        with self.assertRaises(PermissionError):
            guard.delete("Archive")
        with self.assertRaises(PermissionError):
            guard.expunge()
        with self.assertRaises(PermissionError):
            guard.append("INBOX", None, None, b"raw")
        with self.assertRaises(PermissionError):
            guard.uid("STORE", "101", "+FLAGS", "(\\Seen)")
        with self.assertRaises(PermissionError):
            guard.uid("COPY", "101", "Trash")
        with self.assertRaises(PermissionError):
            guard.uid("MOVE", "101", "Trash")
        with self.assertRaises(PermissionError):
            guard.uid("EXPUNGE", "101")
        with self.assertRaises(PermissionError):
            guard.uid("FETCH", "101", "(BODY[])")
        with self.assertRaises(PermissionError):
            guard.fetch("101", "(BODY[])")

        pulled = fetch_imap_readonly(self.config, imap_factory=lambda host, port: fake)
        self.assertEqual(len(pulled), 1)
        self.assertEqual(pulled[0][0], "imap:INBOX:uid-101")
        self.assertIn(("select", "INBOX", True), fake.calls)
        self.assertIn(("uid", "FETCH", "101", "(BODY.PEEK[])"), fake.calls)

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                fetch_imap_readonly(self.config)


if __name__ == "__main__":
    unittest.main()
