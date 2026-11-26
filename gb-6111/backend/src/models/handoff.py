from sqlalchemy import JSON, BigInteger, Column, ForeignKey, String, Table
from .base import metadata


# 每份资料登记时生成一份独立的核验凭据，单独交给馆方离线对账。
credentials = Table(
    "credentials",
    metadata,
    Column("case_id", ForeignKey("cases.id"), primary_key=True),
    Column("digest", String(64), nullable=False),
    Column("credential", JSON(none_as_null=True), nullable=False),
    Column("created_at", BigInteger, nullable=False),
)

# 每次成功交卷后的交卷包（含 COPY 字节与段摘要），供馆方下载。
deliveries = Table(
    "deliveries",
    metadata,
    Column("run_id", ForeignKey("runs.id"), primary_key=True),
    Column("digest", String(64), nullable=False),
    Column("package", JSON(none_as_null=True), nullable=False),
    Column("created_at", BigInteger, nullable=False),
)
