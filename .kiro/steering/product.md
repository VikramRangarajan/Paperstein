---
inclusion: always
---

# Product: Paperstein 🧟

Paperstein is a hackathon project built for **Kiroween** — Kiro's Halloween
hackathon. The theme is Frankenstein: taking something messy and stitched
together and bringing it to life, cleaned up.

## The idea

A user hands Paperstein an academic paper (think ML/AI papers with an attached
code repo). Paperstein then:

1. **Analyzes the paper with an LLM** to understand what the code is supposed to
   do and what the repository should contain.
2. **Forks the paper's repository** so the original is never touched.
3. **Fixes it up** — cleans the haphazard, half-working code into something a
   person can actually install, read, and run.

## Why "Paperstein"

Research code — especially for ML papers — is notoriously rough: a pile of
body parts haphazardly stitched together. Half-finished scripts, missing
dependencies, no setup instructions, dead code, and results you can't
reproduce. Paperstein is the doctor that stitches the monster back into
something that lives: a repo that installs cleanly, runs, and matches the paper.

## Core user flow

1. Submit a paper (and/or a link to its repository).
2. Paperstein analyzes the paper and the repo with an LLM.
3. Paperstein forks the repo and applies fixes (dependencies, structure, docs,
   runnable entry points, reproducibility).
4. The user gets back a cleaned-up fork they can inspect and run.

## Scope & spirit

This is a hackathon-scale project (Kiroween). Keep features small, the code
readable, and the scope tight. Favor clarity and simplicity over premature
optimization or elaborate abstractions. It is a demo of the idea, not a
production product.
