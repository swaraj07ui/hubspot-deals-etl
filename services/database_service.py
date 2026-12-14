"""Database query and cleanup service for extracted DLT datasets."""

import logging
from typing import Any, Dict, List, Optional
import dlt
from sqlalchemy import inspect, text

from models.database import get_db_manager
from utils import (
    build_pagination_info,
    build_sql_queries,
    convert_db_rows_to_dicts,
    extract_columns_from_result,
    validate_identifier,
    validate_scan_id,
)


class DatabaseService:
    """Queries and cleans up DLT-extracted HubSpot deal tables across PostgreSQL or SQLite."""

    def __init__(self, pipeline_name: str, destination, db_manager=None):
        self.pipeline_name = pipeline_name
        self.destination = destination
        self._db_manager = db_manager
        self.logger = logging.getLogger(__name__)

    def _get_manager(self):
        return self._db_manager or get_db_manager()

    def _is_sqlite(self) -> bool:
        try:
            manager = self._get_manager()
            return manager.engine is not None and manager.engine.dialect.name == "sqlite"
        except Exception:
            return False

    def get_table_columns(self, client, dataset_name: str, table_name: str, dialect: str = "postgresql") -> List[str]:
        """Get column names for a table."""
        queries = build_sql_queries(dataset_name, table_name, dialect=dialect)

        if dialect == "sqlite":
            try:
                rows = client.execute(text(queries['columns_schema'])).fetchall()
                cols = [row[1] for row in rows]
                if cols:
                    return cols
            except Exception as exc:
                self.logger.warning("Could not read SQLite columns via PRAGMA: %s", exc)
            return []

        try:
            schema_result = client.execute_sql(queries['columns_schema'])
            schema_rows = schema_result.fetchall() if hasattr(schema_result, 'fetchall') else list(schema_result)
            columns = [row[0] for row in schema_rows]
            if columns:
                return columns
        except Exception as exc:
            self.logger.warning("Could not get columns from information_schema: %s", exc)

        try:
            structure_result = client.execute_sql(queries['columns_structure'])
            return extract_columns_from_result(structure_result) or []
        except Exception as exc:
            self.logger.warning("Could not get columns from LIMIT 0 query: %s", exc)
            return []

    def execute_count_query(self, client, query: str, is_sqlalchemy: bool = False) -> int:
        """Execute a count query and return integer count."""
        try:
            if is_sqlalchemy:
                row = client.execute(text(query)).fetchone()
                return int(row[0]) if row else 0
            result = client.execute_sql(query)
            if hasattr(result, 'fetchone'):
                count_row = result.fetchone()
                return int(count_row[0]) if count_row else 0
            result_list = list(result)
            return int(result_list[0][0]) if result_list else 0
        except Exception as exc:
            self.logger.warning("Error executing count query: %s", exc)
            return 0

    def execute_data_query(
        self,
        client,
        query: str,
        columns: List[str],
        is_sqlalchemy: bool = False,
    ) -> List[Dict[str, Any]]:
        """Execute a data query and return serialized row dictionaries."""
        try:
            if is_sqlalchemy:
                result = client.execute(text(query))
                if not columns:
                    columns = extract_columns_from_result(result) or []
                rows = result.fetchall()
            else:
                result = client.execute_sql(query)
                if not columns:
                    columns = extract_columns_from_result(result) or []
                rows = result.fetchall() if hasattr(result, 'fetchall') else list(result)
            return convert_db_rows_to_dicts(rows, columns)
        except Exception as exc:
            self.logger.error("Error executing data query: %s", exc)
            return []

    def get_available_tables(self, client, dataset_name: str, dialect: str = "postgresql") -> List[str]:
        """Get list of available non-system tables in dataset."""
        safe_dataset = validate_identifier(dataset_name, "dataset_name")
        queries = build_sql_queries(safe_dataset, "", dialect=dialect)
        try:
            if dialect == "sqlite":
                rows = client.execute(text(queries['tables_list'])).fetchall()
                prefix = f"{safe_dataset}__"
                return [row[0][len(prefix):] for row in rows if row[0].startswith(prefix)]

            tables_result = client.execute_sql(queries['tables_list'])
            table_rows = tables_result.fetchall() if hasattr(tables_result, 'fetchall') else list(tables_result)
            return [row[0] for row in table_rows]
        except Exception as exc:
            self.logger.warning("Error getting tables: %s", exc)
            return []

    def get_scan_data(
        self,
        dataset_name: str,
        table_name: str = "deals",
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Get extracted scan data with pagination."""
        try:
            safe_dataset = validate_identifier(dataset_name, "dataset_name")
            safe_table = validate_identifier(table_name, "table_name")
        except ValueError as exc:
            return {"success": False, "message": str(exc)}

        if self._is_sqlite():
            return self._get_scan_data_sqlite(safe_dataset, safe_table, limit, offset)

        try:
            pipeline = dlt.pipeline(
                pipeline_name=self.pipeline_name,
                destination=self.destination,
                dataset_name=safe_dataset,
            )

            with pipeline.sql_client() as client:
                available_tables = self.get_available_tables(client, safe_dataset, dialect="postgresql")
                if available_tables and safe_table not in available_tables:
                    return {
                        "success": False,
                        "message": f"Table '{safe_table}' not found in dataset '{safe_dataset}'",
                    }

                queries = build_sql_queries(safe_dataset, safe_table, limit, offset, dialect="postgresql")
                total_count = self.execute_count_query(client, queries['count'])
                columns = self.get_table_columns(client, safe_dataset, safe_table, dialect="postgresql")
                rows = self.execute_data_query(client, queries['data'], columns)

                return {
                    "success": True,
                    "data": {
                        "tableName": safe_table,
                        "records": rows,
                        "pagination": build_pagination_info(total_count, limit, offset),
                        "availableTables": available_tables,
                        "columns": columns,
                    },
                }
        except Exception as exc:
            self.logger.error("Error getting scan data: %s", exc)
            return {"success": False, "message": f"Failed to retrieve scan data: {exc}"}

    def _get_scan_data_sqlite(
        self,
        dataset_name: str,
        table_name: str,
        limit: int,
        offset: int,
    ) -> Dict[str, Any]:
        """SQLite implementation of get_scan_data for deterministic local/seeded tests."""
        try:
            manager = self._get_manager()
            with manager.engine.connect() as conn:
                available_tables = self.get_available_tables(conn, dataset_name, dialect="sqlite")
                if table_name not in available_tables:
                    return {
                        "success": False,
                        "message": f"Table '{table_name}' not found in dataset '{dataset_name}'",
                    }
                queries = build_sql_queries(dataset_name, table_name, limit, offset, dialect="sqlite")
                total_count = self.execute_count_query(conn, queries['count'], is_sqlalchemy=True)
                columns = self.get_table_columns(conn, dataset_name, table_name, dialect="sqlite")
                rows = self.execute_data_query(conn, queries['data'], columns, is_sqlalchemy=True)

                return {
                    "success": True,
                    "data": {
                        "tableName": table_name,
                        "records": rows,
                        "pagination": build_pagination_info(total_count, limit, offset),
                        "availableTables": available_tables,
                        "columns": columns,
                    },
                }
        except Exception as exc:
            self.logger.error("Error getting SQLite scan data: %s", exc)
            return {"success": False, "message": f"Failed to retrieve scan data: {exc}"}

    def get_tables_with_counts(
        self,
        dataset_name: str,
        table_info: Optional[Dict[str, int]] = None,
    ) -> List[Dict[str, Any]]:
        """Get available tables with their row counts."""
        safe_dataset = validate_identifier(dataset_name, "dataset_name")

        if self._is_sqlite():
            try:
                manager = self._get_manager()
                with manager.engine.connect() as conn:
                    available_tables = self.get_available_tables(conn, safe_dataset, dialect="sqlite")
                    tables = []
                    for tbl in available_tables:
                        queries = build_sql_queries(safe_dataset, tbl, dialect="sqlite")
                        row_count = self.execute_count_query(conn, queries['count'], is_sqlalchemy=True)
                        tables.append({
                            "name": tbl,
                            "rowCount": row_count,
                            "extractedCount": table_info.get(tbl, row_count) if table_info else row_count,
                        })
                    return tables
            except Exception as exc:
                self.logger.warning("Error getting SQLite table list: %s", exc)
                return []

        try:
            pipeline = dlt.pipeline(
                pipeline_name=self.pipeline_name,
                destination=self.destination,
                dataset_name=safe_dataset,
            )
            with pipeline.sql_client() as client:
                available_tables = self.get_available_tables(client, safe_dataset, dialect="postgresql")
                tables = []
                for tbl in available_tables:
                    safe_tbl = validate_identifier(tbl, "table_name")
                    count_query = f'SELECT COUNT(*) FROM "{safe_dataset}"."{safe_tbl}"'
                    row_count = self.execute_count_query(client, count_query)
                    tables.append({
                        "name": tbl,
                        "rowCount": row_count,
                        "extractedCount": table_info.get(tbl, row_count) if table_info else row_count,
                    })
                return tables
        except Exception as exc:
            self.logger.warning("Error getting table list: %s", exc)
            return [{
                "name": "deals",
                "rowCount": 0,
                "extractedCount": 0,
            }]

    def get_database_info(self) -> Dict[str, Any]:
        """Get database statistics and health information."""
        if self._is_sqlite():
            try:
                manager = self._get_manager()
                inspector = inspect(manager.engine)
                table_names = inspector.get_table_names()
                return {
                    "connected": True,
                    "dialect": "sqlite",
                    "database": manager.config.DB_NAME,
                    "total_tables": len(table_names),
                    "total_schemas": 1,
                    "schemas": {"main": table_names},
                    "health_check_passed": True,
                }
            except Exception as exc:
                return {
                    "connected": False,
                    "error": str(exc),
                    "health_check_passed": False,
                    "schemas": {},
                }

        try:
            pipeline = dlt.pipeline(
                pipeline_name=self.pipeline_name,
                destination=self.destination,
            )
            with pipeline.sql_client() as client:
                size_info = None
                try:
                    size_result = client.execute_sql(
                        "SELECT pg_size_pretty(pg_database_size(current_database())), pg_database_size(current_database())"
                    )
                    size_info = size_result.fetchone() if hasattr(size_result, 'fetchone') else list(size_result)[0]
                except Exception:
                    pass

                table_result = client.execute_sql(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('information_schema', 'pg_catalog')"
                )
                table_count = (table_result.fetchone() if hasattr(table_result, 'fetchone') else list(table_result)[0])[0]

                schema_result = client.execute_sql(
                    "SELECT COUNT(DISTINCT table_schema) FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('information_schema', 'pg_catalog', 'pg_toast')"
                )
                schema_count = (schema_result.fetchone() if hasattr(schema_result, 'fetchone') else list(schema_result)[0])[0]

                all_tables_result = client.execute_sql(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('information_schema', 'pg_catalog', 'pg_toast') "
                    "ORDER BY table_schema, table_name"
                )
                table_rows = all_tables_result.fetchall() if hasattr(all_tables_result, 'fetchall') else list(all_tables_result)
                schemas: Dict[str, List[str]] = {}
                for schema_name, tbl_name in table_rows:
                    schemas.setdefault(schema_name, []).append(tbl_name)

                conn_info = None
                try:
                    conn_result = client.execute_sql(
                        "SELECT current_database(), current_user, inet_server_addr(), inet_server_port()"
                    )
                    conn_info = conn_result.fetchone() if hasattr(conn_result, 'fetchone') else list(conn_result)[0]
                except Exception:
                    pass

            return {
                "connected": True,
                "database": conn_info[0] if conn_info else "hubspot_deals_data",
                "user": conn_info[1] if conn_info else "postgres",
                "host": str(conn_info[2]) if conn_info and conn_info[2] else "postgres",
                "port": conn_info[3] if conn_info else 5432,
                "size_pretty": size_info[0] if size_info else "unknown",
                "size_bytes": size_info[1] if size_info else 0,
                "total_tables": table_count,
                "total_schemas": schema_count,
                "schemas": schemas,
                "health_check_passed": True,
            }
        except Exception as exc:
            self.logger.error("Error getting database info: %s", exc)
            return {
                "connected": False,
                "error": str(exc),
                "health_check_passed": False,
                "schemas": {},
            }

    def remove_dataset_tables(self, dataset_name: str, scan_id: str) -> int:
        """Safely remove records belonging to scan_id from dataset tables."""
        try:
            safe_dataset = validate_identifier(dataset_name, "dataset_name")
            safe_scan_id = validate_scan_id(scan_id)
        except ValueError as exc:
            self.logger.warning("Invalid identifier in remove_dataset_tables: %s", exc)
            return 0

        if self._is_sqlite():
            records_removed = 0
            try:
                manager = self._get_manager()
                with manager.engine.begin() as conn:
                    available_tables = self.get_available_tables(conn, safe_dataset, dialect="sqlite")
                    for tbl in available_tables:
                        safe_tbl = validate_identifier(tbl, "table_name")
                        physical = f"{safe_dataset}__{safe_tbl}"
                        res = conn.execute(
                            text(f'DELETE FROM "{physical}" WHERE _scan_id = :scan_id'),
                            {"scan_id": safe_scan_id},
                        )
                        records_removed += res.rowcount or 0
                return records_removed
            except Exception as exc:
                self.logger.error("Error removing SQLite scan data: %s", exc)
                return 0

        try:
            records_removed = 0
            pipeline = dlt.pipeline(
                pipeline_name=self.pipeline_name,
                destination=self.destination,
                dataset_name=safe_dataset,
            )
            with pipeline.sql_client() as client:
                tables = self.get_available_tables(client, safe_dataset, dialect="postgresql")
                for tbl in tables:
                    safe_tbl = validate_identifier(tbl, "table_name")
                    try:
                        res = client.execute_sql(
                            f'DELETE FROM "{safe_dataset}"."{safe_tbl}" WHERE _scan_id = %s',
                            safe_scan_id,
                        )
                        if hasattr(res, 'rowcount') and res.rowcount is not None:
                            records_removed += res.rowcount
                    except Exception as tbl_err:
                        self.logger.warning("Error deleting from table %s: %s", safe_tbl, tbl_err)
            return records_removed
        except Exception as exc:
            self.logger.error("Error removing scan data for %s: %s", safe_scan_id, exc)
            return 0
