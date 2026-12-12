from spinzero.keymap import Action, lookup


def test_screen_keys_differ_by_view():
    assert lookup("KEY_5", "now") is Action.PLAY_PAUSE
    assert lookup("KEY_Z", "now") is Action.SEEK_BACK


def test_global_keys():
    for view in ("now",):
        assert lookup("KEY_7", view) is Action.VOL_DOWN
        assert lookup("KEY_8", view) is Action.VOL_UP
        assert lookup("KEY_3", view) is Action.PREV_SCREEN
        assert lookup("KEY_9", view) is Action.NEXT_SCREEN


def test_ctrl_r_reconnects_and_other_ctrl_keys_do_nothing():
    assert lookup("KEY_R", "now", ctrl=True) is Action.RECONNECT
    assert lookup("KEY_R", "now") is Action.REPEAT
    assert lookup("KEY_5", "now", ctrl=True) is None


def test_every_screen_has_a_help_page_that_fits():
    from spinzero.keymap import HELP_PAGES
    from spinzero.state import VIEWS

    assert set(HELP_PAGES) == set(VIEWS)
    for left, right in HELP_PAGES.values():
        assert len(left) <= 7 and len(right) <= 7  # 15 px rows between the status bar and the key bar
