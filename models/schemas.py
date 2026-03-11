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
    ids: list[int]
    status: int  # 1 高危, 2 误判
    remarks: str = ""


class WorkOrderCreate(BaseModel):
    project_id: int
    cycle_id: int
    unit: str = ""
    deadline: str
    remarks: str = ""
    defect_ids: list[int]


class WorkOrderStatusUpdate(BaseModel):
    status: int  # 0待审核, 1进行中, 2已完成
