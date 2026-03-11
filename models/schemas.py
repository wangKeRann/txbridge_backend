"""Pydantic 请求/响应模型"""
from typing import Optional
from pydantic import BaseModel


class ProjectCreate(BaseModel):
    name: str
    address: str = ""
    unit: str = ""
    remark: str = ""


class CycleCreate(BaseModel):
    project_id: int
    start_date: str  # YYYY-MM-DD
    end_date: Optional[str] = None


class DetectionResultRemarksUpdate(BaseModel):
    remarks: str = ""
