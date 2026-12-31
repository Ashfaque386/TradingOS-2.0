# IMPORTANT: every model module MUST be imported here.
#
# Alembic autogenerate (and Base.metadata.create_all) only sees tables whose
# model class has actually been imported into the Python process. A model
# defined in src/models/some_new_table.py that is never imported below is
# invisible to migrations — this exact defect class broke autogenerate in a
# prior build. When you add a new model module, add its import to this file
# in the SAME change, not as a follow-up.

from src.models.agent_binding import AgentBinding
from src.models.agent_config_version import AgentConfigVersion, ConfigVersionStatus
from src.models.agent_identity import AgentIdentity
from src.models.agent_to_agent_policy import AgentToAgentPolicy
from src.models.approval_request import ApprovalRequest, ApprovalStatus
from src.models.audit_log import AuditLog
from src.models.base import Base
from src.models.calendar_exclusion import CalendarExclusion
from src.models.chat_message import ChatMessage, ChatMessageRole
from src.models.chat_session import ChatSession
from src.models.company_fundamentals import CompanyFundamentals
from src.models.corporate_action import CorporateAction
from src.models.dataset_freshness_record import DatasetFreshnessRecord
from src.models.encryption_key_custody import EncryptionKeyCustody
from src.models.engine_alert_event import EngineAlertEvent
from src.models.equity_snapshot import EquitySnapshot
from src.models.fo_underlying import FoUnderlying
from src.models.heartbeat_log import HeartbeatLog, HeartbeatStatus
from src.models.instrument import Instrument
from src.models.investor_report import InvestorReport
from src.models.jwt_signing_key import JwtSigningKey
from src.models.kill_switch_state import KillSwitchState
from src.models.macro import MacroEvent, MacroIndicator
from src.models.market_data_provenance import MarketDataProvenance
from src.models.memory_settings import MemorySettings
from src.models.nse_daily_list import NseDailyList
from src.models.nse_holiday import NseHoliday
from src.models.nse_special_session import NseSpecialSession
from src.models.operator_setting import OperatorSetting
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_report import OrchestratorReport
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.playbook_backtest import PlaybookBacktest
from src.models.prompt_version import PromptVersion, PromptVersionStatus
from src.models.refresh_token import RefreshToken
from src.models.research import ResearchProposal, ResearchStudy
from src.models.risk_limit import RiskLimit, RiskLimitChangeRequest, RiskLimitChangeStatus
from src.models.rule_test import RuleTest
from src.models.scheduled_job_override import ScheduledJobOverride
from src.models.scheduled_job_run import ScheduledJobRun, ScheduledJobRunStatus
from src.models.screener_journal import JournalEntry, ScreenerWatch
from src.models.trusted_device import TrustedDevice
from src.models.user import User

__all__ = [
    "AgentBinding",
    "AgentConfigVersion",
    "AgentIdentity",
    "AgentToAgentPolicy",
    "ApprovalRequest",
    "ApprovalStatus",
    "AuditLog",
    "Base",
    "CalendarExclusion",
    "ChatMessage",
    "ChatMessageRole",
    "ChatSession",
    "ConfigVersionStatus",
    "CorporateAction",
    "DatasetFreshnessRecord",
    "HeartbeatLog",
    "HeartbeatStatus",
    "Instrument",
    "CompanyFundamentals",
    "EncryptionKeyCustody",
    "EngineAlertEvent",
    "EquitySnapshot",
    "FoUnderlying",
    "JournalEntry",
    "KillSwitchState",
    "InvestorReport",
    "JwtSigningKey",
    "MarketDataProvenance",
    "MemorySettings",
    "MacroEvent",
    "MacroIndicator",
    "NseDailyList",
    "NseHoliday",
    "NseSpecialSession",
    "OperatorSetting",
    "OrchestratorDecision",
    "OrchestratorLiveOrder",
    "OrchestratorReport",
    "OrchestratorTrade",
    "ResearchProposal",
    "ResearchStudy",
    "PlaybookBacktest",
    "PromptVersion",
    "PromptVersionStatus",
    "RefreshToken",
    "RiskLimit",
    "RiskLimitChangeRequest",
    "RiskLimitChangeStatus",
    "RuleTest",
    "ScheduledJobOverride",
    "ScheduledJobRun",
    "ScheduledJobRunStatus",
    "ScreenerWatch",
    "TrustedDevice",
    "User",
]
