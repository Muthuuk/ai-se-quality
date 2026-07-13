# AI for Software Engineering Quality and Productivity — companion tools

Free, open companion to the book (Elsevier).
Two tools, both pure Python standard library: **no pip, no dependencies, no data leaves your machine.**

---

## 1. Design principles self-assessment

**→ [Open the checklist](https://muthuuk.github.io/ai-se-quality/)**

43 items: 18 software engineering design principles, 15 AI ethics principles, and the
10-question design and code review checklist.

Runs entirely in your browser. **Nothing is transmitted** — no server, no account, no
submission — so you can use it on confidential or proprietary systems. Export your own
report when you are done.

Each SE principle is tagged with what `aiqa` can measure for you:

- **MEASURED** — the tool reports on it directly
- **PARTIAL** — it detects patterns, not proof
- **JUDGEMENT** — it cannot see this. Only you can.

All 15 AI ethics principles are tagged *judgement*. Fairness cannot be read from an
abstract syntax tree.

**They are also tagged by lifecycle phase.** Ethics is not an end-of-project audit: each
principle carries the phase at which the obligation *originates*, and most cannot be
discharged retrospectively. **Nine of the fifteen originate in Requirements** — two thirds of
the ethical obligations of an AI system are incurred before a line of code is written. If
fairness was never defined in requirements, there is nothing to test for later. If
explainability was not architected, it cannot be added to a trained black box. If data
provenance was not recorded when the data was acquired, no audit can reconstruct it [1, 2].

---

## 2. `aiqa` — assess AI-generated code

```bash
python3 aiqa.py analyse src/
python3 aiqa.py analyse src/ --fail-on high      # CI gate: exit 1 on a violation
python3 aiqa.py analyse src/ --json report.json
```

Or in Colab, with nothing to install: **[open the notebook](aiqa_colab.ipynb)**.

### What it measures

| Principle | Measure |
|---|---|
| High cohesion | LCOM4, TCC |
| Low coupling | Efferent (Ce), Afferent (Ca), Instability |
| Simplicity (KISS) | Cyclomatic (McCabe), cognitive complexity |
| Modularity | size, nesting depth, parameter count |
| Encapsulation | public mutable state |
| Extensibility | open/closed: type-dispatch chains |
| Reliability | swallowed exceptions, bare `except` |
| Security by design | hardcoded secrets, `eval`, `shell=True` |
| Maintainability | Maintainability Index (Coleman) |
| Testability | test adequacy against the McCabe floor |

Plus the risks specific to generated code: **hallucinated imports**, **unreferenced code**,
**duplicated blocks**, **tests that assert nothing**.

### Testing quality

A function of cyclomatic complexity *CC* needs at least *CC* tests to exercise every
independent path (McCabe). So the project's total complexity is a **floor** on the tests
required — and it can be computed without running anything.

```
TESTING QUALITY
  3 test(s), 1 assertion(s) (0.3 per test)
  McCabe floor: 20 independent paths need 20 tests for full branch coverage
  Test adequacy: 0.15  (essentially untested)
  1 test(s) assert nothing
```

*A test with no assertion cannot fail.* It runs green and checks nothing.

### Effort: COCOMO II applied to AI-generated code

COCOMO II already prices code you did not write — its **reuse and adaptation model**.
AI-generated code is exactly that: it must be assessed, understood, integrated and
verified, and none of that is free.

```
AAF   = 0.4·DM + 0.3·CM + 0.3·IM
AAM   = [AA + AAF(1 + 0.02·SU·UNFM)] / 100
ESLOC = ASLOC × AAM
```

**Software Understanding (SU)** is rated by COCOMO on structure and self-descriptiveness —
which is what this tool has already measured. So SU is *computed from the code*, not guessed.
**Programmer unfamiliarity (UNFM)** is high by definition for code a model wrote.

The same 10,000 generated lines, differing only in structure:

| Code quality | SU | Equivalent SLOC | Effort (PM) | Saving |
|---|---|---|---|---|
| Excellent, documented | 20.2 | 1,590 | 4.9 | **86.8%** |
| Good | 27.3 | 2,572 | 8.3 | **77.5%** |
| Average | 32.2 | 3,610 | 12.1 | **67.4%** |
| Poor (low cohesion) | 37.8 | 5,254 | 18.2 | **50.7%** |
| Poor + heavy rework | 37.8 | 7,179 | 25.7 | **30.5%** |
| *Written from scratch* | — | 10,000 | 37.0 | *0%* |

The saving is real. It is not 90%, and **it collapses as structure degrades**.

---

## Try it

```bash
python3 aiqa.py analyse examples/
```

`examples/` holds what a model actually produces when asked for an order system and a
payment service. It compiles. It reads well. It has a hardcoded API key, `eval()`,
`shell=True`, a class with three unrelated responsibilities, and a test that asserts nothing.

---

## Honest limits

- **Python only.** The AST work is language-specific.
- **Structure, not correctness.** It cannot tell you the logic is wrong, only that the design is.
- **Not a security scanner.** Use a mature tool for that.
- **Scalability and performance efficiency are not measurable from source.** They are runtime
  properties, and the tool says so rather than pretending.

---

## References

1. Ramachandran, M. (2026) *Engineering Ethics of AI by Design: Principles, Practices, and
   Frameworks for Responsible Artificial Intelligence.* Springer.
   https://doi.org/10.1007/978-981-95-2909-4
2. Ramachandran, M. (2025) *AI Ethics by Design: Overview of AI Ethics and Integration of Ethics
   at the Design Phase of AI Models and Systems.* Udemy course, Forti5 Technologies UK.
   https://tinyurl.com/AI-Ethics-Design

---

MIT licence. Companion to *AI for Software Engineering Quality and Productivity*,
Ramachandran & Mnkandla (Elsevier).
