from aigauge.webview import profile as profile_module


class FakeSignal:
    def connect(self, slot):
        pass


class FakeCookieStore:
    cookieAdded = FakeSignal()
    cookieRemoved = FakeSignal()

    def loadAllCookies(self):
        pass


class FakeProfile:
    PersistentCookiesPolicy = profile_module.QWebEngineProfile.PersistentCookiesPolicy

    def __init__(self, name):
        self.name = name
        self.calls = []

    def cookieStore(self):
        return FakeCookieStore()

    def __getattr__(self, attr):
        if attr.startswith("set"):
            return lambda *args: self.calls.append((attr, args))
        raise AttributeError(attr)


def test_get_profile_requests_english_pages(monkeypatch):
    monkeypatch.setattr(profile_module, "QWebEngineProfile", FakeProfile)
    monkeypatch.setattr(profile_module, "_profiles", {})

    profile = profile_module.get_profile("codex")

    languages = [args[0] for attr, args in profile.calls if attr == "setHttpAcceptLanguage"]
    assert len(languages) == 1
    assert languages[0].startswith("en-US")
    assert profile_module.get_profile("codex") is profile


def test_claude_profile_user_agent_matches_embedded_chromium_major(monkeypatch):
    monkeypatch.setattr(profile_module, "QWebEngineProfile", FakeProfile)
    monkeypatch.setattr(profile_module, "_profiles", {})
    monkeypatch.setattr(profile_module, "_cookie_watchers", {})
    monkeypatch.setattr(
        profile_module, "qWebEngineChromiumVersion", lambda: "140.0.7339.264"
    )

    profile = profile_module.get_profile("claude-secondary")

    user_agent = next(
        args[0] for attr, args in profile.calls if attr == "setHttpUserAgent"
    )
    assert "Chrome/140.0.0.0" in user_agent


def test_other_provider_keeps_existing_user_agent(monkeypatch):
    monkeypatch.setattr(profile_module, "QWebEngineProfile", FakeProfile)
    monkeypatch.setattr(profile_module, "_profiles", {})
    monkeypatch.setattr(profile_module, "_cookie_watchers", {})
    monkeypatch.setattr(
        profile_module, "qWebEngineChromiumVersion", lambda: "140.0.7339.264"
    )

    profile = profile_module.get_profile("codex")

    user_agent = next(
        args[0] for attr, args in profile.calls if attr == "setHttpUserAgent"
    )
    assert user_agent == profile_module._REALISTIC_UA  # noqa: SLF001
