# day-trader-skill

`backend/src/engine/daytrade/` is ported from **day-trader-skill**,
https://github.com/Jakeschincariol/day-trader-skill, commit `3d0f4ef` (2026-10-20), read in full
on 2026-12-13. The fixtures in `backend/tests/fixtures/day_trader_skill/` are copied from its
`tests/fixtures/` unchanged, so the parity tests can reproduce its published numbers.

| Original file | Ported to | What was kept, what changed |
|---|---|---|
| `trader-timemachine/timemachine.py` | `timemachine.py` | the replays, the draws and their order, the history replay, the verdict; NSE session, ticks, a sell side, costs in R |
| `trader-entry/entry.py` | `entry.py` | the opening-range and level triggers and their states; a sell side; no Yahoo polling |
| `trader-exit/exit.py` | `exit_plan.py` | the stop and target rules and refusals; ticks, a sell side |
| `trader-budget/size.py` (plan mode) | `budget.py` | the sizing limits; lots, margin a unit, costs in the loss |
| `trader-risk/check.py` | `risk_budget.py` | the entry and exit rules; NSE ban period, price band and results day; no Alpaca format checks, no PDT guard |
| `trader-scanner/scan.py` (setup rules) | `setups.py` | the five daily setups and the opening-range hit |

Not ported: the Yahoo, Nasdaq Trader and SEC fetching, `trader-news`, `trader-analyst`,
`trader-pelosi` and `trader-broker` (its approve-only-the-checked-order rule is planned for the
live path).

## Licence

MIT License

Copyright (c) 2026 Jake Schincariol

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
