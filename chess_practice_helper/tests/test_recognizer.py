import selftest_recognizer


def test_recognizer_is_exact_on_synthetic_boards():
    s = selftest_recognizer.main()
    assert s["wrong"] == 0 and s["dot_bad"] == 0
    assert s["right"] >= 0.99 * s["total"]
