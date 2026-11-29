"""Read-only data-readiness and collection-health endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.schemas import (
    CatalogCoverageResponse,
    CollectionContinuityOut,
    CollectionHealthOut,
    ReadinessReportOut,
)
from app.services.catalog_coverage import get_catalog_coverage
from app.services.data_readiness import (
    build_collection_continuity_report,
    build_collection_health_report,
    build_readiness_report,
)
from app.services.discovery_scheduler import get_scheduler

router = APIRouter(prefix="/api/v1/readiness", tags=["readiness"])


@router.get("", response_model=ReadinessReportOut)
def data_readiness(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    detail: str | None = Query(
        default=None,
        description=(
            "full or intervals: include snapshot-gap histograms (default). "
            "core: omit histograms; dashboard health should use /health or detail=core."
        ),
    ),
) -> ReadinessReportOut:
    payload = build_readiness_report(db, settings, get_scheduler(), detail=detail)
    return ReadinessReportOut.model_validate(payload)


@router.get("/coverage", response_model=CatalogCoverageResponse)
def catalog_coverage(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CatalogCoverageResponse:
    payload = get_catalog_coverage(db, settings)
    return CatalogCoverageResponse.model_validate(payload)


@router.get("/health", response_model=CollectionHealthOut)
def collection_health_endpoint(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CollectionHealthOut:
    payload = build_collection_health_report(db, settings, get_scheduler())
    return CollectionHealthOut.model_validate(payload)


@router.get("/continuity", response_model=CollectionContinuityOut)
def collection_continuity_endpoint(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CollectionContinuityOut:
    payload = build_collection_continuity_report(db, settings)
    return CollectionContinuityOut.model_validate(payload)
