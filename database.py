"""数据库初始化与连接"""
import sqlite3

from config import DB_PATH, UPLOADS_ROOT


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # 项目表
    cur.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            address TEXT,
            unit TEXT,
            remark TEXT,
            tags TEXT,                                  -- 项目标签（JSON 字符串，预留扩展）
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 巡检周期表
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

    # 检测结果表（直接带上业务升级字段）
    cur.execute("""
        CREATE TABLE IF NOT EXISTS detection_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            raw_path TEXT NOT NULL,
            result_path TEXT,
            op INTEGER DEFAULT 1,                       -- 1=Mask(分割) 2=Box(检测)
            defect_type TEXT,
            geom_params TEXT,
            severity TEXT,
            confidence REAL,
            review_status INTEGER DEFAULT 0,           -- 0待复检, 1高危, 2模型误判
            work_order_id INTEGER,                     -- 绑定的工单ID
            remarks TEXT,                              -- 人工备注（替代展示置信度等）
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cycle_id) REFERENCES inspection_cycles(id)
        )
    """)

    # 兼容旧库：补齐 detection_results 字段
    try:
        cur.execute("PRAGMA table_info(detection_results)")
        dr_cols = {row[1] for row in cur.fetchall()}
        if "op" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN op INTEGER DEFAULT 1")
        # 修复状态相关（一线工人处理结果）
        if "repair_status" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_status INTEGER DEFAULT 0")
        if "repair_pic_path" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_pic_path TEXT")
        if "repair_remark" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_remark TEXT")
        if "repaired_at" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repaired_at TIMESTAMP")
    except Exception:
        pass

    # 维修工单表
    cur.execute("""
        CREATE TABLE IF NOT EXISTS work_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_no TEXT NOT NULL,                    -- 工单编号
            project_id INTEGER NOT NULL,               -- 关联项目
            cycle_id INTEGER NOT NULL,                 -- 关联周期
            unit TEXT,                                 -- 负责单位
            deadline TEXT,                             -- 要求完成时间
            status INTEGER DEFAULT 0,                  -- 0待审核, 1进行中, 2已完成
            remarks TEXT,                              -- 工单备注
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id),
            FOREIGN KEY (cycle_id) REFERENCES inspection_cycles(id)
        )
    """)

    conn.commit()
    conn.close()
    UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
    (UPLOADS_ROOT / "repairs").mkdir(parents=True, exist_ok=True)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn
