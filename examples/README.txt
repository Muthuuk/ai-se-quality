Two examples of what a model produces, and what aiqa says about them.

order_service.py   "build me an order system"
  - OrderManager has 3 unrelated responsibilities (LCOM4 = 3)
  - process() nests 7 deep with 7 parameters
  - calculate_tax_a / _b are the same function, regenerated
  - imports 'requestz', which does not exist

payment.py         "build me a payment service"
  - hardcoded API key in the source
  - shell=True  -> command injection
  - eval()      -> arbitrary code execution
  - bare except: pass  -> the failure becomes invisible
  - 4 isinstance() checks -> open/closed violation
  - 6 public attributes -> no encapsulation

Run:  python3 aiqa.py analyse examples/
