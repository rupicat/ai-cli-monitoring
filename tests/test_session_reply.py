"""Verify what fits in a completed reply preview."""
import unittest

from monitor_app.session_reply import fit_reply_preview, make_reply_preview, make_start_preview


class SessionReplyTest(unittest.TestCase):
    def test_preview_starts_at_reply_and_normalizes_markup_and_wrapping(self):
        self.assertEqual(make_reply_preview("# 첫 문장입니다.\n\n다음 문장입니다."),
                         "첫 문장입니다. 다음 문장입니다.")
        self.assertEqual(make_reply_preview(None), "")
        self.assertEqual(make_reply_preview("\x1b[31mDone.\x1b[0m"), "Done.")

    def test_start_preview_uses_the_first_visible_sentence(self):
        self.assertEqual(make_start_preview("# 먼저 확인할게요. 다음 단계도 확인할게요."), "먼저 확인할게요.")
        self.assertEqual(make_start_preview("Reading test.py first."), "Reading test.py first.")
        self.assertEqual(make_start_preview(None), "")

    def test_full_reply_on_two_lines_has_no_ellipsis(self):
        self.assertEqual(fit_reply_preview("First. Then.", 7, len), "First.\nThen.")

    def test_limited_reply_fits_two_lines_and_gets_one_ellipsis(self):
        preview = make_reply_preview("가" * 300)
        self.assertEqual(len(preview), 221)
        self.assertEqual(fit_reply_preview(preview, 8, len), "가" * 8 + "\n" + "가" * 7 + "…")
        self.assertEqual(fit_reply_preview("First. Second. Third.", 8, len), "First.\nSecond.…")
