"""score_desk.py on made-up results: no camera, no pictures, no models."""

import io
import unittest
from contextlib import redirect_stdout

import score_desk as sd

BURST = 5.0


def rows_for(steps, fps=5, change=6.0, hold=14.0, view="wide"):
    """Rows as record_desk writes them: (name, object, phone) steps, change-over then hold, all looked over."""
    rows, t, n = [], 0.0, 0
    for name, obj, phone in steps:
        for k in range(int((change + hold) * fps)):
            at = k / fps
            n += 1
            between = at < change + 2.0 or at >= change + hold - 1.0
            rows.append({"file": f"{view}/{name}-{n:05d}.jpg", "seconds": f"{t + at:.2f}", "step": name, "object": obj,
                         "phone": "unsure" if between else phone, "between": "yes" if between else "no", "checked": "yes"})
        t += change + hold
    return rows


def hits(*names):
    """A model that sees a phone on every picture of the named steps, change-over included."""
    return lambda r: r["step"] in names


class ReplayTests(unittest.TestCase):
    def test_three_of_five_at_the_idle_pace(self):
        rows = [{"seconds": f"{k / 5:.2f}"} for k in range(10)]
        on = sd.replay(rows, lambda r: True, BURST)
        # As in run_tracker: a check at 0.0 s at the idle pace, the next half a second later (0.6 s, the
        # first picture due), then five a second: the third hit, at 0.8 s, turns it on.
        self.assertEqual(on[:6], [False, False, False, False, True, True])

    def test_skipped_pictures_keep_the_last_check(self):
        rows = [{"seconds": f"{k / 5:.2f}", "hit": k == 4} for k in range(6)]
        seen = []

        def raw(r):
            seen.append(r["seconds"])
            return r["hit"]

        on = sd.replay(rows, raw, BURST)
        # A check every half second while nothing is seen: 0.6 s is the first picture due after 0.0 s, and
        # the next is not due before 1.1 s, so the phone at 0.8 s falls between two checks, as in the app.
        self.assertEqual(seen, ["0.00", "0.60"])
        self.assertEqual(on, [False] * 6)

    def test_two_clear_checks_turn_it_off(self):
        rows = [{"seconds": f"{k / 5:.2f}", "hit": k < 10} for k in range(20)]
        on = sd.replay(rows, lambda r: r["hit"], BURST)
        self.assertTrue(on[9])
        self.assertFalse(on[-1])

    def test_five_a_second_with_a_real_cameras_uneven_times(self):
        rows = [{"seconds": f"{k / 5 + (0.02 if k % 2 == 0 else 0):.2f}"} for k in range(50)]
        seen = []
        sd.replay(rows, lambda r: seen.append(r) or True, BURST)
        self.assertGreaterEqual(len(seen), 47)

    def test_first_hit_waits_out_the_idle_slot_as_the_worker_does(self):
        on = sd.replay([{"seconds": f"{k / 5:.2f}"} for k in range(10)], lambda r: True, BURST)
        self.assertEqual(on.index(True), 4)  # worker: checks at 0, 0.5 (here 0.6), then 0.2 later


class ScoreTests(unittest.TestCase):
    steps = [("phone-use", "phone", "yes"), ("pen", "pen", "no"), ("phone-ear", "phone", "yes"),
             ("wallet", "wallet", "no"), ("empty-hands", "none", "no"), ("typing", "none", "no")]

    def test_per_step_and_marks(self):
        rows = rows_for(self.steps)
        res = sd.score_pass(rows, {"shipped": hits("phone-use", "pen", "wallet"), "new": hits("phone-use", "phone-ear")}, BURST)
        by = {s.step: s for s in res}
        self.assertTrue(by["phone-use"].on_phone["shipped"] and by["phone-use"].on_phone["new"])
        self.assertFalse(by["phone-ear"].on_phone["shipped"])
        self.assertTrue(by["pen"].on_none["shipped"])
        self.assertFalse(by["pen"].on_none["new"])
        old, new = sd.tally(res, "shipped"), sd.tally(res, "new")
        self.assertEqual((old["phone steps noticed"], new["phone steps noticed"], old["phone steps"]), (1, 2, 2))
        self.assertEqual((old["other object steps set off"], new["other object steps set off"]), (2, 0))
        self.assertTrue(all(sd.marks(old, new).values()))

    def test_state_carries_over_but_the_change_over_clears_it(self):
        # The phone is seen through phone-use's change-over and hold only: by the time pen is scored the
        # reminder is off, so pen is quiet even though the state was never reset.
        rows = rows_for(self.steps[:2])
        res = sd.score_pass(rows, {"shipped": hits("phone-use"), "new": hits("phone-use")}, BURST)
        self.assertFalse({s.step: s for s in res}["pen"].on_none["new"])

    def test_phone_still_in_view_into_the_next_step_counts(self):
        rows = rows_for(self.steps[:2])
        late = lambda r: r["step"] == "phone-use" or float(r["seconds"]) < 20 + 9  # into pen's scored part
        res = sd.score_pass(rows, {"shipped": late, "new": hits("phone-use")}, BURST)
        pen = {s.step: s for s in res}["pen"]
        self.assertTrue(pen.on_none["shipped"])
        self.assertFalse(pen.on_none["new"])

    def test_unreviewed_and_unsure_pictures_do_not_count(self):
        rows = rows_for(self.steps[:2])
        for r in rows:
            if r["step"] == "pen":
                r["checked"] = "no"
        res = sd.score_pass(rows, {"shipped": hits("pen"), "new": hits("pen")}, BURST)
        pen = {s.step: s for s in res}["pen"]
        self.assertEqual((pen.scored_phone, pen.scored_none), (0, 0))
        self.assertEqual(sd.tally(res, "shipped")["other object steps"], 0)
        c = sd.counts(rows)
        self.assertEqual(c["not looked over"], 55)  # 20 s at 5 a second, less 9 s changing over or settling
        self.assertEqual(c["scored"] + c["changing over"] + c["not looked over"] + c["not sure"], c["pictures"])

    def test_a_phone_put_away_just_before_scoring_does_not_count_against_the_object(self):
        rows = rows_for(self.steps[:2])
        late = lambda r: r["step"] == "phone-use" or float(r["seconds"]) < 20 + 7.9  # pen is scored from 8.0
        pen = {s.step: s for s in sd.score_pass(rows, {"new": late}, BURST)}["pen"]
        self.assertFalse(pen.on_none["new"])

    def test_a_phone_seen_only_while_changing_over_is_not_noticed(self):
        rows = rows_for(self.steps[1:3])
        early = lambda r: r["step"] == "phone-ear" and float(r["seconds"]) < 20 + 7.9
        ear = {s.step: s for s in sd.score_pass(rows, {"new": early}, BURST)}["phone-ear"]
        self.assertFalse(ear.on_phone["new"])

    def test_nothing_looked_over_is_not_a_pass(self):
        rows = [dict(r, checked="no") for r in rows_for(self.steps)]
        res = sd.score_pass(rows, {"shipped": hits(), "new": hits("pen", "wallet")}, BURST)
        with redirect_stdout(io.StringIO()):
            self.assertFalse(sd.report("wide", rows, res, ["shipped", "new"]))

    def test_marks(self):
        base = {"phone steps noticed": 5, "other object steps set off": 3, "nothing held steps set off": 1}
        self.assertTrue(all(sd.marks(base, dict(base, **{"other object steps set off": 1})).values()))
        self.assertFalse(sd.marks(base, dict(base, **{"other object steps set off": 2}))["other objects, at most half of shipped's (none if shipped has one or none)"])
        one = dict(base, **{"other object steps set off": 1})
        self.assertFalse(all(sd.marks(one, one).values()))  # shipped one: the new set-up must have none
        self.assertFalse(all(sd.marks(base, dict(base, **{"phone steps noticed": 4})).values()))
        self.assertFalse(all(sd.marks(base, dict(base, **{"other object steps set off": 0, "nothing held steps set off": 2})).values()))


if __name__ == "__main__":
    unittest.main()
