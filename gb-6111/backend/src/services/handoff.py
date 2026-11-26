from time import time

from fastapi import HTTPException
from sqlalchemy import select

from src.domain import handoff
from src.models.handoff import credentials, deliveries
from src.utils.serial import content_digest


def issue(db, case_id, case_code, payload):
    """资料登记时生成核验凭据并落库，等待单独交付馆方。"""
    credential = handoff.issue_credential(payload, case_code)
    db.execute(credentials.insert().values(
        case_id=case_id,
        digest=content_digest(credential),
        credential=credential,
        created_at=int(time()),
    ))
    return credential


def get(db, case_id):
    row = db.execute(select(credentials).where(credentials.c.case_id == case_id)).mappings().first()
    return dict(row) if row else None


def export(db, case_id):
    entry = get(db, case_id)
    if entry is None:
        raise HTTPException(404, "该资料没有核验凭据")
    return entry


def save_delivery(db, run_id, package):
    existing = db.execute(select(deliveries).where(deliveries.c.run_id == run_id)).first()
    if existing is not None:
        return dict(db.execute(select(deliveries).where(deliveries.c.run_id == run_id)).mappings().first())
    db.execute(deliveries.insert().values(
        run_id=run_id,
        digest=content_digest(package),
        package=package,
        created_at=int(time()),
    ))
    return dict(db.execute(select(deliveries).where(deliveries.c.run_id == run_id)).mappings().first())


def get_delivery(db, run_id):
    row = db.execute(select(deliveries).where(deliveries.c.run_id == run_id)).mappings().first()
    return dict(row) if row else None
