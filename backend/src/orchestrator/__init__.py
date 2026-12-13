"""The Trading Day Orchestrator: one loop that runs the trading day while the app is up.

Every few seconds it works out where the day stands (pre-open, open, wind-down, after the close,
or shut) from the NSE calendar, and does that part of the day's work: during the session it
watches the day's setups, and later phases add the plan, the odds, the size, the risk gate and
the orders (docs/orchestrator.md). Every step it takes is written to the decision log with its
reason, which is what the Today screen and the reports show.

It is off until the operator turns it on (Settings > Operating values, or the Today screen), and
it only ever trades on paper until the live path is built. The safety layer stays above it: it
places nothing that the risk gate has not passed.
"""
