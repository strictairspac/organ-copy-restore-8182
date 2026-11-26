"""馆方离线验收：只凭交卷包与核验凭据对账，不读源卷。

用法：
    python -m scripts.offline_accept --delivery delivery-7.json --credential credential-CASE.json
    python -m scripts.offline_accept --delivery ... --credential ... --restore-dsn postgresql://...

无 --restore-dsn 时只核对并打印报告（退出码 0 受理 / 1 拒收）。
带 --restore-dsn 时先核对，受理后把交卷行写入本地隔离临时表并核对行数；
拒收时不写任何表，退出码 1。
"""

import argparse
import json
import sys

from src.domain import handoff


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def restore(dsn, tables):
    """把交卷还原到隔离临时表（仅本地目标库，不触碰源卷）。"""
    import psycopg

    counts = {}
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            names = {key: f"offline_{key}" for key in handoff.COLUMNS}
            cursor.execute("BEGIN")
            for key, _, columns in handoff.SEGMENTS:
                cursor.execute(f"DROP TABLE IF EXISTS {names[key]}")
            cursor.execute(f"CREATE TEMP TABLE {names['organs']} "
                           "(organ_id text PRIMARY KEY, label text NOT NULL) ON COMMIT DROP")
            cursor.execute(f"CREATE TEMP TABLE {names['visits']} "
                           "(visit_id text PRIMARY KEY, organ_id text NOT NULL REFERENCES "
                           f"{names['organs']}, service_day date NOT NULL) ON COMMIT DROP")
            cursor.execute(f"CREATE TEMP TABLE {names['readings']} "
                           "(reading_id text PRIMARY KEY, visit_id text NOT NULL REFERENCES "
                           f"{names['visits']}, detail text NOT NULL) ON COMMIT DROP")
            for key, _, columns in handoff.SEGMENTS:
                data = handoff.write_segment(columns, tables[key])
                with cursor.copy(f"COPY {names[key]} ({', '.join(columns)}) "
                                 "FROM STDIN WITH (FORMAT CSV)") as copy:
                    copy.write(data)
                counts[key] = len(tables[key])
            connection.commit()
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线核对并恢复管风琴维护卷交卷包")
    parser.add_argument("--delivery", required=True, help="交卷包 JSON")
    parser.add_argument("--credential", required=True, help="核验凭据 JSON")
    parser.add_argument("--designated", nargs="*", help="本次应送出的单号；缺省取凭据登记值")
    parser.add_argument("--restore-dsn", help="受理后写入的本地 PostgreSQL 连接串")
    args = parser.parse_args(argv)

    package = load(args.delivery)
    credential = load(args.credential)
    # 未显式给出时以凭据登记的指定单号为契约，绝不改用交卷包自述单号。
    designated = args.designated if args.designated else None
    report = handoff.verify(package, credential, designated)
    report["summary"] = handoff.summary(report)
    if report["accepted"] and args.restore_dsn:
        report["restored"] = restore(args.restore_dsn, handoff.restore_tables(package))
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
