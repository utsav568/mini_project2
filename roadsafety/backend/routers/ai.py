"""
roadsafety/backend/routers/ai.py
================================
AI Triage intelligence endpoints reusing the Zero-Shot NLP and heuristic engine.
"""

from fastapi import APIRouter, HTTPException
from ..schemas import AIAnalyzeRequest, AIAnalysisResponse
from ..database import BASE_DIR

import sys
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from modules.triage_engine import IntelligentTriageEngine

router = APIRouter(prefix="/api/ai", tags=["AI Intelligence Engine"])
_triage_engine = IntelligentTriageEngine()

FIRE_KEYWORDS = ("fire", "burning", "flame", "flames", "explosion", "engulfed", "blast")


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
