# Alcovia Tool Layer

A small FastAPI service implementing the eight assistant tools against the supplied synthetic JSON data.

## Run

Python 3.10+:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Open `http://127.0.0.1:8000/docs`. Run tests with `python -m unittest discover -s tests -v`.

## Data observations and decisions

- The dataset's authoritative clock is `data/meta.json` (2026-12-21T10:00:00+05:30); no system clock is used for session classification or scheduling decisions.
- Source records contain malformed/variant dates, a lower-case student ID in one progress row, a duplicate session ID (S057), a scheduled session already in the past, and a future session marked cancelled. Progress parsing accepts ISO and DD/MM/YYYY; malformed/mismatched rows are omitted. Duplicate session IDs are not guessed during actions.
- Session results expose only the family-facing summary, never `internal_note`. Cancelled sessions are excluded from upcoming results. Session times are compared as timezone-aware instants.
- FAQ entries contain conflicting rescheduling policies. The tool layer applies the safer interpretation (24-hour notice and no more than two reschedules/month) and ranks matching FAQ versions by relevance and update date. Internal FAQs are coach-only.
- Authorization is checked against the corresponding source relationship on every student-scoped request. The request identity is treated as app-authenticated input as specified by the assignment; production deployment must bind it to verified authentication middleware rather than trust arbitrary client-supplied identities.
- Actions append JSON Lines to `actions_log.jsonl`; reschedules also update `data/sessions.json`. No action sends messages. `POST /reset` restores snapshots from `data/original/` and clears the log.

The service intentionally favours refusal over guessing where source records are ambiguous. It is a take-home implementation using local JSON persistence, not a production multi-process database.
