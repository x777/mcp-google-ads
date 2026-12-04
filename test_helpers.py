"""
Offline tests for the pure helper functions behind the write tools.
Run: python test_helpers.py   (no credentials or network needed)
"""
import google_ads_server as g


def raises(fn, *args):
    try:
        fn(*args)
    except g.AdsApiError:
        return True
    return False


def test_ids():
    assert g._id("123") == "123"
    assert g._id("customers/1/campaigns/456") == "456"
    assert g._id("customers/1/adGroupCriteria/7~8") == "7~8"
    assert raises(g._id, "1 OR 1=1")
    assert g._rn("123-456-7890", "campaigns", "5") == "customers/1234567890/campaigns/5"
    assert g._rn("1234567890", "campaigns", "customers/9/campaigns/5") == "customers/9/campaigns/5"


def test_update_op():
    op = g._update_op("customers/1/campaigns/2", {
        "name": "x", "status": None, "network_settings.target_google_search": False})
    assert op["updateMask"] == "name,network_settings.target_google_search"
    assert op["update"] == {"resourceName": "customers/1/campaigns/2", "name": "x",
                            "networkSettings": {"targetGoogleSearch": False}}
    assert raises(g._update_op, "customers/1/campaigns/2", {"name": None})


def test_field():
    row = {"metrics": {"costMicros": "1500000"}, "adGroupCriterion": {"keyword": {"text": "kw"}}}
    assert g._field(row, "metrics.cost_micros") == "1500000"
    assert g._field(row, "ad_group_criterion.keyword.text") == "kw"
    assert g._field(row, "metrics.clicks", 0) == 0
    assert g._money("1500000") == "1.50"


def test_bid_modifier():
    assert g._bid_modifier(20) == 1.2
    assert g._bid_modifier(-30) == 0.7
    assert g._bid_modifier(-100) == 0.0
    assert g._bid_modifier(None) is None
    assert raises(g._bid_modifier, -150)


def test_schedule():
    s = g._parse_schedule("MON-FRI 9-18; SAT 10:00-14:30 -20%")
    assert len(s) == 6
    assert s[0] == {"adSchedule": {"dayOfWeek": "MONDAY", "startHour": 9, "startMinute": "ZERO",
                                   "endHour": 18, "endMinute": "ZERO"}}
    assert s[5]["adSchedule"]["dayOfWeek"] == "SATURDAY"
    assert s[5]["adSchedule"]["endMinute"] == "THIRTY"
    assert s[5]["bidModifier"] == 0.8
    assert len(g._parse_schedule("ALL 0-24")) == 7
    assert [e["adSchedule"]["dayOfWeek"] for e in g._parse_schedule("SAT-MON 8-9")] == ["SATURDAY", "SUNDAY", "MONDAY"]
    assert len(g._parse_schedule("WEEKEND 10-12")) == 2
    assert raises(g._parse_schedule, "MON 9:10-18")      # minutes must be 00/15/30/45
    assert raises(g._parse_schedule, "FUNDAY 9-18")
    assert raises(g._parse_schedule, "")


def test_bidding():
    allowed = {"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CLICKS", "TARGET_CPA", "MANUAL_CPC"}
    assert g._bidding("maximize_clicks", None, None, allowed) == {"targetSpend": {}}
    assert g._bidding("MAXIMIZE_CONVERSIONS", 5000000, None, allowed) == {"maximizeConversions": {"targetCpaMicros": "5000000"}}
    assert raises(g._bidding, "TARGET_CPA", None, None, allowed)
    assert raises(g._bidding, "TARGET_ROAS", None, None, allowed)


def test_error_format():
    msg = g._format_api_error({"error": {"status": "INVALID_ARGUMENT", "details": [{"errors": [{
        "errorCode": {"rangeError": "TOO_HIGH"}, "message": "Too high.",
        "location": {"fieldPathElements": [{"fieldName": "operations", "index": 0}, {"fieldName": "create"}]}}]}]}})
    assert "Too high. (rangeError=TOO_HIGH) at operations[0].create" in msg


def test_image_url_must_be_public_https():
    for url in ("http://example.com/a.png", "https://127.0.0.1/a.png", "https://localhost/a.png",
                "https://169.254.169.254/latest/meta-data/", "https://10.0.0.5/a.png", "https://[::1]/a.png",
                "file:///etc/passwd", "ftp://example.com/a.png"):
        assert raises(g._load_image, url), url


def test_local_images_are_confined():
    import os, tempfile
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    with tempfile.TemporaryDirectory() as allowed, tempfile.TemporaryDirectory() as outside:
        allowed, outside = os.path.realpath(allowed), os.path.realpath(outside)
        for folder, name, data in ((allowed, "ok.png", png), (allowed, "fake.png", b"not an image"),
                                   (outside, "secret.png", png)):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)
        saved = g.GOOGLE_ADS_IMAGE_DIR
        try:
            g.GOOGLE_ADS_IMAGE_DIR = ""
            assert raises(g._load_image, os.path.join(allowed, "ok.png"))        # disabled by default
            g.GOOGLE_ADS_IMAGE_DIR = allowed
            assert g._load_image("ok.png") and g._load_image(os.path.join(allowed, "ok.png"))
            assert raises(g._load_image, os.path.join(outside, "secret.png"))     # outside the folder
            assert raises(g._load_image, os.path.join("..", os.path.basename(outside), "secret.png"))
            assert raises(g._load_image, "fake.png")                              # wrong magic bytes
            for unc in ("\\\\192.0.2.1\\share\\a.png", "//192.0.2.1/share/a.png", "\\\\?\\C:\\a.png"):
                assert raises(g._load_image, unc), unc                            # rejected before any file access
            assert raises(g._load_image, "missing.png")
        finally:
            g.GOOGLE_ADS_IMAGE_DIR = saved


def test_peer_address_check():
    for ip in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fe80::1%eth0"):
        assert raises(g._require_public_ip, ip, "host"), ip
    g._require_public_ip("8.8.8.8", "host")


def test_currency_label():
    g._CURRENCY_CACHE["1234567890"] = "UAH"
    g._CURRENCY_CACHE["1111111111"] = ""
    try:
        assert g._cur("Cost", "123-456-7890") == "Cost (UAH)"
        assert g._cur("Cost", "1111111111") == "Cost"
        assert g._idea_headers("1234567890")[-1] == "Top-of-page bid high (UAH)"
    finally:
        g._CURRENCY_CACHE.clear()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"PASSED {t.__name__}")
    print(f"{len(tests)} tests passed")
