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

    # 检测结果表（整合旧有字段与新增的二次分析/1对N分割字段）
    cur.execute("""
        CREATE TABLE IF NOT EXISTS detection_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cycle_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            raw_path TEXT NOT NULL,
            result_path TEXT,                           -- 1v1 检测结果图路径 (Box)
            segment_paths TEXT,                         -- 【新增】1对N 分割结果图路径列表 (JSON字符串, ["/path/1.png", "/path/2.png"])
            op INTEGER DEFAULT 1,                       -- 1=Mask(分割) 2=Box(检测)
            
            -- 【新增】模型分析详细统计字段
            total_defects INTEGER DEFAULT 0,            -- 总缺陷数量
            defect_counts TEXT,                         -- 缺陷分类统计 (JSON字典, 如 '{"裂缝": 3, "剥落": 6}')
            max_confidence REAL DEFAULT 0.0,            -- 该图中所有缺陷的最高置信度
            has_high_conf INTEGER DEFAULT 0,            -- 是否包含高置信度 (1=是, 0=否)
            is_secondary_processed INTEGER DEFAULT 0,   -- 是否已进行二次分割/处理 (1=是, 0=否)
            detection_items TEXT,                       -- 单病害明细列表(JSON字符串)
            
            -- 【原有】向后兼容或用于手动覆盖的字段
            defect_type TEXT,
            geom_params TEXT,
            severity TEXT,
            confidence REAL,                            -- (兼容旧逻辑的整体置信度)
            review_status INTEGER DEFAULT 0,            -- 0待复检, 1高危, 2模型误判
            work_order_id INTEGER,                      -- 绑定的工单ID (保留)
            remarks TEXT,                               -- 人工备注
            
            -- 【原有】维修及一线工人处理状态 (保留)
            repair_status INTEGER DEFAULT 0,
            repair_pic_path TEXT,
            repair_remark TEXT,
            repaired_at TIMESTAMP,
            
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (cycle_id) REFERENCES inspection_cycles(id)
        )
    """)

    # 兼容旧库：如果本地已经有数据库文件了，动态补齐缺失的字段，防止报错
    try:
        cur.execute("PRAGMA table_info(detection_results)")
        dr_cols = {row[1] for row in cur.fetchall()}
        
        # 修复旧有字段
        if "op" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN op INTEGER DEFAULT 1")
        if "repair_status" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_status INTEGER DEFAULT 0")
        if "repair_pic_path" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_pic_path TEXT")
        if "repair_remark" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repair_remark TEXT")
        if "repaired_at" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN repaired_at TIMESTAMP")
            
        # 动态补齐【新增】的二次分析字段
        if "segment_paths" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN segment_paths TEXT")
        if "total_defects" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN total_defects INTEGER DEFAULT 0")
        if "defect_counts" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN defect_counts TEXT")
        if "max_confidence" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN max_confidence REAL DEFAULT 0.0")
        if "has_high_conf" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN has_high_conf INTEGER DEFAULT 0")
        if "is_secondary_processed" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN is_secondary_processed INTEGER DEFAULT 0")
        if "detection_items" not in dr_cols:
            cur.execute("ALTER TABLE detection_results ADD COLUMN detection_items TEXT")
            
    except Exception as e:
        print(f"动态更新检测结果表字段时出错: {e}")

    # 维修工单表（保持完全不变）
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
    
    # 初始化物理文件夹：为了支持你的新结构，我们额外增加检测图和分割图的专用文件夹
    UPLOADS_ROOT.mkdir(parents=True, exist_ok=True)
    (UPLOADS_ROOT / "raw").mkdir(parents=True, exist_ok=True)              # 存放原图
    (UPLOADS_ROOT / "results_detect").mkdir(parents=True, exist_ok=True)   # 存放 1v1 检测框结果图
    (UPLOADS_ROOT / "results_segment").mkdir(parents=True, exist_ok=True)  # 存放 1对N 分割结果图
    (UPLOADS_ROOT / "repairs").mkdir(parents=True, exist_ok=True)          # 存放维修反馈图


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn