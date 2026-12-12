import os

from dotenv import load_dotenv
from sqlalchemy import create_engine

load_dotenv()

READONLY_DATABASE_URL = os.getenv("READONLY_DATABASE_URL")

if not READONLY_DATABASE_URL:
    raise ValueError("READONLY_DATABASE_URL is missing")

readonly_engine = create_engine(
    READONLY_DATABASE_URL,
    pool_pre_ping=True,
)
