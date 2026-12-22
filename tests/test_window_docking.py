"""Verify docking edges, linked placement and safe restoration of docking relations."""
import unittest

from monitor_app.window_docking import DockLink, align_linked, linked_group, normalize_links, snap_group, stack_limits


class WindowDockingTests(unittest.TestCase):
    def test_horizontal_and_vertical_edges_align(self):
        stationary = (300, 100, 100, 100)
        for candidate, expected, link in (
            ((408, 125, 80, 60), (400, 100, 80, 60), DockLink("claude", "codex", "horizontal")),
            ((210, 120, 80, 60), (220, 100, 80, 60), DockLink("codex", "claude", "horizontal")),
            ((330, 209, 80, 60), (300, 200, 80, 60), DockLink("claude", "codex", "vertical")),
            ((320, 30, 80, 60), (300, 40, 80, 60), DockLink("codex", "claude", "vertical")),
        ):
            with self.subTest(candidate=candidate):
                rects, links = snap_group({"claude": stationary, "codex": candidate}, (), "codex")
                self.assertEqual(rects, {"claude": stationary, "codex": expected})
                self.assertEqual(links, (link,))

    def test_moves_a_linked_group_without_moving_the_target(self):
        horizontal = DockLink("claude", "codex", "horizontal")
        rects = {"claude": (15, 0, 100, 60), "codex": (115, 0, 100, 60),
                 "antigravity": (220, 12, 100, 60)}
        snapped, links = snap_group(rects, (horizontal,), "claude")
        self.assertEqual(snapped, {"claude": (20, 12, 100, 60), "codex": (120, 12, 100, 60),
                                   "antigravity": (220, 12, 100, 60)})
        self.assertEqual(links, (horizontal, DockLink("codex", "antigravity", "horizontal")))
        self.assertEqual(linked_group(links, "antigravity"), set(rects))

    def test_ignores_corner_nearness_and_rejects_snap_that_overlaps_another_window(self):
        for antigravity, codex in (
            ((800, 400, 100, 100), (208, 202, 100, 100)),
            ((260, 70, 100, 50), (207, 145, 100, 100)),
        ):
            rects = {"claude": (100, 100, 100, 100), "antigravity": antigravity, "codex": codex}
            self.assertEqual(snap_group(rects, (), "codex"), (rects, ()))

    def test_aligns_restored_chain_from_any_anchor_after_a_resize(self):
        links = normalize_links([{"first": "claude", "second": "codex", "axis": "horizontal"},
                                 ["codex", "antigravity", "vertical"]])
        rects = {"claude": (0, 0, 105, 120), "codex": (10, 15, 80, 60),
                 "antigravity": (200, 220, 70, 100)}
        self.assertEqual(align_linked(rects, links, "antigravity"),
                         {"claude": (95, 160, 105, 120), "codex": (200, 160, 80, 60),
                          "antigravity": (200, 220, 70, 100)})

    def test_stacked_windows_use_the_room_the_others_leave(self):
        for wanted, resized, expected in (
            ((200, 300), None, [400, 500]),
            ((900, 200), None, [500, 350]),
            ((420, 420, 420), None, [233, 233, 233]),
            ((900, 400), 0, [600, 100]),  # the window below gives way down to the minimum
            ((250, 900), 1, [250, 450]),  # the window above keeps its height
        ):
            with self.subTest(wanted=wanted, resized=resized):
                self.assertEqual(stack_limits(wanted, 700, minimum=100, resized=resized), expected)

    def test_discard_invalid_links_and_cycles_from_saved_data(self):
        valid = DockLink("claude", "antigravity", "vertical")
        second = DockLink("antigravity", "codex", "horizontal")
        raw = [{"first": [], "second": "codex", "axis": "vertical"},
               {"first": "claude", "second": "codex", "axis": "diagonal"},
               ["codex", "codex", "horizontal"], valid,
               ["antigravity", "claude", "horizontal"], second, ["codex", "claude", "vertical"]]
        self.assertEqual(normalize_links(raw), (valid, second))
        self.assertEqual(normalize_links({"first": "claude"}), ())
