import logging
from decimal import Decimal

from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, render
from django.utils.dateparse import parse_date
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from audit.mixins import AuditLogMixin
from .models import (
    Contract,
    VariationOrder,
    ExtensionOfTime,
    IPC,
    Claim,
    BOQSection,
    BOQItem,
    PhysicalProgress,
    IPCLineItem,
)

from .permissions import ContractScopedPermission
from .services import boq_import, boq_progress

from .serializers import (
    ContractSerializer,
    VariationOrderSerializer,
    ExtensionOfTimeSerializer,
    IPCSerializer,
    ClaimSerializer,
    BOQSectionSerializer,
    BOQItemSerializer,
    PhysicalProgressSerializer,
    IPCLineItemSerializer,
)

logger = logging.getLogger(__name__)


def contract_detail(request, contract_id):

    contract = get_object_or_404(
        Contract,
        contract_id=contract_id
    )

    claims = contract.claims.all()
    ipcs = contract.ipcs.all()
    variation_orders = contract.variation_orders.all()
    extensions_of_time = contract.extensions_of_time.all()

    context = {
        "contract": contract,
        "claims": claims,
        "ipcs": ipcs,
        "variation_orders": variation_orders,
        "extensions_of_time": extensions_of_time,
    }

    return render(
        request,
        "contracts/contract_detail.html",
        context
    )


def _jsonable(value):
    """Decimals as strings (no float rounding), recursively."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _boq_report(result, contract):
    return _jsonable({
        'ok': result.ok,
        'errors': [{'sheet': s, 'row': r, 'message': m} for s, r, m in result.errors],
        'warnings': [{'sheet': s, 'row': r, 'message': m} for s, r, m in result.warnings],
        'preview': boq_import.build_preview(result, contract) if result.ok else None,
        'replacement': boq_import.replacement_status(contract),
    })


class ContractViewSet(AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = ContractSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _parse_boq_upload(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            return None, Response({'detail': 'Choose the filled SSIP BOQ template (.xlsx) to upload.'},
                                  status=status.HTTP_400_BAD_REQUEST)
        try:
            boq_import.validate_upload(upload)
            result = boq_import.parse_boq_workbook(upload)
        except boq_import.BOQImportError as exc:
            return None, Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            logger.exception('BOQ import: unexpected failure while reading %s', upload.name)
            return None, Response(
                {'detail': 'The file could not be read as the SSIP BOQ template. Open it in Excel, '
                           'save it again as .xlsx and upload it again.'},
                status=status.HTTP_400_BAD_REQUEST)
        return (upload, result), None

    @action(detail=True, methods=['get'], url_path='boq-progress',
            permission_classes=[ContractScopedPermission])
    def boq_progress_report(self, request, pk=None):
        """Physical progress (by bill and overall) and financial progress. Read-only; optional ?as_of=YYYY-MM-DD."""
        contract = self.get_object()
        as_of = None
        raw = request.query_params.get('as_of')
        if raw:
            try:
                as_of = parse_date(raw)
            except ValueError:
                as_of = None
            if as_of is None:
                return Response({'detail': 'as_of must be a date in the form YYYY-MM-DD.'},
                                status=status.HTTP_400_BAD_REQUEST)
        return Response(_jsonable(boq_progress.contract_boq_progress(contract, as_of)))

    @action(detail=True, methods=['post'], url_path='boq-import/preview',
            parser_classes=[MultiPartParser, FormParser], permission_classes=[ContractScopedPermission])
    def boq_import_preview(self, request, pk=None):
        """Validate the uploaded template and show what would be imported. Nothing is saved."""
        contract = self.get_object()
        parsed, error = self._parse_boq_upload(request)
        if error:
            return error
        _, result = parsed
        return Response(_boq_report(result, contract))

    @action(detail=True, methods=['post'], url_path='boq-import/confirm',
            parser_classes=[MultiPartParser, FormParser], permission_classes=[ContractScopedPermission])
    def boq_import_confirm(self, request, pk=None):
        """Re-validate the uploaded template and import it. Send replace=true to replace an existing BOQ."""
        from audit.mixins import AuditAction, _snapshot, _write_log

        contract = self.get_object()
        parsed, error = self._parse_boq_upload(request)
        if error:
            return error
        upload, result = parsed
        if not result.ok:
            return Response(_boq_report(result, contract), status=status.HTTP_400_BAD_REQUEST)

        replace = str(request.data.get('replace', '')).lower() in ('1', 'true', 'yes', 'on')
        try:
            outcome = boq_import.import_boq(
                contract, result, user=request.user, file_name=upload.name, replace=replace)
        except boq_import.BOQImportError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)

        snapshot = _snapshot(outcome.log)
        snapshot['legacy_lines_removed'] = outcome.legacy_lines_removed
        snapshot['legacy_lines_csv'] = outcome.legacy_csv_path
        _write_log(request, AuditAction.CREATE, outcome.log, snapshot)
        return Response(_jsonable({
            'detail': 'BOQ imported and locked.',
            'log_id': outcome.log.pk,
            'file_name': outcome.log.file_name,
            'boq_total': outcome.log.boq_total,
            'sections': outcome.sections,
            'items': outcome.items,
            'replaced_existing': outcome.replaced,
            'legacy_lines_removed': outcome.legacy_lines_removed,
            'legacy_lines_csv': outcome.legacy_csv_path,
            'comparison': boq_import.compare_with_contract(result, contract.contract_amount),
        }), status=status.HTTP_201_CREATED)

    def get_queryset(self):
        user = self.request.user
        qs = (
            Contract.objects
            .select_related('project', 'contractor_org', 'consultant_org')
            .prefetch_related('variation_orders', 'extensions_of_time', 'ipcs', 'claims')
            .annotate(_has_boq=Exists(BOQItem.objects.filter(contract=OuterRef('pk'))))
            .all()
        )

        project_id = self.request.query_params.get('project')
        if project_id:
            qs = qs.filter(project_id=project_id)

        if user.role in ('regional_manager', 'engineer'):
            # Regional managers can only see contracts for projects in their region
            return qs.filter(project__region=user.region)
        
        # Admins and national viewers see all contracts
        return qs

    def list(self, request, *args, **kwargs):
        # One grouped query gives every contract its physical % so the list
        # serializer doesn't run 2 queries per contract. Same evaluated rows
        # feed the map and the serializer (no double fetch).
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        rows = page if page is not None else queryset
        self._physical_pct_map = boq_progress.physical_progress_bulk(list(rows))
        serializer = self.get_serializer(rows, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['physical_pct_map'] = getattr(self, '_physical_pct_map', None)
        return context


class ContractChildViewSet(AuditLogMixin, viewsets.ModelViewSet):
    """
    Base for the lifecycle viewsets (VO / EoT / IPC / Claim).
    Honors ?contract=<id> and keeps regional managers inside their region,
    mirroring ContractViewSet.get_queryset.
    """
    permission_classes = [ContractScopedPermission]

    def get_queryset(self):
        user = self.request.user
        qs = self.queryset.select_related('contract', 'contract__project').all()

        contract_id = self.request.query_params.get('contract')
        if contract_id:
            qs = qs.filter(contract_id=contract_id)

        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(contract__project__region=user.region)

        return qs


class VariationOrderViewSet(ContractChildViewSet):
    queryset = VariationOrder.objects.all()
    serializer_class = VariationOrderSerializer


class ExtensionOfTimeViewSet(ContractChildViewSet):
    queryset = ExtensionOfTime.objects.all()
    serializer_class = ExtensionOfTimeSerializer


class IPCViewSet(ContractChildViewSet):
    queryset = IPC.objects.all()
    serializer_class = IPCSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        boq_status = self.request.query_params.get('boq_status')
        if boq_status:
            qs = qs.filter(boq_status=boq_status)
        return qs

    @action(detail=True, methods=['get', 'put'], url_path='boq-breakdown')
    def boq_breakdown(self, request, pk=None):
        """
        Per-BOQ-line quantity breakdown behind this IPC.
        GET returns every line plus totals/verdict/warnings.
        PUT saves quantity_this_period lines atomically (edit rules apply).
        """
        from .services import ipc_breakdown as breakdown
        ipc = self.get_object()
        if request.method == 'GET':
            return Response(breakdown.breakdown_payload(ipc))
        result = breakdown.save_breakdown(
            ipc,
            lines_payload=request.data.get('lines', []),
            user=request.user,
            reason=request.data.get('reason', ''),
        )
        return Response(result)


class ClaimViewSet(ContractChildViewSet):
    queryset = Claim.objects.all()
    serializer_class = ClaimSerializer


# ============================================================================
# BOQ ViewSets
# ============================================================================

class BOQLockMixin:
    """Sections and items of an imported (locked) BOQ cannot be edited one by one."""

    def _ensure_unlocked(self, contract):
        if contract.boq_locked_at:
            raise PermissionDenied(
                'This BOQ was imported and is locked. To change it, import a corrected file '
                '(possible until physical progress or IPC quantities are recorded).'
            )

    def perform_create(self, serializer):
        self._ensure_unlocked(serializer.validated_data['contract'])
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self._ensure_unlocked(serializer.instance.contract)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._ensure_unlocked(instance.contract)
        super().perform_destroy(instance)


class BOQSectionViewSet(BOQLockMixin, AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = BOQSectionSerializer
    permission_classes = [ContractScopedPermission]

    def get_queryset(self):
        user = self.request.user
        qs = (
            BOQSection.objects
            .select_related('contract', 'contract__project', 'parent_section')
            .prefetch_related('items', 'child_sections', 'child_sections__items')
        )
        contract_id = self.request.query_params.get('contract')
        if contract_id:
            qs = qs.filter(contract_id=contract_id)
        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(contract__project__region=user.region)
        return qs


class BOQItemViewSet(BOQLockMixin, AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = BOQItemSerializer
    permission_classes = [ContractScopedPermission]

    def get_queryset(self):
        user = self.request.user
        qs = BOQItem.objects.select_related('section', 'contract', 'contract__project')
        contract_id = self.request.query_params.get('contract')
        if contract_id:
            qs = qs.filter(contract_id=contract_id)
        section_id = self.request.query_params.get('section')
        if section_id:
            qs = qs.filter(section_id=section_id)
        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(contract__project__region=user.region)
        return qs


class PhysicalProgressViewSet(AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = PhysicalProgressSerializer
    permission_classes = [ContractScopedPermission]

    def get_queryset(self):
        user = self.request.user
        qs = PhysicalProgress.objects.select_related(
            'boq_item', 'boq_item__contract', 'boq_item__contract__project', 'recorded_by'
        )
        contract_id = self.request.query_params.get('contract')
        if contract_id:
            qs = qs.filter(boq_item__contract_id=contract_id)
        boq_item_id = self.request.query_params.get('boq_item')
        if boq_item_id:
            qs = qs.filter(boq_item_id=boq_item_id)
        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(boq_item__contract__project__region=user.region)
        return qs

    def perform_create(self, serializer):
        from audit.mixins import AuditAction, _snapshot, _write_log
        instance = serializer.save(recorded_by=self.request.user)
        _write_log(self.request, AuditAction.CREATE, instance, _snapshot(instance))


class PendingApprovalsView(APIView):
    """
    GET  /contracts/pending-approvals/          -> pending IPCs + physical readings
    POST /contracts/pending-approvals/          -> approve the listed ids

    Managers see their region, admins see everything; everyone else is refused.
    Approving goes through the normal serializers so the same validation and
    approver stamping apply as when approving a single record.
    """
    permission_classes = [permissions.IsAuthenticated]

    def _check_role(self, request):
        if request.user.role not in ('admin', 'regional_manager'):
            raise PermissionDenied('Only managers can review pending approvals.')

    def _scoped(self, request):
        # rejected items wait for the engineer to correct them, so they leave the queue
        ipcs = IPC.objects.filter(
            approved_date__isnull=True, rejection_reason=''
        ).select_related('contract', 'contract__project', 'approved_by')
        readings = PhysicalProgress.objects.filter(
            approved_date__isnull=True, rejection_reason=''
        ).select_related(
            'boq_item', 'boq_item__contract', 'boq_item__contract__project', 'recorded_by')
        if request.user.role == 'regional_manager':
            ipcs = ipcs.filter(contract__project__region=request.user.region)
            readings = readings.filter(
                boq_item__contract__project__region=request.user.region)
        return ipcs, readings

    def get(self, request):
        self._check_role(request)
        ipcs, readings = self._scoped(request)
        return Response({
            'ipcs': [{
                'id': str(i.pk),
                'contract_id': str(i.contract_id),
                'contract_number': i.contract.contract_number,
                'ipc_number': i.ipc_number,
                'ipc_date': i.ipc_date,
                'certified_amount': i.certified_amount,
            } for i in ipcs.order_by('contract__contract_number', 'sequence')],
            'physical_progress': [{
                'id': str(p.pk),
                'contract_id': str(p.boq_item.contract_id),
                'contract_number': p.boq_item.contract.contract_number,
                'item_no': p.boq_item.item_no,
                'description': p.boq_item.description,
                'unit': p.boq_item.unit,
                'record_date': p.record_date,
                'actual_qty_completed': p.actual_qty_completed,
                'recorded_by_name': p.recorded_by.full_name if p.recorded_by else None,
            } for p in readings.order_by(
                'boq_item__contract__contract_number', 'boq_item__item_no', 'record_date')],
        })

    def post(self, request):
        from datetime import date
        from audit.mixins import AuditAction, _diff, _snapshot, _write_log

        self._check_role(request)
        ipcs, readings = self._scoped(request)
        approved, failed = [], []
        today = date.today().isoformat()

        batches = (
            ('ipcs', ipcs, IPCSerializer),
            ('physical_progress', readings, PhysicalProgressSerializer),
        )
        for key, queryset, serializer_class in batches:
            ids = request.data.get(key) or []
            # oldest first so cumulative-quantity checks see earlier readings approved
            order = ('sequence',) if key == 'ipcs' else ('record_date',)
            for obj in queryset.filter(pk__in=ids).order_by(*order):
                old = _snapshot(obj)
                serializer = serializer_class(
                    obj, data={'approved_date': today}, partial=True,
                    context={'request': request})
                if not serializer.is_valid():
                    failed.append({'type': key, 'id': str(obj.pk), 'errors': serializer.errors})
                    continue
                instance = serializer.save()
                diff = _diff(old, _snapshot(instance))
                if diff:
                    _write_log(request, AuditAction.UPDATE, instance, diff)
                approved.append({'type': key, 'id': str(obj.pk)})

        return Response({'approved': approved, 'failed': failed})


class RejectPendingView(PendingApprovalsView):
    """
    POST /contracts/pending-approvals/reject/ {ipcs: [...], physical_progress: [...], reason}

    Sends pending records back to the engineer with a reason. They stay pending
    (never counted); an engineer edit puts them back in the queue.
    """
    http_method_names = ['post', 'options']

    def post(self, request):
        from django.utils import timezone
        from audit.mixins import AuditAction, _diff, _snapshot, _write_log

        self._check_role(request)
        reason = str(request.data.get('reason') or '').strip()
        if not reason:
            return Response({'reason': 'A reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

        ipcs, readings = self._scoped(request)
        rejected = []
        for key, queryset in (('ipcs', ipcs), ('physical_progress', readings)):
            ids = request.data.get(key) or []
            for obj in queryset.filter(pk__in=ids):
                old = _snapshot(obj)
                obj.rejection_reason = reason
                obj.rejected_by = request.user
                obj.rejected_at = timezone.now()
                obj.save()
                diff = _diff(old, _snapshot(obj))
                if diff:
                    _write_log(request, AuditAction.UPDATE, obj, diff)
                rejected.append({'type': key, 'id': str(obj.pk)})
        return Response({'rejected': rejected})


class IPCLineItemViewSet(AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = IPCLineItemSerializer
    permission_classes = [ContractScopedPermission]

    def get_queryset(self):
        user = self.request.user
        qs = IPCLineItem.objects.select_related(
            'boq_item', 'boq_item__contract', 'boq_item__contract__project', 'ipc'
        )
        contract_id = self.request.query_params.get('contract')
        if contract_id:
            qs = qs.filter(boq_item__contract_id=contract_id)
        ipc_id = self.request.query_params.get('ipc')
        if ipc_id:
            qs = qs.filter(ipc_id=ipc_id)
        boq_item_id = self.request.query_params.get('boq_item')
        if boq_item_id:
            qs = qs.filter(boq_item_id=boq_item_id)
        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(boq_item__contract__project__region=user.region)
        return qs

    def perform_create(self, serializer):
        from audit.mixins import AuditAction, _snapshot, _write_log
        instance = serializer.save(recorded_by=self.request.user)
        _write_log(self.request, AuditAction.CREATE, instance, _snapshot(instance))