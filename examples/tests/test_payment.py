"""What a model produces when you ask it for tests."""
from payment import PaymentProcessor


def test_charge():
    p = PaymentProcessor()
    result = p.charge("card", 100)          # no assertion: this test cannot fail


def test_refund():
    pass                                     # empty


def test_currency():
    p = PaymentProcessor()
    assert p.currency == "GBP"               # one real assertion
