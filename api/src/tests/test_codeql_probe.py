"""Temporary: shows how CodeQL reports a finding on a pull request. The next commit removes it."""


def is_ours(url: str) -> bool:
    return "serniacapital.com" in url


def test_probe():
    assert is_ours("https://serniacapital.com/a")
