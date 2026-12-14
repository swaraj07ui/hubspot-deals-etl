"""Marshmallow validation schemas for HubSpot Deals Extraction API."""

from datetime import datetime
from marshmallow import Schema, ValidationError, fields, post_load, validate


class AuthSchema(Schema):
    """Authentication schema for HubSpot Private App tokens."""

    accessToken = fields.Str(
        required=True,
        validate=[
            validate.Length(min=10),
            validate.Regexp(r'^\S+$', error='Access token cannot contain whitespace'),
        ],
        error_messages={'required': 'Access token is required'},
    )
    tenantUrl = fields.Str(
        required=False,
        allow_none=True,
        validate=validate.Regexp(
            r'^(https?://)?[a-zA-Z0-9.-]+(\.[a-zA-Z]{2,})+(/.*)?$',
            error='Invalid URL format',
        ),
    )
    # Backward compatibility for template typo
    teneantUrl = fields.Str(required=False, allow_none=True)

    @post_load
    def validate_token_format(self, data, **kwargs):
        token = (data.get('accessToken') or '').strip()
        if len(token) < 10:
            raise ValidationError('Access token must be at least 10 characters long', field_name='accessToken')
        data['accessToken'] = token
        return data


class DateRangeSchema(Schema):
    """Date range filter schema (YYYY-MM-DD)."""

    startDate = fields.Str(
        validate=validate.Regexp(r'^\d{4}-\d{2}-\d{2}$', error='Date must be in YYYY-MM-DD format'),
        allow_none=True,
    )
    endDate = fields.Str(
        validate=validate.Regexp(r'^\d{4}-\d{2}-\d{2}$', error='Date must be in YYYY-MM-DD format'),
        allow_none=True,
    )

    @post_load
    def validate_date_range(self, data, **kwargs):
        start_date = data.get('startDate')
        end_date = data.get('endDate')
        if start_date and end_date:
            start = datetime.strptime(start_date, '%Y-%m-%d')
            end = datetime.strptime(end_date, '%Y-%m-%d')
            if start > end:
                raise ValidationError('Start date must be before end date')
        return data


class FiltersSchema(Schema):
    """HubSpot Deals extraction filters schema."""

    properties = fields.List(
        fields.Str(),
        allow_none=True,
        validate=validate.Length(min=1),
        error_messages={'validator_failed': 'Properties list cannot be empty'},
    )
    archived = fields.Bool(load_default=False)
    includeArchived = fields.Bool(load_default=False)
    includeProperties = fields.Bool(load_default=True)
    batchSize = fields.Int(validate=validate.Range(min=1, max=100), load_default=100)
    checkpointInterval = fields.Int(validate=validate.Range(min=1, max=100), load_default=5)
    dateRange = fields.Nested(DateRangeSchema, allow_none=True)

    @post_load
    def normalize_archived(self, data, **kwargs):
        if 'archived' not in data and 'includeArchived' in data:
            data['archived'] = data['includeArchived']
        return data


class ScanConfigSchema(Schema):
    """Scan configuration schema."""

    scanId = fields.Str(
        required=True,
        validate=[
            validate.Length(min=1, max=255),
            validate.Regexp(
                r'^[a-zA-Z0-9_-]+$',
                error='Scan ID can only contain letters, numbers, underscores, and hyphens',
            ),
        ],
        error_messages={'required': 'Scan ID is required'},
    )
    organizationId = fields.Str(
        required=True,
        validate=[
            validate.Length(min=1, max=255),
            validate.Regexp(
                r'^[a-zA-Z0-9_-]+$',
                error='Organization ID can only contain letters, numbers, underscores, and hyphens',
            ),
        ],
        error_messages={'required': 'Organization ID is required'},
    )
    type = fields.List(
        fields.Str(validate=validate.OneOf(['deal', 'deals'])),
        required=True,
        validate=validate.Length(min=1),
        error_messages={
            'required': 'Type is required',
            'validator_failed': 'Type must contain at least one value ("deal" or "deals")',
        },
    )
    auth = fields.Nested(
        AuthSchema,
        required=True,
        error_messages={'required': 'Authentication is required'},
    )
    filters = fields.Nested(FiltersSchema, load_default=dict)


class ScanRequestSchema(Schema):
    """Top-level scan request wrapper schema."""

    config = fields.Nested(
        ScanConfigSchema,
        required=True,
        error_messages={'required': 'Config is required'},
    )


class PaginationSchema(Schema):
    """Pagination parameters schema."""

    limit = fields.Int(
        validate=validate.Range(min=1, max=1000),
        load_default=100,
        error_messages={'validator_failed': 'Limit must be between 1 and 1000'},
    )
    offset = fields.Int(
        validate=validate.Range(min=0),
        load_default=0,
        error_messages={'validator_failed': 'Offset cannot be negative'},
    )


class CleanupRequestSchema(Schema):
    """Cleanup request schema."""

    daysOld = fields.Int(
        validate=validate.Range(min=1, max=365),
        load_default=7,
        error_messages={'validator_failed': 'daysOld must be between 1 and 365 days'},
    )


class ScanConfig:
    """Scan configuration data holder."""

    def __init__(self, scanId: str, organizationId: str, type: list, auth: dict, filters: dict = None):
        self.scanId = scanId
        self.organizationId = organizationId
        self.type = type
        self.auth = auth
        self.filters = filters or {}


scan_config_schema = ScanConfigSchema()
scan_request_schema = ScanRequestSchema()
pagination_schema = PaginationSchema()
cleanup_request_schema = CleanupRequestSchema()


def validate_scan_request(json_data: dict) -> dict:
    """Validate scan request JSON payload and return normalized config dict."""
    validated = scan_request_schema.load(json_data)
    return validated['config']


def validate_pagination_params(limit, offset, max_limit: int = 1000) -> tuple:
    """Validate pagination query parameters."""
    class DynamicPaginationSchema(PaginationSchema):
        limit = fields.Int(
            validate=validate.Range(min=1, max=max_limit),
            load_default=min(100, max_limit),
            error_messages={'validator_failed': f'Limit must be between 1 and {max_limit}'},
        )

    validated = DynamicPaginationSchema().load({'limit': limit, 'offset': offset})
    return validated['limit'], validated['offset']


def validate_cleanup_request(json_data: dict) -> int:
    """Validate cleanup request payload and return daysOld."""
    validated = cleanup_request_schema.load(json_data)
    return validated['daysOld']
