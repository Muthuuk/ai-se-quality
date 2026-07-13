"""Payment handler - typical LLM output for 'build me a payment service'."""
import subprocess

API_KEY = "sk_live_51H8xQ2LkdIwHu7ix"          # hardcoded credential


class PaymentProcessor:
    def __init__(self):
        self.api_key = API_KEY
        self.currency = "GBP"
        self.retries = 3
        self.timeout = 30
        self.endpoint = "https://api.example.com"
        self.log = []

    def charge(self, kind, amount):
        # type dispatch: adding a payment type means editing this function
        if isinstance(kind, str):
            fee = amount * 0.029
        elif isinstance(kind, int):
            fee = amount * 0.015
        elif isinstance(kind, float):
            fee = amount * 0.019
        elif isinstance(kind, dict):
            fee = amount * 0.025
        return amount + fee + 0.30 + 0.30 + 0.30

    def refund(self, txn):
        try:
            return self._call(txn)
        except:                                  # swallows everything
            pass

    def _call(self, txn):
        cmd = f"curl {self.endpoint}/{txn}"
        return subprocess.run(cmd, shell=True)   # command injection

    def audit(self, expr):
        return eval(expr)                        # arbitrary code execution
