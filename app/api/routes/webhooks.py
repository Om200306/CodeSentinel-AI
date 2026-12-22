import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.github_app import GitHubWebhookAckResponse
from app.services.github_app_service import github_app_service

router = APIRouter(
    prefix="/webhooks",
    tags=["Webhooks"],
)


@router.post(
    "/github",
    response_model=GitHubWebhookAckResponse,
    status_code=status.HTTP_200_OK,
)
async def handle_github_webhook(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    x_github_event: Annotated[str | None, Header(alias="X-GitHub-Event")] = None,
    x_github_delivery: Annotated[str | None, Header(alias="X-GitHub-Delivery")] = None,
    x_hub_signature_256: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
):
    """Verify HMAC-SHA256 GitHub webhook signature and process installation/repo/PR events."""
    raw_body = await request.body()
    if not github_app_service.verify_webhook_signature(raw_body, x_hub_signature_256):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid GitHub webhook signature.",
        )

    if not github_app_service.record_webhook_delivery(x_github_delivery):
        return GitHubWebhookAckResponse(
            received=True,
            event=x_github_event or "unknown",
            delivery_id=x_github_delivery,
            status="duplicate_ignored",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON webhook payload.",
        ) from exc

    details = github_app_service.process_webhook_event(
        db,
        event=x_github_event or "",
        payload=payload if isinstance(payload, dict) else {},
    )
    return GitHubWebhookAckResponse(
        received=True,
        event=x_github_event or "unknown",
        delivery_id=x_github_delivery,
        status="processed" if details.get("handled") else "ignored",
        details=details,
    )
