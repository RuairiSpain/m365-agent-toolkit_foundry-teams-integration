"""Query the Fabric SQL endpoint with the signed-in user's delegated token."""
import datetime
import decimal
import json
import struct

import sql_guard

SQL_COPT_SS_ACCESS_TOKEN = 1256
MAX_ROWS = 100
MAX_CHARS = 40_000

SCHEMA_SQL = (
    "SELECT TOP 500 TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE "
    "FROM INFORMATION_SCHEMA.COLUMNS ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION"
)


def token_struct(token: str) -> bytes:
    raw = token.encode("utf-16-le")
    return struct.pack("<I", len(raw)) + raw


def _plain(value):
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return value


class FabricSql:
    def __init__(self, server: str, database: str, connect=None):
        for value in (server, database):
            if not value or any(c in value for c in ";{}"):
                raise ValueError("Invalid Fabric server or database name.")
        self._conn_str = f"Server={server};Database={database};Encrypt=yes;TrustServerCertificate=no;"
        self._connect = connect

    def run(self, sql: str, user_token: str, max_rows: int = MAX_ROWS) -> dict:
        sql = sql_guard.validate(sql)
        connect = self._connect
        if connect is None:
            import mssql_python
            connect = mssql_python.connect
        # A new connection per call, so a connection is never shared between users.
        conn = connect(self._conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct(user_token)})
        try:
            conn.timeout = 30
            cursor = conn.cursor()
            cursor.execute(sql)
            columns = [d[0] for d in cursor.description]
            rows = cursor.fetchmany(max_rows + 1)
        finally:
            conn.close()
        result = {
            "columns": columns,
            "rows": [[_plain(v) for v in row] for row in rows[:max_rows]],
            "truncated": len(rows) > max_rows,
        }
        while result["rows"] and len(json.dumps(result, default=str)) > MAX_CHARS:
            result["rows"] = result["rows"][: len(result["rows"]) // 2]
            result["truncated"] = True
        return result

    def schema(self, user_token: str) -> dict:
        return self.run(SCHEMA_SQL, user_token, max_rows=500)
