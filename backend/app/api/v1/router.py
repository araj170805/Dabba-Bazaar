"""API v1 router registry."""

from fastapi import APIRouter

api_router = APIRouter()

# Future domain routers (auth, users, providers, meals, orders, payments)
# will be mounted on api_router in subsequent implementation steps.
