"""交卷包、核验凭据与离线核对（只依赖标准库，断网可运行）。

分工：
* 源卷登记时，巡修组从源卷生成「核验凭据」并**单独**交给馆方；凭据只含
  入选闭包的逐行摘要与单号，不含任何字段正文。
* 交卷按馆方指定的单号带上琴体、维修工单和全部子测记；未选工单和测记的
  编号与内容都不随包送出。
* 馆方拿不到源卷，用交卷包恢复隔离表，用凭据逐行对账。

判定：交卷包自带的段摘要只能证明文件未被意外改动，不能自证交卷内容。
是否受理一律以核验凭据为准——即使交卷包把段摘要重算得天衣无缝，只要某张
维修单漏单、漏测记、夹带或换件，也拒收并指出涉及哪张维修单。
"""

import base64
import csv
import io
import json
import re
from hashlib import sha256

CREDENTIAL_FORMAT = "organ-handoff-credential/1"
PACKAGE_FORMAT = "organ-handoff-delivery/1"
REPORT_FORMAT = "organ-handoff-verification/1"

DEFECTS = (
    "missing_visit",
    "missing_reading",
    "smuggled_visit",
    "substituted_visit",
    "substituted_reading",
    "missing_organ",
    "substituted_organ",
)

SEGMENTS = (
    ("organs", "琴体", ("organ_id", "label")),
    ("visits", "维修工单", ("visit_id", "organ_id", "service_day")),
    ("readings", "测记", ("reading_id", "visit_id", "detail")),
)
COLUMNS = {key: columns for key, _, columns in SEGMENTS}
LABELS = {key: label for key, label, _ in SEGMENTS}

ISSUE_LABELS = {
    "missing_visit": "漏单",
    "missing_reading": "漏测记",
    "missing_organ": "漏琴体",
    "smuggled_visit": "夹带工单",
    "smuggled_reading": "夹带测记",
    "smuggled_organ": "夹带琴体",
    "substituted_visit": "换件（工单）",
    "substituted_reading": "换件（测记）",
    "substituted_organ": "换件（琴体）",
    "duplicate_row": "重复行",
    "segment_digest": "段摘要不符",
    "segment_count": "段行数不符",
    "malformed": "交卷无法解析",
    "credential": "核验凭据无效",
    "case_mismatch": "卷号不符",
}

DEFECT_LABELS = {
    "missing_visit": "漏单",
    "missing_reading": "漏测记",
    "smuggled_visit": "夹带未选工单",
    "substituted_visit": "工单换件",
    "substituted_reading": "测记换件",
    "missing_organ": "漏琴体",
    "substituted_organ": "琴体换件",
}


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return sha256(data).hexdigest()


def row_digest(columns, row):
    """逐行摘要：只取本表列，与 COPY 的字节格式无关。"""
    return digest(canonical_json({column: row[column] for column in columns}))


# ---------------------------------------------------------------- 凭据

def issue_credential(payload, case_code):
    """源卷登记时生成；只覆盖馆方指定单号的闭包。"""
    selected = list(payload["requested"])
    selected_set = set(selected)
    visits = {}
    organ_ids = set()
    for row in payload["visits"]:
        if row["visit_id"] in selected_set:
            visits[row["visit_id"]] = {
                "digest": row_digest(COLUMNS["visits"], row),
                "organ_id": row["organ_id"],
            }
            organ_ids.add(row["organ_id"])
    organs = {
        row["organ_id"]: {"digest": row_digest(COLUMNS["organs"], row)}
        for row in payload["organs"] if row["organ_id"] in organ_ids
    }
    readings = {
        row["reading_id"]: {
            "digest": row_digest(COLUMNS["readings"], row),
            "visit_id": row["visit_id"],
        }
        for row in payload["readings"] if row["visit_id"] in selected_set
    }
    return {
        "format": CREDENTIAL_FORMAT,
        "case_code": case_code,
        "requested": selected,
        "organs": organs,
        "visits": visits,
        "readings": readings,
        "counts": {"organs": len(organs), "visits": len(visits), "readings": len(readings)},
    }


# ---------------------------------------------------------------- 交卷包

def build_package(case_code, designated, contents):
    """contents: {relation: COPY 字节}。段摘要按交卷字节计算。"""
    segments = {}
    for key, _, columns in SEGMENTS:
        data = contents[key]
        segments[key] = {
            "content": base64.b64encode(data).decode("ascii"),
            "digest": digest(data),
            "row_count": len(read_segment(data, columns)),
        }
    return {
        "format": PACKAGE_FORMAT,
        "case_code": case_code,
        "requested": list(designated),
        "segments": segments,
    }


def segment_bytes(package, key):
    return base64.b64decode(package["segments"][key]["content"])


def read_segment(data, columns):
    """把 COPY 的 UTF-8 CSV 字节读成字典行。"""
    if not data:
        return []
    rows = []
    for fields in csv.reader(io.StringIO(data.decode("utf-8"), newline="")):
        if len(fields) != len(columns):
            raise ValueError("交卷段列数不符合归档约定")
        rows.append(dict(zip(columns, fields, strict=True)))
    return rows


def write_segment(columns, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([row[column] for column in columns])
    return buffer.getvalue().encode("utf-8")


def damage(package, relation):
    """模拟传输损伤：字节被改坏，交卷包声明的段摘要仍是原值。"""
    if relation not in package.get("segments", {}):
        return package
    current = segment_bytes(package, relation)
    package["segments"][relation]["content"] = base64.b64encode(
        current + b"transport-corruption\n"
    ).decode("ascii")
    return package


def tamper(package, payload, spec):
    """模拟交卷环节的差错或调包，并重算段摘要，让交卷包自洽。"""
    if not spec:
        return package
    defect = spec["defect"]
    visit_id = spec["visit_id"]
    visit_row = next((row for row in payload["visits"] if row["visit_id"] == visit_id), None)
    if visit_row is None:
        raise ValueError(f"演练工单 {visit_id} 不在源卷中")

    def rows(key):
        return read_segment(segment_bytes(package, key), COLUMNS[key])

    def store(key, items):
        items = sorted(items, key=lambda row: row[COLUMNS[key][0]])
        data = write_segment(COLUMNS[key], items)
        package["segments"][key]["content"] = base64.b64encode(data).decode("ascii")
        package["segments"][key]["digest"] = digest(data)
        package["segments"][key]["row_count"] = len(items)

    def pick_reading(collection):
        wanted = spec.get("reading_id")
        match = [row for row in collection if row["visit_id"] == visit_id and (wanted is None or row["reading_id"] == wanted)]
        if not match:
            raise ValueError(f"工单 {visit_id} 下没有要演练的测记")
        return match[0]

    if defect == "missing_visit":
        store("visits", [row for row in rows("visits") if row["visit_id"] != visit_id])
    elif defect == "missing_reading":
        target = pick_reading(rows("readings"))
        store("readings", [row for row in rows("readings") if row["reading_id"] != target["reading_id"]])
    elif defect == "substituted_visit":
        store("visits", [
            {**row, "service_day": "2026-11-30"} if row["visit_id"] == visit_id else row
            for row in rows("visits")
        ])
    elif defect == "substituted_reading":
        target = pick_reading(rows("readings"))
        store("readings", [
            {**row, "detail": f"{row['detail']}·换件"} if row["reading_id"] == target["reading_id"] else row
            for row in rows("readings")
        ])
    elif defect == "smuggled_visit":
        if any(row["visit_id"] == visit_id for row in rows("visits")):
            raise ValueError(f"工单 {visit_id} 已经随包送出，无法演练夹带")
        store("visits", rows("visits") + [visit_row])
        organ_id = visit_row["organ_id"]
        organs = rows("organs")
        if not any(row["organ_id"] == organ_id for row in organs):
            organ = next(row for row in payload["organs"] if row["organ_id"] == organ_id)
            store("organs", organs + [organ])
        store("readings", rows("readings") + [row for row in payload["readings"] if row["visit_id"] == visit_id])
    elif defect == "missing_organ":
        organ_id = visit_row["organ_id"]
        store("organs", [row for row in rows("organs") if row["organ_id"] != organ_id])
    elif defect == "substituted_organ":
        organ_id = visit_row["organ_id"]
        store("organs", [
            {**row, "label": f"{row['label']}·换件"} if row["organ_id"] == organ_id else row
            for row in rows("organs")
        ])
    else:
        raise ValueError(f"不支持的交接差错演练：{defect}")
    return package


def describe_defect(spec):
    return DEFECT_LABELS.get(spec["defect"], spec["defect"])


# ---------------------------------------------------------------- 范围守卫

def _id_pattern(identifier):
    return re.compile(rf"(?<![A-Za-z0-9-]){re.escape(identifier)}(?![A-Za-z0-9-])")


def scope_violations(payload, designated, package):
    """交卷包不得带出未选工单/测记的编号与内容。

    返回结构化违反项（visit_id + 说明）；为空表示交卷严格限定在指定单号
    的闭包内。verify 已报告的同类问题由调用方去重。
    """
    designated_set = set(designated)
    organ_ids = {
        row["organ_id"] for row in payload["visits"] if row["visit_id"] in designated_set
    }
    violations = []
    try:
        visits = read_segment(segment_bytes(package, "visits"), COLUMNS["visits"])
        readings = read_segment(segment_bytes(package, "readings"), COLUMNS["readings"])
        organs = read_segment(segment_bytes(package, "organs"), COLUMNS["organs"])
    except (KeyError, TypeError, ValueError):
        # 段无法读取时由 verify 统一拒收，这里不再重复归因。
        return []
    for row in visits:
        if row["visit_id"] not in designated_set:
            violations.append({"visit_id": row["visit_id"],
                               "detail": f"交卷夹带未选工单 {row['visit_id']}"})
    for row in readings:
        if row["visit_id"] not in designated_set:
            violations.append({"visit_id": row["visit_id"],
                               "detail": f"交卷夹带未选测记 {row['reading_id']}（工单 {row['visit_id']}）"})
    for row in organs:
        if row["organ_id"] not in organ_ids:
            violations.append({"visit_id": None,
                               "detail": f"交卷夹带未选琴体 {row['organ_id']}"})
    if list(package.get("requested", [])) != list(designated):
        violations.append({"visit_id": None, "detail": "交卷声明单号与本次指定单号不一致"})

    outside_visits = {row["visit_id"] for row in payload["visits"]} - designated_set
    outside_readings = {row["reading_id"] for row in payload["readings"] if row["visit_id"] not in designated_set}
    haystack = json.dumps(package, ensure_ascii=False)
    for identifier in outside_visits | outside_readings:
        if _id_pattern(identifier).search(haystack):
            violations.append({"visit_id": None, "detail": f"交卷元数据夹带未选编号 {identifier}"})
    return violations


# ---------------------------------------------------------------- 核对

def _issue(issues, kind, relation, visit_id, detail):
    issues.append({
        "kind": kind,
        "label": ISSUE_LABELS[kind],
        "relation": relation,
        "visit_id": visit_id,
        "detail": detail,
    })


def verify(package, credential, designated=None):
    """按核验凭据逐行核对交卷包。

    契约（应送单号）来自凭据一侧；缺省取凭据登记的指定单号，绝不单独采信
    交卷包自己声明的单号。
    """
    issues = []
    if not isinstance(package, dict) or package.get("format") != PACKAGE_FORMAT:
        _issue(issues, "malformed", None, None, "交卷包格式不正确")
        return _report(issues)
    if not isinstance(credential, dict) or credential.get("format") != CREDENTIAL_FORMAT:
        _issue(issues, "credential", None, None, "缺少可用的核验凭据，不能凭交卷包自证")
        return _report(issues)
    if package.get("case_code") != credential.get("case_code"):
        _issue(issues, "case_mismatch", None, None, "核验凭据与交卷包不属于同一卷")
    try:
        credential_visits = credential["visits"]
        credential_readings = credential["readings"]
        credential_organs = credential["organs"]
        contract = list(credential["requested"]) if designated is None else list(designated)
        segments = package["segments"]
    except (KeyError, TypeError):
        _issue(issues, "malformed", None, None, "交卷包或凭据缺少必要的段与单号")
        return _report(issues)

    order = {visit_id: index for index, visit_id in enumerate(contract)}
    contract_set = set(contract)

    parsed = {}
    for key, label, columns in SEGMENTS:
        try:
            segment = segments[key]
            data = base64.b64decode(segment["content"])
        except (KeyError, TypeError, ValueError):
            parsed[key] = []
            _issue(issues, "malformed", key, None, f"{label}段无法读取")
            return _report(issues)
        # 先核段摘要，字节被改坏时即使解析失败也记为传输损伤。
        if digest(data) != segment.get("digest"):
            _issue(issues, "segment_digest", key, None, f"{label}段摘要与交卷包声明不符")
        try:
            parsed[key] = read_segment(data, columns)
        except ValueError:
            _issue(issues, "malformed", key, None, f"{label}段无法解析")
            return _report(issues)
        if len(parsed[key]) != segment.get("row_count"):
            _issue(issues, "segment_count", key, None, f"{label}段行数与交卷包声明不符")

    suppressed = set()
    declared = package.get("requested") if isinstance(package.get("requested"), list) else []
    for visit_id in declared:
        if visit_id not in contract_set:
            suppressed.add(visit_id)
            _issue(issues, "smuggled_visit", "visits", visit_id, f"交卷夹带馆方未指定的工单 {visit_id}")
        elif visit_id not in credential_visits:
            suppressed.add(visit_id)
            _issue(issues, "smuggled_visit", "visits", visit_id, f"交卷包含凭据中不存在的工单 {visit_id}")
    for visit_id in contract:
        if visit_id not in declared:
            _issue(issues, "missing_visit", "visits", visit_id, f"馆方指定的工单 {visit_id} 未随包送出（漏单）")

    visit_rows = {}
    for row in parsed["visits"]:
        key = row["visit_id"]
        if key in visit_rows:
            _issue(issues, "duplicate_row", "visits", key, f"工单 {key} 在交卷中重复出现")
            continue
        visit_rows[key] = row
        if key not in contract_set:
            suppressed.add(key)
            _issue(issues, "smuggled_visit", "visits", key, f"交卷包含未选工单 {key}")
    for visit_id in contract:
        row = visit_rows.get(visit_id)
        if row is None:
            if visit_id not in suppressed:
                _issue(issues, "missing_visit", "visits", visit_id, f"工单 {visit_id} 未随包送出（漏单）")
            # 整单缺失：其残余琴体/测记随该单一起归为漏送，不再另报夹带。
            suppressed.add(visit_id)
            continue
        expected = credential_visits.get(visit_id)
        if expected is None:
            _issue(issues, "smuggled_visit", "visits", visit_id, f"交卷工单 {visit_id} 不在核验凭据中")
            continue
        if row_digest(COLUMNS["visits"], row) != expected["digest"]:
            _issue(issues, "substituted_visit", "visits", visit_id, f"工单 {visit_id} 的内容与凭据不符（换件）")
        if row["organ_id"] != expected["organ_id"]:
            _issue(issues, "substituted_visit", "visits", visit_id, f"工单 {visit_id} 的琴体编号与凭据不符（换件）")

    # 只对确实随包送达的工单要求其琴体与测记，避免整单缺失时重复报漏。
    delivered = {visit_id for visit_id in contract if visit_id in visit_rows and visit_id not in suppressed}

    expected_organs = {}
    for visit_id in contract:
        if visit_id in delivered and visit_id in credential_visits:
            expected_organs[credential_visits[visit_id]["organ_id"]] = visit_id
    organ_owner = {}
    for visit_id, info in credential_visits.items():
        organ_owner.setdefault(info["organ_id"], visit_id)
    organ_rows = {}
    for row in parsed["organs"]:
        key = row["organ_id"]
        if key in organ_rows:
            _issue(issues, "duplicate_row", "organs", expected_organs.get(key), f"琴体 {key} 在交卷中重复出现")
            continue
        organ_rows[key] = row
        if key not in expected_organs:
            owner = organ_owner.get(key)
            if owner not in suppressed:
                _issue(issues, "smuggled_organ", "organs", owner, f"琴体 {key} 不属于入选工单（夹带）")
            continue
        expected = credential_organs.get(key)
        if expected is None or row_digest(COLUMNS["organs"], row) != expected["digest"]:
            _issue(issues, "substituted_organ", "organs", expected_organs[key], f"琴体 {key} 的内容与凭据不符（换件）")
    for organ_id, visit_id in expected_organs.items():
        if organ_id not in organ_rows:
            _issue(issues, "missing_organ", "organs", visit_id, f"工单 {visit_id} 的琴体 {organ_id} 未随包送出")

    expected_readings = {}
    for reading_id, info in credential_readings.items():
        if info["visit_id"] in delivered:
            expected_readings[reading_id] = info["visit_id"]
    reading_owner = {reading_id: info["visit_id"] for reading_id, info in credential_readings.items()}
    reading_rows = {}
    for row in parsed["readings"]:
        key = row["reading_id"]
        if key in reading_rows:
            _issue(issues, "duplicate_row", "readings", row["visit_id"], f"测记 {key} 在交卷中重复出现")
            continue
        reading_rows[key] = row
        if key not in expected_readings:
            owner = reading_owner.get(key, row["visit_id"])
            if owner not in suppressed:
                _issue(issues, "smuggled_reading", "readings", owner, f"工单 {owner} 夹带未选测记 {key}")
            continue
        if row["visit_id"] != expected_readings[key]:
            _issue(issues, "substituted_reading", "readings", expected_readings[key],
                   f"测记 {key} 的归属工单与凭据不符（换件）")
        elif row_digest(COLUMNS["readings"], row) != credential_readings[key]["digest"]:
            _issue(issues, "substituted_reading", "readings", expected_readings[key],
                   f"工单 {expected_readings[key]} 的测记 {key} 与凭据不符（换件）")
    for reading_id, visit_id in expected_readings.items():
        if reading_id not in reading_rows:
            _issue(issues, "missing_reading", "readings", visit_id, f"工单 {visit_id} 漏测记 {reading_id}")

    involved = sorted(
        {issue["visit_id"] for issue in issues if issue["visit_id"]},
        key=lambda visit_id: order.get(visit_id, len(order)),
    )
    return _report(issues, involved)


def _report(issues, involved=None):
    if involved is None:
        involved = sorted({issue["visit_id"] for issue in issues if issue["visit_id"]})
    return {
        "format": REPORT_FORMAT,
        "accepted": not issues,
        "verdict": "受理" if not issues else "拒收",
        "issues": issues,
        "involved_visits": involved,
    }


def summary(report, limit=2):
    if report["accepted"]:
        return "交卷与核验凭据一致，予以受理。"
    visits = "、".join(report["involved_visits"]) or "—"
    details = "；".join(issue["detail"] for issue in report["issues"][:limit])
    return f"交卷核验拒收（涉及 {visits}）：{details}"


def restore_tables(package):
    """把交卷包还原成 {relation: [行字典]}，供离线写入隔离表。"""
    tables = {}
    for key, _, columns in SEGMENTS:
        tables[key] = read_segment(segment_bytes(package, key), columns)
    return tables
