import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    # Fail loudly at startup instead of crashing later with a confusing
    # error. Locally: copy backend/.env.example to backend/.env and fill it
    # in. On Render: set DATABASE_URL in the API service's Environment tab.
    raise RuntimeError(
        "DATABASE_URL is not set. Copy backend/.env.example to backend/.env "
        "and set DATABASE_URL (for example postgresql://user:pass@host/dbname "
        "from Neon, or sqlite:///./sharekart.db for local development)."
    )
# Hosts give "postgres://..." or "postgresql://..."; SQLAlchemy also needs the driver name
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

if DATABASE_URL.startswith("sqlite"):
    # SQLite is only for local development and tests. check_same_thread
    # lets FastAPI's worker threads share the connection.
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    # Fail fast instead of hanging a request forever on a sick
    # database (the server-side half of "API timeouts"; the frontend
    # has its own 60s fetch timeout):
    #  * connect_timeout: give up opening a connection after 10s.
    #  * pool_timeout: give up waiting for a free pooled connection
    #    after 10s instead of queueing silently.
    #  * pool_pre_ping: drop dead connections (Neon suspends idle
    #    compute) instead of erroring the first request after wake.
    #  * pool_recycle: refresh connections hourly so none is ancient.
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_timeout=10,
        pool_recycle=3600,
        connect_args={"connect_timeout": 10},
    )

    # Per-transaction statement timeout: no single query may run
    # longer than 15s. SET LOCAL is deliberate -- Neon pools through
    # PgBouncer in transaction mode, where a plain SET (or the
    # options=-c startup parameter) either leaks to the next client
    # sharing the server connection or is refused outright. SET
    # LOCAL inside the transaction is the documented safe form: it
    # applies to this transaction only and reverts at commit.
    @event.listens_for(engine, "begin")
    def _set_statement_timeout(connection):
        # One round-trip, not two: the database is in another region
        # from the API, so every extra statement here is paid on
        # every single request.
        connection.exec_driver_sql(
            "SET LOCAL statement_timeout = '15s'; "
            "SET LOCAL lock_timeout = '5s'"
        )

SessionLocal = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
