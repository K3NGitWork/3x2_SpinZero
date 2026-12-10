from spinzero.keymap import Action, lookup


def test_screen_keys_differ_by_view():
    assert lookup("KEY_5", "now") is Action.PLAY_PAUSE
    assert lookup("KEY_5", "ha") is Action.ENTITY_RUN
    assert lookup("KEY_Z", "now") is Action.SEEK_BACK
    assert lookup("KEY_Z", "ha") is Action.PAGE_PREV


def test_global_keys():
    for view in ("now", "ha"):
        assert lookup("KEY_7", view) is Action.VOL_DOWN
        assert lookup("KEY_8", view) is Action.VOL_UP
        assert lookup("KEY_3", view) is Action.PREV_SCREEN
        assert lookup("KEY_9", view) is Action.NEXT_SCREEN


def test_ctrl_r_reconnects_and_other_ctrl_keys_do_nothing():
    assert lookup("KEY_R", "now", ctrl=True) is Action.RECONNECT
    assert lookup("KEY_R", "now") is Action.REPEAT
    assert lookup("KEY_5", "now", ctrl=True) is None
