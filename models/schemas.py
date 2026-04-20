"""Pydantic 请求/响应模型"""
from typing import Optional
from pydantic import BaseModel


class ProjectCreate(BaseModel):
    name: str
    address: str = ""
    unit: str = ""
    remark: str = ""
    tags: list[str] = []


class CycleCreate(BaseModel):
    project_id: int
    start_date: str  # YYYY-MM-DD
    end_date: Optional[str] = None


class DetectionResultRemarksUpdate(BaseModel):
    remarks: str = ""


class ReviewUpdate(BaseModel):
    # 支持两种格式：
    # 1) 图片级: [123, 124]
    # 2) 病害级(virtual_id): ["123_0", "123_2"]
    ids: list[int | str]
    status: int  # 1 高危, 2 误判
    remarks: str = ""
    # 前端扩展：复检动作与人工调整等级
    # review_action: "pass" | "override" | "abnormal"
    review_action: str | None = None
    # manual_level: "无" | "轻微" | "中等" | "高危" | "未定"（override 时）
    manual_level: str | None = None


class WorkOrderCreate(BaseModel):
    project_id: int
    cycle_id: int
    unit: str = ""
    deadline: str
    remarks: str = ""
    defect_ids: list[int]


class WorkOrderStatusUpdate(BaseModel):
    status: int  # 0待审核, 1进行中, 2已完成
