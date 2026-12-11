"""An inbound TC Check email with no PDF gets no reply (2026-12-11).
Nearly all were spam bots; replying burned Resend sends and reputation.

    python3 -m unittest tests.test_no_pdf_silent
"""
import os
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["OFFER_OUTPUT_DIR"] = os.path.join(_TMP, "offers")
os.makedirs(os.environ["OFFER_OUTPUT_DIR"], exist_ok=True)
for _k in ("APIFY_API_TOKEN", "TWILIO_AUTH_TOKEN", "RESEND_API_KEY", "SENDGRID_API_KEY"):
    os.environ[_k] = ""

import app as app_module


class NoPdfSilentTest(unittest.TestCase):
    def test_no_pdf_email_is_dropped_without_reply(self):
        client = app_module.app.test_client()
        with mock.patch.object(app_module, "TC_CHECK_EMAIL_TOKEN", "tok"), \
             mock.patch.object(app_module, "junk_sender_reason", return_value=None), \
             mock.patch.object(app_module, "check_and_increment", return_value=True), \
             mock.patch.object(app_module, "send_html_email") as send, \
             mock.patch.object(app_module, "track_event") as track:
            r = client.post("/v1/tc/check/email/tok",
                            data={"from": "Spam Bot <bot123@gmail.com>", "subject": "SEO", "text": "hi"})
        self.assertEqual(r.status_code, 200)
        send.assert_not_called()
        track.assert_called_once_with("tc_check_email_rejected",
                                      metadata={"reason": "no_pdf", "sender": "bot123@gmail.com"})


if __name__ == "__main__":
    unittest.main()
