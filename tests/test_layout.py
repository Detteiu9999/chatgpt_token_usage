import unittest
from unittest.mock import Mock, patch

from app import Application


class LayoutTests(unittest.TestCase):
    def make_app(self, layout="horizontal", x=None, y=None):
        app = Application.__new__(Application)
        app.config = {"layout": layout, "x": x, "y": y}
        app.scale = 1
        app.root = Mock()
        app.root.winfo_y.return_value = 100
        app._outer = Mock()
        app._outer.winfo_reqheight.return_value = 280
        app.move_window = Mock()
        return app

    @patch("app.window_frame_size", return_value=(16, 39))
    @patch("app.monitor_work_area", return_value=(-1920, 0, 0, 1040))
    def test_bottom_placement_excludes_taskbar_and_native_title_bar(self, area, frame):
        app = self.make_app("horizontal-bottom")
        app.position()
        app.root.geometry.assert_called_once_with("1080x161")
        app.move_window.assert_called_once_with(-1120, 832)

    @patch("app.window_frame_size", return_value=(16, 39))
    @patch("app.monitor_work_area", return_value=(0, 40, 1000, 800))
    def test_saved_position_is_clamped_to_monitor_and_width_fits(self, area, frame):
        app = self.make_app(x=950, y=790)
        app.position()
        app.root.geometry.assert_called_once_with("984x161")
        app.move_window.assert_called_once_with(0, 600)

    @patch("app.window_frame_size", return_value=(16, 39))
    @patch("app.monitor_work_area", return_value=(0, 40, 1920, 1080))
    def test_saved_drag_position_is_preserved_on_restore(self, area, frame):
        app = self.make_app("horizontal-bottom", x=120, y=150)
        app.position()
        app.move_window.assert_called_once_with(120, 150)

    @patch("app.window_frame_size", return_value=(16, 39))
    @patch("app.monitor_work_area", return_value=(0, 0, 1920, 1080))
    def test_vertical_layout_uses_content_height(self, area, frame):
        app = self.make_app("vertical")
        app.position()
        app.root.geometry.assert_called_once_with("354x280")

    def test_switching_to_bottom_discards_saved_y_before_positioning(self):
        app = self.make_app(x=120, y=150)
        app.layout_var = Mock()
        app.layout_var.get.return_value = "horizontal-bottom"
        app.build_ui = Mock()
        app.position = Mock(side_effect=lambda: self.assertIsNone(app.config["y"]))
        app.persist = Mock()
        app.root.winfo_x.return_value = 120
        app.root.winfo_y.return_value = 713
        app.change_layout()
        app.build_ui.assert_called_once()
        app.position.assert_called_once()
        self.assertEqual(app.config, {"layout": "horizontal-bottom", "x": 120, "y": 713})
        app.persist.assert_called_once()

    def test_switching_provider_keeps_window_where_it_is(self):
        # Moved by the native title bar: the saved position is stale, the window's is current.
        app = self.make_app("vertical", x=10, y=20)
        app.config["provider"] = "codex"
        app.root.state.return_value = "normal"
        app.root.winfo_x.return_value = 640
        app.root.winfo_y.return_value = 300
        app.build_ui = Mock()
        app.position = Mock(side_effect=lambda: self.assertEqual((app.config["x"], app.config["y"]), (640, 300)))
        app.persist = Mock()
        app.wake_all = Mock()
        app.tray = None
        app.switch_provider()
        app.position.assert_called_once()
        self.assertEqual(app.config["provider"], "claude")


if __name__ == "__main__":
    unittest.main()
