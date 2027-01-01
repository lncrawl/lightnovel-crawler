from fastapi import APIRouter, Body, Security

from ...context import ctx
from ...dao import NotificationItem, User
from ...server.models import PutNotificationRequest, UpdateRequest
from ..security import ensure_user

# The root router
router = APIRouter()

_ITEMS = {str(item.value): item for item in NotificationItem}


@router.put(
    "/notifications",
    summary="Save user notification settings",
)
def put_notification_settings(
    user: User = Security(ensure_user), body: PutNotificationRequest = Body()
) -> bool:
    request = UpdateRequest(
        extra={
            "email_alerts": {
                _ITEMS[str(key)]: 1
                for key, is_enabled in body.email_alerts.items()
                if is_enabled and str(key) in _ITEMS
            }
        }
    )
    ctx.users.update(user.id, request)
    return True
