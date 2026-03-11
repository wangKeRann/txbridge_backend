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


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn
