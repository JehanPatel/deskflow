"""Unit tests for deskflow.coalescer."""

from deskflow.coalescer import coalesce_events, group_steps_by_context


def _click(ts: str, x: int, y: int, name: str = "Input", *, is_password: bool = False, window: str = "App - Login", process: str = "app") -> tuple[str, dict]:
    return (
        "event.click",
        {
            "timestamp": ts,
            "button": "left",
            "x": x,
            "y": y,
            "element": {
                "name": name,
                "control_type": "Edit",
                "is_password": is_password,
                "bounds": {"x": x - 10, "y": y - 10, "width": 200, "height": 30},
                "app_context": {"process_name": process, "window_title": window, "url": None},
                "selectors": [{"strategy": "automation_id", "value": f"txt{name}", "score": 0.95}],
            },
        },
    )


def _key(ch: str | None, key: str | None = None, *, is_password: bool = False, window: str = "App - Login", process: str = "app") -> tuple[str, dict]:
    return (
        "event.key",
        {
            "key": key or (ch.upper() if ch else ""),
            "char": None if is_password else ch,
            "is_password": is_password,
            "app_context": {"process_name": process, "window_title": window, "url": None},
        },
    )


def test_merges_keystrokes_and_applies_backspace() -> None:
    events = [
        _click("2027-01-01T10:00:00.000Z", 100, 100, "Email"),
        _key("a"),
        _key("d"),
        _key("m"),
        _key("x"),
        _key(None, "Backspace"),
        _key("i"),
        _key("n"),
        _key(None, "Enter"),
    ]
    steps = coalesce_events(events)
    assert [s.action for s in steps] == ["click", "type", "hotkey"]
    assert steps[1].value == "admin"
    assert steps[2].value == "enter"
    assert steps[1].is_secret is False


def test_masks_password_keystrokes() -> None:
    events = [
        _click("2027-01-01T10:00:00.000Z", 100, 150, "Password", is_password=True),
        _key("s", is_password=True),
        _key("e", is_password=True),
        _key("c", is_password=True),
    ]
    steps = coalesce_events(events)
    assert len(steps) == 2
    assert steps[0].is_secret is True
    assert steps[1].action == "type"
    assert steps[1].is_secret is True
    assert steps[1].value == ""
    assert "secret" in steps[1].description.lower()


def test_promotes_rapid_clicks_to_double_click() -> None:
    events = [
        _click("2027-01-01T10:00:00.000Z", 200, 200, "Invoice"),
        _click("2027-01-01T10:00:00.220Z", 202, 201, "Invoice"),
    ]
    steps = coalesce_events(events)
    assert len(steps) == 1
    assert steps[0].action == "double_click"


def test_drops_modifier_noise_and_middle_clicks() -> None:
    events = [
        _key(None, "Shift"),
        _key(None, "Control"),
        ("event.click", {"button": "middle", "x": 10, "y": 10, "element": {}}),
        _click("2027-01-01T10:00:01.000Z", 50, 50, "Save"),
    ]
    steps = coalesce_events(events)
    assert len(steps) == 1
    assert steps[0].action == "click"


def test_groups_consecutive_steps_by_window_context() -> None:
    events = [
        _click("2027-01-01T10:00:00.000Z", 100, 100, "User", window="Login", process="erp"),
        _click("2027-01-01T10:00:01.000Z", 100, 140, "OK", window="Login", process="erp"),
        _click("2027-01-01T10:00:02.000Z", 300, 200, "New", window="Dashboard", process="erp"),
        ("event.hotkey", {"keys": ["ctrl", "s"], "app_context": {"process_name": "erp", "window_title": "Dashboard"}}),
    ]
    steps = coalesce_events(events)
    groups = group_steps_by_context(steps)
    assert len(groups) == 2
    assert groups[0].app_context.window_title == "Login"
    assert len(groups[0].steps) == 2
    assert groups[1].app_context.window_title == "Dashboard"
    assert len(groups[1].steps) == 2
