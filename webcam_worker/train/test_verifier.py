"""Checks of the second look's data rules (python -m unittest test_verifier, in .venv-train)."""

import unittest

from verifier import session_key


class SessionTests(unittest.TestCase):
    def test_a_training_picture_and_its_val3_partner_share_a_session(self):
        # One of the 133 pairs in the audit's v2 drop.csv: two frames of one Windows camera session, a second apart.
        self.assertEqual(session_key("held:hold-oghj8:WIN_20230625_14_20_25_Pro"),
                         session_key("held:hold-oghj8:WIN_20230625_14_20_23_Pro"))
        # The phone uploads with -826x-11ed- UUIDs are one session, and the "-N-" copy part is ignored.
        self.assertEqual(session_key("held:hold-oghj8:6263a3e2-8265-11ed-8ea1-0242ac1c000c"),
                         session_key("held:hold-oghj8:d282b6a8-8266-11ed-a160-0242ac1c000c"))
        self.assertEqual(session_key("held:hold-oghj8:WIN_20230625_14_19_57_Pro-2-"),
                         session_key("held:hold-oghj8:WIN_20230625_14_19_51_Pro"))
        self.assertEqual(session_key("syn-held:study-detection:make-card-wallet-6-of-28"),
                         session_key("wallet-iiyy3:make-card-wallet-12-of-28"))

    def test_other_sessions_and_plain_names_do_not_match(self):
        self.assertNotEqual(session_key("held:hold-oghj8:WIN_20230625_14_20_25_Pro"),
                            session_key("held:hold-oghj8:WIN_20230625_14_21_25_Pro"))
        for group in ("online-proctoring-system-x27ou:final-2:3", "coco:115942", "held:phoneinhand:image_3",
                      "held:hold-oghj8:1333", "wallet-iiyy3:maxresdefault-3-_jpg"):
            self.assertIsNone(session_key(group), group)


if __name__ == "__main__":
    unittest.main()
