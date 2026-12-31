"""API v1 router registry."""

from fastapi import APIRouter

from app.api.v1.addresses import router as addresses_router
from app.api.v1.auth import router as auth_router
from app.api.v1.discovery import router as discovery_router
from app.api.v1.meal_categories import router as meal_categories_router
from app.api.v1.meals import router as meals_router
from app.api.v1.providers import router as providers_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(providers_router)
api_router.include_router(meals_router)
api_router.include_router(meal_categories_router)
api_router.include_router(addresses_router)
api_router.include_router(discovery_router)
