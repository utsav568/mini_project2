"""
roadsafety/backend/routers/ai.py
================================
AI Triage intelligence endpoints reusing the Zero-Shot NLP and heuristic engine.
"""

from typing import List
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from ..schemas import AIAnalyzeRequest, AIAnalysisResponse
from ..database import BASE_DIR

import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.triage_engine import IntelligentTriageEngine

router = APIRouter(prefix="/api/ai", tags=["AI Intelligence Engine"])
_triage_engine = IntelligentTriageEngine()

FIRE_KEYWORDS = ("fire", "burning", "flame", "flames", "explosion", "engulfed", "blast")


class AIBatchAnalyzeRequest(BaseModel):
    items: List[AIAnalyzeRequest]


HAZARD_CATALOG = {
    "Fire": ("fire", "burning", "flame", "flames", "engulfed"),
    "Explosion": ("explosion", "blast", "detonation"),
    "Smoke/Toxic": ("smoke", "toxic", "fumes", "gas leak", "chemical"),
    "Trapped": ("trapped", "pinned", "crushed", "stuck"),
    "Flood/Water": ("flood", "waterlogging", "submerged", "drowning"),
    "Rollover": ("overturned", "rollover", "flipped"),
}


class HazardExtractRequest(BaseModel):
    text: str


@router.post("/hazards")
def extract_hazards(payload: HazardExtractRequest):
    """Extract structured hazard flags from raw incident description text."""
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    lowered = text.lower()
    detected = [
        label for label, keywords in HAZARD_CATALOG.items()
        if any(kw in lowered for kw in keywords)
    ]
    return {
        "count": len(detected),
        "hazards": detected,
        "high_risk": any(h in ("Fire", "Explosion", "Smoke/Toxic", "Trapped") for h in detected),
    }


@router.get("/units")
def list_recommended_unit_types():
    """List standard emergency response unit types and their primary capabilities."""
    return {
        "units": [
            {"code": "ALS", "label": "Advanced Life Support Ambulance", "best_for": ["Critical Trauma", "Cardiac"]},
            {"code": "BLS", "label": "Basic Life Support Ambulance", "best_for": ["Moderate Injury", "Transport"]},
            {"code": "FIRE", "label": "Heavy Foam Tender", "best_for": ["Fire", "Explosion", "Chemical"]},
            {"code": "RESCUE", "label": "Hydraulic Rescue Van", "best_for": ["Trapped", "Rollover", "Extrication"]},
            {"code": "POLICE", "label": "Highway Patrol Intercept", "best_for": ["Traffic Control", "Crowd Safety"]},
            {"code": "HELI", "label": "Air Trauma Helicopter", "best_for": ["Gridlock Critical", "Mass Casualty"]},
        ]
    }


@router.get("/rubric")
def get_triage_rubric():
    """Expose AI triage severity tiers, fire detection keywords, and SLA defaults."""
    return {
        "fire_keywords": list(FIRE_KEYWORDS),
        "severity_tiers": [
            {"severity": "Critical", "urgency_range": "8.0 - 10.0", "default_sla_min": 8.0},
            {"severity": "Severe", "urgency_range": "6.5 - 7.99", "default_sla_min": 12.0},
            {"severity": "Moderate", "urgency_range": "4.0 - 6.49", "default_sla_min": 15.0},
            {"severity": "Minor", "urgency_range": "1.0 - 3.99", "default_sla_min": 25.0},
        ],
        "max_batch_size": 25,
    }


@router.post("/batch-analyze")
def batch_analyze_incidents(payload: AIBatchAnalyzeRequest):
    """Run on-demand AI triage across a batch of up to 25 incident statements."""
    if not payload.items:
        raise HTTPException(status_code=400, detail="Batch items list cannot be empty")
    if len(payload.items) > 25:
        raise HTTPException(status_code=400, detail="Batch size cannot exceed 25 statements")

    results = []
    for idx, item in enumerate(payload.items):
        analysis = analyze_incident_text(item)
        results.append({"index": idx, **analysis})

    high_priority = sum(1 for r in results if r["urgency_index"] >= 7.0)
    return {
        "count": len(results),
        "high_priority_count": high_priority,
        "results": results,
    }


@router.post("/analyze", response_model=AIAnalysisResponse)
def analyze_incident_text(payload: AIAnalyzeRequest):
    """
    On-demand AI accident analysis: extracts vehicle count, casualties, fire,
    hazard tier, severity, and generates an explainable reasoning summary.
    """
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Incident description text cannot be empty")

    triage = _triage_engine.analyze(
        witness_text=text,
        visual_tags=payload.visual_tags,
    )

    veh_count = payload.vehicles_hint or 1
    cas_count = payload.casualties_hint or 0
    if "vehicle_count" in triage.entities and veh_count == 1:
        try:
            veh_count = int(triage.entities["vehicle_count"][0])
        except Exception:
            pass
    if "casualty_count" in triage.entities and cas_count == 0:
        try:
            cas_count = int(triage.entities["casualty_count"][0])
        except Exception:
            pass

    lowered = text.lower()
    fire = "Fire/Explosion" in triage.top_label or any(kw in lowered for kw in FIRE_KEYWORDS)
    hazard_level = "High" if triage.urgency_index >= 7.0 else "Moderate"

    raw_confidence = triage.label_scores.get(triage.top_label, 0.85) if triage.label_scores else 0.85
    confidence_score = round(max(0.0, min(1.0, float(raw_confidence))), 3)

    explanation = (
        f"AI classified this scene as '{triage.top_label}' with Urgency Index {triage.urgency_index:.2f}/10.00 ({triage.severity_level}). "
        f"Extracted {veh_count} vehicle(s), {cas_count} casualty/injuries. "
        f"Recommended units: {', '.join(triage.recommended_units)}."
    )

    return {
        "category": triage.top_label,
        "vehicle_count": veh_count,
        "reported_casualties": cas_count,
        "fire_mentioned": fire,
        "hazard_level": hazard_level,
        "severity": triage.severity_level,
        "urgency_index": triage.urgency_index,
        "golden_hour_sla_min": triage.golden_hour_sla_min,
        "recommended_resources": triage.recommended_units,
        "explanation": explanation,
        "confidence_score": confidence_score,
    }
