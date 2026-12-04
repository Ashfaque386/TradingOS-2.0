"""Before the first live session: what the app can check for itself (gap G10).

The first real session (docs/runbooks/first-session.md) needs the operator at the keyboard with
real accounts during market hours; nothing here replaces that. What can be checked beforehand is,
here, by the server, each with where to fix it: the keys, the live starting capital, the brokers'
tokens, a recent backup that is also off this machine, WAL archiving, the holiday calendar, the
kill switches, an alert channel a test alert has reached, and no strategy left trading by itself.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.security import get_signing_key_status
from src.data.backup_copy import read_copy_status
from src.data.nse_calendar import calendar_file_covers_year
from src.data.pg_backup import list_backups
from src.data.wal_archive import archive_problem, read_archive_status
from src.engine.paper_trading.market_hours import IST
from src.models.engine_alert_event import EngineAlertEvent
from src.models.kill_switch_state import KillSwitchState
from src.models.live_trading_subscription import LiveTradingSubscription
from src.notifications.alertmanager_config import TEST_ALERT_NAME
from src.notifications.channel_store import (
    NotificationChannelStoreError,
    get_notification_channel_store,
)
from src.notifications.types import AlertLevel, NotificationChannel
from src.security.key_custody import custody_of, key_fingerprint
from src.security.secrets_store import SecretsStoreError, get_secrets_store

BACKUP_MAX_AGE = timedelta(hours=24)
COPY_MAX_AGE = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Check:
    key: str
    label: str
    ok: bool
    detail: str
    # Where to put it right.
    where: str


async def readiness_checks(db: AsyncSession, *, now: datetime | None = None) -> list[Check]:
    moment = now or datetime.now(UTC)
    settings = get_settings()
    checks: list[Check] = []

    signing = await get_signing_key_status(db)
    checks.append(
        Check(
            "signing_key",
            "Login signing key is strong",
            signing.weakness is None,
            "Strong." if signing.weakness is None else f"It is weak: {signing.weakness}.",
            "Settings > Security",
        )
    )

    fingerprint = key_fingerprint()
    custody = await custody_of(db, fingerprint) if fingerprint else None
    checks.append(
        Check(
            "key_custody",
            "Encryption key is kept off this machine",
            custody is not None,
            f"Confirmed by {custody.confirmed_by}."
            if custody
            else (
                "Not confirmed yet."
                if fingerprint
                else "No encryption key is set: credentials cannot be saved."
            ),
            "Settings > Security",
        )
    )

    capital = settings.live_starting_capital
    checks.append(
        Check(
            "live_starting_capital",
            "Live starting capital is set",
            capital is not None,
            f"₹{capital:,.0f}." if capital is not None else "Not set: live equity is not measured.",
            "Settings > Operating values",
        )
    )

    try:
        store = get_secrets_store()
        tokens = {b: store.get_credentials(b) for b in ("zerodha", "upstox")}
    except SecretsStoreError:
        tokens = {"zerodha": None, "upstox": None}
    for broker, credentials in tokens.items():
        state = credentials.token_status if credentials else "not configured"
        checks.append(
            Check(
                f"broker_{broker}",
                f"{broker.capitalize()} is connected today",
                state == "valid",
                {
                    "valid": "Its token is current.",
                    "expired": "Its token has expired: sign in again (tokens end each morning).",
                    "never-connected": "Its keys are saved but it has never been signed in.",
                }.get(state, "Not configured."),
                "Settings > Brokers",
            )
        )

    backups = list_backups(Path(settings.postgres_backup_path))
    newest = next((b for b in backups if b.status == "ok"), None)
    recent = newest is not None and moment - newest.created_at <= BACKUP_MAX_AGE
    checks.append(
        Check(
            "backup_recent",
            "A database backup from the last 24 hours",
            recent,
            f"The newest is from {newest.created_at.astimezone(IST):%d %b %H:%M} IST."
            if newest
            else "There is no backup.",
            "Settings > System and backups > Back up now",
        )
    )

    copy_status = read_copy_status(
        Path(settings.backup_copy_path) if settings.backup_copy_path else None
    )
    copied = (
        settings.backup_copy_enabled == "on"
        and copy_status.finished_at is not None
        and moment - copy_status.finished_at <= COPY_MAX_AGE
        and not copy_status.problems
    )
    checks.append(
        Check(
            "backup_copied",
            "Backups are copied off this machine",
            copied,
            "The last copy pass was recent and clean."
            if copied
            else "No recent clean copy pass (check the copy folder and its setting).",
            "Settings > System and backups",
        )
    )

    if settings.wal_archive_path:
        problem = archive_problem(await read_archive_status(db), moment)
        archive_ok, archive_detail = problem is None, problem or "Keeping up."
    else:
        archive_ok, archive_detail = False, "Not configured in this deployment."
    checks.append(
        Check(
            "wal_archive",
            "WAL archiving is keeping up",
            archive_ok,
            archive_detail,
            "Settings > System and backups",
        )
    )

    today = moment.astimezone(IST).date()
    years = [today.year] + ([today.year + 1] if today.month == 12 else [])
    missing = [str(y) for y in years if not calendar_file_covers_year(y)]
    checks.append(
        Check(
            "holidays",
            "NSE holidays are in for " + " and ".join(str(y) for y in years),
            not missing,
            "In." if not missing else f"Missing for {', '.join(missing)}.",
            "Settings > NSE holidays",
        )
    )

    tripped = (
        (await db.execute(select(KillSwitchState.mode).where(KillSwitchState.tripped.is_(True))))
        .scalars()
        .all()
    )
    checks.append(
        Check(
            "kill_switches",
            "Kill switches are not tripped",
            not tripped,
            "Neither is tripped." if not tripped else f"Tripped: {', '.join(tripped)}.",
            "Risk",
        )
    )

    try:
        channel_store = get_notification_channel_store()
        engine_channels = [
            c.value
            for c in NotificationChannel
            if (config := channel_store.get_config(c)) is not None
            and config.receives(AlertLevel.ENGINE)
        ]
    except NotificationChannelStoreError:
        engine_channels = []
    delivered = (
        await db.execute(
            select(func.max(EngineAlertEvent.notified_at)).where(
                EngineAlertEvent.kind == TEST_ALERT_NAME
            )
        )
    ).scalar_one()
    checks.append(
        Check(
            "alerts",
            "A channel takes engine alerts and a test alert has reached it",
            bool(engine_channels) and delivered is not None,
            (
                f"{', '.join(engine_channels)}; a test alert went out "
                f"{delivered.astimezone(IST):%d %b %H:%M} IST."
                if engine_channels and delivered
                else (
                    "No channel takes engine alerts."
                    if not engine_channels
                    else "No test alert has made the round trip yet."
                )
            ),
            "Settings > Notification channels",
        )
    )

    autonomous = (
        await db.execute(
            select(func.count())
            .select_from(LiveTradingSubscription)
            .where(LiveTradingSubscription.autonomous_trading_enabled.is_(True))
        )
    ).scalar_one()
    checks.append(
        Check(
            "no_autonomous_trading",
            "No strategy trades live by itself during the first session",
            autonomous == 0,
            "None is switched on."
            if autonomous == 0
            else f"{autonomous} live subscription(s) have Live Autonomous Trading on.",
            "Live trading",
        )
    )
    return checks
