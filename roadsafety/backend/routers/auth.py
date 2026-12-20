"""
roadsafety/backend/routers/auth.py
==================================
Authentication endpoints: login, citizen registration, profile, and user listing.
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import User, CitizenProfile
from ..schemas import UserLogin, TokenResponse, UserCreate, UserResponse
from ..security import (
    verify_password, hash_password, create_access_token,
    get_current_user, require_roles, record_audit
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str


class CitizenProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    phone: Optional[str] = None
    emergency_contact: Optional[str] = None
    language_preference: Optional[str] = None


class UserActiveToggle(BaseModel):
    is_active: bool


@router.post("/login", response_model=TokenResponse)
def login(payload: UserLogin, db: Session = Depends(get_db)):
    """Authenticate user with username and password, returning signed JWT."""
    user = db.query(User).filter(User.username == payload.username.strip()).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated",
        )

    token = create_access_token({"sub": user.username, "role": user.role, "id": user.id})
    record_audit(db, user.username, user.role, "LOGIN_SUCCESS", "AUTH", f"User {user.username} logged in via API")

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "badge_number": user.badge_number,
            "hospital_id": user.hospital_id,
            "vehicle_id": user.vehicle_id,
        }
    }


@router.post("/register", response_model=TokenResponse)
def register(payload: UserCreate, db: Session = Depends(get_db)):
    """Register a new citizen account with safe role and input validation."""
    username = payload.username.strip()
    full_name = payload.full_name.strip()
    if len(username) < 3:
        raise HTTPException(status_code=400, detail="Username must be at least 3 characters")
    if len(payload.password or "") < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
    if not full_name:
        raise HTTPException(status_code=400, detail="Full name is required")

    requested_role = (payload.role or "CITIZEN").strip().upper()
    if requested_role != "CITIZEN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration only permits the CITIZEN role",
        )

    existing = db.query(User).filter(User.username == username).first()
    if existing:
        raise HTTPException(status_code=400, detail="Username already registered")

    new_user = User(
        username=username,
        password_hash=hash_password(payload.password),
        full_name=full_name,
        role="CITIZEN",
        badge_number=payload.badge_number,
        phone=payload.phone,
        hospital_id=None,
        vehicle_id=None,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    profile = CitizenProfile(
        user_id=new_user.id,
        full_name=new_user.full_name,
        phone=payload.phone or "N/A",
    )
    db.add(profile)
    record_audit(db, new_user.username, new_user.role, "USER_REGISTERED", "AUTH", f"Citizen account '{new_user.username}' registered")
    db.commit()

    token = create_access_token({"sub": new_user.username, "role": new_user.role, "id": new_user.id})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": new_user.id,
            "username": new_user.username,
            "full_name": new_user.full_name,
            "role": new_user.role,
            "badge_number": new_user.badge_number,
            "hospital_id": new_user.hospital_id,
            "vehicle_id": new_user.vehicle_id,
        }
    }


@router.get("/me")
def get_current_user_profile(user: User = Depends(get_current_user)):
    """Return profile details of logged-in user."""
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "badge_number": user.badge_number,
        "phone": user.phone,
        "hospital_id": user.hospital_id,
        "vehicle_id": user.vehicle_id,
    }


@router.post("/change-password")
def change_password(
    payload: PasswordChangeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Change the currently authenticated user's password."""
    if not verify_password(payload.current_password or "", user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if len(payload.new_password or "") < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters")
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=400, detail="New password must differ from current password")

    user.password_hash = hash_password(payload.new_password)
    record_audit(db, user.username, user.role, "PASSWORD_CHANGED", user.username, "User updated password")
    db.commit()
    return {"success": True, "username": user.username}


@router.get("/profile")
def get_citizen_profile(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Retrieve citizen profile preferences (creates default profile if absent)."""
    profile = db.query(CitizenProfile).filter(CitizenProfile.user_id == user.id).first()
    if not profile:
        return {
            "user_id": user.id,
            "full_name": user.full_name,
            "phone": user.phone or "N/A",
            "emergency_contact": None,
            "language_preference": "en",
        }
    return {
        "user_id": user.id,
        "full_name": profile.full_name,
        "phone": profile.phone,
        "emergency_contact": profile.emergency_contact,
        "language_preference": profile.language_preference,
    }


@router.patch("/profile")
def update_citizen_profile(
    payload: CitizenProfileUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update citizen contact details, emergency contact, and language preference."""
    profile = db.query(CitizenProfile).filter(CitizenProfile.user_id == user.id).first()
    if not profile:
        profile = CitizenProfile(
            user_id=user.id,
            full_name=user.full_name,
            phone=user.phone or "N/A",
            language_preference="en",
        )
        db.add(profile)

    if payload.full_name is not None:
        cleaned = payload.full_name.strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="full_name cannot be empty")
        profile.full_name = cleaned
        user.full_name = cleaned
    if payload.phone is not None:
        profile.phone = payload.phone.strip() or "N/A"
        user.phone = profile.phone
    if payload.emergency_contact is not None:
        profile.emergency_contact = payload.emergency_contact.strip() or None
    if payload.language_preference is not None:
        lang = payload.language_preference.strip().lower()
        if lang not in ("en", "hi"):
            raise HTTPException(status_code=400, detail="language_preference must be 'en' or 'hi'")
        profile.language_preference = lang

    record_audit(db, user.username, user.role, "PROFILE_UPDATED", user.username, f"lang={profile.language_preference}")
    db.commit()
    db.refresh(profile)
    return {
        "success": True,
        "user_id": user.id,
        "full_name": profile.full_name,
        "phone": profile.phone,
        "emergency_contact": profile.emergency_contact,
        "language_preference": profile.language_preference,
    }


@router.patch("/users/{user_id}/status")
def set_user_active_status(
    user_id: int,
    payload: UserActiveToggle,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Activate or deactivate a user account (admin only)."""
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target.id == admin.id and not payload.is_active:
        raise HTTPException(status_code=400, detail="Admins cannot deactivate their own account")

    target.is_active = bool(payload.is_active)
    record_audit(
        db, admin.username, admin.role, "SET_USER_ACTIVE", target.username,
        f"is_active={target.is_active}"
    )
    db.commit()
    db.refresh(target)
    return {
        "success": True,
        "user_id": target.id,
        "username": target.username,
        "is_active": target.is_active,
    }


@router.get("/verify")
def verify_token(user: User = Depends(get_current_user)):
    """Confirm the caller's Bearer JWT is valid and account is active."""
    return {"valid": True, "username": user.username, "role": user.role, "user_id": user.id}


@router.get("/roles-summary")
def get_roles_summary(
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(["SUPER_ADMIN", "admin"])),
):
    """Return user counts grouped by role and active status (admin only)."""
    users = db.query(User).all()
    by_role = {}
    active_count = 0
    for u in users:
        by_role[u.role] = by_role.get(u.role, 0) + 1
        if u.is_active:
            active_count += 1
    return {
        "total_users": len(users),
        "active_users": active_count,
        "inactive_users": len(users) - active_count,
        "by_role": by_role,
    }


class PasswordStrengthCheck(BaseModel):
    password: str


@router.post("/check-password-strength")
def check_password_strength(payload: PasswordStrengthCheck):
    """Evaluate password strength criteria without storing or logging the value."""
    pw = payload.password or ""
    has_len = len(pw) >= 8
    has_upper = any(c.isupper() for c in pw)
    has_lower = any(c.islower() for c in pw)
    has_digit = any(c.isdigit() for c in pw)
    has_sym = any(not c.isalnum() for c in pw)
    score = sum([has_len, has_upper, has_lower, has_digit, has_sym])
    tier = "Strong" if score >= 4 else ("Moderate" if score >= 3 else "Weak")
    return {
        "score": score,
        "max_score": 5,
        "strength": tier,
        "checks": {
            "min_length_8": has_len,
            "uppercase": has_upper,
            "lowercase": has_lower,
            "digit": has_digit,
            "symbol": has_sym,
        },
    }


@router.get("/users")
def list_users(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(["SUPER_ADMIN", "admin"]))
):
    """List all registered system users (admin only)."""
    users = db.query(User).order_by(User.id).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role": u.role,
            "badge_number": u.badge_number,
            "hospital_id": u.hospital_id,
            "vehicle_id": u.vehicle_id,
            "is_active": u.is_active,
            "created_at": u.created_at,
        }
        for u in users
    ]
