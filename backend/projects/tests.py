"""
Tests for projects/geo.py UTM conversion + the location endpoints.

The assertions use round-trip checks and rough bounds rather than
exact coordinates so small PROJ version differences don't break them.
"""

import io

from django.test import TestCase
from rest_framework.test import APIClient

from . import geo
from .models import Project
from geography.models import (
    Region, Zone, Woreda, ProjectType, WaterSource,
    IrrigationTechnology, IrrigationSystem, ProjectCategory,
    FinancingSource,
)
from accounts.models import User


class UTMConversionTests(TestCase):
    """Pure pyproj conversions — no DB needed."""

    EASTING, NORTHING = 445_000, 1_000_000

    def test_wgs84_zone37n_converts_to_ethiopia(self):
        lon, lat, epsg = geo.utm_to_wgs84(37, 'N', self.EASTING, self.NORTHING)
        self.assertEqual(epsg, 32637)
        self.assertTrue(37 < lon < 41, lon)
        self.assertTrue(8 < lat < 10, lat)
        self.assertTrue(geo.in_ethiopia(lat, lon))

    def test_southern_hemisphere_uses_32700_series(self):
        lon, lat, epsg = geo.utm_to_wgs84(37, 'S', self.EASTING, self.NORTHING)
        self.assertEqual(epsg, 32737)
        self.assertLess(lat, 0)

    def test_adindan_shifted_relative_to_wgs84(self):
        """Same UTM numbers, different datum -> different WGS84 point."""
        wgs_lon, wgs_lat, wgs_epsg = geo.utm_to_wgs84(
            37, 'N', self.EASTING, self.NORTHING, 'wgs84')
        adi_lon, adi_lat, adi_epsg = geo.utm_to_wgs84(
            37, 'N', self.EASTING, self.NORTHING, 'adindan')
        self.assertEqual(wgs_epsg, 32637)
        self.assertEqual(adi_epsg, 20137)
        # Adindan->WGS84 shift for Ethiopia is on the order of ~200m,
        # so the points must differ but still be close.
        self.assertNotAlmostEqual(wgs_lon, adi_lon, places=4)
        self.assertNotAlmostEqual(wgs_lat, adi_lat, places=4)
        self.assertAlmostEqual(wgs_lon, adi_lon, places=2)
        self.assertAlmostEqual(wgs_lat, adi_lat, places=2)

    def test_adindan_rejects_southern_hemisphere(self):
        with self.assertRaises(ValueError):
            geo.utm_to_wgs84(37, 'S', self.EASTING, self.NORTHING, 'adindan')

    def test_adindan_rejects_zone_outside_33_38(self):
        with self.assertRaises(ValueError):
            geo.utm_to_wgs84(40, 'N', self.EASTING, self.NORTHING, 'adindan')

    def test_round_trip(self):
        lon, lat, _ = geo.utm_to_wgs84(37, 'N', self.EASTING, self.NORTHING)
        zone, hemi, e, n, epsg = geo.wgs84_to_utm(lon, lat)
        self.assertEqual((zone, hemi, epsg), (37, 'N', 32637))
        self.assertAlmostEqual(e, self.EASTING, places=3)
        self.assertAlmostEqual(n, self.NORTHING, places=3)

    def test_zone_for_longitude(self):
        self.assertEqual(geo.zone_for_longitude(39.0), 37)
        self.assertEqual(geo.zone_for_longitude(36.0), 37)
        self.assertEqual(geo.zone_for_longitude(35.9), 36)

    def test_validate_utm_range_errors(self):
        errors, _, _ = geo.validate_utm(0, 'N', 445000, 1000000, 'wgs84')
        self.assertIn('utm_zone', errors)
        errors, _, _ = geo.validate_utm(61, 'N', 445000, 1000000, 'wgs84')
        self.assertIn('utm_zone', errors)
        errors, _, _ = geo.validate_utm(37, 'X', 445000, 1000000, 'wgs84')
        self.assertIn('utm_hemisphere', errors)
        errors, _, _ = geo.validate_utm(37, 'N', 50_000, 1000000, 'wgs84')
        self.assertIn('utm_easting', errors)
        errors, _, _ = geo.validate_utm(37, 'N', 445000, 12_000_000, 'wgs84')
        self.assertIn('utm_northing', errors)

    def test_validate_utm_outside_ethiopia_warns(self):
        # Valid UTM but zone 45 puts the point far from Ethiopia.
        errors, warnings, resolved = geo.validate_utm(
            45, 'N', 445000, 1000000, 'wgs84')
        self.assertEqual(errors, {})
        self.assertTrue(any('outside Ethiopia' in w for w in warnings))

    def test_validate_utm_southern_hemisphere_warns(self):
        errors, warnings, resolved = geo.validate_utm(
            37, 'S', 445000, 9_000_000, 'wgs84')
        self.assertEqual(errors, {})
        self.assertTrue(warnings)

    def test_to_dms(self):
        self.assertEqual(geo.to_dms(9.145, is_lat=True), '9°08′42.0″N')
        self.assertEqual(geo.to_dms(-33.8688, is_lat=True), '33°52′07.7″S')
        self.assertTrue(geo.to_dms(40.4897, is_lat=False).endswith('E'))


class LocationAPITests(TestCase):
    """Create/update via the project API with UTM input."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            email='admin@example.com', password='pass',
            full_name='Admin', role='admin')
        cls.region = Region.objects.create(name='Amhara')
        cls.zone = Zone.objects.create(name='North Gondar', region=cls.region)
        cls.woreda = Woreda.objects.create(name='Gondar', zone=cls.zone)
        cls.ptype = ProjectType.objects.create(name='Small-scale')
        cls.wsrc = WaterSource.objects.create(name='River')
        cls.itech = IrrigationTechnology.objects.create(name='Surface')
        cls.isys = IrrigationSystem.objects.create(name='Gravity')
        cls.cat = ProjectCategory.objects.create(name='New')
        cls.fin = FinancingSource.objects.create(name='GoE')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _payload(self, **extra):
        payload = {
            'project_name': 'Test Scheme',
            'project_code': 'TST-01',
            'region': self.region.id,
            'zone': self.zone.id,
            'woreda': self.woreda.id,
            'project_type': self.ptype.id,
            'water_source': self.wsrc.id,
            'irrigation_technology': self.itech.id,
            'irrigation_system': self.isys.id,
            'category': self.cat.id,
            'financing_source': self.fin.id,
        }
        payload.update(extra)
        return payload

    def test_create_with_utm_sets_wgs84_and_audit_fields(self):
        res = self.client.post('/api/projects/projects/', self._payload(
            input_mode='utm',
            utm_zone=37, utm_hemisphere='N',
            utm_easting=445000, utm_northing=1000000,
            datum='wgs84', elevation=2133, position_method='gps',
        ), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        p = Project.objects.get(project_code='TST-01')
        self.assertIsNotNone(p.gps_location)
        self.assertEqual(p.source_epsg, 32637)
        self.assertEqual(p.input_mode, 'utm')
        self.assertEqual(p.utm_zone, 37)
        self.assertTrue(geo.in_ethiopia(p.gps_location.y, p.gps_location.x))
        # Representation carries GeoJSON + DMS
        self.assertEqual(res.data['location']['type'], 'Point')
        self.assertTrue(res.data['dms']['latitude'].endswith('N'))
        self.assertEqual(res.data['location_warnings'], [])

    def test_create_with_adindan_records_epsg(self):
        res = self.client.post('/api/projects/projects/', self._payload(
            project_code='TST-02',
            utm_zone=37, utm_hemisphere='N',
            utm_easting=445000, utm_northing=1000000,
            datum='adindan',
        ), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['source_epsg'], 20137)

    def test_invalid_utm_returns_field_errors(self):
        res = self.client.post('/api/projects/projects/', self._payload(
            utm_zone=99, utm_hemisphere='N',
            utm_easting=445000, utm_northing=1000000,
        ), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('utm_zone', res.data)

    def test_decimal_latlon_still_works(self):
        res = self.client.post('/api/projects/projects/', self._payload(
            latitude=9.03, longitude=38.75,
        ), format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['source_epsg'], 4326)
        self.assertAlmostEqual(res.data['latitude'], 9.03, places=4)

    def test_csv_import_updates_locations_with_per_row_errors(self):
        self.client.post('/api/projects/projects/', self._payload(), format='json')
        csv_data = (
            'name,zone,hemisphere,easting,northing,datum,elevation\n'
            'TST-01,37,N,445000,1000000,wgs84,2100\n'
            'NOPE-99,37,N,445000,1000000,wgs84,\n'
            'TST-01,99,N,445000,1000000,wgs84,\n'
        )
        res = self.client.post(
            '/api/projects/projects/import-locations/',
            {'file': io.BytesIO(csv_data.encode())},
            format='multipart',
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(len(res.data['updated']), 1)
        self.assertEqual(len(res.data['errors']), 2)
        p = Project.objects.get(project_code='TST-01')
        self.assertIsNotNone(p.gps_location)
        self.assertEqual(p.elevation, 2100)

    def test_csv_import_missing_columns_400(self):
        res = self.client.post(
            '/api/projects/projects/import-locations/',
            {'file': io.BytesIO(b'a,b,c\n1,2,3\n')},
            format='multipart',
        )
        self.assertEqual(res.status_code, 400)
