"""盘点并回填 meta_table.access_scope（表级数据范围）。

默认只报告；设置必须显式指定表名与范围：
  python scripts/backfill_access_scope.py
  python scripts/backfill_access_scope.py --table dwd_xj --scope row
  python scripts/backfill_access_scope.py --table dim_zy --scope global
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.meta import MetaTable, ensure_meta_columns, new_session

SCOPES = ("row", "global", "admin_only", "unset")


def main() -> int:
    ap = argparse.ArgumentParser(description="盘点/回填表级数据范围 access_scope")
    ap.add_argument("--table", action="append", default=[], help="表名，可重复")
    ap.add_argument("--scope", choices=SCOPES, help="配合 --table：要设置的数据范围")
    args = ap.parse_args()

    ensure_meta_columns()
    session = new_session()
    try:
        if args.table:
            if not args.scope:
                print("[abort] 指定 --table 时必须同时给 --scope")
                return 2
            rows = session.query(MetaTable).filter(MetaTable.name.in_(args.table)).all()
            found = {t.name for t in rows}
            for name in args.table:
                if name not in found:
                    print(f"[warn] 表不存在，跳过: {name}")
            for t in rows:
                if args.scope == "row" and not t.dept_column:
                    print(f"[skip] {t.name}: 按部门裁剪必须先配置部门列")
                    continue
                t.access_scope = args.scope
                print(f"[set] {t.name} → {args.scope}")
            session.commit()

        rows = session.query(MetaTable).order_by(MetaTable.name).all()
        counts: dict[str, int] = {}
        unset: list[str] = []
        for t in rows:
            scope = t.access_scope or "unset"
            counts[scope] = counts.get(scope, 0) + 1
            if scope == "unset":
                unset.append(t.name)
        print(f"[scope] 共 {len(rows)} 张表: {counts}")
        if unset:
            tail = " …" if len(unset) > 50 else ""
            print(f"[attention] 未配置 {len(unset)} 张，普通用户不可查询: {', '.join(unset[:50])}{tail}")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
