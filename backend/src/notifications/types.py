"""Shared types for the notifications package (Build Spec §18). Kept
dependency-free (no DB/httpx imports) so every other module here -- and
the channel/inbound/outbound modules that import from it -- can share one
definition of "which channel" and "which alert level" without a cycle.
"""

from enum import StrEnum


class NotificationChannel(StrEnum):
    TELEGRAM = "telegram"
    DISCORD = "discord"
    SLACK = "slack"


class AlertLevel(StrEnum):
    """The closed set of alert levels a channel can subscribe to (the frontend's Settings >
    Notification Channels screen offers exactly these: lib/api.ts's ALERT_LEVELS). Not an
    open-ended list a module invents on its own.

    `ENGINE` is for the trading engine itself needing a person: a position nobody is watching, a
    price feed that has stopped, a stop-loss that fired, a futures roll or an expiry square-off
    that could not be done, a broker that refused the stored credentials, and the infrastructure
    alerts Prometheus raises through Alertmanager (src.orchestration.engine_alerts).

    `SCANNER` is the Screener's analytics (src.orchestration.screener_alerts): a stock entering a
    board's top N, or a watched stock's price reaching one of its order blocks. Never a trade, and
    never subscribed to unless the operator ticks it.

    The orchestrator's (src.orchestrator.alerts, Phase 5): `PLAN` the opening bell, the day's plan
    when the stocks are chosen, and NSE announcements about a watched stock; `TRADE` each paper
    entry and exit, a held exit, a move past the alert threshold, the flat-by reminder, and an
    announcement about a stock with a trade open; `REPORT` the daily and weekly reports;
    `APPROVAL` (Phase 7) a live order waiting for a person's yes, with the words that approve it,
    and one that expired unanswered.
    """

    KILL_SWITCH = "kill-switch"
    SIGN_OFF = "sign-off"
    GO_LIVE = "go-live"
    DAILY = "daily"
    ENGINE = "engine"
    SCANNER = "scanner"
    PLAN = "plan"
    TRADE = "trade"
    REPORT = "report"
    APPROVAL = "approval"
