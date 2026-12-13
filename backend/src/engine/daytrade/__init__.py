"""Day trading, step by step: setups, the entry trigger, the exit plan, the Time Machine's odds,
position sizing and the day-trading risk budget.

Ported from day-trader-skill (https://github.com/Jakeschincariol/day-trader-skill, commit
3d0f4ef, MIT, (c) 2026 Jake Schincariol; the licence is in docs/licenses/day-trader-skill.md).
The original is a set of standard-library tools for US equities that read Yahoo, Nasdaq Trader
and SEC data. What is kept is its arithmetic and its rules; what changes:

- the market is a parameter (`market.Market`): NSE by default (09:15 to 15:30 IST, 75 five-minute
  bars), the NYSE only so the parity tests can reproduce the original's published numbers;
- prices round to the instrument's own tick size, not to the cent;
- a short side as well as a long one (intraday shorts in cash, and futures);
- quantities in shares or whole lots, amounts in the account's currency;
- trading costs can be counted in the odds and in the loss at the stop;
- no data fetching and no files: every function is pure, and the app's own data layer feeds it.

Nothing here places an order. A setup is a match, not a buy; the Time Machine is a simulation
built from the instrument's own recent bars, not a prediction; and a stop is a plan, not a
guarantee.
"""
