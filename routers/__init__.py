from .projects import router as projects_router
from .cycles import router as cycles_router
from .detect import router as detect_router
from .reviews import router as reviews_router
from .work_orders import router as work_orders_router

__all__ = ["projects_router", "cycles_router", "detect_router", "reviews_router", "work_orders_router"]
