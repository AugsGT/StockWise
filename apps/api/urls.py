from apps.api.assistant import router as assistant_router
from apps.api.base import api
from apps.api.business import router as business_router
from apps.api.stock import router as stock_router

api.add_router("", stock_router)
api.add_router("", business_router)
api.add_router("", assistant_router)

urls = api.urls
