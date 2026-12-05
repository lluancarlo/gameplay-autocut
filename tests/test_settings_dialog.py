import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_file_menu_and_settings_take_over_the_tabs_widgets(app):
    from src.gui import MainWindow

    window = MainWindow()
    try:
        file_menu = window.menuBar().actions()[0].menu()
        assert [a.text().replace("&", "") for a in file_menu.actions() if a.text()] == ["Settings…", "Exit"]
        dialog = window.settings_dialog
        for widget in (window.analyze_tab.language_combo, window.analyze_tab.min_ai, window.shorts_tab.dest_edit,
                       window.upload_tab.client_button, window.upload_tab.connect_button,
                       window.upload_tab.signout_button, window.upload_tab.tags_edit):
            assert dialog.isAncestorOf(widget)
        dialog.prefix.setText("[TEST]")
        dialog.upper.setChecked(False)
        dialog.footer.setText("#a")
        defaults = window.upload_tab.defaults
        assert (defaults.title_prefix, defaults.title_uppercase, defaults.description_footer) == ("[TEST]", False, "#a")
    finally:
        window.prefs.values.update({"youtube/gta6/prefix": "[GTAVI]", "youtube/upper": True,
                                    "youtube/gta6/footer": "#GTA6 #GTAVI #Shorts"})
        window.close()


def test_gauge_text_turns_yellow_from_50_and_red_from_80():
    from src.gui import gauge_color

    assert [gauge_color(v) for v in (None, 0, 49.9)] == ["", "", ""]
    assert gauge_color(50) == gauge_color(79.9) == "#f5c518"
    assert gauge_color(80) == gauge_color(100) == "#ff4d4d"
