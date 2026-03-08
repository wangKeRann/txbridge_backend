from .projects import router as projects_router
from .cycles import router as cycles_router
from .detect import router as detect_router

__all__ = ["projects_router", "cycles_router", "detect_router"]
