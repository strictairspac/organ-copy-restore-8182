from hashlib import sha256

from .relations import RELATIONS, select_sql


def export_selection(db, source, requested):
    """按外键闭包导出各段 COPY 字节，键为关系名。"""
    contents = {}
    with db.connection.driver_connection.cursor() as cursor:
        for rel in RELATIONS:
            select = select_sql(source, rel)
            with cursor.copy(f"COPY ({select}) TO STDOUT WITH (FORMAT CSV)", (requested,)) as copy:
                contents[rel.key] = b"".join(bytes(chunk) for chunk in copy)
    return contents


def apply_archive(db, target, contents):
    """把各段 COPY 字节按外键顺序写回隔离目标表。"""
    with db.connection.driver_connection.cursor() as cursor:
        for rel in RELATIONS:
            columns = ", ".join(rel.columns)
            with cursor.copy(f"COPY {target[rel.key]} ({columns}) FROM STDIN WITH (FORMAT CSV)") as copy:
                copy.write(contents[rel.key])


def reexport_digest(db, target, relation):
    """重新导出目标表并返回字节摘要。"""
    columns = ", ".join(relation.columns)
    with db.connection.driver_connection.cursor() as cursor:
        with cursor.copy(
            f'COPY (SELECT {columns} FROM {target[relation.key]} '
            f'ORDER BY {relation.columns[0]} COLLATE "C") TO STDOUT WITH (FORMAT CSV)'
        ) as copy:
            return sha256(b"".join(bytes(chunk) for chunk in copy)).hexdigest()
