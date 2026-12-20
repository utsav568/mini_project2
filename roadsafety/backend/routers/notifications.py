"""
roadsafety/backend/routers/notifications.py
===========================================
Persistent alert and notification feed endpoints for control room operators,
drivers, hospitals, and citizens with real-time WebSocket fan-out.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Notification, User
from ..security import get_current_user, require_roles
from ..websocket_manager import ws_manager

router = APIRouter(prefix="/api/notifications", tags=["Notifications & Alerts"])


class NotificationCreate(BaseModel):
    recipient_role: Optional[str] = "All"
    recipient_id: Optional[str] = None
    event_type: str
    title: str
    message: str
    incident_id: Optional[str] = None


def _serialize_notification(n: Notification) -> dict:
    return {
        "id": n.id,
        "recipient_role": n.recipient_role,
        "recipient_id": n.recipient_id,
        "event_type": n.event_type,
        "title": n.title,
        "message": n.message,
        "incident_id": n.incident_id,
        "is_read": bool(n.is_read),
        "created_at": n.created_at.isoformat() if n.created_at else None,
    }


def _scope_query(query, role: Optional[str], recipient_id: Optional[str]):
    if role:
        query = query.filter(
            or_(Notification.recipient_role == role, Notification.recipient_role == "All")
        )
    if recipient_id:
        query = query.filter(
            or_(Notification.recipient_id == recipient_id, Notification.recipient_id.is_(None))
        )
    return query


@router.get("")
def list_notifications(
    role: Optional[str] = Query(None, description="Filter notifications targeting this role (plus All)"),
    recipient_id: Optional[str] = Query(None, description="Filter by recipient identifier"),
    unread_only: bool = Query(False, description="Return only unread notifications"),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """List persistent notifications ordered from newest to oldest."""
    query = _scope_query(db.query(Notification), role, recipient_id)
    if unread_only:
        query = query.filter(Notification.is_read == False)  # noqa: E712
    items = query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit).all()
    return {
        "count": len(items),
        "notifications": [_serialize_notification(n) for n in items],
    }


@router.get("/stats")
def get_notification_stats(db: Session = Depends(get_db)):
    """Return total, unread, and event-type distribution of stored notifications."""
    items = db.query(Notification).all()
    by_event = {}
    unread = 0
    for n in items:
        by_event[n.event_type] = by_event.get(n.event_type, 0) + 1
        if not n.is_read:
            unread += 1
    return {
        "total": len(items),
        "unread": unread,
        "read": len(items) - unread,
        "by_event_type": by_event,
    }


@router.delete("/{notification_id}")
def delete_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Delete a persistent notification by ID."""
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification not found")
    db.delete(notif)
    db.commit()
    return {"success": True, "deleted_id": notification_id}


@router.get("/unread-count")
def get_unread_count(
    role: Optional[str] = Query(None),
    recipient_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Return count of unread notifications for a given role or recipient."""
    query = _scope_query(db.query(Notification), role, recipient_id).filter(
        Notification.is_read == False  # noqa: E712
    )
    return {"unread_count": query.count(), "role": role, "recipient_id": recipient_id}


@router.post("")
async def create_notification(
    payload: NotificationCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin", "dispatcher"])),
):
    """Create and broadcast a persistent operational notification."""
    title = (payload.title or "").strip()
    message = (payload.message or "").strip()
    event_type = (payload.event_type or "").strip().upper()
    if not title or not message or not event_type:
        raise HTTPException(
            status_code=400,
            detail="event_type, title, and message are required",
        )

    notif = Notification(
        recipient_role=(payload.recipient_role or "All").strip(),
        recipient_id=payload.recipient_id.strip() if payload.recipient_id else None,
        event_type=event_type,
        title=title,
        message=message,
        incident_id=payload.incident_id,
        is_read=False,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)

    data = _serialize_notification(notif)
    await ws_manager.broadcast("NOTIFICATION_CREATED", {**data, "created_by": user.username})
    return data


@router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Mark a single notification as read."""
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification not found")
    notif.is_read = True
    db.commit()
    db.refresh(notif)
    return {"success": True, "notification": _serialize_notification(notif)}


@router.post("/read-all")
def mark_all_notifications_read(
    role: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Mark all unread notifications (optionally scoped to a role) as read."""
    target_role = role or user.role
    query = _scope_query(db.query(Notification), target_role, None).filter(
        Notification.is_read == False  # noqa: E712
    )
    updated = query.update({"is_read": True}, synchronize_session=False)
    db.commit()
    return {"success": True, "marked_read": int(updated), "role": target_role}
