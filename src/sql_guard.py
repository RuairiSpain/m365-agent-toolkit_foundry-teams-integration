"""Allow one read-only T-SQL SELECT. Defence in depth: Fabric permissions are the real boundary."""
import sqlglot
from sqlglot import exp
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import SqlglotError

_BLOCKED = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter,
    exp.Command, exp.Into, exp.TruncateTable, exp.Grant, exp.Set, exp.Use,
)
# T-SQL does not need ";" between statements, so also reject these words anywhere outside quotes.
_BLOCKED_WORDS = {
    "INSERT", "UPDATE", "DELETE", "MERGE", "DROP", "ALTER", "CREATE", "TRUNCATE", "GRANT",
    "REVOKE", "DENY", "EXEC", "EXECUTE", "INTO", "DECLARE", "SET", "USE", "WAITFOR", "KILL",
    "SHUTDOWN", "BACKUP", "RESTORE", "DBCC", "BEGIN", "COMMIT", "ROLLBACK", "COPY", "REVERT",
    "OPENROWSET", "OPENDATASOURCE", "OPENQUERY",
}
_QUOTED = {"STRING", "NATIONAL_STRING", "IDENTIFIER"}
_BLOCKED_SOURCES = {"openrowset", "opendatasource", "openquery"}


class UnsafeQuery(ValueError):
    pass


def validate(sql: str) -> str:
    try:
        for token in TSQL().tokenize(sql):
            if token.comments:
                raise UnsafeQuery("Comments are not allowed.")
            if token.token_type.name not in _QUOTED and any(w in _BLOCKED_WORDS for w in token.text.upper().split()):
                raise UnsafeQuery("Query contains a blocked keyword.")
        statements = [s for s in sqlglot.parse(sql, read="tsql") if s is not None]
    except SqlglotError as err:
        raise UnsafeQuery("Query could not be parsed.") from err
    if len(statements) != 1:
        raise UnsafeQuery("Exactly one statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise UnsafeQuery("Only SELECT queries are allowed.")
    if any(True for _ in tree.find_all(*_BLOCKED)):
        raise UnsafeQuery("Query contains a blocked operation.")
    for node in tree.find_all(exp.Anonymous, exp.Table):
        if node.name.lower() in _BLOCKED_SOURCES:
            raise UnsafeQuery("External data sources are blocked.")
    for table in tree.find_all(exp.Table):
        if len(table.parts) > 3:
            raise UnsafeQuery("Linked servers are blocked.")
    # Run the original text. The row cap is applied when fetching.
    return sql
