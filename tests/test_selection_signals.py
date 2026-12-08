from har2load.selection_signals import session_review


def test_redirect_target_beyond_early_excluded_candidates_and_cookie_header_evidence():
    url = "https://example.invalid/start"
    entries = [{"request": {"url": url}, "response": {"status": 302, "headers": [
        {"name": "Location", "value": "/next"}, {"name": "Set-Cookie", "value": "SECRET=value"}]}}]
    entries.extend({"request": {"url": url.replace("start", "next"),
                                "headers": [{"name": "Cookie", "value": "SECRET=private"}]},
                    "response": {"status": 200}} for _ in range(7))
    result = session_review(entries, {6, 7})
    assert result["examples"] == [
        {"evidence": "redirect_target", "excluded_index": 0, "later_kept_index": 6},
        {"evidence": "cookie_name", "excluded_index": 0, "later_kept_index": 6}]
    assert result["scan_complete"] and "SECRET" not in repr(result)


def test_not_evidence_when_only_earlier_request_used_cookie_name():
    entries = [{"request": {"cookies": [{"name": "s"}]}},
               {"response": {"cookies": [{"name": "s"}]}}]
    assert session_review(entries, {0})["examples"] == []


def test_example_cap_and_scan_budget_are_independent():
    url = "https://example.invalid/"
    excluded = {"request": {"url": url}, "response": {"cookies": [{"name": "same"}]}}
    keep = {"request": {"url": url, "cookies": [{"name": "same"}]}}
    entries = [excluded] * 21 + [keep]
    result = session_review(entries, {21})
    assert result["examples_truncated"] and result["scan_complete"] and result["signal_count"] == 21
    over_budget = {"request": {"url": url}, "response": {"cookies": [{"name": "same"}] * 100001}}
    incomplete = session_review([over_budget, keep], {1})
    assert not incomplete["scan_complete"] and not incomplete["examples_truncated"]
