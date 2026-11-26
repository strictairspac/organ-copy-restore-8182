from fastapi import APIRouter, Depends, HTTPException, Response

from src.config.resources import engine
from src.constants.job_state import JobState
from src.controllers.access import identity
from src.domain import handoff as handoff_domain
from src.services import cases as case_service
from src.services import handoff as handoff_service
from src.services import runs as run_service
from src.utils.serial import canonical_json

router = APIRouter(tags=["Handoff"])


@router.get("/cases/{case_id}/credential")
def export_credential(case_id: int, _user=Depends(identity)):
    with engine.connect() as db:
        case = case_service.get(db, case_id)
        entry = handoff_service.export(db, case_id)
    return Response(canonical_json(entry["credential"]), media_type="application/json", headers={
        "Content-Disposition": f"attachment; filename=credential-{case['code']}.json",
    })


@router.get("/runs/{run_id}/delivery")
def export_delivery(run_id: int, _user=Depends(identity)):
    with engine.connect() as db:
        run = run_service.get(db, run_id)
        if run["status"] != JobState.DONE:
            raise HTTPException(409, "批次成功执行后才能导出交卷包")
        entry = handoff_service.get_delivery(db, run_id)
    if entry is None:
        raise HTTPException(404, "该批次没有交卷包")
    return Response(canonical_json(entry["package"]), media_type="application/json", headers={
        "Content-Disposition": f"attachment; filename=delivery-{run_id}.json",
    })


@router.post("/verify")
def verify_offline(body: dict, _user=Depends(identity)):
    """离线核对：馆方拿交卷包与核验凭据自查，不读源卷。

    designated 缺省取凭据登记的指定单号；若交卷时按参数上限截断，馆方应
    传入该批次实际指定的单号（批次结果里的 designated），不采信交卷包自述。
    """
    package = body.get("package")
    credential = body.get("credential")
    designated = body.get("designated")
    report = handoff_domain.verify(package, credential, designated)
    return {**report, "summary": handoff_domain.summary(report)}
