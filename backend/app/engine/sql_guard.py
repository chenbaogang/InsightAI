
import re

import sqlglot
from sqlglot import exp


class GuardError(Exception):
    pass


FORBIDDEN = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter,
    exp.Merge, exp.Command, exp.Transaction, exp.Commit, exp.Rollback,
    exp.Grant, exp.Set,
)

SYSTEM_SCHEMA_PREFIXES = ("information_schema", "mysql", "pg_", "sys", "performance_schema", "dual")

_DEPT_VALUE_RE = re.compile(r"^[\w\u4e00-\u9fff\- ]{1,64}$")

READABLE_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


def _check_readonly(tree: exp.Expression) -> None:
    for node_type in FORBIDDEN:
        if tree.find(node_type):
            raise GuardError(f"检测到禁止操作: {node_type.__name__}")
    for t in tree.find_all(exp.Table):
        schema = (t.db or "").lower()
        if schema.startswith(SYSTEM_SCHEMA_PREFIXES):
            raise GuardError(f"禁止访问系统表: {t.sql()}")


def _cte_names(tree: exp.Expression) -> set[str]:
    return {(c.alias_or_name or "").lower() for c in tree.find_all(exp.CTE)}


def _direct_sources(select: exp.Select) -> list[exp.Table]:
    """只取该层 SELECT 直接引用的表：FROM 里的子查询交给其内部 SELECT 处理，CTE 名不算基表。"""
    out: list[exp.Table] = []
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is not None and isinstance(from_.this, exp.Table):
        out.append(from_.this)
    for join in select.args.get("joins") or []:
        if isinstance(join.this, exp.Table):
            out.append(join.this)
    return out


def _apply_scope(tree: exp.Expression, policy: dict[str, tuple[str, str | None]], values: list[str]) -> None:
    """按表级数据范围处理：row 注入部门过滤；global 放行；admin_only / 未配置 一律拒绝。"""
    ctes = _cte_names(tree)
    for select in tree.find_all(exp.Select):
        for t in _direct_sources(select):
            name = (t.name or "").lower()
            if name in ctes:
                continue
            scope, col = policy.get(name, ("unset", None))
            if scope == "admin_only":
                raise GuardError(f"表 {t.name} 仅管理员可查询")
            if scope == "row":
                if not col:
                    raise GuardError(f"表 {t.name} 设为按部门裁剪，但未配置部门列")
                alias = t.alias or t.name
                target = exp.column(col, table=alias)
                if len(values) == 1:
                    cond = exp.EQ(this=target, expression=exp.Literal.string(values[0]))
                else:
                    cond = exp.In(this=target, expressions=[exp.Literal.string(v) for v in values])
                select.where(cond, append=True, copy=False)
                continue
            if scope == "global":
                continue
            raise GuardError(f"表 {t.name} 未配置数据范围，请联系管理员在语义管理页设置")


def _enforce_limit(tree: exp.Expression, row_limit: int) -> None:
    existing = tree.args.get("limit")
    if existing is not None:
        literals = [lit.name for lit in existing.find_all(exp.Literal)]
        for name in literals:
            try:
                if int(name) <= row_limit:
                    return
            except ValueError:
                break
    limit_node = exp.Limit(expression=exp.Literal.number(row_limit))
    tree.set("limit", limit_node)


def guard(
    sql: str,
    *,
    dialect: str,
    policy: dict[str, tuple[str, str | None]],
    dept_value: str | list[str] | None,
    row_limit: int = 1000,
    admin: bool = False,
) -> str:
    statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    if len(statements) != 1:
        raise GuardError(f"禁止多语句执行（本次解析出 {len(statements)} 条）")
    tree = statements[0]

    if isinstance(tree, exp.With):
        tree = tree.this
    if not isinstance(tree, READABLE_ROOTS):
        raise GuardError(f"仅允许 SELECT 查询，收到: {type(tree).__name__}")

    _check_readonly(tree)

    if not admin:
        values = dept_value if isinstance(dept_value, list) else ([dept_value] if dept_value else [])
        if not values:
            raise GuardError("缺少部门数据权限，无法执行查询")
        if len(values) > 50:
            raise GuardError(f"部门取值数量非法: {len(values)}")
        for v in values:
            if not _DEPT_VALUE_RE.match(v):
                raise GuardError(f"部门标识非法: {v!r}")
        _apply_scope(tree, policy, values)

    _enforce_limit(tree, row_limit)

    guarded = tree.sql(dialect=dialect)
    sqlglot.parse_one(guarded, read=dialect)
    return guarded

