import urllib.error

from scripts import load_check


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


def test_hit_reports_http_status(monkeypatch):
    monkeypatch.setattr(
        load_check.urllib.request,
        'urlopen',
        lambda *args, **kwargs: FakeResponse(),
    )

    status, elapsed = load_check.hit('https://example.test/health')

    assert status == 200
    assert elapsed >= 0


def test_hit_reports_http_error_status(monkeypatch):
    error = urllib.error.HTTPError(
        'https://example.test/health',
        503,
        'unavailable',
        hdrs=None,
        fp=None,
    )

    def raise_http_error(*args, **kwargs):
        raise error

    monkeypatch.setattr(load_check.urllib.request, 'urlopen', raise_http_error)

    status, _ = load_check.hit('https://example.test/health')

    assert status == 503


def test_main_rejects_invalid_url(capsys):
    assert load_check.main(['not-a-url']) == 2
    assert 'Usage:' in capsys.readouterr().out
