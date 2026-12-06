# Screener validation

Written by `backend/scripts/validate_screener.py` (gap V1; the plan is analysis section 2.12, the method is `docs/screener-method.md`). It replays kept sessions through the same `analyze` the live board runs, with the clock injected as each minute's cutoff, and measures what came after. **Analytics, not investment advice:** a positive result here says the score ranked moves in the past sessions, not that it will.

## Not run yet

There are no kept sessions to replay. Sessions come from live days (the Screener keeps each one after the close), from the first-day backfill (21 sessions), or from `python -m scripts.validate_screener download --sessions 60` with a broker connected. Then run `python -m scripts.validate_screener replay`. 60 sessions are needed for a result; fewer give a first look.
