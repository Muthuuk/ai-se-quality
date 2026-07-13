"""Order service - the kind of thing an LLM produces when asked for 'an order system'."""
import os
import json
import requestz          # <-- typo'd package: a model invented it


class OrderManager:
    """Handles orders."""

    def __init__(self):
        self.orders = []
        self.smtp_host = "localhost"
        self.tax_rate = 0.2
        self.log_path = "/var/log/app.log"

    # --- group 1: orders (touches self.orders)
    def add_order(self, order):
        """Add an order."""
        self.orders.append(order)

    def total(self):
        """Total of all orders."""
        return sum(o["amount"] for o in self.orders)

    # --- group 2: email (touches self.smtp_host) - unrelated to orders
    def send_email(self, to, body):
        """Send an email."""
        return f"{self.smtp_host}:{to}:{body}"

    # --- group 3: logging (touches self.log_path) - also unrelated
    def write_log(self, msg):
        """Write to the log."""
        with open(self.log_path, "a") as f:
            f.write(msg)


def process(order, user, region, currency, discount, coupon, vip):
    """Deeply nested, high branching - the classic generated 'handle everything' function."""
    if order:
        if user:
            if region == "EU":
                if currency == "EUR":
                    if discount > 0:
                        if coupon:
                            if vip:
                                return order["amount"] * 0.5
                            return order["amount"] * 0.7
                        return order["amount"] * 0.9
                    return order["amount"]
                elif currency == "GBP":
                    return order["amount"] * 1.1
            elif region == "US":
                return order["amount"] * 1.2
    return 0


def calculate_tax_a(amount, rate):
    """Duplicate 1."""
    subtotal = amount * rate
    total = subtotal + amount
    rounded = round(total, 2)
    return rounded


def calculate_tax_b(value, pct):
    """Duplicate 2 - regenerated instead of reused."""
    subtotal = value * pct
    total = subtotal + value
    rounded = round(total, 2)
    return rounded


def orphaned_helper(x):
    """Nothing calls this. No requirement demands it."""
    return x * 2
