import csv
import io

from django.contrib.gis.geos import Point
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from audit.mixins import AuditLogMixin, AuditAction, _snapshot, _write_log
from . import geo
from .models import Program, Project, ProjectMilestone, MilestoneType
from .serializers import ProgramSerializer, ProjectSerializer, ProjectMilestoneSerializer, MilestoneTypeSerializer
from .permissions import ProgramPermission, ProjectPermission


class ProgramViewSet(AuditLogMixin, viewsets.ModelViewSet):
    queryset = Program.objects.all()
    serializer_class = ProgramSerializer
    permission_classes = [ProgramPermission]


class ProjectViewSet(AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = ProjectSerializer
    permission_classes = [ProjectPermission]

    def get_queryset(self):
        user = self.request.user
        qs = Project.objects.all()
        if user.role in ('regional_manager', 'engineer'):
            qs = qs.filter(region=user.region)
        params = self.request.query_params
        if params.get('region'):
            qs = qs.filter(region_id=params['region'])
        if params.get('program'):
            qs = qs.filter(program_id=params['program'])
        if params.get('status'):
            qs = qs.filter(overall_status_flag=params['status'])
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        if user.role in ('regional_manager', 'engineer'):
            instance = serializer.save(region=user.region)
        else:
            instance = serializer.save()
        _write_log(self.request, AuditAction.CREATE, instance, _snapshot(instance))

    def partial_update(self, request, *args, **kwargs):
        user = request.user
        if user.role == 'national_viewer':
            allowed_fields = {'priority_level'}
    LOCATION_CSV_COLUMNS = {
        'name', 'zone', 'hemisphere', 'easting', 'northing', 'datum', 'elevation',
    }

    @action(detail=False, methods=['post'], url_path='import-locations')
    def import_locations(self, request):
        """
        POST /api/projects/projects/import-locations/ with a `file` CSV
        upload. Columns: name (project code or name), zone, hemisphere,
        easting, northing, datum (optional, default wgs84), elevation
        (optional). Valid rows update the project's location; invalid
        rows are reported per-row without aborting the batch.
        """
        upload = request.FILES.get('file')
        if not upload:
            return Response(
                {'detail': 'Upload a CSV file in the "file" field.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            text = io.TextIOWrapper(upload.file, encoding='utf-8-sig')
            rows = list(csv.DictReader(text))
        except (UnicodeDecodeError, csv.Error) as exc:
            return Response(
                {'detail': f'Could not read CSV: {exc}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not rows or not {'name', 'zone', 'easting', 'northing'} <= set(rows[0]):
            return Response(
                {'detail': (
                    'CSV must have columns: name, zone, hemisphere, '
                    'easting, northing (datum, elevation optional).'
                )},
                status=status.HTTP_400_BAD_REQUEST,
            )

        updated, errors = [], []
        for i, row in enumerate(rows, start=2):  # header is row 1
            name = (row.get('name') or '').strip()
            if not name:
                errors.append({'row': i, 'errors': ['Missing project name/code.']})
                continue

            project = (
                Project.objects.filter(project_code__iexact=name).first()
                or Project.objects.filter(project_name__iexact=name).first()
            )
            if project is None:
                errors.append({'row': i, 'errors': [f'No project matching "{name}".']})
                continue

            datum = (row.get('datum') or 'wgs84').strip().lower()
            row_errors, warnings, resolved = geo.validate_utm(
                row.get('zone'), row.get('hemisphere'),
                row.get('easting'), row.get('northing'), datum,
            )
            if row_errors:
                errors.append({'row': i, 'errors': [str(v) for v in row_errors.values()]})
                continue

            try:
                elevation = float(row['elevation']) if row.get('elevation') else None
            except (TypeError, ValueError):
                errors.append({'row': i, 'errors': ['Elevation must be a number.']})
                continue

            project.gps_location = Point(resolved['lon'], resolved['lat'], srid=4326)
            project.input_mode = 'utm'
            project.utm_zone = resolved['zone']
            project.utm_hemisphere = resolved['hemisphere']
            project.utm_easting = resolved['easting']
            project.utm_northing = resolved['northing']
            project.datum = datum
            project.source_epsg = resolved['source_epsg']
            project.elevation = elevation
            project.save(update_fields=[
                'gps_location', 'input_mode', 'utm_zone', 'utm_hemisphere',
                'utm_easting', 'utm_northing', 'datum', 'source_epsg',
                'elevation', 'updated_at',
            ])
            entry = {'row': i, 'project_code': project.project_code}
            if warnings:
                entry['warnings'] = warnings
            updated.append(entry)

        return Response({'updated': updated, 'errors': errors})


class MilestoneTypeViewSet(AuditLogMixin, viewsets.ModelViewSet):
    queryset = MilestoneType.objects.all()
    serializer_class = MilestoneTypeSerializer
    permission_classes = [permissions.IsAuthenticated]


class ProjectMilestoneViewSet(AuditLogMixin, viewsets.ModelViewSet):
    serializer_class = ProjectMilestoneSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = ProjectMilestone.objects.all()
        project_id = self.request.query_params.get('project')
        if project_id:
            qs = qs.filter(project_id=project_id)
        if user.role in ('regional_manager', 'engineer'):
            return qs.filter(project__region=user.region)
        return qs