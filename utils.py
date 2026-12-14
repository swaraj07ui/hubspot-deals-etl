import decimal
import json
import re
import uuid
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

IDENTIFIER_RE = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]{0,127}$')
SCAN_ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,255}$')


def validate_identifier(name: str, field_name: str = "identifier") -> str:
    """Validate SQL identifier (schema or table name) to prevent SQL injection."""
    if not name or not isinstance(name, str) or not IDENTIFIER_RE.match(name):
        raise ValueError(f"Invalid {field_name}: must match ^[a-zA-Z_][a-zA-Z0-9_]{{0,127}}$")
    return name


def validate_scan_id(scan_id: str) -> str:
    """Validate scan/job identifier format."""
    if not scan_id or not isinstance(scan_id, str) or not SCAN_ID_RE.match(scan_id):
        raise ValueError("Invalid scan ID format")
    return scan_id


def make_json_serializable(obj: Any) -> Any:
    """Convert objects to JSON-serializable format."""
    if obj is None:
        return None
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, (int, float, str)):
        return obj
    if isinstance(obj, (list, tuple)):
        return [make_json_serializable(item) for item in obj]
    if isinstance(obj, dict):
        return {str(key): make_json_serializable(value) for key, value in obj.items()}
    if hasattr(obj, '__dict__'):
        try:
            return {str(k): make_json_serializable(v) for k, v in obj.__dict__.items()}
        except Exception:
            return str(obj)
    return str(obj)


def deep_serialize(data: Any) -> Any:
    """Recursively serialize nested data structures ensuring proper JSON key-value format."""
    if isinstance(data, dict):
        return {str(key): deep_serialize(value) for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return [deep_serialize(item) for item in data]
    return make_json_serializable(data)


def build_dataset_name(organization_id: str, prefix: str = "hubspot_deals") -> str:
    """Build a sanitized SQL schema / dataset name from organization ID."""
    sanitized = re.sub(r'[^a-zA-Z0-9_]', '_', str(organization_id).strip()).strip('_').lower()
    if not sanitized:
        sanitized = "default"
    dataset = f"{prefix}_{sanitized}"
    return validate_identifier(dataset, "dataset_name")


def calculate_duration(start_time_str: str, end_time_str: str) -> Optional[float]:
    """Calculate duration between two ISO datetime strings in seconds."""
    try:
        start_time = datetime.fromisoformat(start_time_str.replace('Z', '+00:00'))
        end_time = datetime.fromisoformat(end_time_str.replace('Z', '+00:00'))
        if start_time.tzinfo is None:
            start_time = start_time.replace(tzinfo=timezone.utc)
        if end_time.tzinfo is None:
            end_time = end_time.replace(tzinfo=timezone.utc)
        return (end_time - start_time).total_seconds()
    except Exception:
        return None


def enhance_filters_with_metadata(
    filters: Dict[str, Any],
    scan_id: str,
    organization_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Attach scan and tenant metadata to filters dictionary."""
    enriched = {
        **(filters or {}),
        'scan_id': scan_id,
    }
    if organization_id is not None:
        enriched['organization_id'] = organization_id
    return enriched


def build_dlt_env_vars(config: Dict[str, Any]) -> Dict[str, str]:
    """Build DLT environment variables from configuration."""
    return {
        'DESTINATION__POSTGRES__CREDENTIALS__DATABASE': config.get('db_name', 'hubspot_deals_data'),
        'DESTINATION__POSTGRES__CREDENTIALS__USERNAME': config.get('db_user', 'postgres'),
        'DESTINATION__POSTGRES__CREDENTIALS__PASSWORD': config.get('db_password', ''),
        'DESTINATION__POSTGRES__CREDENTIALS__HOST': config.get('db_host', 'localhost'),
        'DESTINATION__POSTGRES__CREDENTIALS__PORT': str(config.get('db_port', 5432)),
    }


def parse_hubspot_float(value: Any) -> Optional[float]:
    """Safely convert HubSpot numeric string/number to float."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def parse_hubspot_int(value: Any) -> Optional[int]:
    """Safely convert HubSpot integer string/number to int."""
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return None


def parse_hubspot_bool(value: Any) -> Optional[bool]:
    """Safely convert HubSpot boolean representation to bool."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ('true', '1', 'yes'):
            return True
        if lowered in ('false', '0', 'no'):
            return False
        return None
    return bool(value)


def parse_hubspot_datetime(value: Any) -> Optional[str]:
    """Normalize HubSpot ISO-8601 string or epoch-millisecond timestamp to UTC ISO-8601."""
    if value is None or value == "":
        return None

    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()

    raw = str(value).strip()
    if not raw:
        return None

    # HubSpot sometimes returns epoch milliseconds as numeric strings
    if raw.isdigit() and len(raw) >= 10:
        try:
            ts_val = int(raw)
            if len(raw) >= 13:
                ts_val = ts_val / 1000.0
            return datetime.fromtimestamp(ts_val, tz=timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            return raw

    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return raw


def build_sql_queries(
    dataset_name: str,
    table_name: str,
    limit: int = 100,
    offset: int = 0,
    dialect: str = "postgresql",
) -> Dict[str, str]:
    """Build validated SQL queries for PostgreSQL or SQLite data retrieval."""
    safe_dataset = validate_identifier(dataset_name, "dataset_name")
    safe_limit = max(1, int(limit))
    safe_offset = max(0, int(offset))

    if table_name:
        safe_table = validate_identifier(table_name, "table_name")
    else:
        safe_table = ""

    if dialect == "sqlite":
        sqlite_table = f"{safe_dataset}__{safe_table}" if safe_table else ""
        return {
            'count': f'SELECT COUNT(*) as total FROM "{sqlite_table}"',
            'data': (
                f'SELECT * FROM "{sqlite_table}" '
                f'ORDER BY "_extracted_at" DESC, "id" '
                f'LIMIT {safe_limit} OFFSET {safe_offset}'
            ),
            'columns_schema': f'PRAGMA table_info("{sqlite_table}")',
            'columns_structure': f'SELECT * FROM "{sqlite_table}" LIMIT 0',
            'tables_list': (
                "SELECT name FROM sqlite_master "
                "WHERE type='table' "
                f"AND name LIKE '{safe_dataset}__%' "
                "AND name NOT LIKE '%_dlt%'"
            ),
            'physical_table': sqlite_table,
        }

    full_table_name = f'"{safe_dataset}"."{safe_table}"' if safe_table else ""
    return {
        'count': f"SELECT COUNT(*) as total FROM {full_table_name}",
        'data': (
            f"SELECT * FROM {full_table_name} "
            f'ORDER BY "_extracted_at" DESC, "id" '
            f"LIMIT {safe_limit} OFFSET {safe_offset}"
        ),
        'columns_schema': (
            "SELECT column_name "
            "FROM information_schema.columns "
            f"WHERE table_schema = '{safe_dataset}' "
            f"AND table_name = '{safe_table}' "
            "ORDER BY ordinal_position"
        ),
        'columns_structure': f'SELECT * FROM {full_table_name} LIMIT 0',
        'tables_list': (
            "SELECT table_name "
            "FROM information_schema.tables "
            f"WHERE table_schema = '{safe_dataset}' "
            "AND table_type = 'BASE TABLE' "
            "AND table_name NOT LIKE '_dlt%'"
        ),
        'physical_table': full_table_name,
    }


def convert_db_rows_to_dicts(rows: List[tuple], columns: List[str]) -> List[Dict[str, Any]]:
    """Convert database rows to dictionary format with proper JSON serialization."""
    result = []
    for row in rows:
        row_dict = {}
        if columns:
            for i, value in enumerate(row):
                col_name = columns[i].strip('"').strip("'") if i < len(columns) else f"additional_field_{i}"
                row_dict[col_name] = make_json_serializable(value)
        else:
            for i, value in enumerate(row):
                row_dict[f"field_{i}"] = make_json_serializable(value)
        result.append(row_dict)
    return result


def extract_columns_from_result(result, fallback_columns: List[str] = None) -> Optional[List[str]]:
    """Extract column names from database result."""
    if hasattr(result, 'keys'):
        keys = list(result.keys())
        if keys:
            return keys
    if hasattr(result, 'description') and result.description:
        return [desc[0] for desc in result.description]
    return fallback_columns


def build_pagination_info(total_count: int, limit: int, offset: int) -> Dict[str, Any]:
    """Build pagination metadata dictionary."""
    return {
        "total": total_count,
        "limit": limit,
        "offset": offset,
        "hasMore": offset + limit < total_count,
        "totalPages": max(1, (total_count + limit - 1) // limit) if total_count > 0 else 0,
    }
