from contextlib import contextmanager
import logging
import time
from typing import Generator, Optional
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from config import get_config, get_database_engine_config

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Database connection manager supporting PostgreSQL and SQLite (for tests)."""

    def __init__(self, config_name: Optional[str] = None):
        self.config_name = config_name
        self.config = get_config(config_name)
        self.engine = None
        self.SessionLocal = None
        self._connection_retries = 1 if self.config.TESTING else 3
        self._retry_delay = 1.0
        self._initialize()

    def _initialize(self):
        """Initialize SQLAlchemy engine and session factory."""
        for attempt in range(self._connection_retries):
            try:
                engine_config = get_database_engine_config(self.config_name)
                db_url = engine_config['url']

                if db_url.startswith('sqlite'):
                    kwargs = {
                        'connect_args': {'check_same_thread': False},
                        'echo': engine_config.get('echo', False),
                    }
                    if ':memory:' in db_url:
                        kwargs['poolclass'] = StaticPool
                    self.engine = create_engine(db_url, **kwargs)
                else:
                    self.engine = create_engine(
                        db_url,
                        pool_size=engine_config['pool_size'],
                        max_overflow=engine_config['max_overflow'],
                        pool_timeout=engine_config['pool_timeout'],
                        pool_recycle=engine_config['pool_recycle'],
                        pool_pre_ping=engine_config['pool_pre_ping'],
                        echo=engine_config['echo'],
                    )

                with self.engine.connect() as conn:
                    conn.execute(text("SELECT 1"))

                self.SessionLocal = sessionmaker(
                    autocommit=False,
                    autoflush=False,
                    bind=self.engine,
                )

                logger.info(
                    "Database connection initialized successfully (dialect=%s, attempt=%s/%s)",
                    self.engine.dialect.name,
                    attempt + 1,
                    self._connection_retries,
                )
                return

            except Exception as exc:
                logger.error(
                    "Database connection attempt %s/%s failed: %s",
                    attempt + 1,
                    self._connection_retries,
                    str(exc),
                )
                if attempt < self._connection_retries - 1:
                    time.sleep(self._retry_delay)
                    self._retry_delay *= 2
                else:
                    raise

    def get_session(self) -> Session:
        """Get a new database session."""
        if not self.SessionLocal:
            raise RuntimeError("Database not initialized")
        return self.SessionLocal()

    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        """Provide a transactional scope around database operations."""
        session = self.get_session()
        try:
            yield session
            session.commit()
        except Exception as exc:
            session.rollback()
            logger.error("Database transaction rolled back: %s", str(exc))
            raise
        finally:
            session.close()

    def init_tables(self, drop_existing: bool = False):
        """Create all ORM database tables."""
        from models.models import Base

        if drop_existing:
            Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        logger.info("Database tables created: %s", list(Base.metadata.tables.keys()))

    def health_check(self, detailed: bool = False) -> dict:
        """Check database connection health."""
        health_info = {
            'healthy': False,
            'timestamp': time.time(),
            'database': self.config.DB_NAME,
            'host': self.config.DB_HOST,
            'dialect': self.engine.dialect.name if self.engine else 'unknown',
        }
        try:
            start_time = time.time()
            with self.session_scope() as session:
                result = session.execute(text("SELECT 1 as test")).fetchone()
                if detailed:
                    health_info['response_time_ms'] = round((time.time() - start_time) * 1000, 2)
                    health_info['test_query_result'] = result[0] if result else None
                    try:
                        jobs_count = session.execute(text("SELECT COUNT(*) FROM jobs")).scalar()
                        health_info['jobs_table_accessible'] = True
                        health_info['total_jobs'] = jobs_count
                    except Exception:
                        health_info['jobs_table_accessible'] = False
            health_info['healthy'] = True
        except (OperationalError, SQLAlchemyError) as exc:
            health_info['error'] = str(exc)
        except Exception as exc:
            health_info['error'] = str(exc)
        return health_info

    def get_connection_info(self) -> dict:
        """Get current database connection metadata."""
        if not self.engine:
            return {'status': 'not_initialized'}
        try:
            url_str = str(self.engine.url)
            if self.config.DB_PASSWORD:
                url_str = url_str.replace(f':{self.config.DB_PASSWORD}@', ':***@')
            return {
                'status': 'connected',
                'dialect': self.engine.dialect.name,
                'url': url_str,
            }
        except Exception as exc:
            return {'status': 'error', 'error': str(exc)}

    def close(self):
        """Close database engine connections."""
        if self.engine:
            self.engine.dispose()
            logger.info("Database connections closed")


db_manager: Optional[DatabaseManager] = None


def get_db_manager(config_name: Optional[str] = None) -> DatabaseManager:
    """Get or create the global database manager instance."""
    global db_manager
    if db_manager is None:
        db_manager = DatabaseManager(config_name)
    return db_manager


def initialize_database(config_name: Optional[str] = None, drop_existing: bool = False):
    """Initialize global database manager and create ORM tables."""
    global db_manager
    if db_manager is not None:
        db_manager.close()
    db_manager = DatabaseManager(config_name)
    db_manager.init_tables(drop_existing=drop_existing)
    return db_manager


def get_db_session() -> Session:
    return get_db_manager().get_session()


def get_db_session_scope():
    return get_db_manager().session_scope()


def init_database(drop_existing: bool = False):
    get_db_manager().init_tables(drop_existing=drop_existing)


def check_database_health(detailed: bool = False) -> dict:
    return get_db_manager().health_check(detailed=detailed)


def get_database_info() -> dict:
    return get_db_manager().get_connection_info()


def close_database():
    global db_manager
    if db_manager:
        db_manager.close()
        db_manager = None


@contextmanager
def temporary_db_manager(config_name: str) -> Generator[DatabaseManager, None, None]:
    temp_manager = DatabaseManager(config_name)
    try:
        yield temp_manager
    finally:
        temp_manager.close()
