import math

from rest_framework import serializers
from django.contrib.gis.geos import Point
from . import geo
from .models import Program, Project, ProjectMilestone, MilestoneType
from .ethiopia_boundary import is_in_ethiopia


class ProgramSerializer(serializers.ModelSerializer):
    project_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Program
        fields = '__all__'

    def get_project_count(self, obj):
        return obj.projects.count()


class ProjectSerializer(serializers.ModelSerializer):
    latitude = serializers.FloatField(required=False, allow_null=True, write_only=True)
    longitude = serializers.FloatField(required=False, allow_null=True, write_only=True)
    
    # Read-only fields for displaying lookup names
    crop_names = serializers.StringRelatedField(source='crops', many=True, read_only=True)

    region_name = serializers.CharField(source='region.name', read_only=True)
    zone_name = serializers.CharField(source='zone.name', read_only=True)
    woreda_name = serializers.CharField(source='woreda.name', read_only=True)
    kebele_name = serializers.CharField(source='kebele.name', read_only=True)
    project_type_name = serializers.CharField(source='project_type.name', read_only=True)
    water_source_name = serializers.CharField(source='water_source.name', read_only=True)
    irrigation_technology_name = serializers.CharField(source='irrigation_technology.name', read_only=True)
    irrigation_system_name = serializers.CharField(source='irrigation_system.name', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)
    financing_source_name = serializers.CharField(source='financing_source.name', read_only=True)
    program_name = serializers.CharField(source='program.name', read_only=True, default='')

    class Meta:
        model = Project
        fields = '__all__'
        read_only_fields = ['project_id', 'created_at', 'updated_at', 'gps_location']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        fields = (
            'target_beneficiaries_thh',
            'target_beneficiaries_male',
            'target_beneficiaries_female',
        )
        values = {
            f: attrs[f] if f in attrs else getattr(self.instance, f, None)
            for f in fields
        }
        if all(v is not None for v in values.values()):
            total = values['target_beneficiaries_male'] + values['target_beneficiaries_female']
            if values['target_beneficiaries_thh'] != total:
                raise serializers.ValidationError({
                    'target_beneficiaries_thh': (
                        'Target Beneficiaries (Households) must equal '
                        'Male Beneficiaries + Female Beneficiaries '
                        f'({total}).'
                    )
                })
        return self._resolve_location(attrs)

    def _resolve_location(self, attrs):
        """
        Turn the submitted location input into gps_location (WGS84) and
        stamp source_epsg/input_mode. UTM input wins over lat/lon.
        Warnings (plausibility) are stashed on the serializer for the
        response; errors raise ValidationError keyed to the UTM fields.
        """
        mode = attrs.get('input_mode') or ''

        utm_vals = [
            attrs.get('utm_zone'), attrs.get('utm_hemisphere'),
            attrs.get('utm_easting'), attrs.get('utm_northing'),
        ]
        utm_complete = all(v is not None and v != '' for v in utm_vals)

        if mode == 'utm' and not utm_complete:
            raise serializers.ValidationError({
                'utm': 'UTM mode requires zone, hemisphere, easting and northing.'
            })

        if utm_complete and mode not in ('decimal', 'map'):
            errors, warnings, resolved = geo.validate_utm(
                attrs['utm_zone'], attrs['utm_hemisphere'],
                attrs['utm_easting'], attrs['utm_northing'],
                attrs.get('datum') or geo.DATUM_WGS84,
            )
            if errors:
                raise serializers.ValidationError(errors)
            attrs['gps_location'] = Point(resolved['lon'], resolved['lat'], srid=4326)
            attrs['source_epsg'] = resolved['source_epsg']
            attrs['input_mode'] = 'utm'
            attrs['utm_zone'] = resolved['zone']
            attrs['utm_hemisphere'] = resolved['hemisphere']
            attrs['utm_easting'] = resolved['easting']
            attrs['utm_northing'] = resolved['northing']
            return attrs

        lat, lon = attrs.get('latitude'), attrs.get('longitude')
        has_lat_key = 'latitude' in attrs or 'longitude' in attrs
        if lat is not None and lon is not None:
            attrs['gps_location'] = Point(float(lon), float(lat), srid=4326)
            attrs['source_epsg'] = 4326
            if not mode:
                attrs['input_mode'] = 'decimal'
        elif has_lat_key and lat is None and lon is None:
            # Explicitly cleared: drop the point and the original input.
            attrs['gps_location'] = None
            attrs['input_mode'] = ''
            attrs['source_epsg'] = None
            attrs['utm_zone'] = attrs['utm_hemisphere'] = None
            attrs['utm_easting'] = attrs['utm_northing'] = None
        elif has_lat_key:
            raise serializers.ValidationError(
                {'latitude': 'Provide both latitude and longitude, or neither.'}
            )
        return attrs

    def _check_coord(self, value, label):
        if value is not None and not math.isfinite(value):
            raise serializers.ValidationError(f'{label} must be a valid number.')
        return value

    def validate_latitude(self, value):
        return self._check_coord(value, 'Latitude')

    def validate_longitude(self, value):
        return self._check_coord(value, 'Longitude')

    def create(self, validated_data):
        validated_data.pop('latitude', None)
        validated_data.pop('longitude', None)
        
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data.pop('latitude', None)
        validated_data.pop('longitude', None)
        return super().update(instance, validated_data)
    
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        if instance.gps_location:
            lon, lat = instance.gps_location.x, instance.gps_location.y
            representation['latitude'] = lat
            representation['longitude'] = lon
            representation['location'] = {
                'type': 'Point',
                'coordinates': [lon, lat],
            }
            representation['dms'] = {
                'latitude': geo.to_dms(lat, is_lat=True),
                'longitude': geo.to_dms(lon, is_lat=False),
            }
            warnings = geo.plausibility_warnings(
                lat, lon,
                zone=instance.utm_zone, hemisphere=instance.utm_hemisphere,
            )
        else:
            representation['latitude'] = None
            representation['longitude'] = None
            representation['location'] = None
            representation['dms'] = None
            warnings = []
        representation['location_warnings'] = warnings

        # Report live progress per field: measured contract data (BOQ
        # quantities + certified IPCs) is the source of truth, the latest
        # ProgressRecord is the fallback for projects without measurable
        # contract data, and the denormalized columns are the last resort.
        measured = instance.measured_progress()
        latest = None
        if measured['physical'] is None or measured['financial'] is None:
            latest = instance.progress_records.order_by('-record_date').first()

        if measured['physical'] is not None:
            representation['physical_status_pct'] = float(measured['physical'])
        elif latest:
            representation['physical_status_pct'] = float(latest.physical_progress_pct)

        if measured['financial'] is not None:
            representation['financial_status_pct'] = float(measured['financial'])
        elif latest:
            representation['financial_status_pct'] = float(latest.financial_progress_pct)
        representation['financial_pct_exceeded'] = measured['financial_exceeded']
        representation['approved_variation_orders_total'] = float(
            measured['approved_variation_orders_total'])
        return representation

class MilestoneTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = MilestoneType
        fields = '__all__'


class ProjectMilestoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectMilestone
        fields = '__all__'