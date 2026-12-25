# 建库建表 SQL（MySQL 8）

给公司内部部署时 DBA 用的脚本，两种方式二选一：

| 方式 | 做法 |
|---|---|
| **A · hub 自动建表**（默认） | 只执行 `mysql-01-建库建用户.sql`（给 `covhub` 账号该库的全部权限），hub 首次启动时 `covhub db upgrade` 自动建表；以后升级 covhub 也自动升表结构 |
| **B · DBA 手工建表** | 执行 `mysql-01-建库建用户.sql`（把 GRANT 换成只给 DML 的那行）+ `mysql-02-建表.sql`，hub 配置里 `database.autoUpgrade: false`；以后升级 covhub 时由 DBA 拿新版本的迁移 SQL 再执行 |

`mysql-02-建表.sql` 与 `covhub/db/models.py`、Alembic 迁移 `0001` + `0002` + `0003` + `0004` + `0005` **完全等价**（列、类型、约束、索引、外键删除规则逐项比对过），
末尾写入 `alembic_version = 0005`，所以之后跑 `covhub db upgrade` / `db current` 会认为结构已是最新，不会重复建表。
**两条路只走一条**：手工建表时别漏掉脚本末尾写 `alembic_version` 那一句，否则 hub 会再去建表并因「表已存在」失败。
已有 0003 库采用方式 B 时，执行一次 `mysql-03-insights.sql` 升级到 0004。已有 0004 库执行 [系统设置增量脚本](mysql-04-settings.sql) 升级到 0005。

```bash
mysql -u root -p < mysql-01-建库建用户.sql          # 先改脚本里的密码和主机
mysql -u covhub -p covhub < mysql-02-建表.sql       # 方式 B 才需要
python covhub.py db current                          # hub 上核对：应显示 当前 0005，最新 0005（mysql+pymysql://covhub:***@…）
```

PostgreSQL 的话不提供手写 SQL，直接让 hub 自动建表（方式 A）；SQLite 单机试用什么都不用做。

重新导出（改了 models / 迁移之后核对用）：

```bash
python - <<'PY'
from sqlalchemy.schema import CreateTable
from sqlalchemy.dialects import mysql
from covhub.db.models import Base
for t in Base.metadata.sorted_tables:
    print(str(CreateTable(t).compile(dialect=mysql.dialect())).strip() + ";")
PY
```
