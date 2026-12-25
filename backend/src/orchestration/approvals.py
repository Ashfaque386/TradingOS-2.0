"""ApprovalRequest lifecycle (Build Spec §7.3): a sign-off a person asks for and another decides.
`subject_type`/`subject_id`/`transition_type` are free-form strings the caller defines; today the
one caller is the orchestrator's go-live sign-off (src.orchestrator.go_live), which also judges
whether a decided request still allows live mode (the latest one only, not too old, and not
approved by the person who asked while "Ask a second person" is on).

Until December 2026 this module also answered "was this transition ever approved?" for the older
pipeline's strategy promotions (src.orchestration.transitions); that pipeline was retired, and an
any-approval-ever check would be the wrong rule for the go-live sign-off, so it went with it.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from src.models.approval_request import ApprovalRequest, ApprovalStatus
from src.notifications.dispatch import notify
from src.notifications.types import AlertLevel


async def create_approval_request(
    db: AsyncSession,
    *,
    subject_type: str,
    subject_id: str,
    transition_type: str,
    run_id: uuid.UUID | None = None,
    requested_by: str | None = None,
    reason: str | None = None,
) -> ApprovalRequest:
    request = ApprovalRequest(
        run_id=run_id,
        subject_type=subject_type,
        subject_id=subject_id,
        transition_type=transition_type,
        status=ApprovalStatus.PENDING,
        requested_by=requested_by,
        reason=reason,
    )
    db.add(request)
    await db.commit()
    await db.refresh(request)

    await notify(
        AlertLevel.SIGN_OFF,
        title=f"New sign-off item: {subject_type}",
        body=reason or f"{transition_type} for {subject_type} {subject_id} needs approval",
        details={
            "subject_type": subject_type,
            "subject_id": subject_id,
            "transition_type": transition_type,
        },
    )

    return request


async def decide_approval_request(
    db: AsyncSession,
    request_id: uuid.UUID,
    *,
    approve: bool,
    decided_by: str,
    reason: str | None = None,
) -> ApprovalRequest | None:
    request = await db.get(ApprovalRequest, request_id)
    if request is None or request.status != ApprovalStatus.PENDING:
        return None

    request.status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
    request.decided_by = decided_by
    request.decided_at = datetime.now(UTC)
    request.decision_reason = reason
    await db.commit()
    await db.refresh(request)
    return request
