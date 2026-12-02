-- Fabric Warehouse / SQL database example. Shows that OBO gives per-user rows.
CREATE SCHEMA sec;
GO
CREATE TABLE dbo.Sales (Region VARCHAR(50), Owner VARCHAR(256), Amount DECIMAL(18,2));
GO
INSERT INTO dbo.Sales VALUES ('North', 'alice@contoso.com', 100), ('South', 'bob@contoso.com', 200);
GO
CREATE FUNCTION sec.fn_owner(@Owner AS VARCHAR(256)) RETURNS TABLE WITH SCHEMABINDING AS
RETURN SELECT 1 AS ok WHERE @Owner = USER_NAME();
GO
CREATE SECURITY POLICY sec.SalesFilter ADD FILTER PREDICATE sec.fn_owner(Owner) ON dbo.Sales WITH (STATE = ON);
GO
-- Grant read to users or an Entra group. Do not make them workspace Admin/Member for this test.
-- GRANT SELECT ON dbo.Sales TO [alice@contoso.com];
