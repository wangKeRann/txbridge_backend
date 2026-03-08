"""数据库初始化与连接"""
import sqlite3

from config import DB_PATH, UPLOADS_ROOT


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            address TEXT,
            unit TEXT,
            remark TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # 兼容旧版 projects 表：补齐缺失的列，避免 SELECT 时因列不存在报错
    cur.execute("PRAGMA table_info(projects)")
    project_cols = {r[1] for r in cur.fetchall()}
    if "address" not in project_cols:
        cur.execute("ALTER TABLE projects ADD COLUMN address TEXT")
    if "unit" not in project_cols:
        cur.execute("ALTER TABLE projects ADD COLUMN unit TEXT")
    if "remark" not in project_cols:
        cur.execute("ALTER TABLE projects ADD COLUMN remark TEXT")
    if "created_at" not in project_cols:
        cur.execute("ALTER TABLE projects ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS inspection_cycles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id)
        )
    """)
    # 迁移：若存在 cycle_date 列则重建表，移除 cycle_date
    cur.execute("PRAGMA table_info(inspection_cycles)")
    cols = [r[1] for r in cur.fetchall()]
    if "cycle_date" in cols:
        cur.execute("""
            CREATE TABLE inspection_cycles_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (project_id) REFERENCES projects(id)
            )
        """)
        cur.execute("""
            INSERT INTO inspection_cycles_new (id, project_id, start_date, end_date, created_at)
            SELECT id, project_id,
                COALESCE(NULLIF(trim(start_date), ''), cycle_date),
                COALESCE(NULLIF(trim(end_date), ''), cycle_date),
                created_at
            FROM inspection_cycles
        """)
        cur.execute("DROP TABLE inspection_cycles")
        cur.execute("ALTER TABLE inspection_cycles_new RENAME TO inspection_cycles")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS detection_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            raw_path TEXT NOT NULL,
            result_path TEXT,
            defect_type TEXT,
            geom_params TEXT,
            severity TEXT,
            confidence REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cycle_id) REFERENCES inspection_cycles(id)
        )
    """)
    conn.commit()
    conn.close()
    UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn
