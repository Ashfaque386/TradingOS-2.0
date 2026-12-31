"""Trading rules under test (src.orchestrator.rule_tests), as plain code over years of one-minute
prices: `grid` lays the prices out by day and minute, `same_day` and `multi_day` find the entries,
`walk` ends them, `money` sizes and charges them, `judge` says whether a result is more than luck.

None of it trades: a rule that passes is shown to a person, and nothing here is read by the desk.
"""
