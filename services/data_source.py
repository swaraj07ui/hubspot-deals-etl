"""DLT data source implementation for HubSpot CRM Deals extraction."""

from datetime import datetime, timezone
import json
from typing import Any, Callable, Dict, Iterator, List, Optional
import dlt

from loki_logger import get_logger
from utils import (
    parse_hubspot_bool,
    parse_hubspot_datetime,
    parse_hubspot_float,
    parse_hubspot_int,
)
from .hubspot_api_service import HubSpotAPIService

FLOAT_DEAL_FIELDS = {
    'amount',
    'amount_in_home_currency',
    'hs_forecast_amount',
    'hs_projected_amount',
    'hs_projected_amount_in_home_currency',
    'hs_closed_amount',
    'hs_closed_amount_in_home_currency',
    'hs_acv',
    'hs_arr',
    'hs_mrr',
    'hs_tcv',
    'hs_deal_stage_probability',
    'hs_forecast_probability',
    'days_to_close',
    'hs_days_to_close_raw',
}

INT_DEAL_FIELDS = {
    'num_associated_contacts',
    'num_contacted_notes',
    'num_notes',
}

BOOL_DEAL_FIELDS = {
    'archived',
    'hs_is_closed',
    'hs_is_closed_won',
    'hs_is_closed_lost',
    'hs_is_deal_split',
}

DATETIME_DEAL_FIELDS = {
    'createdate',
    'closedate',
    'hs_lastmodifieddate',
    'created_at',
    'updated_at',
    'notes_last_updated',
    'notes_last_contacted',
    'notes_next_activity_date',
    'hubspot_owner_assigneddate',
}


def transform_deal_record(
    raw_deal: Dict[str, Any],
    scan_id: str,
    tenant_id: str,
    page_number: int,
    requested_properties: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Transform a raw HubSpot deal payload into a normalized PostgreSQL/DLT record.

    Applies numeric, boolean, and UTC ISO-8601 timestamp conversions and injects
    mandatory ETL metadata fields (_extracted_at, _scan_id, _tenant_id).
    """
    deal_id = str(raw_deal.get('id') or raw_deal.get('hs_object_id') or '')
    properties = raw_deal.get('properties') or {}

    if requested_properties:
        selected_props = {
            prop: properties.get(prop)
            for prop in requested_properties
            if prop in properties
        }
    else:
        selected_props = dict(properties)

    record: Dict[str, Any] = {
        'id': deal_id,
        'hs_object_id': str(properties.get('hs_object_id') or deal_id),
        'created_at': parse_hubspot_datetime(raw_deal.get('createdAt') or properties.get('createdate')),
        'updated_at': parse_hubspot_datetime(raw_deal.get('updatedAt') or properties.get('hs_lastmodifieddate')),
        'archived': parse_hubspot_bool(raw_deal.get('archived', False)),
    }

    for key, val in selected_props.items():
        if key in FLOAT_DEAL_FIELDS:
            record[key] = parse_hubspot_float(val)
        elif key in INT_DEAL_FIELDS:
            record[key] = parse_hubspot_int(val)
        elif key in BOOL_DEAL_FIELDS:
            record[key] = parse_hubspot_bool(val)
        elif key in DATETIME_DEAL_FIELDS:
            record[key] = parse_hubspot_datetime(val)
        else:
            record[key] = val

    record['raw_properties'] = json.dumps(properties, default=str)
    record.update({
        '_extracted_at': datetime.now(timezone.utc).isoformat(),
        '_scan_id': scan_id,
        '_tenant_id': tenant_id,
        '_page_number': page_number,
        '_source_service': 'hubspot_deals',
    })
    return record


def create_data_source(
    job_config: Dict[str, Any],
    auth_config: Dict[str, Any],
    filters: Dict[str, Any],
    checkpoint_callback: Optional[Callable] = None,
    check_cancel_callback: Optional[Callable] = None,
    check_pause_callback: Optional[Callable] = None,
    resume_from: Optional[Dict[str, Any]] = None,
    api_service: Optional[HubSpotAPIService] = None,
):
    """
    Create DLT source resources for HubSpot Deals extraction with checkpoint support.
    """
    logger = get_logger(__name__)
    client = api_service or HubSpotAPIService()

    access_token = (auth_config or {}).get('accessToken')
    if not access_token:
        raise ValueError("Missing required auth parameter: accessToken")

    organization_id = (
        (job_config or {}).get('organizationId')
        or (filters or {}).get('organization_id')
    )
    if not organization_id:
        raise ValueError("Missing required job parameter: organizationId")

    scan_id = (
        (filters or {}).get('scan_id')
        or (job_config or {}).get('scanId')
        or 'unknown'
    )

    checkpoint_interval = max(1, int((filters or {}).get('checkpointInterval') or (filters or {}).get('checkpoint_interval') or 5))
    batch_size = max(1, min(int((filters or {}).get('batchSize') or (filters or {}).get('batch_size') or 100), 100))
    include_archived = bool((filters or {}).get('archived', (filters or {}).get('includeArchived', False)))
    requested_properties = (filters or {}).get('properties') or None
    date_range = (filters or {}).get('dateRange') or {}
    start_date = date_range.get('startDate')
    end_date = date_range.get('endDate')
    include_properties_table = bool((filters or {}).get('includeProperties', True))

    def _save_checkpoint(
        phase: str,
        records_processed: int,
        cursor: Optional[str],
        page_number: int,
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not checkpoint_callback:
            return
        payload = {
            'phase': phase,
            'records_processed': records_processed,
            'cursor': cursor,
            'page_number': page_number,
            'batch_size': batch_size,
            'checkpoint_data': {
                'service': 'hubspot_deals',
                'tenant_id': organization_id,
                **(extra_data or {}),
            },
        }
        try:
            checkpoint_callback(scan_id, payload)
        except Exception as cp_err:
            logger.warning(
                "Failed to save checkpoint",
                extra={'job_id': scan_id, 'phase': phase, 'error': str(cp_err)},
            )

    @dlt.resource(name="deal_properties", write_disposition="replace", primary_key="name")
    def get_deal_properties() -> Iterator[Dict[str, Any]]:
        """Extract HubSpot deal property schema definitions."""
        logger.info("Extracting HubSpot deal properties", extra={'scan_id': scan_id, 'tenant_id': organization_id})
        data = client.get_deal_properties(access_token, archived=include_archived)
        extracted_at = datetime.now(timezone.utc).isoformat()
        for prop_def in data.get('results', []):
            item = {
                'name': prop_def.get('name'),
                'label': prop_def.get('label'),
                'type': prop_def.get('type'),
                'field_type': prop_def.get('fieldType'),
                'group_name': prop_def.get('groupName'),
                'description': prop_def.get('description'),
                'calculated': prop_def.get('calculated'),
                'external_options': prop_def.get('externalOptions'),
                'has_unique_value': prop_def.get('hasUniqueValue'),
                'hidden': prop_def.get('hidden'),
                'hubspot_defined': prop_def.get('hubspotDefined'),
                'options': json.dumps(prop_def.get('options', [])),
                '_extracted_at': extracted_at,
                '_scan_id': scan_id,
                '_tenant_id': organization_id,
                '_extraction_type': 'deal_property',
            }
            yield item

    @dlt.resource(name="deals", write_disposition="merge", primary_key="id")
    def get_deals() -> Iterator[Dict[str, Any]]:
        """Extract HubSpot CRM deals with cursor pagination, checkpointing, and transformations."""
        if resume_from:
            after_cursor = resume_from.get('cursor')
            page_count = int(resume_from.get('page_number', 0))
            total_records = int(resume_from.get('records_processed', 0))
            logger.info(
                "Resuming HubSpot deals extraction from checkpoint",
                extra={'scan_id': scan_id, 'page_number': page_count + 1, 'records_processed': total_records},
            )
        else:
            after_cursor = None
            page_count = 0
            total_records = 0
            logger.info(
                "Starting fresh HubSpot deals extraction",
                extra={'scan_id': scan_id, 'tenant_id': organization_id},
            )

        max_pages = 10000
        while page_count < max_pages:
            try:
                if check_cancel_callback and check_cancel_callback(scan_id):
                    _save_checkpoint(
                        'deals_cancelled',
                        total_records,
                        after_cursor,
                        page_count,
                        {'cancellation_reason': 'user_requested'},
                    )
                    logger.info("Deals extraction cancelled", extra={'scan_id': scan_id, 'page': page_count})
                    break

                if check_pause_callback and check_pause_callback(scan_id):
                    _save_checkpoint(
                        'deals_paused',
                        total_records,
                        after_cursor,
                        page_count,
                        {'pause_reason': 'user_requested', 'paused_at': datetime.now(timezone.utc).isoformat()},
                    )
                    logger.info("Deals extraction paused", extra={'scan_id': scan_id, 'page': page_count})
                    break

                if start_date or end_date:
                    data = client.search_deals(
                        access_token=access_token,
                        start_date=start_date,
                        end_date=end_date,
                        limit=batch_size,
                        after=after_cursor,
                        properties=requested_properties,
                    )
                else:
                    data = client.get_deals(
                        access_token=access_token,
                        limit=batch_size,
                        after=after_cursor,
                        properties=requested_properties,
                        archived=include_archived,
                    )

                deals = data.get('results', [])
                next_cursor = (
                    data.get('paging', {}).get('next', {}).get('after')
                )

                page_records = 0
                for raw_deal in deals:
                    if check_pause_callback and check_pause_callback(scan_id):
                        _save_checkpoint(
                            'deals_paused_mid_page',
                            total_records + page_records,
                            after_cursor,
                            page_count,
                            {'pause_reason': 'user_requested_mid_page', 'records_completed_in_page': page_records},
                        )
                        return

                    if check_cancel_callback and check_cancel_callback(scan_id):
                        _save_checkpoint(
                            'deals_cancelled_mid_page',
                            total_records + page_records,
                            after_cursor,
                            page_count,
                            {'cancellation_reason': 'user_requested_mid_page'},
                        )
                        return

                    transformed = transform_deal_record(
                        raw_deal=raw_deal,
                        scan_id=scan_id,
                        tenant_id=organization_id,
                        page_number=page_count + 1,
                        requested_properties=requested_properties,
                    )
                    yield transformed
                    page_records += 1

                total_records += page_records
                page_count += 1

                if next_cursor:
                    if page_count % checkpoint_interval == 0:
                        _save_checkpoint(
                            'deals',
                            total_records,
                            next_cursor,
                            page_count,
                            {'pages_processed': page_count, 'last_page_records': page_records},
                        )
                    after_cursor = next_cursor
                else:
                    _save_checkpoint(
                        'deals_completed',
                        total_records,
                        None,
                        page_count,
                        {'completion_status': 'success', 'total_pages': page_count, 'final_total': total_records},
                    )
                    logger.info(
                        "HubSpot deals extraction completed",
                        extra={'scan_id': scan_id, 'total_records': total_records, 'total_pages': page_count},
                    )
                    break

            except Exception as exc:
                _save_checkpoint(
                    'deals_error',
                    total_records,
                    after_cursor,
                    page_count,
                    {'error': str(exc), 'error_page': page_count + 1},
                )
                logger.error(
                    "Error extracting HubSpot deals page",
                    extra={'scan_id': scan_id, 'page': page_count + 1, 'error': str(exc)},
                    exc_info=True,
                )
                raise

    if include_properties_table:
        return [get_deal_properties, get_deals]
    return [get_deals]
