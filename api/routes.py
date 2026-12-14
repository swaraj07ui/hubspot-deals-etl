"""Flask-RESTX route definitions and v1 compatibility blueprint for HubSpot Deals API."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import uuid
from flask import Blueprint, g, jsonify, request
from flask_restx import Api, Namespace, Resource
from marshmallow import ValidationError

from config import get_config
from loki_logger import get_logger, log_business_event, log_security_event
from services.extraction_service import ExtractionService
from utils import validate_scan_id
from .schemas import (
    validate_cleanup_request,
    validate_pagination_params,
    validate_scan_request,
)
from .swagger_schemas import register_models

logger = get_logger(__name__)
executor = ThreadPoolExecutor(max_workers=4)


class APIHandlers:
    """Shared request handlers powering both /api and /api/v1 routes without logic duplication."""

    def __init__(self, config, extraction_service: ExtractionService):
        self.config = config
        self.api_config = config.get_api_config()
        self.extraction_service = extraction_service

    @staticmethod
    def _validate_id(scan_id: str):
        try:
            return validate_scan_id(scan_id), None
        except ValueError:
            return None, (
                {
                    "success": False,
                    "message": "Invalid scan ID format",
                    "error": "Invalid scan ID format",
                },
                400,
            )

    def start_scan(self):
        request_id = getattr(g, 'request_id', str(uuid.uuid4()))
        json_data = request.get_json(silent=True)
        if not json_data or not isinstance(json_data, dict):
            return {
                "success": False,
                "message": "Invalid or missing JSON payload",
                "error": "Invalid or missing JSON payload",
            }, 400

        try:
            validated_config = validate_scan_request(json_data)
        except ValidationError as err:
            logger.warning("Scan request validation failed", extra={'request_id': request_id, 'errors': err.messages})
            return {
                "success": False,
                "message": f"Configuration validation failed: {err.messages}",
                "error": f"Configuration validation failed: {err.messages}",
                "validation_errors": err.messages,
            }, 400

        scan_id = validated_config['scanId']
        existing_scan = self.extraction_service.get_scan_status(scan_id)
        if existing_scan:
            return {
                "success": False,
                "message": f"A scan with ID '{scan_id}' already exists",
                "error": f"A scan with ID '{scan_id}' already exists",
            }, 409

        access_token = validated_config['auth']['accessToken']
        creds_ok, auth_status, auth_err = self.extraction_service.validate_scan_credentials(access_token)
        if not creds_ok and auth_status in (401, 403):
            return {
                "success": False,
                "message": auth_err or "Invalid or unauthorized HubSpot API token",
                "error": auth_err or "Invalid or unauthorized HubSpot API token",
            }, 401

        try:
            self.extraction_service.create_scan_job(validated_config)
        except Exception as create_err:
            # Handle concurrent race if another request inserted the same scanId first
            if self.extraction_service.get_scan_status(scan_id):
                return {
                    "success": False,
                    "message": f"A scan with ID '{scan_id}' already exists",
                    "error": f"A scan with ID '{scan_id}' already exists",
                }, 409
            logger.error("Failed creating job %s: %s", scan_id, create_err, exc_info=True)
            return {
                "success": False,
                "message": f"Failed to initialize scan: {create_err}",
                "error": str(create_err),
            }, 500

        executor.submit(self.extraction_service.run_scan_sync, scan_id)

        log_business_event(
            logger,
            "scan_creation_accepted",
            scan_id=scan_id,
            organization_id=validated_config['organizationId'],
        )
        return {
            "success": True,
            "scanId": scan_id,
            "status": "pending",
            "message": "Scan initialization accepted and is now processing in the background.",
        }, 202

    def get_scan_status(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        scan_status = self.extraction_service.get_scan_status(safe_id)
        if not scan_status:
            return {
                "success": False,
                "message": f"No scan found with ID: {safe_id}",
                "error": f"No scan found with ID: {safe_id}",
            }, 404
        return {"success": True, "data": scan_status}, 200

    def cancel_scan(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        result = self.extraction_service.cancel_scan(safe_id)
        if result.get('success'):
            return result, 200
        status_code = 404 if result.get('error_type') == 'not_found' else 409
        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def pause_scan(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        result = self.extraction_service.pause_scan(safe_id)
        if result.get('success'):
            return result, 200
        status_code = 404 if result.get('error_type') == 'not_found' else 409
        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def resume_scan(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        result = self.extraction_service.prepare_resume_scan(safe_id)
        if result.get('success'):
            executor.submit(self.extraction_service.run_scan_sync, safe_id)
            return result, 202
        status_code = 404 if result.get('error_type') == 'not_found' else 409
        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def list_scans(self):
        organization_id = request.args.get('organizationId')
        try:
            limit, offset = validate_pagination_params(
                request.args.get('limit', self.api_config['default_scan_list_limit']),
                request.args.get('offset', 0),
                max_limit=self.api_config['max_scan_list_limit'],
            )
        except ValidationError as err:
            return {
                "success": False,
                "message": f"Validation error: {err.messages}",
                "error": f"Validation error: {err.messages}",
                "validation_errors": err.messages,
            }, 400

        scans = self.extraction_service.list_scans(organization_id, limit, offset)
        total = self.extraction_service.count_scans(organization_id)
        return {
            "success": True,
            "data": {
                "scans": scans,
                "pagination": {
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "hasMore": (offset + len(scans)) < total,
                    "returned": len(scans),
                },
            },
        }, 200

    def get_scan_statistics(self):
        organization_id = request.args.get('organizationId')
        statistics = self.extraction_service.get_scan_statistics(organization_id)
        return {"success": True, "data": statistics}, 200

    def get_available_tables(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        result = self.extraction_service.get_available_tables(safe_id)
        if result.get('success'):
            return {"success": True, "data": result['data']}, 200
        status_code = 404 if result.get('error_type') == 'not_found' else 409
        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def get_scan_results(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp

        table_name = request.args.get('tableName', 'deals')
        try:
            limit, offset = validate_pagination_params(
                request.args.get('limit', self.api_config['default_results_limit']),
                request.args.get('offset', 0),
                max_limit=self.api_config['max_results_limit'],
            )
        except ValidationError as err:
            return {
                "success": False,
                "message": f"Validation error: {err.messages}",
                "error": f"Validation error: {err.messages}",
                "validation_errors": err.messages,
            }, 400

        result = self.extraction_service.get_scan_results(safe_id, table_name, limit, offset)
        if result.get('success'):
            return {"success": True, "data": result['data']}, 200

        error_type = result.get('error_type')
        if error_type == 'not_found':
            status_code = 404
        elif error_type == 'invalid_state':
            status_code = 409
        else:
            status_code = 400

        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def remove_scan(self, scan_id: str):
        safe_id, err_resp = self._validate_id(scan_id)
        if err_resp:
            return err_resp
        result = self.extraction_service.remove_scan(safe_id)
        if result.get('success'):
            return result, 200
        status_code = 404 if result.get('error_type') == 'not_found' else 409
        return {
            "success": False,
            "message": result.get('message'),
            "error": result.get('message'),
        }, status_code

    def get_pipeline_info(self):
        return {"success": True, "data": self.extraction_service.get_pipeline_info()}, 200

    def cleanup_scans(self):
        json_data = request.get_json(silent=True)
        if json_data is None and request.data:
            return {
                "success": False,
                "message": "Invalid JSON format",
                "error": "Invalid JSON format",
            }, 400
        try:
            days_old = validate_cleanup_request(json_data or {})
        except ValidationError as err:
            return {
                "success": False,
                "message": f"Validation error: {err.messages}",
                "error": f"Validation error: {err.messages}",
                "validation_errors": err.messages,
            }, 400
        cleaned_count = self.extraction_service.cleanup_old_scans(days_old)
        log_security_event(logger, "data_cleanup_performed", cleaned_count=cleaned_count, days_old=days_old)
        return {
            "success": True,
            "data": {"cleanedCount": cleaned_count, "daysOld": days_old},
            "message": f"Successfully cleaned up {cleaned_count} old scan results",
        }, 200

    def detect_crashed(self):
        timeout_minutes = request.args.get(
            'timeoutMinutes', self.api_config['crash_detection_timeout'], type=int
        )
        if timeout_minutes is None or timeout_minutes < 1 or timeout_minutes > self.api_config['max_crash_detection_timeout']:
            return {
                "success": False,
                "message": f"Timeout minutes must be between 1 and {self.api_config['max_crash_detection_timeout']}",
                "error": f"Timeout minutes must be between 1 and {self.api_config['max_crash_detection_timeout']}",
            }, 400

        crashed_ids = self.extraction_service.detect_crashed_jobs(timeout_minutes)
        return {
            "success": True,
            "data": {
                "crashedJobIds": crashed_ids,
                "crashedCount": len(crashed_ids),
                "timeoutMinutes": timeout_minutes,
            },
            "message": f"Detected {len(crashed_ids)} crashed jobs",
        }, 200

    def get_stats(self):
        return {"success": True, "data": self.extraction_service.get_service_statistics()}, 200

    def get_health(self):
        try:
            pipeline_info = self.extraction_service.get_pipeline_info()
            is_healthy = bool(pipeline_info.get('database_health'))
            payload = {
                "status": "healthy" if is_healthy else "unhealthy",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "service": self.config.DLT_PIPELINE_NAME,
                "version": self.config.APP_VERSION,
                "pipeline": pipeline_info,
            }
            return payload, (200 if is_healthy else 503)
        except Exception as exc:
            return {
                "status": "unhealthy",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "service": self.config.DLT_PIPELINE_NAME,
                "error": str(exc),
            }, 503


def create_v1_blueprint(handlers: APIHandlers) -> Blueprint:
    """Create /api/v1 compatibility blueprint aligned with TEST-GUIDELINES-V1.md."""
    v1_bp = Blueprint('api_v1', __name__, url_prefix='/api/v1')

    def _json_response(fn, *args, **kwargs):
        body, status = fn(*args, **kwargs)
        return jsonify(body), status

    @v1_bp.route('/health', methods=['GET'])
    def v1_health():
        return _json_response(handlers.get_health)

    @v1_bp.route('/stats', methods=['GET'])
    def v1_stats():
        return _json_response(handlers.get_stats)

    @v1_bp.route('/scan/start', methods=['POST'])
    def v1_start_scan():
        return _json_response(handlers.start_scan)

    @v1_bp.route('/scan/status/<string:scan_id>', methods=['GET'])
    @v1_bp.route('/scan/<string:scan_id>/status', methods=['GET'])
    def v1_scan_status(scan_id: str):
        return _json_response(handlers.get_scan_status, scan_id)

    @v1_bp.route('/scan/result/<string:scan_id>', methods=['GET'])
    @v1_bp.route('/results/<string:scan_id>/result', methods=['GET'])
    def v1_scan_result(scan_id: str):
        return _json_response(handlers.get_scan_results, scan_id)

    @v1_bp.route('/results/<string:scan_id>/tables', methods=['GET'])
    def v1_scan_tables(scan_id: str):
        return _json_response(handlers.get_available_tables, scan_id)

    @v1_bp.route('/scan/cancel/<string:scan_id>', methods=['POST'])
    @v1_bp.route('/scan/<string:scan_id>/cancel', methods=['POST'])
    def v1_cancel_scan(scan_id: str):
        return _json_response(handlers.cancel_scan, scan_id)

    @v1_bp.route('/scan/pause/<string:scan_id>', methods=['POST'])
    @v1_bp.route('/scan/<string:scan_id>/pause', methods=['POST'])
    def v1_pause_scan(scan_id: str):
        return _json_response(handlers.pause_scan, scan_id)

    @v1_bp.route('/scan/resume/<string:scan_id>', methods=['POST'])
    @v1_bp.route('/scan/<string:scan_id>/resume', methods=['POST'])
    def v1_resume_scan(scan_id: str):
        return _json_response(handlers.resume_scan, scan_id)

    @v1_bp.route('/scan/remove/<string:scan_id>', methods=['DELETE'])
    @v1_bp.route('/scan/<string:scan_id>/remove', methods=['DELETE'])
    def v1_remove_scan(scan_id: str):
        return _json_response(handlers.remove_scan, scan_id)

    @v1_bp.route('/scan/list', methods=['GET'])
    @v1_bp.route('/jobs/jobs', methods=['GET'])
    def v1_list_jobs():
        return _json_response(handlers.list_scans)

    @v1_bp.route('/scan/statistics', methods=['GET'])
    @v1_bp.route('/jobs/statistics', methods=['GET'])
    def v1_job_statistics():
        return _json_response(handlers.get_scan_statistics)

    @v1_bp.route('/pipeline/info', methods=['GET'])
    def v1_pipeline_info():
        return _json_response(handlers.get_pipeline_info)

    @v1_bp.route('/maintenance/cleanup', methods=['POST'])
    def v1_cleanup():
        return _json_response(handlers.cleanup_scans)

    @v1_bp.route('/maintenance/detect-crashed', methods=['POST'])
    def v1_detect_crashed():
        return _json_response(handlers.detect_crashed)

    return v1_bp


def create_api(config=None):
    """Create and configure the Flask-RESTX API and return (api, handlers)."""
    config = config or get_config()
    api_config = config.get_api_config()

    api = Api(
        title=config.APP_TITLE,
        version=config.APP_VERSION,
        description=config.APP_DESCRIPTION,
        doc=api_config['docs_path'],
        prefix=api_config['prefix'],
    )

    models = register_models(api)
    extraction_service = ExtractionService(config.get_extraction_config())
    handlers = APIHandlers(config, extraction_service)

    scan_ns = Namespace('scan', description='HubSpot Deals scan operations')
    deals_ns = Namespace('deals', description='HubSpot Deals schema and metadata')
    results_ns = Namespace('results', description='Extraction results operations')
    pipeline_ns = Namespace('pipeline', description='DLT pipeline operations')
    maintenance_ns = Namespace('maintenance', description='Maintenance operations')

    api.add_namespace(scan_ns)
    api.add_namespace(deals_ns)
    api.add_namespace(results_ns)
    api.add_namespace(pipeline_ns)
    api.add_namespace(maintenance_ns)

    @scan_ns.route('/start')
    class StartScan(Resource):
        @scan_ns.expect(models['scan_request_model'])
        @scan_ns.response(202, 'Scan accepted')
        @scan_ns.response(400, 'Invalid request data')
        @scan_ns.response(401, 'Unauthorized HubSpot token')
        @scan_ns.response(409, 'Scan already exists')
        def post(self):
            """Start a new HubSpot Deals extraction scan."""
            return handlers.start_scan()

    @scan_ns.route('/<string:scan_id>/status')
    class ScanStatus(Resource):
        @scan_ns.response(200, 'Scan status retrieved')
        @scan_ns.response(404, 'Scan not found')
        def get(self, scan_id):
            """Get the status of a specific scan."""
            return handlers.get_scan_status(scan_id)

    @scan_ns.route('/<string:scan_id>/cancel')
    class CancelScan(Resource):
        @scan_ns.response(200, 'Scan cancelled')
        @scan_ns.response(404, 'Scan not found')
        @scan_ns.response(409, 'Cannot cancel scan')
        def post(self, scan_id):
            """Cancel a pending or running scan."""
            return handlers.cancel_scan(scan_id)

    @scan_ns.route('/<string:scan_id>/pause')
    class PauseScan(Resource):
        @scan_ns.response(200, 'Scan paused')
        @scan_ns.response(404, 'Scan not found')
        @scan_ns.response(409, 'Cannot pause scan')
        def post(self, scan_id):
            """Pause a running or pending scan."""
            return handlers.pause_scan(scan_id)

    @scan_ns.route('/<string:scan_id>/resume')
    class ResumeScan(Resource):
        @scan_ns.response(202, 'Scan resuming')
        @scan_ns.response(404, 'Scan not found')
        @scan_ns.response(409, 'Cannot resume scan')
        def post(self, scan_id):
            """Resume a paused or crashed scan from its latest checkpoint."""
            return handlers.resume_scan(scan_id)

    @scan_ns.route('/list')
    class ListScans(Resource):
        @scan_ns.param('organizationId', 'Filter by organization ID')
        @scan_ns.param('limit', f'Number of results per page (max {api_config["max_scan_list_limit"]})', type=int)
        @scan_ns.param('offset', 'Number of results to skip', type=int)
        def get(self):
            """List all scans with optional filtering and pagination."""
            return handlers.list_scans()

    @scan_ns.route('/statistics')
    class ScanStatistics(Resource):
        @scan_ns.param('organizationId', 'Filter statistics by organization ID')
        def get(self):
            """Get scan job statistics."""
            return handlers.get_scan_statistics()

    @scan_ns.route('/<string:scan_id>/remove')
    class RemoveScan(Resource):
        @scan_ns.response(200, 'Scan removed')
        @scan_ns.response(404, 'Scan not found')
        @scan_ns.response(409, 'Cannot remove active scan')
        def delete(self, scan_id):
            """Remove a scan and its extracted data."""
            return handlers.remove_scan(scan_id)

    @results_ns.route('/<string:scan_id>/tables')
    class GetAvailableTables(Resource):
        @results_ns.response(200, 'Tables retrieved')
        @results_ns.response(404, 'Scan not found')
        @results_ns.response(409, 'Scan not completed')
        def get(self, scan_id):
            """Get available tables for a completed scan."""
            return handlers.get_available_tables(scan_id)

    @results_ns.route('/<string:scan_id>/result')
    class GetScanResults(Resource):
        @results_ns.param('tableName', 'Name of the table to query (default: deals)', default='deals')
        @results_ns.param('limit', f'Number of records per page (max {api_config["max_results_limit"]})', type=int)
        @results_ns.param('offset', 'Number of records to skip', type=int)
        @results_ns.response(200, 'Results retrieved')
        @results_ns.response(404, 'Scan or table not found')
        @results_ns.response(409, 'Scan not completed')
        def get(self, scan_id):
            """Get scan results with pagination and table selection."""
            return handlers.get_scan_results(scan_id)

    @deals_ns.route('/properties')
    class DealPropertiesInfo(Resource):
        def get(self):
            """List default HubSpot deal properties extracted by this service."""
            return {
                "success": True,
                "data": {
                    "defaultProperties": list(extraction_service.api_service.DEFAULT_DEAL_PROPERTIES),
                    "requiredScope": "crm.objects.deals.read",
                },
            }, 200

    @pipeline_ns.route('/info')
    class PipelineInfo(Resource):
        def get(self):
            """Get information about the DLT pipeline configuration."""
            return handlers.get_pipeline_info()

    @maintenance_ns.route('/cleanup')
    class Cleanup(Resource):
        @maintenance_ns.expect(models['cleanup_request_model'])
        def post(self):
            """Clean up old scan results."""
            return handlers.cleanup_scans()

    @maintenance_ns.route('/detect-crashed')
    class DetectCrashedJobs(Resource):
        @maintenance_ns.param('timeoutMinutes', 'Timeout in minutes for crash detection', type=int)
        def post(self):
            """Detect and mark crashed jobs."""
            return handlers.detect_crashed()

    @api.route('/stats')
    class ServiceStats(Resource):
        def get(self):
            """Get service statistics."""
            return handlers.get_stats()

    @api.route('/health')
    class Health(Resource):
        def get(self):
            """Health check endpoint."""
            return handlers.get_health()

    return api, handlers
