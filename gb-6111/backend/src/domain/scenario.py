from sqlalchemy import text

from . import handoff
from .archive import apply_archive, export_selection, reexport_digest
from .relations import RELATIONS, create_tables, validate, write_source


CONFIG = {
    "title": "风栎琴作·管风琴维护卷复原",
    "team": "风栎琴作 12 人巡修与档案组",
    "description": "从整月维护卷择单归档，把关联琴体、维修工单和测记复原到隔离表，再用凭据确认缺卷、夹带、换件或传输损伤。",
    "direction": "逻辑备份与选择性恢复",
    "mechanism": "PostgreSQL 原生 COPY、外键依赖闭包、逐段 SHA-256 与逐行核验凭据比对。",
    "modules": ["维修库卷宗", "复原范围", "归档演练", "复原证明"],
    "unit": "维护卷",
    "max_parameter": 100,
    "default_parameter": 20,
    "parameter_label": "本次最多复原工单数",
    "facts": ["源卷目录", "核验凭据", "隔离复原", "离线对账"],
    "palette": 11,
    "fixture": "organ-ledger-2026-11.copy",
    "defects": [{"value": key, "label": handoff.DEFECT_LABELS[key]} for key in handoff.DEFECTS],
}


def run(payload, parameter, db, credential, case_code):
    validate(payload)
    designated = payload["requested"][:parameter]
    if credential is None:
        raise ValueError("该资料未生成核验凭据，不能交卷")

    source = create_tables(db, "source")
    write_source(db, source, payload)
    contents = export_selection(db, source, designated)

    package = handoff.build_package(case_code, designated, contents)
    if payload.get("simulate_damage"):
        handoff.damage(package, payload["simulate_damage"])
    if payload.get("handoff_defect"):
        handoff.tamper(package, payload, payload["handoff_defect"])

    report = handoff.verify(package, credential, designated)
    leaks = handoff.scope_violations(payload, designated, package)
    if leaks:
        # 与 verify 已归因的夹带问题去重，避免同一张工单重复记一次。
        seen = {(issue["kind"], issue["visit_id"]) for issue in report["issues"]}
        extra = [
            {
                "kind": "smuggled_visit",
                "label": handoff.ISSUE_LABELS["smuggled_visit"],
                "relation": None,
                "visit_id": leak["visit_id"],
                "detail": leak["detail"],
            }
            for leak in leaks
            if ("smuggled_visit", leak["visit_id"]) not in seen
        ]
        if extra or not report["accepted"]:
            report = dict(report)
            report["issues"] = [*report["issues"], *extra]
            report["accepted"] = False
            report["verdict"] = "拒收"

    rows = []
    for rel in RELATIONS:
        declared = package["segments"][rel.key]
        rows.append({
            "归档段": rel.label,
            "源卷行数": len(payload[rel.key]),
            "归档行数": declared["row_count"],
            "归档字节": len(handoff.segment_bytes(package, rel.key)),
            "还原行数": 0,
            "SHA-256": declared["digest"],
            "核验": "待交卷" if not report["accepted"] else "待导入",
        })

    restored = {rel.key: 0 for rel in RELATIONS}
    if report["accepted"]:
        target = create_tables(db, "target")
        apply_archive(db, target, {rel.key: handoff.segment_bytes(package, rel.key) for rel in RELATIONS})
        for row, rel in zip(rows, RELATIONS, strict=True):
            row["还原行数"] = restored[rel.key] = db.execute(
                text(f"SELECT count(*) FROM {target[rel.key]}")
            ).scalar_one()
            row["核验"] = "确认" if reexport_digest(db, target, rel) == row["SHA-256"] else "未导入"
        if any(row["核验"] != "确认" for row in rows):
            raise ValueError("复原后的 COPY 字节摘要与原归档不一致")
        reason = (
            f"交卷与核验凭据一致，已还原 {restored['visits']} 张工单；"
            "目标外键与重新导出的字节摘要均已核验。"
        )
        verdict = "受理"
    else:
        for row in rows:
            row["核验"] = "拒收"
        reason = handoff.summary(report) if report["issues"] else "交卷核验拒收。"
        verdict = "拒收"

    return {
        "summary": reason,
        "verdict": verdict,
        "metrics": {
            "指定工单": len(designated),
            "交卷工单": restored["visits"],
            "还原测记": restored["readings"],
            "涉及工单": len(report["involved_visits"]),
        },
        "rows": rows,
        "verification": report,
        "involved_visits": report["involved_visits"],
        "designated": list(designated),
        "delivery": package,
    }
