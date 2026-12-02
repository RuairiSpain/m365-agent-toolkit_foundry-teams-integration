import base64, json, sys, uuid
from pathlib import Path
from types import SimpleNamespace as NS
import jwt, pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
import sql_guard, setup_identity
from agent import FoundryAgent
from fabric import FabricSql, token_struct
from identity import check_sql_token


@pytest.mark.parametrize("sql", [
    "SELECT TOP 5 * FROM dbo.Sales",
    "WITH a AS (SELECT Region FROM dbo.Sales) SELECT * FROM a",
    "SELECT 1 UNION SELECT 2",
    "SELECT [delete], 'drop table' FROM dbo.t ORDER BY 1",
    "SELECT Region, SUM(Amount) OVER (ORDER BY Region ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM dbo.Sales",
])
def test_allows_select(sql):
    assert sql_guard.validate(sql) == sql


@pytest.mark.parametrize("sql", [
    "DELETE FROM dbo.Sales", "UPDATE dbo.Sales SET Amount=0", "DROP TABLE dbo.Sales",
    "SELECT 1; DELETE FROM dbo.Sales", "SELECT 1 DELETE FROM dbo.Sales",
    "SELECT * INTO dbo.Copy FROM dbo.Sales", "EXEC sp_who",
    "WITH a AS (SELECT * FROM dbo.Sales) DELETE FROM a",
    "SELECT * FROM OPENROWSET(BULK 'https://x/y.csv', FORMAT='CSV') AS r",
    "SELECT * FROM srv.db.dbo.t", "", "GRANT SELECT ON dbo.Sales TO bob",
    "SELECT 1 EXEC sp_who", "SELECT 1 -- x\rDELETE FROM dbo.Sales", "SELECT 1 WAITFOR DELAY '1:00'",
])
def test_blocks_everything_else(sql):
    with pytest.raises(sql_guard.UnsafeQuery):
        sql_guard.validate(sql)


class Conn:
    def __init__(self, rows): self.rows, self.closed = rows, False
    def cursor(self):
        return NS(execute=lambda s: None, description=[("n",)], fetchmany=lambda n: self.rows[:n])
    def close(self): self.closed = True


def test_user_token_reaches_driver_and_rows_are_capped():
    seen, conn = {}, Conn([(i,) for i in range(500)])
    def connect(s, attrs_before): seen.update(s=s, a=attrs_before); return conn
    out = FabricSql("x.datawarehouse.fabric.microsoft.com", "db", connect).run("SELECT n FROM t", "tok")
    assert seen["a"][1256] == token_struct("tok") and "Pwd" not in seen["s"]
    assert len(out["rows"]) == 100 and out["truncated"] and conn.closed


def test_rejects_connection_string_injection():
    with pytest.raises(ValueError):
        FabricSql("x;Authentication=Foo", "db")


def make(**claims):
    base = {"aud": "https://database.windows.net/", "tid": "t", "oid": "u", "scp": "user_impersonation"}
    return jwt.encode({**base, **claims}, "k" * 32)


def test_token_checks():
    assert check_sql_token(make(), "t") == "u"
    for bad in (make(aud="sso-app"), make(tid="other"), make(scp=None), ""):
        with pytest.raises(PermissionError):
            check_sql_token(bad, "t")


class FakeOpenAI:
    def __init__(self, loop_forever=False):
        self.sent, self.forever = [], loop_forever
        self.responses = NS(create=self.create)
    def create(self, **kw):
        self.sent.append(kw)
        if len(self.sent) == 1 or (self.forever and "limit" not in str(kw["input"])):
            call = NS(type="function_call", call_id="c1", name="run_sql", arguments=json.dumps({"query": "SELECT 1"}))
            return NS(output=[call], output_text="")
        return NS(output=[], output_text="done")


class FakeFabric:
    def __init__(self): self.tokens = []
    def run(self, q, t): self.tokens.append(t); return {"rows": [[1]]}


def test_agent_loop_keeps_token_away_from_model():
    client, fabric = FakeOpenAI(), FakeFabric()
    assert FoundryAgent(client, "a", fabric).ask("conv", "hi", "SECRET-TOKEN") == "done"
    assert fabric.tokens == ["SECRET-TOKEN"]
    assert "SECRET-TOKEN" not in str(client.sent)


def test_agent_loop_is_bounded():
    client, fabric = FakeOpenAI(loop_forever=True), FakeFabric()
    assert FoundryAgent(client, "a", fabric, max_rounds=2).ask("c", "hi", "t") == "done"
    assert len(fabric.tokens) == 2


def test_subject_encoding_matches_published_bot_token_store_value():
    assert setup_identity.b64guid(setup_identity.BOT_TOKEN_STORE) == "9ExAW52n_ky4ZiS_jhpJIQ"
