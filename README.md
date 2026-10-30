# Paperstein 🧟

Paperstein is a hackathon project built for **Kiroween** — Kiro's Halloween
hackathon. Hand it an academic paper (think ML/AI papers with an attached code
repo) and Paperstein analyzes the paper with an LLM, forks the paper's
repository so the original is never touched, and fixes it up into something a
person can actually install, read, and run.

Research code is notoriously rough — a pile of body parts haphazardly stitched
together. Paperstein is the doctor that stitches the monster back into something
that lives.

## Stack

- **Backend:** Python 3.14, FastAPI, SQLModel, Postgres (served via Uvicorn).
- **Frontend:** TypeScript, Vite, Bun.
- **Infra:** Docker + Docker Compose (separate backend/frontend containers plus a
  Postgres `db` service).

See `.kiro/steering/` for the full project context, standards, and workflow.
