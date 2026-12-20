"""
roadsafety/backend/routers/contacts.py
======================================
Regional emergency helpline and quick-dial directory router for citizens,
control room dispatchers, and responders.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..models import User
from ..security import require_roles

router = APIRouter(prefix="/api/contacts", tags=["Emergency Contacts"])

_contacts_store: List[dict] = [
    {"id": 1, "name": "National Emergency Helpline", "number": "112", "category": "Emergency", "region": "All India", "is_24x7": True},
    {"id": 2, "name": "CATS Ambulance Service", "number": "102", "category": "Medical", "region": "Delhi NCR", "is_24x7": True},
    {"id": 3, "name": "Delhi Fire Service", "number": "101", "category": "Fire", "region": "Delhi NCR", "is_24x7": True},
    {"id": 4, "name": "Delhi Police Control Room", "number": "100", "category": "Police", "region": "Delhi NCR", "is_24x7": True},
    {"id": 5, "name": "National Highway Helpline (NHAI)", "number": "1033", "category": "Highway", "region": "All India", "is_24x7": True},
    {"id": 6, "name": "Road Accident Trauma Desk", "number": "108", "category": "Medical", "region": "Delhi NCR", "is_24x7": True},
]
_next_id = 7


@router.get("/categories")
def list_contact_categories():
    """Return distinct emergency contact categories."""
    categories = sorted({c["category"] for c in _contacts_store})
    return {"count": len(categories), "categories": categories}


@router.get("")
def list_contacts(
    category: Optional[str] = Query(None),
    region: Optional[str] = Query(None),
):
    """List emergency helplines with optional category or region filters."""
    items = list(_contacts_store)
    if category:
        items = [c for c in items if c["category"].lower() == category.strip().lower()]
    if region:
        items = [c for c in items if region.strip().lower() in c["region"].lower()]
    return {"count": len(items), "contacts": items}


class ContactCreate(BaseModel):
    name: str
    number: str
    category: str = "Emergency"
    region: str = "Delhi NCR"
    is_24x7: bool = True


@router.post("")
def add_contact(
    payload: ContactCreate,
    admin: User = Depends(require_roles(["SUPER_ADMIN", "CONTROL_ROOM_OPERATOR", "admin"])),
):
    """Register a custom regional emergency contact entry."""
    global _next_id
    name = (payload.name or "").strip()
    number = (payload.number or "").strip()
    if not name or not number:
        raise HTTPException(status_code=400, detail="name and number are required")
    entry = {
        "id": _next_id,
        "name": name,
        "number": number,
        "category": (payload.category or "Emergency").strip(),
        "region": (payload.region or "Delhi NCR").strip(),
        "is_24x7": bool(payload.is_24x7),
        "added_by": admin.username,
    }
    _next_id += 1
    _contacts_store.append(entry)
    return entry


@router.delete("/{contact_id}")
def delete_contact(
    contact_id: int,
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Remove an emergency contact entry by ID."""
    for idx, c in enumerate(_contacts_store):
        if c["id"] == contact_id:
            removed = _contacts_store.pop(idx)
            return {"success": True, "removed": removed}
    raise HTTPException(status_code=404, detail="Emergency contact not found")
