from app.media import media_url_allowed


def test_exact_playback_hosts_only():
    for host in ("v5-hl-mly-ov.zjcdn.com", "v5-dy-ov-experiment.zjcdn.com"):
        assert media_url_allowed(f"https://{host}/test")
        for url in (f"http://{host}/", f"https://{host}:8080/", f"https://sub.{host}/",
                    f"https://{host}.example.org/", f"https://user@{host}/", f"https://@{host}/"):
            assert not media_url_allowed(url)
    assert not media_url_allowed("https://other.zjcdn.com/test")
