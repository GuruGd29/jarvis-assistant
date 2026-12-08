"""Parcel watches (Canada Post) and alerts by email to the user's own Gmail. No browser, network or database.
The tracking numbers are made up (with valid check digits); the page text follows Canada Post's layout (Dec 2026).

  .venv/bin/python -m unittest tests.test_parcel
"""
import asyncio
import base64
import email
import unittest
from datetime import date
from unittest import mock

from jarvis import mail, sites, watches

PIN = "RR123456785CA"
NOT_FOUND_ROW = f"{PIN} We didn’t find an item associated with this number. Find out why.You can also edit this number."


class Numbers(unittest.TestCase):
    def test_tracking_numbers_in_what_the_user_types(self):
        self.assertEqual(watches.parcel_number(f"track my parcel {PIN.lower()} please"), PIN)
        self.assertEqual(watches.parcel_number("RR 12345678 5 CA"), PIN)
        self.assertEqual(watches.parcel_number("rr 123 456 785 ca"), PIN)
        self.assertEqual(watches.parcel_number("1234 5678 9012 3456"), "1234567890123456")
        self.assertIsNone(watches.parcel_number("bus to Chennai on Friday under 500"))
        self.assertIsNone(watches.parcel_number("RR123456785IN"))  # another country's post

    def test_check_digit(self):
        self.assertTrue(watches._s10_ok("12345678", "5"))
        self.assertTrue(watches._s10_ok("98765432", "6"))
        self.assertFalse(watches._s10_ok("12345678", "4"))

    def test_clean(self):
        p, day = watches.clean("parcel", {"number": " rr123456785ca ", "name": "Books", "email": True}, None)
        self.assertEqual((p, day), ({"number": PIN, "name": "Books", "email": True}, None))
        p, _ = watches.clean("parcel", {"number": PIN}, None)
        self.assertEqual(p["email"], False)
        for wrong in ["", "RR123456784CA", "hello", f"{PIN} and more"]:
            with self.assertRaises(ValueError, msg=wrong):
                watches.clean("parcel", {"number": wrong}, None)
        self.assertEqual(watches.title_for("parcel", {"number": PIN}), f"Parcel {PIN}")
        self.assertEqual(watches.title_for("parcel", {"number": PIN, "name": "Books"}), "Books")
        self.assertIsNotNone(watches.until_for("parcel", {}, None))

    def test_fill_needs_no_ai(self):
        with mock.patch("httpx.AsyncClient", side_effect=AssertionError("no AI for a tracking number")):
            form = asyncio.run(watches.fill(f"Canada Post {PIN}, email me when it's dispatched"))
        self.assertEqual(form["kind"], "parcel")
        self.assertEqual(form["params"], {"number": PIN, "name": "", "email": True})
        self.assertIsNone(form["day"])
        self.assertEqual(form["every"], 60)
        self.assertEqual(watches.form_from({"kind": "parcel"}, PIN, date(2026, 12, 9))["params"]["email"], False)


class Page(unittest.TestCase):
    def test_not_handed_over_yet(self):
        s = sites.parcel_status(PIN, NOT_FOUND_ROW, ["Item Details Expected delivery", NOT_FOUND_ROW], "")
        self.assertEqual(s["stage"], "waiting")

    def test_on_its_way(self):
        row = f"{PIN} Item accepted at the Post Office Dec. 10, 2026 Expected delivery: Not available"
        s = sites.parcel_status(PIN, row, ["Item Details Expected delivery", row], "")
        self.assertEqual(s["stage"], "moving")
        self.assertTrue(s["status"].startswith("Item accepted at the Post Office"))
        events = ["Dec. 12, 2026 3:40 pm MISSISSAUGA, ON Item in transit to destination country",
                  "Dec. 10, 2026 10:21 am TORONTO, ON Item accepted at the Post Office"]
        s = sites.parcel_status(PIN, None, ["Date Time Location Progress", *events], f"Tracking {PIN} ...")
        self.assertEqual((s["stage"], s["status"], s["events"]), ("moving", events[0], events))

    def test_delivered(self):
        events = ["Dec. 20, 2026 11:05 am CHENNAI Item delivered to the recipient",
                  "Dec. 10, 2026 10:21 am TORONTO, ON Item accepted at the Post Office"]
        self.assertEqual(sites.parcel_status(PIN, None, events, PIN)["stage"], "delivered")
        for not_yet in ["Item could not be delivered", "Out for delivery", "Item was not delivered",
                        "Notice card left; item undelivered", "Expected delivery Dec. 20"]:
            row = f"{PIN} {not_yet} Dec. 18, 2026"
            self.assertEqual(sites.parcel_status(PIN, row, [row], "")["stage"], "moving", not_yet)

    def test_a_page_without_the_parcel(self):
        with self.assertRaises(sites.PageChanged):
            sites.parcel_status(PIN, None, [], "Something else entirely")


class Alerts(unittest.TestCase):
    def watch(self, found=None):
        return {"kind": "parcel", "title": "Books", "params": {"number": PIN}, "found": found}

    def result(self, stage, status="Item accepted at the Post Office"):
        return {"ok": True, "stage": stage, "status": status, "met": stage != "waiting", "summary": status}

    def test_told_once_dispatched_and_once_delivered(self):
        self.assertEqual(watches.evaluate("parcel", {}, self.result("waiting"))["met"], False)
        self.assertFalse(watches._is_news(self.watch(), self.result("waiting"), None))
        self.assertTrue(watches._is_news(self.watch(), self.result("moving"), None))
        moving = {"text": "Item accepted", "stage": "moving"}
        self.assertFalse(watches._is_news(self.watch(moving), self.result("moving", "In transit"), None))
        self.assertTrue(watches._is_news(self.watch(moving), self.result("delivered"), None))
        self.assertFalse(watches._is_news(self.watch({"stage": "delivered"}), self.result("delivered"), None))
        self.assertTrue(watches._is_news(self.watch(), self.result("delivered"), None))  # found late: delivered

    def test_messages(self):
        self.assertEqual(watches.message(self.watch(), self.result("moving")),
                         ("Books is on its way", "Canada Post: Item accepted at the Post Office"))
        self.assertEqual(watches.message(self.watch(), self.result("delivered", "Delivered"))[0], "Books was delivered")


class EmailToSelf(unittest.TestCase):
    def service(self):
        s = mock.MagicMock()
        s.users().getProfile().execute.return_value = {"emailAddress": "me@example.com"}
        return s

    def test_from_and_to_are_the_users_own_address(self):
        s = self.service()
        self.assertEqual(mail.send_to_self("Books is on its way\r\nBcc: x@example.com", "Canada Post: accepted", s),
                         "me@example.com")
        raw = s.users().messages().send.call_args.kwargs["body"]["raw"]
        sent = email.message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertEqual((sent["From"], sent["To"], sent["Bcc"]), ("me@example.com", "me@example.com", None))
        self.assertEqual(sent["Subject"], "Books is on its way Bcc: x@example.com")
        self.assertIn("Canada Post: accepted", sent.get_payload())

    def test_needs_the_send_permission(self):
        creds = mock.Mock(scopes=["https://www.googleapis.com/auth/gmail.readonly"])
        with mock.patch.object(mail.calendars, "google_credentials", return_value=creds), \
                mock.patch.object(mail, "_service") as service:
            with self.assertRaises(PermissionError):
                mail.send_to_self("x", "y")
        service.assert_not_called()

    def test_watch_email_failure_is_told_in_the_app(self):
        with mock.patch.object(mail, "send_to_self", side_effect=PermissionError("sign in again")), \
                mock.patch("jarvis.web.notify.notify") as notify:
            watches.email_news({"id": 7, "title": "Books"}, ("Books is on its way", "Canada Post: x"), None)
        kind, title, body, data = notify.call_args.args
        self.assertEqual((kind, data), ("problems", {"url": "/#watches/7"}))
        self.assertIn("sign in again", body)


if __name__ == "__main__":
    unittest.main()
