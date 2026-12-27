from datetime import timedelta

from aigauge.models import SnapshotStatus
from aigauge.providers.claude import (
    CLAUDE_SCRAPE_URL,
    CLAUDE_USAGE_URL,
    ClaudeProvider,
    _build_snapshot,
)
from aigauge.webview.targets import VERIFY_TARGETS


def test_claude_scrape_loads_shell_before_opening_usage_menu():
    assert CLAUDE_USAGE_URL == "https://claude.ai/settings/usage"
    assert CLAUDE_SCRAPE_URL == "https://claude.ai/new"
    assert VERIFY_TARGETS["claude"][0] == CLAUDE_SCRAPE_URL


def test_claude_provider_starts_with_the_plain_app_shell(monkeypatch):
    captured = {}

    class FakeRunner:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def run(self, on_done):
            pass

    monkeypatch.setattr("aigauge.providers.claude.ScrapeRunner", FakeRunner)
    ClaudeProvider().refresh(lambda _snapshot: None)

    assert captured["url"] == CLAUDE_SCRAPE_URL


def test_claude_cloudflare_payload_is_auth_required():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Just a moment...",
            "body_text": "Verify you are human Cloudflare",
        }
    )

    assert snapshot.status == SnapshotStatus.AUTH_REQUIRED
    assert "security verification" in (snapshot.error or "")


def test_claude_usage_rows_ignore_cloudflare_chat_titles():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": {"percent": 5, "kind": "used", "reset_text": "6 min"},
            "weekly_all": {"percent": 26, "kind": "used", "reset_text": "Thu 9:59 AM"},
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "New chat Search Chats Projects Recents "
                "Cloudflare push model for local GitHub repos "
                "Plan usage limits Current session 5% used All models 26% used"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [metric.label for metric in snapshot.metrics] == ["Session", "Weekly"]


def test_claude_usage_rows_ignore_connectivity_chat_titles():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": {"percent": 5, "kind": "used", "reset_text": "6 min"},
            "weekly_all": {"percent": 26, "kind": "used", "reset_text": "Thu 9:59 AM"},
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "New chat Search Chats Projects Recents "
                "Can't reach Claude, check your connection and try again "
                "Plan usage limits Current session 5% used All models 26% used"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [metric.label for metric in snapshot.metrics] == ["Session", "Weekly"]


def test_claude_idle_usage_ignores_cloudflare_chat_titles():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "New chat Search Chats Projects Recents "
                "Just a moment debugging Cloudflare "
                "Plan usage limits Current session Resets when you next use this limit "
                "All models Resets when you next use this limit"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [(metric.label, metric.percent_used) for metric in snapshot.metrics] == [
        ("Session", 0.0),
        ("Weekly", 0.0),
    ]


def test_claude_logout_payload_is_auth_required():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": "https://claude.ai/logout",
            "body_text": "Loading...",
        }
    )

    assert snapshot.status == SnapshotStatus.AUTH_REQUIRED
    assert "Not signed in" in (snapshot.error or "")


def test_claude_signed_in_empty_usage_payload_is_idle_zero():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "New chat - Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "New chat Search Chats Projects Recents Plan usage limits "
                "Current session Resets when you next use this limit "
                "All models Resets when you next use this limit"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [
        (metric.label, metric.percent_used, metric.reset_label)
        for metric in snapshot.metrics
    ] == [
        ("Session", 0.0, "idle"),
        ("Weekly", 0.0, "idle"),
    ]
    assert all(metric.window is None for metric in snapshot.metrics)


def test_claude_new_session_keeps_weekly_usage_and_marks_idle_rows():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": {"percent": 0, "kind": "used", "reset_text": None},
            "weekly_all": {
                "percent": 2,
                "kind": "used",
                "reset_text": "Mon 5:59 PM",
            },
            "weekly_fable": {
                "percent": 0,
                "kind": "used",
                "reset_text": None,
            },
            "title": "New chat - Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "Plan usage limits Current session Starts when a message is sent "
                "0% used Weekly limits All models Resets Mon 5:59 PM 2% used "
                "Fable You haven’t used Fable yet 0% used"
            ),
        },
        show_fable=True,
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [
        (metric.label, metric.percent_used, metric.reset_label)
        for metric in snapshot.metrics
    ] == [
        ("Session", 0.0, "idle"),
        ("Weekly", 2.0, None),
        ("Fable", 0.0, "idle"),
    ]


def test_claude_usage_without_session_row_keeps_weekly_metric():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": {
                "percent": 21,
                "kind": "used",
                "reset_text": "Sunday 6:00 AM",
            },
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "Your usage Ultra This week 21% used",
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [(metric.label, metric.percent_used) for metric in snapshot.metrics] == [
        ("Weekly", 21.0),
    ]


def test_claude_weekly_cap_keeps_all_visible_usage_rows():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": {
                "percent": 8,
                "kind": "used",
                "reset_text": "Paused until your week resets",
            },
            "weekly_all": {
                "percent": 100,
                "kind": "used",
                "reset_text": "at 6:00 PM",
            },
            "weekly_fable": {
                "percent": 76,
                "kind": "used",
                "reset_text": "at 6:00 PM",
            },
            "title": "New chat - Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": (
                "Your usage Current session Paused until your week resets 8% used "
                "This week Resets at 6:00 PM 100% used "
                "Fable this week Resets at 6:00 PM 76% used"
            ),
        },
        show_fable=True,
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [(metric.label, metric.percent_used) for metric in snapshot.metrics] == [
        ("Session", 8.0),
        ("Weekly", 100.0),
        ("Fable", 76.0),
    ]
    assert snapshot.metrics[0].resets_at is None
    assert snapshot.metrics[0].note == "Paused until your week resets"


def test_claude_legacy_usage_url_can_still_be_idle_zero():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": "https://claude.ai/settings/usage",
            "body_text": (
                "Plan usage limits Current session Resets when you next use this limit "
                "All models Resets when you next use this limit"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert [(metric.label, metric.percent_used) for metric in snapshot.metrics] == [
        ("Session", 0.0),
        ("Weekly", 0.0),
    ]


def test_claude_partial_render_payload_is_layout_error():
    # Sidebar-only body (main usage pane hasn't populated yet) must NOT be
    # classified as idle — it should surface as an error so the provider
    # retries instead of showing a confident 0/0.
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "New chat Search Chats Projects Recents",
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "layout may have changed" in (snapshot.error or "")


def test_claude_redirect_to_new_without_usage_rows_is_not_success():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "New chat - Claude",
            "url": "https://claude.ai/new",
            "body_text": "New chat Search Chats Projects Recents",
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "layout may have changed" in (snapshot.error or "")


def test_claude_error_snapshot_does_not_persist_page_text():
    page_text = "private page text that must not appear in saved diagnostics"
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "New session - Claude",
            "url": "https://claude.ai/new",
            "body_text": page_text,
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "body_text" not in snapshot.raw
    assert page_text not in repr(snapshot.raw)


def test_claude_empty_usage_snapshot_can_be_rebuilt_without_page_text():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": "https://claude.ai/settings/usage",
            "body_text": (
                "Plan usage limits Current session Resets when you next use this limit "
                "All models Resets when you next use this limit"
            ),
        }
    )

    assert snapshot.status == SnapshotStatus.OK
    assert "body_text" not in snapshot.raw
    assert snapshot.raw["empty_usage_confirmed"] is True

    rebuilt = _build_snapshot(snapshot.raw)
    assert rebuilt.status == SnapshotStatus.OK
    assert [(metric.label, metric.percent_used) for metric in rebuilt.metrics] == [
        ("Session", 0.0),
        ("Weekly", 0.0),
    ]


def test_claude_usage_header_without_idle_rows_is_not_zero_usage():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "New chat - Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "New chat Your usage Current session This week",
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "layout may have changed" in (snapshot.error or "")


def test_claude_unparsed_usage_payload_still_reports_layout_error():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "Plan usage limits Current session 15% used",
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "layout may have changed" in (snapshot.error or "")


def test_claude_cant_reach_page_is_load_failure():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": None,
            "weekly_all": None,
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "Can't reach Claude Check your connection. Try again",
        }
    )

    assert snapshot.status == SnapshotStatus.ERROR
    assert "load failed" in (snapshot.error or "")


def test_claude_zero_weekly_usage_keeps_weekday_reset():
    snapshot = _build_snapshot(
        {
            "logged_out": False,
            "session": {"percent": 2, "kind": "used", "reset_text": "4 hr 58 min"},
            "weekly_all": {"percent": 0, "kind": "used", "reset_text": "Mon 6:00 PM"},
            "title": "Claude",
            "url": CLAUDE_USAGE_URL,
            "body_text": "Plan usage limits Current session 2% All models 0%",
        }
    )

    weekly = next(metric for metric in snapshot.metrics if metric.label == "Weekly")
    assert weekly.percent_used == 0
    assert weekly.resets_at is not None
    assert weekly.reset_label is None


def _max_plan_payload() -> dict:
    return {
        "logged_out": False,
        "session": {"percent": 18, "kind": "used", "reset_text": "3 hr 10 min"},
        "weekly_all": {"percent": 2, "kind": "used", "reset_text": "22 hr 0 min"},
        "weekly_fable": {"percent": 4, "kind": "used", "reset_text": "22 hr 0 min"},
        "title": "Claude",
        "url": CLAUDE_USAGE_URL,
        "body_text": (
            "Plan usage limits Max (5x) Current session 18% used "
            "Weekly limits All models 2% used Fable 4% used"
        ),
    }


def test_claude_fable_row_is_read_when_enabled():
    snapshot = _build_snapshot(_max_plan_payload(), show_fable=True)

    assert snapshot.status == SnapshotStatus.OK
    assert [metric.label for metric in snapshot.metrics] == [
        "Session",
        "Weekly",
        "Fable",
    ]
    fable = snapshot.metrics[2]
    assert fable.percent_used == 4
    assert fable.window == timedelta(days=7)


def test_claude_fable_row_is_ignored_when_disabled():
    snapshot = _build_snapshot(_max_plan_payload())

    assert snapshot.status == SnapshotStatus.OK
    assert [metric.label for metric in snapshot.metrics] == ["Session", "Weekly"]


def test_claude_fable_enabled_on_plan_without_the_row_is_not_an_error():
    payload = _max_plan_payload()
    payload["weekly_fable"] = None
    payload["body_text"] = (
        "Plan usage limits Current session 18% used All models 2% used"
    )

    snapshot = _build_snapshot(payload, show_fable=True)

    assert snapshot.status == SnapshotStatus.OK
    assert [metric.label for metric in snapshot.metrics] == ["Session", "Weekly"]


def test_claude_reading_over_100_logs_the_row_text(caplog):
    """A reading over 100% most likely means a page change: keep its row text."""
    raw = "This weekResets Monday 5:00 PMNow: day 4 of 732%"
    with caplog.at_level("WARNING", logger="aigauge.providers.claude"):
        snapshot = _build_snapshot(
            {
                "logged_out": False,
                "session": {"percent": 48, "kind": "unknown", "reset_text": None},
                "weekly_all": {
                    "percent": 732,
                    "kind": "unknown",
                    "reset_text": None,
                    "raw": raw,
                },
                "title": "Settings - Claude",
                "url": CLAUDE_USAGE_URL,
                "body_text": "Your usage Current session 48% This week 732%",
            },
        )

    assert [m.percent_used for m in snapshot.metrics] == [48.0, 732.0]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "key=weekly_all" in warnings[0] and raw in warnings[0]


def test_used_row_without_a_reset_time_logs_its_text_once(caplog, monkeypatch):
    """A used row always has a reset, so an unreadable one means a page change."""
    monkeypatch.setattr("aigauge.providers.claude._unread_resets_logged", {})

    def build(percent: int) -> None:
        _build_snapshot(
            {
                "logged_out": False,
                "session": {
                    "percent": percent,
                    "kind": "unknown",
                    "reset_text": None,
                    "raw": f"Current session Renews later {percent}%",
                },
                "weekly_all": {
                    "percent": 0, "kind": "unknown", "reset_text": None, "raw": "This week 0%",
                },
                "title": "Settings - Claude",
                "url": CLAUDE_USAGE_URL,
                "body_text": "Your usage",
            },
        )

    with caplog.at_level("WARNING", logger="aigauge.providers.claude"):
        build(17)
        build(18)

    messages = [r.getMessage() for r in caplog.records if "without a reset time" in r.getMessage()]
    assert len(messages) == 1
    assert "key=session" in messages[0] and "Renews later 17%" in messages[0]
